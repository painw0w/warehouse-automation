import logging

from django.contrib import admin
from asgiref.sync import async_to_sync
from .models import (
    Fitting, Product, Specification,
    Supplier, PurchaseOrder, PurchaseOrderItem,
    StockTransaction, SupplierInvoiceDocument, SupplierInvoiceItem,
    SupplierFittingMapping,
)
from .invoice_processing import (
    create_draft_order_from_invoice,
    create_supplier_from_invoice,
    update_purchase_order_status,
)

logger = logging.getLogger(__name__)


def _notify_invoice_order_created(document, order, supplier_created=False):
    """Notify the source Telegram chat after admin creates a real draft order."""
    from .telegram_notifications import notify_invoice_order_created

    async_to_sync(notify_invoice_order_created)(
        chat_id=document.telegram_chat_id,
        supplier_name=document.supplier.name,
        invoice_number=document.invoice_number,
        order_id=order.pk if order else None,
        supplier_created=supplier_created,
    )


@admin.register(Fitting)
class FittingAdmin(admin.ModelAdmin):
    list_display = ('sku', 'name', 'unit', 'untouchable_reserve')
    search_fields = ('sku', 'name')
    list_filter = ('unit',)


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ('sku', 'name')
    search_fields = ('sku', 'name')


@admin.register(Specification)
class SpecificationAdmin(admin.ModelAdmin):
    list_display = ('product', 'fitting', 'quantity')
    list_filter = ('product',)


@admin.register(Supplier)
class SupplierAdmin(admin.ModelAdmin):
    list_display = ('name', 'inn')
    search_fields = ('name', 'inn')


@admin.register(PurchaseOrder)
class PurchaseOrderAdmin(admin.ModelAdmin):
    list_display = ('invoice_number', 'supplier', 'invoice_date', 'status', 'created_at')
    list_filter = ('status', 'supplier')
    search_fields = ('invoice_number',)
    readonly_fields = ('status',)
    actions = ('mark_in_transit', 'mark_received', 'cancel_orders')

    def _apply_status_action(self, request, queryset, new_status, success_label):
        succeeded = 0
        unchanged = 0
        failed = 0
        for order in queryset:
            try:
                _, changed = update_purchase_order_status(order.pk, new_status)
            except ValueError:
                failed += 1
                continue
            if changed:
                succeeded += 1
            else:
                unchanged += 1
        self.message_user(
            request,
            f"{success_label}: {succeeded}; без изменений: {unchanged}; "
            f"требуют проверки: {failed}.",
        )

    @admin.action(description="Отметить выбранные закупки как находящиеся в пути")
    def mark_in_transit(self, request, queryset):
        self._apply_status_action(request, queryset, "IN_TRANSIT", "Отмечено как в пути")

    @admin.action(description="Подтвердить фактический приход и записать его на склад")
    def mark_received(self, request, queryset):
        self._apply_status_action(request, queryset, "RECEIVED", "Приход записан")

    @admin.action(description="Отменить выбранные закупки")
    def cancel_orders(self, request, queryset):
        self._apply_status_action(request, queryset, "CANCELLED", "Отменено")


@admin.register(PurchaseOrderItem)
class PurchaseOrderItemAdmin(admin.ModelAdmin):
    list_display = ('order', 'fitting', 'quantity', 'price')
    list_filter = ('order',)


@admin.register(StockTransaction)
class StockTransactionAdmin(admin.ModelAdmin):
    list_display = ('fitting', 'type', 'quantity', 'order', 'product', 'created_at')
    list_filter = ('type', 'fitting')
    search_fields = ('fitting__sku',)


class SupplierInvoiceItemInline(admin.TabularInline):
    model = SupplierInvoiceItem
    extra = 0
    autocomplete_fields = ('fitting',)
    fields = (
        'line_number', 'line_type', 'description', 'supplier_sku',
        'fitting', 'quantity', 'unit', 'conversion_factor', 'unit_price',
    )


@admin.register(SupplierFittingMapping)
class SupplierFittingMappingAdmin(admin.ModelAdmin):
    list_display = (
        'supplier', 'supplier_sku', 'supplier_unit', 'fitting',
        'units_per_invoice_unit', 'is_active',
    )
    list_filter = ('supplier', 'is_active')
    search_fields = ('supplier__name', 'supplier_sku', 'fitting__sku', 'fitting__name')
    autocomplete_fields = ('supplier', 'fitting')


@admin.register(SupplierInvoiceDocument)
class SupplierInvoiceDocumentAdmin(admin.ModelAdmin):
    list_display = (
        'id', 'invoice_number', 'supplier_name', 'supplier_inn', 'status', 'created_at',
        'purchase_order',
    )
    list_filter = ('status', 'created_at')
    search_fields = ('invoice_number', 'supplier_name', 'original_filename', 'sha256')
    readonly_fields = (
        'telegram_chat_id', 'telegram_message_id', 'telegram_file_id',
        'telegram_file_unique_id', 'original_file', 'original_filename',
        'content_type', 'sha256', 'extracted_data', 'supplier_name',
        'supplier_inn', 'processing_error', 'status',
        'created_at', 'processed_at', 'purchase_order',
    )
    inlines = (SupplierInvoiceItemInline,)
    actions = ('create_suppliers_and_draft_orders', 'create_draft_orders')

    @admin.action(description="Подтвердить поставщика из счёта и создать черновик закупки")
    def create_suppliers_and_draft_orders(self, request, queryset):
        suppliers_created = 0
        suppliers_resolved = 0
        orders_ready = 0
        unresolved = 0
        notification_failures = 0
        for document in queryset:
            had_order = bool(document.purchase_order_id)
            supplier, order, created = create_supplier_from_invoice(document.pk)
            suppliers_created += int(created)
            suppliers_resolved += int(bool(supplier) and not created)
            orders_ready += int(order is not None)
            unresolved += int(order is None)
            if created or (order and not had_order):
                document.refresh_from_db()
                try:
                    _notify_invoice_order_created(document, order, created)
                except Exception as exc:
                    notification_failures += 1
                    logger.warning(
                        "Не удалось уведомить Telegram о счёте id=%s (%s)",
                        document.pk,
                        type(exc).__name__,
                    )
        self.message_user(
            request,
            f"Создано поставщиков: {suppliers_created}; сопоставлено существующих: "
            f"{suppliers_resolved}; черновиков закупки готово: {orders_ready}; "
            f"счетов всё ещё требуют проверки: {unresolved}; "
            f"ошибок уведомления бота: {notification_failures}.",
        )

    @admin.action(description="Создать черновики закупок по сопоставленным счетам")
    def create_draft_orders(self, request, queryset):
        created = 0
        unresolved = 0
        notification_failures = 0
        for document in queryset:
            had_order = bool(document.purchase_order_id)
            order = create_draft_order_from_invoice(document.pk)
            if order:
                created += 1
                if not had_order:
                    document.refresh_from_db()
                    try:
                        _notify_invoice_order_created(document, order)
                    except Exception as exc:
                        notification_failures += 1
                        logger.warning(
                            "Не удалось уведомить Telegram о счёте id=%s (%s)",
                            document.pk,
                            type(exc).__name__,
                        )
            else:
                unresolved += 1
        self.message_user(
            request,
            f"Черновиков создано или уже существовало: {created}; требуют проверки: {unresolved}; "
            f"ошибок уведомления бота: {notification_failures}.",
        )
