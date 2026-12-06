import os
import asyncio
import django
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from dotenv import load_dotenv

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


@dp.message()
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


async def main():
    print("Бот запущен...")
    await dp.start_polling(bot)


if __name__ == '__main__':
    asyncio.run(main())