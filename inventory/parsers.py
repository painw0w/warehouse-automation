import re
from asgiref.sync import sync_to_async
from .models import Fitting, Product, Specification, StockTransaction


def parse_warehouse_message(message_text: str) -> dict:
    """
    Парсит сообщение склада.
    Это синхронная функция — работает с текстом, не обращается к БД.
    """
    # Ищем артикул изделия (паттерн: буквы-цифры, например ST-001)
    sku_pattern = r'[A-ZА-Я]{2,}-\d{3}'
    sku_match = re.search(sku_pattern, message_text, re.IGNORECASE)

    if not sku_match:
        return None

    product_sku = sku_match.group(0).upper()

    # Ищем количество
    qty_pattern = r'(\d+)\s*(?:шт|шт\.|единиц)?'
    qty_match = re.search(qty_pattern, message_text)

    if not qty_match:
        return None

    quantity = int(qty_match.group(1))

    return {
        'product_sku': product_sku,
        'quantity': quantity
    }


@sync_to_async
def process_warehouse_message(message_text: str) -> dict:
    """
    Обрабатывает сообщение: парсит, находит изделие, списывает фурнитуру.
    Обёрнута в sync_to_async, чтобы можно было вызывать из async-контекста.
    """
    parsed = parse_warehouse_message(message_text)

    if not parsed:
        return {'success': False, 'error': 'Не удалось распознать артикул или количество'}

    # Ищем изделие в базе (синхронный ORM-запрос)
    try:
        product = Product.objects.get(sku=parsed['product_sku'])
    except Product.DoesNotExist:
        return {'success': False, 'error': f'Изделие {parsed["product_sku"]} не найдено в базе'}

    # Получаем спецификацию
    specifications = Specification.objects.filter(product=product)

    if not specifications.exists():
        return {'success': False, 'error': f'Для изделия {product.name} не задана спецификация'}

    # Списываем фурнитуру
    transactions_created = []
    for spec in specifications:
        total_needed = spec.quantity * parsed['quantity']

        transaction = StockTransaction.objects.create(
            fitting=spec.fitting,
            type='OUT',
            quantity=total_needed,
            product=product,
            comment=f'Упаковано {parsed["quantity"]} шт. {product.name} (сообщение: {message_text[:50]}...)'
        )
        transactions_created.append(transaction)

    return {
        'success': True,
        'product': product.name,
        'quantity_packed': parsed['quantity'],
        'fittings_written_off': len(transactions_created),
        'transactions': [
            {
                'fitting': t.fitting.name,
                'quantity': t.quantity
            }
            for t in transactions_created
        ]
    }