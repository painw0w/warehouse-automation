from decimal import Decimal

from django.db import models
from django.core.validators import MinValueValidator, RegexValidator


class Fitting(models.Model):
    """Справочник фурнитуры"""
    sku = models.CharField(max_length=50, unique=True, verbose_name="Артикул")
    name = models.CharField(max_length=255, verbose_name="Наименование")
    unit = models.CharField(max_length=20, default="шт", verbose_name="Ед. измерения")
    untouchable_reserve = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        verbose_name="Неприкосновенный резерв"
    )

    class Meta:
        verbose_name = "Фурнитура"
        verbose_name_plural = "Фурнитура"
        ordering = ['sku']

    def __str__(self):
        return f"{self.sku} - {self.name}"

    @property
    def current_stock(self):
        """Текущий остаток = Приход - Расход"""
        total_in = self.transactions.filter(type='IN').aggregate(
            total=models.Sum('quantity')
        )['total'] or 0
        total_out = self.transactions.filter(type='OUT').aggregate(
            total=models.Sum('quantity')
        )['total'] or 0
        return total_in - total_out


class Product(models.Model):
    """Справочник изделий (то, что производит склад)"""
    sku = models.CharField(max_length=50, unique=True, verbose_name="Артикул изделия")
    name = models.CharField(max_length=255, verbose_name="Наименование изделия")

    class Meta:
        verbose_name = "Изделие"
        verbose_name_plural = "Изделия"

    def __str__(self):
        return f"{self.sku} - {self.name}"


class Specification(models.Model):
    """Спецификация (BOM): сколько фурнитуры нужно на 1 изделие"""
    product = models.ForeignKey(
        Product, on_delete=models.CASCADE,
        related_name='specifications', verbose_name="Изделие"
    )
    fitting = models.ForeignKey(
        Fitting, on_delete=models.CASCADE,
        related_name='specifications', verbose_name="Фурнитура"
    )
    quantity = models.DecimalField(
        max_digits=10, decimal_places=2,
        validators=[MinValueValidator(0)],
        verbose_name="Количество на 1 шт."
    )

    class Meta:
        verbose_name = "Спецификация"
        verbose_name_plural = "Спецификации"
        unique_together = ('product', 'fitting')

    def __str__(self):
        return f"{self.product.name} -> {self.fitting.name} ({self.quantity})"


class Supplier(models.Model):
    """Поставщики"""
    name = models.CharField(max_length=255, verbose_name="Название поставщика")
    inn = models.CharField(
        max_length=12,
        unique=True,
        null=True,
        blank=True,
        validators=[RegexValidator(r"^(\d{10}|\d{12})$", "ИНН должен содержать 10 или 12 цифр.")],
        verbose_name="ИНН",
    )
    contact_info = models.TextField(blank=True, null=True, verbose_name="Контакты")

    class Meta:
        verbose_name = "Поставщик"
        verbose_name_plural = "Поставщики"

    def __str__(self):
        return self.name


class PurchaseOrder(models.Model):
    """Закупки (счета от поставщиков)"""
    STATUS_CHOICES = [
        ('DRAFT', 'Черновик'),
        ('CONFIRMED', 'Подтвержден'),
        ('IN_TRANSIT', 'В пути'),
        ('RECEIVED', 'Принят на склад'),
        ('CANCELLED', 'Отменен'),
    ]

    supplier = models.ForeignKey(
        Supplier, on_delete=models.PROTECT, verbose_name="Поставщик"
    )
    invoice_number = models.CharField(
        max_length=100, blank=True, null=True, verbose_name="Номер счета"
    )
    invoice_date = models.DateField(null=True, blank=True, verbose_name="Дата счета")
    status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default='DRAFT', verbose_name="Статус"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Закупка (Счет)"
        verbose_name_plural = "Закупки (Счета)"
        ordering = ['-created_at']

    def __str__(self):
        return f"Счет {self.invoice_number} от {self.supplier.name}"


