from decimal import Decimal

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('inventory', '0001_initial'),
    ]

    operations = [
        migrations.AlterField(
            model_name='purchaseorderitem',
            name='price',
            field=models.DecimalField(
                blank=True,
                decimal_places=2,
                max_digits=10,
                null=True,
                verbose_name='Цена за единицу',
            ),
        ),
        migrations.CreateModel(
            name='SupplierInvoiceDocument',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('telegram_chat_id', models.BigIntegerField(verbose_name='ID чата Telegram')),
                ('telegram_message_id', models.BigIntegerField(verbose_name='ID сообщения Telegram')),
                ('telegram_file_id', models.CharField(max_length=255, verbose_name='ID файла Telegram')),
                ('telegram_file_unique_id', models.CharField(blank=True, max_length=255, verbose_name='Уникальный ID файла Telegram')),
                ('original_file', models.FileField(upload_to='supplier_invoices/%Y/%m/%d', verbose_name='Исходный файл')),
                ('original_filename', models.CharField(max_length=255, verbose_name='Имя файла')),
                ('content_type', models.CharField(max_length=100, verbose_name='MIME-тип')),
                ('sha256', models.CharField(max_length=64, unique=True, verbose_name='SHA-256 файла')),
                ('status', models.CharField(choices=[('PROCESSING', 'Обрабатывается'), ('NEEDS_REVIEW', 'Нужна проверка'), ('READY', 'Черновик закупки создан'), ('FAILED', 'Ошибка обработки'), ('REJECTED', 'Отклонён')], default='PROCESSING', max_length=20, verbose_name='Статус обработки')),
                ('supplier_name', models.CharField(blank=True, max_length=255, verbose_name='Поставщик из счёта')),
                ('invoice_number', models.CharField(blank=True, max_length=100, verbose_name='Номер счёта')),
                ('invoice_date', models.DateField(blank=True, null=True, verbose_name='Дата счёта')),
                ('extracted_data', models.JSONField(blank=True, default=dict, verbose_name='Распознанные данные')),
                ('processing_error', models.TextField(blank=True, verbose_name='Ошибка обработки')),
                ('created_at', models.DateTimeField(auto_now_add=True, verbose_name='Получен')),
                ('processed_at', models.DateTimeField(blank=True, null=True, verbose_name='Обработан')),
                ('purchase_order', models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='invoice_document', to='inventory.purchaseorder', verbose_name='Созданная закупка')),
                ('supplier', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='invoice_documents', to='inventory.supplier', verbose_name='Сопоставленный поставщик')),
            ],
            options={
                'verbose_name': 'Счёт поставщика из чата',
                'verbose_name_plural': 'Счета поставщиков из чатов',
                'ordering': ['-created_at'],
            },
        ),
        migrations.CreateModel(
            name='SupplierInvoiceItem',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('line_number', models.PositiveIntegerField(verbose_name='Строка')),
                ('description', models.CharField(max_length=500, verbose_name='Наименование в счёте')),
                ('supplier_sku', models.CharField(blank=True, max_length=100, verbose_name='Артикул поставщика')),
                ('quantity', models.DecimalField(decimal_places=2, max_digits=12, validators=[django.core.validators.MinValueValidator(Decimal('0.01'))], verbose_name='Количество')),
                ('unit', models.CharField(blank=True, max_length=30, verbose_name='Единица измерения')),
                ('unit_price', models.DecimalField(blank=True, decimal_places=2, max_digits=12, null=True, validators=[django.core.validators.MinValueValidator(Decimal('0'))], verbose_name='Цена за единицу')),
                ('document', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='items', to='inventory.supplierinvoicedocument', verbose_name='Счёт')),
                ('fitting', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='supplier_invoice_items', to='inventory.fitting', verbose_name='Наша фурнитура')),
            ],
            options={
                'verbose_name': 'Строка счёта поставщика',
                'verbose_name_plural': 'Строки счёта поставщика',
                'ordering': ['line_number'],
            },
        ),
        migrations.AddConstraint(
            model_name='supplierinvoicedocument',
            constraint=models.UniqueConstraint(fields=('telegram_chat_id', 'telegram_message_id'), name='uniq_invoice_telegram_message'),
        ),
        migrations.AddConstraint(
            model_name='supplierinvoiceitem',
            constraint=models.UniqueConstraint(fields=('document', 'line_number'), name='uniq_supplier_invoice_line_number'),
        ),
    ]
