"""Regression tests for warehouse stock and supplier invoice workflows."""

import hashlib
import tempfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.test import TestCase, TransactionTestCase, override_settings

from . import invoice_processing
from .models import (
    Fitting,
    Product,
    PurchaseOrder,
    PurchaseOrderItem,
    Specification,
    StockTransaction,
    Supplier,
    SupplierFittingMapping,
    SupplierInvoiceDocument,
    SupplierInvoiceItem,
)
from .parsers import (
    parse_incoming_message,
    parse_warehouse_message,
    process_warehouse_message,
)


class InvoiceParsingHelpersTests(TestCase):
    def test_parse_invoice_date_accepts_supported_formats(self):
        self.assertEqual(invoice_processing._parse_invoice_date("2026-12-06"), date(2026, 12, 6))
        self.assertEqual(invoice_processing._parse_invoice_date("06.12.2026"), date(2026, 12, 6))
        self.assertIsNone(invoice_processing._parse_invoice_date("not a date"))

    def test_normalize_inn_keeps_only_valid_length(self):
        self.assertEqual(invoice_processing._normalize_inn("230 000 0000"), "2300000000")
        self.assertEqual(invoice_processing._normalize_inn("123456789"), "")

    def test_service_detection_recognizes_service_unit_and_delivery(self):
        self.assertTrue(invoice_processing._is_service_item("Доставка по городу", "усл."))
        self.assertTrue(invoice_processing._is_service_item("Перевозка товара", "шт."))
        self.assertFalse(invoice_processing._is_service_item("Ручка мебельная", "шт."))

    def test_invoice_line_matches_supplier_mapping_and_conversion_factor(self):
        supplier = Supplier.objects.create(name="Поставщик", inn="2300000000")
        fitting = Fitting.objects.create(sku="SCREW-M4", name="Винт М4", unit="шт")
        SupplierFittingMapping.objects.create(
            supplier=supplier,
            supplier_sku="PACK-100",
            supplier_unit="уп.",
            fitting=fitting,
            units_per_invoice_unit=Decimal("100"),
        )

        match, factor = invoice_processing._match_fitting(
            supplier, "PACK-100", "уп", "Упаковка винтов"
        )

        self.assertEqual(match, fitting)
        self.assertEqual(factor, Decimal("100"))


class WarehouseMessageParserTests(TestCase):
    def test_parse_warehouse_message_extracts_product_and_quantity(self):
        self.assertEqual(
            parse_warehouse_message("Упаковали 50 шт. Стул Модерн, артикул ST-001"),
            {"product_sku": "ST-001", "quantity": 50},
        )

    def test_parse_incoming_message_extracts_fitting_and_quantity(self):
        self.assertEqual(
            parse_incoming_message("Винт SCR-M4 10000 шт"),
            {"fitting_sku": "SCR-M4", "quantity": 10000},
        )


class WarehouseStockMovementTests(TransactionTestCase):
    def setUp(self):
        self.product = Product.objects.create(sku="ST-001", name="Стул Модерн")
        self.fitting = Fitting.objects.create(sku="HR-12", name="Ручка", unit="шт")
        Specification.objects.create(
            product=self.product,
            fitting=self.fitting,
            quantity=Decimal("2"),
        )

    def test_packed_product_writes_off_bom_quantity(self):
        # Test the synchronous business function; the sync_to_async adapter is a
        # runtime integration detail and can deadlock against Django's SQLite test DB.
        result = process_warehouse_message.func("Упаковали 3 шт. ST-001")

        self.assertTrue(result["success"])
        self.assertEqual(result["quantity_packed"], 3)
        movement = StockTransaction.objects.get(type="OUT")
        self.assertEqual(movement.fitting, self.fitting)
        self.assertEqual(movement.product, self.product)
        self.assertEqual(movement.quantity, Decimal("6"))

    def test_unknown_product_does_not_write_off_stock(self):
        result = process_warehouse_message.func("Упаковали 3 шт. XX-999")

        self.assertFalse(result["success"])
        self.assertIn("не найдено", result["error"])
        self.assertEqual(StockTransaction.objects.count(), 0)

    def test_product_without_specification_does_not_write_off_stock(self):
        Specification.objects.all().delete()

        result = process_warehouse_message.func("Упаковали 3 шт. ST-001")

        self.assertFalse(result["success"])
        self.assertIn("не задана спецификация", result["error"])
        self.assertEqual(StockTransaction.objects.count(), 0)


