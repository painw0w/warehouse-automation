"""Invoice extraction and receipt posting services.

These functions are synchronous on purpose: Django ORM and the GigaChat SDK
are synchronous. Telegram handlers call them through ``sync_to_async``.
"""

from __future__ import annotations

import hashlib
import logging
import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from typing import Literal

from asgiref.sync import sync_to_async
from django.conf import settings
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.utils import timezone
from gigachat import GigaChat
from gigachat.models import Chat, Messages, MessagesRole
from pydantic import BaseModel, Field, ValidationError

from .models import (
    Fitting,
    PurchaseOrder,
    PurchaseOrderItem,
    StockTransaction,
    Supplier,
    SupplierFittingMapping,
    SupplierInvoiceDocument,
    SupplierInvoiceItem,
)


logger = logging.getLogger(__name__)

INVOICE_SCHEMA = {
    "type": "object",
    "properties": {
        "supplier_name": {"type": "string"},
        "supplier_inn": {"type": "string", "description": "ИНН поставщика, только цифры; пустая строка, если отсутствует"},
        "invoice_number": {"type": "string"},
        "invoice_date": {"type": "string", "description": "ISO date YYYY-MM-DD; empty if unreadable"},
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "description": {"type": "string"},
                    "supplier_sku": {"type": "string", "description": "Supplier or printed item code; empty if absent"},
                    "line_type": {"type": "string", "enum": ["STOCK", "SERVICE", "OTHER"]},
                    "quantity": {"type": "number", "exclusiveMinimum": 0},
                    "unit": {"type": "string"},
                    "unit_price": {"type": ["number", "null"]},
                },
                "required": ["description", "supplier_sku", "line_type", "quantity", "unit", "unit_price"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["supplier_name", "supplier_inn", "invoice_number", "invoice_date", "items"],
    "additionalProperties": False,
}

INVOICE_PROMPT = """Извлеки из вложенного счёта поставщика данные для складской системы.
Верни только поля, видимые в документе. Не угадывай и не исправляй артикулы.
Если текст поля неразборчив или отсутствует, верни пустую строку; если цены нет,
верни null. Включи каждую строку таблицы, но не включай итоги, НДС и оплату.
Извлеки ИНН поставщика как 10 или 12 цифр без пробелов в поле supplier_inn;
если ИНН отсутствует или неразборчив, верни пустую строку.
Для каждой строки укажи line_type: STOCK — физическая фурнитура/товар на склад,
SERVICE — доставка, работа или услуга, OTHER — прочая не складская строка.
Доставку и услуги никогда не помечай как STOCK. Для каждой строки верни description,
supplier_sku, line_type, quantity, unit, unit_price. quantity должна быть положительным числом.
invoice_date верни как YYYY-MM-DD. Все суммы и количества верни числами, десятичный
разделитель — точка. Если документ не является счётом поставщика или позиции
невозможно разобрать, верни пустой массив items.
"""


class ParsedInvoiceItem(BaseModel):
    description: str = Field(min_length=1, max_length=500)
    supplier_sku: str = Field(default="", max_length=100)
    line_type: Literal["STOCK", "SERVICE", "OTHER"] = "STOCK"
    quantity: Decimal = Field(gt=0)
    unit: str = Field(default="", max_length=30)
    unit_price: Decimal | None = Field(default=None, ge=0)


class ParsedInvoice(BaseModel):
    supplier_name: str = Field(default="", max_length=255)
    supplier_inn: str = Field(default="", max_length=30)
    invoice_number: str = Field(default="", max_length=100)
    invoice_date: str = Field(default="", max_length=30)
    items: list[ParsedInvoiceItem] = Field(default_factory=list)


class InvoiceProcessingError(Exception):
    """A safe, user-facing invoice processing error."""


def _parse_invoice_date(value: str) -> date | None:
    value = value.strip()
    if not value:
        return None

    for date_format in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%d.%m.%y"):
        try:
            return datetime.strptime(value, date_format).date()
        except ValueError:
            continue
    return None


def _normalized_name(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"[^\w]+", " ", value, flags=re.UNICODE).strip()


def _normalized_unit(value: str) -> str:
    return _normalized_name(value).replace(" ", "")


def _normalize_inn(value: str | None) -> str:
    digits = re.sub(r"\D", "", value or "")
    return digits if len(digits) in (10, 12) else ""


def _find_supplier(supplier_name: str, supplier_inn: str = "") -> Supplier | None:
    """Match by the stable tax ID first, then by a normalized exact name."""
    normalized_inn = _normalize_inn(supplier_inn)
    if normalized_inn:
        supplier = Supplier.objects.filter(inn=normalized_inn).first()
        if supplier:
            return supplier

    normalized_name = _normalized_name(supplier_name)
    if not normalized_name:
        return None
    matches = [
        supplier
        for supplier in Supplier.objects.only("id", "name", "inn")
        if _normalized_name(supplier.name) == normalized_name
        and (not normalized_inn or not supplier.inn or supplier.inn == normalized_inn)
    ]
    return matches[0] if len(matches) == 1 else None


def _is_service_item(description: str, unit: str) -> bool:
    normalized_description = _normalized_name(description)
    service_terms = ("доставка", "услуга", "перевозка", "транспортировка", "монтаж", "работа")
    return (
        _normalized_unit(unit).startswith("усл")
        or any(term in normalized_description for term in service_terms)
    )


def _match_fitting(
    supplier: Supplier | None,
    supplier_sku: str,
    unit: str,
    description: str,
) -> tuple[Fitting | None, Decimal]:
    normalized_invoice_unit = _normalized_unit(unit)
    if supplier and supplier_sku:
        mappings = SupplierFittingMapping.objects.filter(
            supplier=supplier,
            supplier_sku__iexact=supplier_sku.strip(),
            is_active=True,
        ).select_related("fitting")
        for mapping in mappings:
            if _normalized_unit(mapping.supplier_unit) == normalized_invoice_unit:
                return mapping.fitting, mapping.units_per_invoice_unit

    if supplier_sku:
        fitting = Fitting.objects.filter(sku__iexact=supplier_sku.strip()).first()
        if fitting and _normalized_unit(fitting.unit) == normalized_invoice_unit:
            return fitting, Decimal("1")

    normalized = _normalized_name(description)
    if not normalized:
        return None, Decimal("1")
    for fitting in Fitting.objects.all().only("id", "name"):
        if (
            _normalized_name(fitting.name) == normalized
            and _normalized_unit(fitting.unit) == normalized_invoice_unit
        ):
            return fitting, Decimal("1")
    return None, Decimal("1")


def _extract_invoice(file_bytes: bytes, filename: str, content_type: str) -> ParsedInvoice:
    if not settings.GIGACHAT_AUTH_KEY:
        raise InvoiceProcessingError("Не настроен GIGACHAT_AUTH_KEY в .env.")

    client_options = {
        "base_url": settings.GIGACHAT_API_URL,
        "credentials": settings.GIGACHAT_AUTH_KEY,
        "scope": settings.GIGACHAT_SCOPE,
        "verify_ssl_certs": True,
    }
    if settings.GIGACHAT_CA_BUNDLE:
        client_options["ca_bundle_file"] = settings.GIGACHAT_CA_BUNDLE

    remote_file_id = None
    with GigaChat(**client_options) as client:
        try:
            uploaded_file = client.upload_file(
                (filename, BytesIO(file_bytes), content_type),
                purpose="general",
            )
            remote_file_id = uploaded_file.id_
            # ``Chat`` and ``Messages`` belong to the SDK's compatibility API.
            # The new ``client.chat.create`` method accepts a different model
            # (ChatCompletionRequest), so call the compatibility method here.
            response = client.chat(
                Chat(
                    model=settings.GIGACHAT_MODEL,
                    messages=[
                        Messages(
                            role=MessagesRole.USER,
                            content=INVOICE_PROMPT,
                            attachments=[remote_file_id],
                        )
                    ],
                    function_call="auto",
                    temperature=0,
                    response_format={
                        "type": "json_schema",
                        "schema": INVOICE_SCHEMA,
                        "strict": True,
                    },
                )
            )
            content = response.choices[0].message.content
            if not isinstance(content, str):
                content = "".join(getattr(part, "text", "") or "" for part in content)
            return ParsedInvoice.model_validate_json(content)
        except (IndexError, KeyError, TypeError, ValidationError, ValueError) as exc:
            raise InvoiceProcessingError(
                "Не удалось разобрать структуру счёта. Проверьте качество файла и повторите отправку."
            ) from exc
        finally:
            if remote_file_id:
                try:
                    client.delete_file(remote_file_id)
                except Exception:
                    # Keep the original document locally; avoid logging document content or credentials.
                    logger.warning("Не удалось удалить временную копию счёта из GigaChat storage.")


def _create_purchase_order(invoice: SupplierInvoiceDocument) -> PurchaseOrder | None:
    """Create a draft purchase order only when every invoice line is mapped."""
    if invoice.purchase_order_id:
        return invoice.purchase_order

    lines = list(invoice.items.select_related("fitting").all())
    stock_lines = [line for line in lines if line.line_type == "STOCK"]
    if (
        not invoice.supplier_id
        or not stock_lines
        or any(line.fitting_id is None for line in stock_lines)
    ):
        invoice.status = "NEEDS_REVIEW"
        if not invoice.supplier_id:
            invoice.processing_error = "Поставщик не сопоставлен со справочником."
        elif not stock_lines:
            invoice.processing_error = "В документе нет складских товарных строк."
        else:
            invoice.processing_error = "Сопоставьте фурнитуру для всех складских строк."
        invoice.processed_at = timezone.now()
        invoice.save(update_fields=("status", "processing_error", "processed_at"))
        return None

    if invoice.invoice_number:
        duplicate = PurchaseOrder.objects.filter(
            supplier=invoice.supplier,
            invoice_number=invoice.invoice_number,
        ).first()
        if duplicate:
            invoice.status = "NEEDS_REVIEW"
            invoice.processing_error = (
                f"Похожий счёт уже зарегистрирован как закупка #{duplicate.pk}. "
                "Проверьте, не является ли это повторной отправкой."
            )
            invoice.processed_at = timezone.now()
            invoice.save(update_fields=("status", "processing_error", "processed_at"))
            return None

    for line in stock_lines:
        if line.supplier_sku:
            SupplierFittingMapping.objects.update_or_create(
                supplier=invoice.supplier,
                supplier_sku=line.supplier_sku.strip(),
                supplier_unit=line.unit.strip(),
                defaults={
                    "fitting": line.fitting,
                    "units_per_invoice_unit": line.conversion_factor,
                    "last_description": line.description,
                    "is_active": True,
                },
            )

    order = PurchaseOrder.objects.create(
        supplier=invoice.supplier,
        invoice_number=invoice.invoice_number or None,
        invoice_date=invoice.invoice_date,
        status="DRAFT",
    )
    PurchaseOrderItem.objects.bulk_create(
        [
            PurchaseOrderItem(
                order=order,
                fitting=line.fitting,
                quantity=line.quantity * line.conversion_factor,
                price=line.unit_price,
            )
            for line in stock_lines
        ]
    )
    invoice.purchase_order = order
    invoice.status = "READY"
    invoice.processing_error = ""
    invoice.processed_at = timezone.now()
    invoice.save(update_fields=("purchase_order", "status", "processing_error", "processed_at"))
    return order


@transaction.atomic
def create_supplier_from_invoice(
    invoice_id: int,
) -> tuple[Supplier | None, PurchaseOrder | None, bool]:
    """Explicitly resolve/create a supplier, match known lines, then try a draft order."""
    invoice = SupplierInvoiceDocument.objects.select_for_update().get(pk=invoice_id)
    if invoice.purchase_order_id:
        return invoice.supplier, invoice.purchase_order, False
    # A previous admin may have set READY manually; allow the explicit action
    # to repair that document when no PurchaseOrder was actually created.
    if invoice.status not in ("NEEDS_REVIEW", "READY"):
        return invoice.supplier, None, False

    supplier = invoice.supplier or _find_supplier(invoice.supplier_name, invoice.supplier_inn)
    created = False
    if supplier is None:
        supplier_name = invoice.supplier_name.strip()
        if not supplier_name:
            invoice.processing_error = "В счёте не распознано название поставщика."
            invoice.save(update_fields=("processing_error",))
            return None, None, False

        supplier_inn = _normalize_inn(invoice.supplier_inn)
        same_name_suppliers = [
            candidate
            for candidate in Supplier.objects.only("id", "name", "inn")
            if _normalized_name(candidate.name) == _normalized_name(supplier_name)
        ]
        if not supplier_inn and len(same_name_suppliers) > 1:
            invoice.processing_error = (
                "Найдено несколько поставщиков с похожим названием. "
                "Выберите поставщика вручную или уточните ИНН в счёте."
            )
            invoice.save(update_fields=("processing_error",))
            return None, None, False
        try:
            with transaction.atomic():
                supplier = Supplier.objects.create(
                    name=supplier_name,
                    inn=supplier_inn or None,
                )
            created = True
        except IntegrityError:
            # Another admin may have confirmed the same INN concurrently.
            supplier = Supplier.objects.filter(inn=supplier_inn).first() if supplier_inn else None
            if supplier is None:
                raise

    invoice.supplier = supplier
    invoice.save(update_fields=("supplier",))

    for line in invoice.items.filter(line_type="STOCK", fitting__isnull=True):
        fitting, conversion_factor = _match_fitting(
            supplier, line.supplier_sku, line.unit, line.description
        )
        if fitting:
            line.fitting = fitting
            line.conversion_factor = conversion_factor
            line.save(update_fields=("fitting", "conversion_factor"))

    order = _create_purchase_order(invoice)
    return supplier, order, created


def process_telegram_invoice(
    *,
    chat_id: int,
    message_id: int,
    file_id: str,
    file_unique_id: str,
    filename: str,
    content_type: str,
    file_bytes: bytes,
) -> tuple[SupplierInvoiceDocument, bool]:
    """Persist and extract one Telegram invoice; repeated messages/files are idempotent."""
    digest = hashlib.sha256(file_bytes).hexdigest()
    existing = SupplierInvoiceDocument.objects.filter(sha256=digest).first()
    retry_failed_document = existing is not None and existing.status == "FAILED"
    if existing and not retry_failed_document:
        return existing, False

    safe_filename = Path(filename).name[:255] or "supplier-invoice"
    if retry_failed_document:
        invoice = existing
        SupplierInvoiceDocument.objects.filter(pk=invoice.pk).update(
            status="PROCESSING", processing_error="", processed_at=None
        )
        invoice.refresh_from_db()
    else:
        try:
            with transaction.atomic():
                existing = SupplierInvoiceDocument.objects.filter(
                    telegram_chat_id=chat_id,
                    telegram_message_id=message_id,
                ).first()
                if existing:
                    return existing, False
                invoice = SupplierInvoiceDocument.objects.create(
                    telegram_chat_id=chat_id,
                    telegram_message_id=message_id,
                    telegram_file_id=file_id,
                    telegram_file_unique_id=file_unique_id,
                    original_filename=safe_filename,
                    content_type=content_type,
                    sha256=digest,
                    status="PROCESSING",
                )
        except IntegrityError:
            # A concurrent retry may win either the Telegram message or file hash constraint.
            existing = SupplierInvoiceDocument.objects.filter(sha256=digest).first()
            if existing:
                return existing, False
            existing = SupplierInvoiceDocument.objects.filter(
                telegram_chat_id=chat_id,
                telegram_message_id=message_id,
            ).first()
            if existing:
                return existing, False
            raise

    try:
        if not invoice.original_file:
            invoice.original_file.save(safe_filename, ContentFile(file_bytes), save=True)
        parsed = _extract_invoice(file_bytes, safe_filename, content_type)
        with transaction.atomic():
            invoice = SupplierInvoiceDocument.objects.select_for_update().get(pk=invoice.pk)
            supplier_name = parsed.supplier_name.strip()
            supplier_inn = _normalize_inn(parsed.supplier_inn)
            supplier = _find_supplier(supplier_name, supplier_inn)
            invoice.supplier_name = supplier_name
            invoice.supplier_inn = supplier_inn
            invoice.supplier = supplier
            invoice.invoice_number = parsed.invoice_number.strip()
            invoice.invoice_date = _parse_invoice_date(parsed.invoice_date)
            invoice.extracted_data = parsed.model_dump(mode="json")
            invoice.processing_error = ""
            invoice.status = "NEEDS_REVIEW"
            invoice.processed_at = timezone.now()
            invoice.save(
                update_fields=(
                    "supplier_name", "supplier", "invoice_number", "invoice_date",
                    "supplier_inn",
                    "extracted_data", "processing_error", "status", "processed_at",
                )
            )

            invoice.items.all().delete()
            extracted_items_data = []
            for line_number, item in enumerate(parsed.items, start=1):
                line_type = item.line_type
                if _is_service_item(item.description, item.unit):
                    line_type = "SERVICE"
                fitting, conversion_factor = (
                    _match_fitting(supplier, item.supplier_sku, item.unit, item.description)
                    if line_type == "STOCK"
                    else (None, Decimal("1"))
                )
                SupplierInvoiceItem.objects.create(
                    document=invoice,
                    line_number=line_number,
                    line_type=line_type,
                    description=item.description,
                    supplier_sku=item.supplier_sku,
                    fitting=fitting,
                    quantity=item.quantity,
                    unit=item.unit,
                    conversion_factor=conversion_factor,
                    unit_price=item.unit_price,
                )
                item_data = item.model_dump(mode="json")
                item_data.update(
                    {
                        "line_type": line_type,
                        "fitting_sku": fitting.sku if fitting else "",
                        "conversion_factor": str(conversion_factor),
                        "stock_quantity": str(item.quantity * conversion_factor),
                        "stock_unit": fitting.unit if fitting else "",
                    }
                )
                extracted_items_data.append(item_data)

            invoice.extracted_data = {
                **parsed.model_dump(mode="json"),
                "items": extracted_items_data,
            }
            invoice.save(update_fields=("extracted_data",))

            if not parsed.items:
                invoice.processing_error = "В документе не распознаны товарные строки."
                invoice.save(update_fields=("processing_error",))
            elif not supplier:
                invoice.processing_error = "Поставщик не найден в справочнике; сопоставьте его в Django Admin."
                invoice.save(update_fields=("processing_error",))
            elif not invoice.items.filter(line_type="STOCK").exists():
                invoice.processing_error = "В документе не распознаны складские позиции фурнитуры."
                invoice.save(update_fields=("processing_error",))
            elif invoice.items.filter(line_type="STOCK", fitting__isnull=True).exists():
                invoice.processing_error = "Есть строки без сопоставленной фурнитуры; проверьте их в Django Admin."
                invoice.save(update_fields=("processing_error",))
            else:
                _create_purchase_order(invoice)
    except InvoiceProcessingError as exc:
        SupplierInvoiceDocument.objects.filter(pk=invoice.pk).update(
            status="FAILED",
            processing_error=str(exc),
            processed_at=timezone.now(),
        )
        raise
    except Exception as exc:
        logger.exception("Ошибка обработки счёта поставщика, document_id=%s", invoice.pk)
        SupplierInvoiceDocument.objects.filter(pk=invoice.pk).update(
            status="FAILED",
            processing_error=f"Внутренняя ошибка ({type(exc).__name__}). Повторите обработку или проверьте Django Admin.",
            processed_at=timezone.now(),
        )
        raise InvoiceProcessingError(
            "Не удалось обработать файл. Попробуйте ещё раз или обратитесь к администратору."
        ) from exc

    return invoice, True


@transaction.atomic
def create_draft_order_from_invoice(invoice_id: int) -> PurchaseOrder | None:
    """Admin retry action after a reviewer maps the supplier and all invoice lines."""
    invoice = SupplierInvoiceDocument.objects.select_for_update().get(pk=invoice_id)
    if invoice.purchase_order_id:
        return invoice.purchase_order
    if invoice.status not in ("NEEDS_REVIEW", "READY"):
        return None
    return _create_purchase_order(invoice)


@transaction.atomic
def update_purchase_order_status(order_id: int, new_status: str) -> tuple[PurchaseOrder, bool]:
    """Update transit/receipt state; stock is posted exactly once on physical receipt."""
    if new_status not in ("IN_TRANSIT", "RECEIVED", "CANCELLED"):
        raise ValueError("Недопустимый статус закупки.")

    order = PurchaseOrder.objects.select_for_update().get(pk=order_id)
    if order.status == "CANCELLED":
        return order, False
    if order.status == "RECEIVED" and new_status != "RECEIVED":
        return order, False

    movements_created = False
    if new_status == "RECEIVED":
        items = list(order.items.select_related("fitting").all())
        if not items:
            raise ValueError("В закупке нет товарных строк; приход не записан.")

        expected_by_fitting: dict[int, Decimal] = {}
        for item in items:
            expected_by_fitting[item.fitting_id] = (
                expected_by_fitting.get(item.fitting_id, Decimal("0"))
                + item.quantity
            )

        recorded_by_fitting: dict[int, Decimal] = {}
        for transaction_row in StockTransaction.objects.filter(order=order, type="IN"):
            recorded_by_fitting[transaction_row.fitting_id] = (
                recorded_by_fitting.get(transaction_row.fitting_id, Decimal("0"))
                + transaction_row.quantity
            )

        for fitting_id, expected_quantity in expected_by_fitting.items():
            recorded_quantity = recorded_by_fitting.get(fitting_id, Decimal("0"))
            if recorded_quantity > expected_quantity:
                raise ValueError(
                    "По этой закупке уже записан приход сверх количества в заказе; "
                    "проверьте движения склада вручную."
                )
            missing_quantity = expected_quantity - recorded_quantity
            if missing_quantity:
                StockTransaction.objects.create(
                    fitting_id=fitting_id,
                    type="IN",
                    quantity=missing_quantity,
                    order=order,
                    comment=f"Фактический приход по счёту {order.invoice_number or order.pk}",
                )
                movements_created = True

    if order.status == new_status:
        return order, movements_created

    order.status = new_status
    order.save(update_fields=("status",))
    return order, True


process_telegram_invoice_async = sync_to_async(process_telegram_invoice, thread_sensitive=True)
create_draft_order_from_invoice_async = sync_to_async(
    create_draft_order_from_invoice, thread_sensitive=True
)
update_purchase_order_status_async = sync_to_async(
    update_purchase_order_status, thread_sensitive=True
)
