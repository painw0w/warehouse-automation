"""Reusable Telegram notifications sent outside the bot polling loop."""

import html
import os

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup


def invoice_order_keyboard(order_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(
                text="Отметить: заказ в пути",
                callback_data=f"invoice:transit:{order_id}",
            )],
            [InlineKeyboardButton(
                text="Подтвердить фактический приход",
                callback_data=f"invoice:receive:{order_id}",
            )],
            [InlineKeyboardButton(
                text="Отменить закупку",
                callback_data=f"invoice:cancel:{order_id}",
            )],
        ]
    )


async def notify_invoice_order_created(
    *,
    chat_id: int,
    supplier_name: str,
    invoice_number: str,
    order_id: int | None,
    supplier_created: bool,
) -> None:
    """Notify the source work chat after an admin confirms an invoice supplier."""
    allowed_chat_id = os.getenv("ALLOWED_CHAT_ID", "")
    if allowed_chat_id and str(chat_id) != allowed_chat_id:
        raise PermissionError("The invoice chat is not configured as the allowed Telegram chat.")

    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not configured.")

    supplier_message = (
        "Создан новый поставщик"
        if supplier_created
        else "Поставщик сопоставлен со справочником"
    )
    if order_id:
        text = (
            f"✅ {supplier_message}: <b>{html.escape(supplier_name)}</b>.\n"
            f"По счёту {html.escape(invoice_number or 'без номера')} "
            f"сохранён черновик закупки <b>#{order_id}</b>.\n\n"
            "Выберите дальнейшее действие. Приход будет записан только после "
            "подтверждения фактического поступления."
        )
        reply_markup = invoice_order_keyboard(order_id)
    else:
        text = (
            f"✅ {supplier_message}: <b>{html.escape(supplier_name)}</b>.\n"
            f"Счёт {html.escape(invoice_number or 'без номера')} сохранён, "
            "но для создания закупки нужно сопоставить все складские строки в Django Admin."
        )
        reply_markup = None

    notifier = Bot(token=token)
    try:
        await notifier.send_message(
            chat_id=chat_id,
            text=text,
            reply_markup=reply_markup,
            parse_mode="HTML",
        )
    finally:
        await notifier.session.close()