class InvoiceWorkflowTests(TestCase):
    def make_invoice(self, *, supplier=None, invoice_number="INV-1", status="NEEDS_REVIEW"):
        payload = b"invoice test content"
        return SupplierInvoiceDocument.objects.create(
            telegram_chat_id=-100123,
            telegram_message_id=1,
            telegram_file_id="file-1",
            telegram_file_unique_id="unique-1",
            original_filename="invoice.pdf",
            content_type="application/pdf",
            sha256=hashlib.sha256(payload).hexdigest(),
            status=status,
            supplier_name="Новый поставщик" if supplier is None else supplier.name,
            supplier_inn="2300000000" if supplier is None else (supplier.inn or ""),
            supplier=supplier,
            invoice_number=invoice_number,
            invoice_date=date(2026, 12, 6),
        )

    def add_line(self, invoice, fitting, *, sku=None, quantity="5", unit="шт", conversion="1"):
        return SupplierInvoiceItem.objects.create(
            document=invoice,
            line_number=1,
            line_type="STOCK",
            description=fitting.name,
            supplier_sku=sku or fitting.sku,
            fitting=fitting,
            quantity=Decimal(quantity),
            unit=unit,
            conversion_factor=Decimal(conversion),
            unit_price=Decimal("12.50"),
        )

    def test_unknown_supplier_is_created_and_draft_order_is_built(self):
        fitting = Fitting.objects.create(sku="HR-12", name="Ручка", unit="шт")
        invoice = self.make_invoice()
        self.add_line(invoice, fitting)

        supplier, order, created = invoice_processing.create_supplier_from_invoice(invoice.pk)

        invoice.refresh_from_db()
        self.assertTrue(created)
        self.assertEqual(supplier.inn, "2300000000")
        self.assertEqual(order.status, "DRAFT")
        self.assertEqual(order.items.get().quantity, Decimal("5"))
        self.assertEqual(invoice.status, "READY")
        self.assertEqual(SupplierFittingMapping.objects.count(), 1)

    def test_existing_supplier_is_matched_by_inn_and_unmapped_item_needs_review(self):
        supplier = Supplier.objects.create(name="Другое отображаемое имя", inn="2300000000")
        invoice = self.make_invoice()
        SupplierInvoiceItem.objects.create(
            document=invoice,
            line_number=1,
            line_type="STOCK",
            description="Неизвестная деталь",
            supplier_sku="UNKNOWN-SKU",
            quantity=Decimal("5"),
            unit="шт",
        )
        invoice.supplier_inn = "230-000-0000"
        invoice.save(update_fields=("supplier_inn",))

        resolved_supplier, order, created = invoice_processing.create_supplier_from_invoice(invoice.pk)

        invoice.refresh_from_db()
        self.assertEqual(resolved_supplier, supplier)
        self.assertFalse(created)
        self.assertIsNone(order)
        self.assertEqual(invoice.status, "NEEDS_REVIEW")
        self.assertIsNone(invoice.purchase_order_id)

    def test_invoice_without_stock_lines_does_not_create_purchase_order(self):
        supplier = Supplier.objects.create(name="Поставщик", inn="2300000000")
        invoice = self.make_invoice(supplier=supplier)
        SupplierInvoiceItem.objects.create(
            document=invoice,
            line_number=1,
            line_type="SERVICE",
            description="Доставка",
            quantity=Decimal("1"),
            unit="усл.",
        )

        order = invoice_processing.create_draft_order_from_invoice(invoice.pk)

        invoice.refresh_from_db()
        self.assertIsNone(order)
        self.assertEqual(invoice.status, "NEEDS_REVIEW")
        self.assertEqual(PurchaseOrder.objects.count(), 0)

    def test_draft_is_not_created_for_duplicate_supplier_invoice_number(self):
        supplier = Supplier.objects.create(name="Поставщик", inn="2300000000")
        fitting = Fitting.objects.create(sku="HR-12", name="Ручка", unit="шт")
        PurchaseOrder.objects.create(supplier=supplier, invoice_number="INV-1", status="DRAFT")
        invoice = self.make_invoice(supplier=supplier)
        self.add_line(invoice, fitting)

        order = invoice_processing.create_draft_order_from_invoice(invoice.pk)

        invoice.refresh_from_db()
        self.assertIsNone(order)
        self.assertEqual(PurchaseOrder.objects.count(), 1)
        self.assertEqual(invoice.status, "NEEDS_REVIEW")
        self.assertIn("уже зарегистрирован", invoice.processing_error)

    def test_repeating_supplier_confirmation_does_not_duplicate_order(self):
        supplier = Supplier.objects.create(name="Поставщик", inn="2300000000")
        fitting = Fitting.objects.create(sku="HR-12", name="Ручка", unit="шт")
        invoice = self.make_invoice(supplier=supplier, status="READY")
        self.add_line(invoice, fitting)
        order = invoice_processing.create_draft_order_from_invoice(invoice.pk)

        supplier_result, repeated_order, created = invoice_processing.create_supplier_from_invoice(invoice.pk)

        self.assertEqual(supplier_result, supplier)
        self.assertEqual(repeated_order, order)
        self.assertFalse(created)
        self.assertEqual(PurchaseOrder.objects.count(), 1)


