import html
import io
import mimetypes
import os
from pathlib import Path
import asyncio
import django
from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command
from dotenv import load_dotenv
from django.conf import settings

# 1. Загружаем переменные из .env
load_dotenv()

# 2. Указываем Django, какие настройки использовать
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'core.settings')

# 3. Инициализируем Django (ОБЯЗАТЕЛЬНО ДО ИМПОРТА МОДЕЛЕЙ!)
django.setup()

# 4. И ТОЛЬКО ТЕПЕРЬ импортируем парсер
from inventory.parsers import (
    process_warehouse_message,
    get_stock_report,
    add_incoming_stock
)
from inventory.invoice_processing import (
    InvoiceProcessingError,
    process_telegram_invoice_async,
    update_purchase_order_status_async,
)
from inventory.models import PurchaseOrder
from inventory.telegram_notifications import invoice_order_keyboard

# 5. Переменные окружения
BOT_TOKEN = os.getenv('TELEGRAM_BOT_TOKEN')
ALLOWED_CHAT_ID = os.getenv('ALLOWED_CHAT_ID', '')

if not BOT_TOKEN:
    raise ValueError("TELEGRAM_BOT_TOKEN не найден в .env файле!")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()


def is_allowed_chat(message: types.Message) -> bool:
    """Проверяет, из правильного ли чата пришло сообщение."""
    if not ALLOWED_CHAT_ID:
        return True
    return str(message.chat.id) == ALLOWED_CHAT_ID


@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    await message.answer(
        "Привет! Я бот для учёта склада.\n\n"
        "📦 <b>Упаковка:</b> отправь сообщение вида\n"
        "«Упаковали 50 шт. Стул Модерн, артикул ST-001»\n\n"
        "📥 <b>Приход:</b> /add 500 шт Ручка HR-12\n\n"
        "📊 <b>Отчёт:</b> /report",
        parse_mode='HTML'
    )


@dp.message(Command("report"))
async def cmd_report(message: types.Message):
    if not is_allowed_chat(message):
        return

    await message.answer("⏳ Формирую отчёт...")
    report_text = await get_stock_report()
    await message.answer(report_text, parse_mode='HTML')


@dp.message(Command("add"))
async def cmd_add(message: types.Message):
    """Команда /add для ручного прихода: /add 500 шт Ручка HR-12"""
    if not is_allowed_chat(message):
        return

    text = message.text
    if not text or len(text.split()) < 2:
        await message.answer(
            "❌ Формат: <b>/add 500 шт Ручка HR-12</b>",
            parse_mode='HTML'
        )
        return

    # Убираем "/add" из начала
    content = text.replace('/add', '', 1).strip()

    result = await add_incoming_stock(content)

    if result['success']:
        await message.answer(
            f"✅ <b>Приход зафиксирован!</b>\n"
            f"📦 {result['fitting']}: <b>{result['quantity']} шт.</b>",
            parse_mode='HTML'
        )
    else:
        await message.answer(f"❌ {result['error']}")


@dp.message(F.text)
async def process_message(message: types.Message):
    """Обработчик всех текстовых сообщений"""
    print(f"Получено сообщение из чата ID: {message.chat.id} (Тип: {message.chat.type})")

    if not is_allowed_chat(message):
        return

    text = message.text
    if not text:
        return

    result = await process_warehouse_message(text)

    if result['success']:
        response = f"✅ <b>Успешно!</b>\n"
        response += f"📦 {result['product']}: <b>{result['quantity_packed']} шт.</b>\n"
        response += f"📋 Списано: {result['fittings_written_off']} поз.\n"
        await message.answer(response, parse_mode='HTML')


