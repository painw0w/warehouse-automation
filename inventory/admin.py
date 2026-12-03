from django.contrib import admin
from .models import (
    Fitting, Product, Specification,
    Supplier, PurchaseOrder, PurchaseOrderItem,
    StockTransaction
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
    list_display = ('name',)
    search_fields = ('name',)


@admin.register(PurchaseOrder)
class PurchaseOrderAdmin(admin.ModelAdmin):
    list_display = ('invoice_number', 'supplier', 'invoice_date', 'status', 'created_at')
    list_filter = ('status', 'supplier')
    search_fields = ('invoice_number',)


@admin.register(PurchaseOrderItem)
class PurchaseOrderItemAdmin(admin.ModelAdmin):
    list_display = ('order', 'fitting', 'quantity', 'price')
    list_filter = ('order',)


@admin.register(StockTransaction)
class StockTransactionAdmin(admin.ModelAdmin):
    list_display = ('fitting', 'type', 'quantity', 'order', 'product', 'created_at')
    list_filter = ('type', 'fitting')
    search_fields = ('fitting__sku',)