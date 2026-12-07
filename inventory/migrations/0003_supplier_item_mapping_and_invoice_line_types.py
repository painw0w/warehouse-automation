from decimal import Decimal

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('inventory', '0002_supplier_invoice_documents'),
    ]

    operations = [
        migrations.AddField(
            model_name='supplierinvoiceitem',
            name='line_type',
            field=models.CharField(
                choices=[
                    ('STOCK', 'Фурнитура'),
                    ('SERVICE', 'Услуга'),
                    ('OTHER', 'Прочее'),
                ],
                default='STOCK',
                max_length=10,
                verbose_name='Тип строки',
            ),
        ),
        migrations.AddField(
            model_name='supplierinvoiceitem',
            name='conversion_factor',
            field=models.DecimalField(
                decimal_places=3,
                default=1,
                max_digits=12,
                validators=[django.core.validators.MinValueValidator(Decimal('0.001'))],
                verbose_name='Складских единиц в единице счёта',
            ),
        ),
        migrations.CreateModel(
            name='SupplierFittingMapping',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('supplier_sku', models.CharField(max_length=100, verbose_name='Артикул поставщика')),
                ('supplier_unit', models.CharField(blank=True, max_length=30, verbose_name='Единица в счёте')),
                ('units_per_invoice_unit', models.DecimalField(decimal_places=3, default=1, max_digits=12, validators=[django.core.validators.MinValueValidator(Decimal('0.001'))], verbose_name='Складских единиц в единице счёта')),
                ('last_description', models.CharField(blank=True, max_length=500, verbose_name='Последнее описание')),
                ('is_active', models.BooleanField(default=True, verbose_name='Активно')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('fitting', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='supplier_mappings', to='inventory.fitting', verbose_name='Наша фурнитура')),
                ('supplier', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='fitting_mappings', to='inventory.supplier', verbose_name='Поставщик')),
            ],
            options={
                'verbose_name': 'Сопоставление артикула поставщика',
                'verbose_name_plural': 'Сопоставления артикулов поставщиков',
                'ordering': ['supplier__name', 'supplier_sku', 'supplier_unit'],
            },
        ),
        migrations.AddConstraint(
            model_name='supplierfittingmapping',
            constraint=models.UniqueConstraint(
                fields=('supplier', 'supplier_sku', 'supplier_unit'),
                name='uniq_supplier_sku_unit_mapping',
            ),
        ),
    ]