@dp.message(F.document | F.photo)
async def handle_supplier_invoice(message: types.Message):
    """Receive a PDF/image, extract it, and prepare a draft purchase order."""
    if not is_allowed_chat(message):
        return

    if message.document:
        telegram_file = message.document
        filename = Path(telegram_file.file_name or "supplier-invoice.pdf").name
        suffix = Path(filename).suffix.lower()
        mime_type = telegram_file.mime_type or mimetypes.guess_type(filename)[0] or ""
        file_id = telegram_file.file_id
        file_unique_id = telegram_file.file_unique_id
        file_size = telegram_file.file_size or 0
    else:
        telegram_file = message.photo[-1]
        filename = f"telegram-{message.message_id}.jpg"
        suffix = ".jpg"
        mime_type = "image/jpeg"
        file_id = telegram_file.file_id
        file_unique_id = telegram_file.file_unique_id
        file_size = telegram_file.file_size or 0

    supported_types = {
        ".pdf": "application/pdf",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".tif": "image/tiff",
        ".tiff": "image/tiff",
        ".bmp": "image/bmp",
    }
    expected_mime = supported_types.get(suffix)
    if not expected_mime or (mime_type and mime_type not in (expected_mime, "application/octet-stream")):
        await message.answer("Пришлите счёт в PDF, JPG, PNG, TIFF или BMP.")
        return

    max_file_size = (
        settings.MAX_INVOICE_IMAGE_BYTES
        if expected_mime.startswith("image/")
        else settings.MAX_INVOICE_FILE_BYTES
    )
    max_size_mb = max_file_size // (1024 * 1024)
    if file_size > 0 and file_size > max_file_size:
        await message.answer(
            f"Файл превышает лимит {max_size_mb} МБ. Уменьшите его и отправьте повторно."
        )
        return

    await message.answer("📄 Файл получен. Сохраняю и распознаю счёт…")
    buffer = io.BytesIO()
    try:
        await bot.download(file_id, destination=buffer)
        file_bytes = buffer.getvalue()
        if not file_bytes:
            await message.answer("Не удалось скачать файл из Telegram. Отправьте его ещё раз.")
            return
        if len(file_bytes) > max_file_size:
            await message.answer(
                f"Файл превышает лимит {max_size_mb} МБ. Уменьшите его и отправьте повторно."
            )
            return

        invoice, created = await process_telegram_invoice_async(
            chat_id=message.chat.id,
            message_id=message.message_id,
            file_id=file_id,
            file_unique_id=file_unique_id,
            filename=filename,
            content_type=expected_mime,
            file_bytes=file_bytes,
        )
    except InvoiceProcessingError as exc:
        await message.answer(html.escape(str(exc)))
        return
    except Exception:
        await message.answer("Не удалось обработать файл. Администратор может проверить его в Django Admin.")
        return

    if not created:
        if invoice.purchase_order_id:
            await message.answer(
                f"Этот файл уже зарегистрирован как закупка #{invoice.purchase_order_id}."
            )
        else:
            await message.answer(
                f"Этот файл уже зарегистрирован. Статус: {html.escape(invoice.get_status_display())}. "
                f"Документ №{invoice.pk}."
            )
        return

    if invoice.purchase_order_id:
        lines = invoice.extracted_data.get("items", [])
        summary = [
            f"• {html.escape(str(item.get('description', 'Позиция')))} — "
            f"<b>{html.escape(str(item.get('stock_quantity', item.get('quantity', ''))))}</b> "
            f"{html.escape(str(item.get('stock_unit') or item.get('unit', '')))}"
            for item in lines
            if item.get("line_type") == "STOCK"
        ]
        service_lines = [item for item in lines if item.get("line_type") == "SERVICE"]
        await message.answer(
            f"✅ Счёт распознан. Создан черновик закупки <b>#{invoice.purchase_order_id}</b>.\n"
            f"Поставщик: {html.escape(invoice.supplier_name)}\n"
            f"Номер: {html.escape(invoice.invoice_number or 'не распознан')}\n\n"
            + "\n".join(summary)
            + (
                f"\n\nСтрок услуг исключено из складского прихода: {len(service_lines)}."
                if service_lines else ""
            )
            + "\n\nОстаток изменится только после нажатия «Подтвердить фактический приход».",
            reply_markup=invoice_order_keyboard(invoice.purchase_order_id),
            parse_mode="HTML",
        )
    else:
        await message.answer(
            f"⚠️ Счёт сохранён для проверки (документ №{invoice.pk}).\n"
            f"{html.escape(invoice.processing_error or 'Не удалось сопоставить все строки.') }\n"
            "Откройте документ в Django Admin, сопоставьте поставщика, фурнитуру "
            "и складскую единицу (коэффициент пересчёта), затем используйте действие "
            "«Создать черновики закупок»."
        )


@dp.callback_query(F.data.startswith("invoice:"))
async def handle_invoice_order_action(callback: types.CallbackQuery):
    if not callback.message or not is_allowed_chat(callback.message):
        await callback.answer("Нет доступа к этому действию.", show_alert=True)
        return

    try:
        _, action, order_id_text = callback.data.split(":", 2)
        order_id = int(order_id_text)
        new_status = {
            "transit": "IN_TRANSIT",
            "receive": "RECEIVED",
            "cancel": "CANCELLED",
        }[action]
        order, changed = await update_purchase_order_status_async(order_id, new_status)
    except (ValueError, KeyError, PurchaseOrder.DoesNotExist):
        await callback.answer("Не удалось изменить статус закупки.", show_alert=True)
        return

    if changed and new_status == "RECEIVED":
        await callback.answer("Поступление записано на склад.")
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.answer(
            f"✅ Закупка #{order.pk} принята. Приход фурнитуры записан в журнал движений."
        )
    elif changed and new_status == "IN_TRANSIT":
        await callback.answer("Закупка отмечена как находящаяся в пути.")
    elif changed and new_status == "CANCELLED":
        await callback.answer("Закупка отменена.")
        await callback.message.edit_reply_markup(reply_markup=None)
    elif order.status == "RECEIVED":
        await callback.answer("Эта закупка уже принята; повторный приход не создавался.", show_alert=True)
    elif order.status == "CANCELLED":
        await callback.answer("Эта закупка уже отменена.", show_alert=True)
    else:
        await callback.answer("Статус закупки не изменился.", show_alert=True)


async def main():
    print("Бот запущен...")
    await dp.start_polling(bot)


if __name__ == '__main__':
    asyncio.run(main())
