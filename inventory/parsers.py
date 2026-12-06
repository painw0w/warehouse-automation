import re
from asgiref.sync import sync_to_async
from .models import Fitting, Product, Specification, StockTransaction


def parse_warehouse_message(message_text: str) -> dict:
    """
    Парсит сообщение склада об упаковке.
    Примеры:
    - "Упаковали 50 шт. Стул Модерн, артикул ST-001"
    - "ST-001 50 штук"
    - "50шт Стул Модерн ST-001"
    """
    # Ищем артикул изделия (паттерн: 2+ буквы, дефис, 2+ букв/цифр)
    sku_pattern = r'\b([A-ZА-Я]{2,}-[A-ZА-Я0-9]{2,})\b'
    sku_match = re.search(sku_pattern, message_text, re.IGNORECASE)

    if not sku_match:
        return None

    product_sku = sku_match.group(1).upper()

    # Ищем количество РЯДОМ со словом "шт"/"штук"/"единиц"
    qty_pattern = r'(\d+)\s*(?:шт\.?|штук|единиц|ед\.?)'
    qty_match = re.search(qty_pattern, message_text, re.IGNORECASE)

    if not qty_match:
        # Если не нашли рядом с "шт", ищем просто число (но не в артикуле!)
        text_without_sku = message_text.replace(product_sku, '')
        qty_match = re.search(r'\b(\d+)\b', text_without_sku)

    if not qty_match:
        return None

    quantity = int(qty_match.group(1))

    return {
        'product_sku': product_sku,
        'quantity': quantity
    }


def parse_incoming_message(message_text: str) -> dict:
    """
    Парсит сообщение о приходе фурнитуры.
    Примеры:
    - "Приход 500 шт Ручка HR-12"
    - "HR-12 1000 штук"
    - "1000шт Петля PT-05"
    - "Винт SCR-M4 10000 шт"
    """
    # Ищем артикул фурнитуры (теперь поддерживает SCR-M4)
    sku_pattern = r'\b([A-ZА-Я]{2,}-[A-ZА-Я0-9]{2,})\b'
    sku_match = re.search(sku_pattern, message_text, re.IGNORECASE)

    if not sku_match:
        return None

    fitting_sku = sku_match.group(1).upper()

    # Ищем количество рядом со словом "шт"
    qty_pattern = r'(\d+)\s*(?:шт\.?|штук|единиц|ед\.?)'
    qty_match = re.search(qty_pattern, message_text, re.IGNORECASE)

    if not qty_match:
        text_without_sku = message_text.replace(fitting_sku, '')
        qty_match = re.search(r'\b(\d+)\b', text_without_sku)

    if not qty_match:
        return None

    quantity = int(qty_match.group(1))

    return {
        'fitting_sku': fitting_sku,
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


@sync_to_async
def get_stock_report() -> str:
    """Формирует текстовый отчёт по текущим остаткам всей фурнитуры."""
    fittings = Fitting.objects.all()

    if not fittings.exists():
        return "📊 Склад пуст. Нет ни одной позиции фурнитуры."

    report = "📊 <b>Текущие остатки на складе:</b>\n\n"

    for f in fittings:
        # Вспоминаем наш @property current_stock из models.py!
        stock = f.current_stock
        reserve = f.untouchable_reserve

        # Подсветим красным, если остаток ниже резерва
        status = " ⚠️ <i>(НИЖЕ РЕЗЕРВА!)</i>" if stock < reserve else ""

        report += f"• {f.name} ({f.sku}): <b>{stock}</b> {f.unit}{status}\n"

    return report


@sync_to_async
def add_incoming_stock(message_text: str) -> dict:
    """
    Обрабатывает сообщение о приходе фурнитуры.
    """
    parsed = parse_incoming_message(message_text)

    if not parsed:
        return {'success': False, 'error': 'Не удалось распознать артикул или количество. Формат: "500 шт Ручка HR-12"'}

    fitting_sku = parsed['fitting_sku']
    quantity = parsed['quantity']

    try:
        fitting = Fitting.objects.get(sku=fitting_sku)
    except Fitting.DoesNotExist:
        return {'success': False, 'error': f'Фурнитура {fitting_sku} не найдена в базе'}

    StockTransaction.objects.create(
        fitting=fitting,
        type='IN',
        quantity=quantity,
        comment=f'Ручной приход через бота (сообщение: {message_text[:50]})'
    )

    return {
        'success': True,
        'fitting': fitting.name,
        'quantity': quantity
    }