class PurchaseReceiptTests(TestCase):
    def setUp(self):
        self.supplier = Supplier.objects.create(name="Поставщик", inn="2300000000")
        self.fitting = Fitting.objects.create(sku="HR-12", name="Ручка", unit="шт")
        self.order = PurchaseOrder.objects.create(
            supplier=self.supplier, invoice_number="INV-2", status="DRAFT"
        )
        PurchaseOrderItem.objects.create(
            order=self.order, fitting=self.fitting, quantity=Decimal("10")
        )

    def test_transit_does_not_change_stock(self):
        order, changed = invoice_processing.update_purchase_order_status(
            self.order.pk, "IN_TRANSIT"
        )

        self.assertTrue(changed)
        self.assertEqual(order.status, "IN_TRANSIT")
        self.assertEqual(StockTransaction.objects.filter(order=order, type="IN").count(), 0)
        self.assertEqual(self.fitting.current_stock, 0)

    def test_receipt_posts_stock_once_and_is_idempotent(self):
        order, changed = invoice_processing.update_purchase_order_status(self.order.pk, "RECEIVED")
        _, repeated_change = invoice_processing.update_purchase_order_status(self.order.pk, "RECEIVED")

        self.assertTrue(changed)
        self.assertFalse(repeated_change)
        self.assertEqual(order.status, "RECEIVED")
        self.assertEqual(StockTransaction.objects.filter(order=order, type="IN").count(), 1)
        self.assertEqual(self.fitting.current_stock, Decimal("10"))

    def test_receipt_restores_only_missing_quantity_after_partial_post(self):
        StockTransaction.objects.create(
            fitting=self.fitting,
            type="IN",
            quantity=Decimal("4"),
            order=self.order,
        )

        invoice_processing.update_purchase_order_status(self.order.pk, "RECEIVED")

        quantities = list(
            StockTransaction.objects.filter(order=self.order, type="IN")
            .order_by("id")
            .values_list("quantity", flat=True)
        )
        self.assertEqual(quantities, [Decimal("4"), Decimal("6")])
        self.assertEqual(self.fitting.current_stock, Decimal("10"))

    def test_receipt_without_purchase_lines_is_rejected_without_status_change(self):
        empty_order = PurchaseOrder.objects.create(
            supplier=self.supplier, invoice_number="EMPTY", status="DRAFT"
        )

        with self.assertRaisesMessage(ValueError, "нет товарных строк"):
            invoice_processing.update_purchase_order_status(empty_order.pk, "RECEIVED")

        empty_order.refresh_from_db()
        self.assertEqual(empty_order.status, "DRAFT")
        self.assertEqual(StockTransaction.objects.filter(order=empty_order).count(), 0)

    def test_invalid_order_status_is_rejected(self):
        with self.assertRaisesMessage(ValueError, "Недопустимый статус"):
            invoice_processing.update_purchase_order_status(self.order.pk, "DRAFT")


class TelegramInvoiceIntakeTests(TestCase):
    @override_settings(GIGACHAT_AUTH_KEY="test-key")
    def test_duplicate_file_is_not_processed_twice(self):
        supplier = Supplier.objects.create(name="Поставщик", inn="2300000000")
        fitting = Fitting.objects.create(sku="HR-12", name="Ручка", unit="шт")
        parsed = invoice_processing.ParsedInvoice(
            supplier_name=supplier.name,
            supplier_inn=supplier.inn,
            invoice_number="INV-TG-1",
            invoice_date="2026-12-06",
            items=[invoice_processing.ParsedInvoiceItem(
                description="Ручка", supplier_sku="HR-12", quantity=Decimal("3"),
                unit="шт", unit_price=Decimal("12.50"),
            )],
        )
        content = b"fake pdf bytes"
        media_dir = tempfile.TemporaryDirectory()
        self.addCleanup(media_dir.cleanup)

        with override_settings(MEDIA_ROOT=Path(media_dir.name)), patch.object(
            invoice_processing, "_extract_invoice", return_value=parsed
        ) as extract:
            first, created = invoice_processing.process_telegram_invoice(
                chat_id=-100123,
                message_id=10,
                file_id="tg-file-1",
                file_unique_id="tg-unique-1",
                filename="invoice.pdf",
                content_type="application/pdf",
                file_bytes=content,
            )
            repeated, processed_again = invoice_processing.process_telegram_invoice(
                chat_id=-100123,
                message_id=11,
                file_id="tg-file-2",
                file_unique_id="tg-unique-2",
                filename="invoice-copy.pdf",
                content_type="application/pdf",
                file_bytes=content,
            )

        first.refresh_from_db()
        self.assertTrue(created)
        self.assertFalse(processed_again)
        self.assertEqual(first.pk, repeated.pk)
        self.assertEqual(first.status, "READY")
        self.assertEqual(first.purchase_order.items.get().fitting, fitting)
        self.assertEqual(SupplierInvoiceDocument.objects.count(), 1)
        self.assertEqual(extract.call_count, 1)