class PurchaseOrderItem(models.Model):
    """Позиции закупки"""
    order = models.ForeignKey(
        PurchaseOrder, on_delete=models.CASCADE,
        related_name='items', verbose_name="Счет"
    )
    fitting = models.ForeignKey(
        Fitting, on_delete=models.PROTECT, verbose_name="Фурнитура"
    )
    quantity = models.DecimalField(
        max_digits=10, decimal_places=2, verbose_name="Количество"
    )
    price = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        verbose_name="Цена за единицу"
    )

    class Meta:
        verbose_name = "Позиция закупки"
        verbose_name_plural = "Позиции закупки"


class StockTransaction(models.Model):
    """Движения склада (транзакции) — самая важная таблица"""
    TYPE_CHOICES = [
        ('IN', 'Приход'),
        ('OUT', 'Расход'),
        ('ADJUST', 'Корректировка'),
    ]

    fitting = models.ForeignKey(
        Fitting, on_delete=models.PROTECT,
        related_name='transactions', verbose_name="Фурнитура"
    )
    type = models.CharField(
        max_length=10, choices=TYPE_CHOICES, verbose_name="Тип операции"
    )
    quantity = models.DecimalField(
        max_digits=10, decimal_places=2,
        validators=[MinValueValidator(0)],
        verbose_name="Количество"
    )
    order = models.ForeignKey(
        PurchaseOrder, on_delete=models.SET_NULL,
        null=True, blank=True, verbose_name="Счет"
    )
    product = models.ForeignKey(
        Product, on_delete=models.SET_NULL,
        null=True, blank=True, verbose_name="Изделие"
    )
    comment = models.TextField(blank=True, null=True, verbose_name="Комментарий")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Движение склада"
        verbose_name_plural = "Движения склада"
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.get_type_display()}: {self.fitting.sku} ({self.quantity})"


class SupplierInvoiceDocument(models.Model):
    """Полученный из рабочего чата файл счёта и результат его разбора."""

    STATUS_CHOICES = [
        ('PROCESSING', 'Обрабатывается'),
        ('NEEDS_REVIEW', 'Нужна проверка'),
        ('READY', 'Черновик закупки создан'),
        ('FAILED', 'Ошибка обработки'),
        ('REJECTED', 'Отклонён'),
    ]

    telegram_chat_id = models.BigIntegerField(verbose_name="ID чата Telegram")
    telegram_message_id = models.BigIntegerField(verbose_name="ID сообщения Telegram")
    telegram_file_id = models.CharField(max_length=255, verbose_name="ID файла Telegram")
    telegram_file_unique_id = models.CharField(
        max_length=255, blank=True, verbose_name="Уникальный ID файла Telegram"
    )
    original_file = models.FileField(
        upload_to='supplier_invoices/%Y/%m/%d', verbose_name="Исходный файл"
    )
    original_filename = models.CharField(max_length=255, verbose_name="Имя файла")
    content_type = models.CharField(max_length=100, verbose_name="MIME-тип")
    sha256 = models.CharField(max_length=64, unique=True, verbose_name="SHA-256 файла")

    status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default='PROCESSING',
        verbose_name="Статус обработки"
    )
    supplier_name = models.CharField(max_length=255, blank=True, verbose_name="Поставщик из счёта")
    supplier_inn = models.CharField(max_length=12, blank=True, verbose_name="ИНН из счёта")
    supplier = models.ForeignKey(
        Supplier, null=True, blank=True, on_delete=models.PROTECT,
        related_name='invoice_documents', verbose_name="Сопоставленный поставщик"
    )
    invoice_number = models.CharField(max_length=100, blank=True, verbose_name="Номер счёта")
    invoice_date = models.DateField(null=True, blank=True, verbose_name="Дата счёта")
    extracted_data = models.JSONField(default=dict, blank=True, verbose_name="Распознанные данные")
    processing_error = models.TextField(blank=True, verbose_name="Ошибка обработки")
    purchase_order = models.OneToOneField(
        PurchaseOrder, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='invoice_document', verbose_name="Созданная закупка"
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Получен")
    processed_at = models.DateTimeField(null=True, blank=True, verbose_name="Обработан")

    class Meta:
        verbose_name = "Счёт поставщика из чата"
        verbose_name_plural = "Счета поставщиков из чатов"
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=('telegram_chat_id', 'telegram_message_id'),
                name='uniq_invoice_telegram_message',
            ),
        ]

    def __str__(self):
        return f"Счёт {self.invoice_number or self.original_filename} ({self.get_status_display()})"


