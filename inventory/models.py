from django.db import models
from django.core.validators import MinValueValidator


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
        max_digits=10, decimal_places=2, verbose_name="Цена за единицу"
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