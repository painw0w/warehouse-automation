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

# 3. Инициализируем Django
django.setup()

# 4. Импортируем парсер (теперь он async благодаря sync_to_async)
from inventory.parsers import process_warehouse_message

# 5. Получаем токен бота
BOT_TOKEN = os.getenv('TELEGRAM_BOT_TOKEN')

if not BOT_TOKEN:
    raise ValueError("TELEGRAM_BOT_TOKEN не найден в .env файле!")

# 6. Создаём экземпляры бота и диспетчера
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()


@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    """Обработчик команды /start"""
    await message.answer(
        "Привет! Я бот для учёта склада.\n\n"
        "Отправь мне сообщение об упаковке, например:\n"
        "«Упаковали 50 шт. Стул Модерн, артикул ST-001»\n\n"
        "Я автоматически спишу фурнитуру по спецификации."
    )


@dp.message(Command("help"))
async def cmd_help(message: types.Message):
    """Обработчик команды /help"""
    await message.answer(
        "Доступные команды:\n"
        "/start - Начать работу\n"
        "/help - Справка\n\n"
        "Пример сообщения:\n"
        "«Упаковали 50 шт. Стул Модерн, артикул ST-001»"
    )


@dp.message()
async def process_message(message: types.Message):
    """Обработчик всех остальных сообщений"""
    text = message.text

    if not text:
        await message.answer("Пожалуйста, отправь текстовое сообщение.")
        return

    # Вызываем парсер с await, потому что теперь он async
    result = await process_warehouse_message(text)

    # Формируем ответ
    if result['success']:
        response = f"✅ <b>Успешно обработано!</b>\n\n"
        response += f"📦 Изделие: <b>{result['product']}</b>\n"
        response += f"🔢 Упаковано: <b>{result['quantity_packed']} шт.</b>\n\n"
        response += f"📋 <b>Списано фурнитуры:</b>\n"

        for item in result['transactions']:
            response += f"• {item['fitting']}: <b>{item['quantity']} шт.</b>\n"

        await message.answer(response, parse_mode='HTML')
    else:
        response = f"❌ <b>Ошибка:</b> {result['error']}\n\n"
        response += "Пример правильного сообщения:\n"
        response += "«Упаковали 50 шт. Стул Модерн, артикул ST-001»"

        await message.answer(response, parse_mode='HTML')


async def main():
    """Запуск бота"""
    print("Бот запущен...")
    await dp.start_polling(bot)


if __name__ == '__main__':
    asyncio.run(main())