class SupplierInvoiceItem(models.Model):
    """Распознанная строка счёта; fitting оставлен пустым для ручного сопоставления."""

    document = models.ForeignKey(
        SupplierInvoiceDocument, on_delete=models.CASCADE,
        related_name='items', verbose_name="Счёт"
    )
    LINE_TYPES = [
        ('STOCK', 'Фурнитура'),
        ('SERVICE', 'Услуга'),
        ('OTHER', 'Прочее'),
    ]
    line_number = models.PositiveIntegerField(verbose_name="Строка")
    line_type = models.CharField(
        max_length=10, choices=LINE_TYPES, default='STOCK', verbose_name="Тип строки"
    )
    description = models.CharField(max_length=500, verbose_name="Наименование в счёте")
    supplier_sku = models.CharField(max_length=100, blank=True, verbose_name="Артикул поставщика")
    fitting = models.ForeignKey(
        Fitting, null=True, blank=True, on_delete=models.PROTECT,
        related_name='supplier_invoice_items', verbose_name="Наша фурнитура"
    )
    quantity = models.DecimalField(
        max_digits=12, decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))], verbose_name="Количество"
    )
    unit = models.CharField(max_length=30, blank=True, verbose_name="Единица измерения")
    conversion_factor = models.DecimalField(
        max_digits=12, decimal_places=3, default=1,
        validators=[MinValueValidator(Decimal('0.001'))],
        verbose_name="Складских единиц в единице счёта"
    )
    unit_price = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(Decimal('0'))], verbose_name="Цена за единицу"
    )

    class Meta:
        verbose_name = "Строка счёта поставщика"
        verbose_name_plural = "Строки счёта поставщика"
        ordering = ['line_number']
        constraints = [
            models.UniqueConstraint(
                fields=('document', 'line_number'),
                name='uniq_supplier_invoice_line_number',
            ),
        ]

    def __str__(self):
        return f"{self.line_number}. {self.description} ({self.quantity})"


class SupplierFittingMapping(models.Model):
    """Reusable mapping from a supplier's article/unit to our stock item."""

    supplier = models.ForeignKey(
        Supplier, on_delete=models.CASCADE,
        related_name='fitting_mappings', verbose_name="Поставщик"
    )
    supplier_sku = models.CharField(max_length=100, verbose_name="Артикул поставщика")
    supplier_unit = models.CharField(max_length=30, blank=True, verbose_name="Единица в счёте")
    fitting = models.ForeignKey(
        Fitting, on_delete=models.PROTECT,
        related_name='supplier_mappings', verbose_name="Наша фурнитура"
    )
    units_per_invoice_unit = models.DecimalField(
        max_digits=12, decimal_places=3, default=1,
        validators=[MinValueValidator(Decimal('0.001'))],
        verbose_name="Складских единиц в единице счёта"
    )
    last_description = models.CharField(max_length=500, blank=True, verbose_name="Последнее описание")
    is_active = models.BooleanField(default=True, verbose_name="Активно")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Сопоставление артикула поставщика"
        verbose_name_plural = "Сопоставления артикулов поставщиков"
        ordering = ['supplier__name', 'supplier_sku', 'supplier_unit']
        constraints = [
            models.UniqueConstraint(
                fields=('supplier', 'supplier_sku', 'supplier_unit'),
                name='uniq_supplier_sku_unit_mapping',
            ),
        ]

    def __str__(self):
        return f"{self.supplier}: {self.supplier_sku} → {self.fitting.sku}"
