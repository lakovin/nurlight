from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.i18n import localized, t
from delivery.models import Product


class CartCallback(CallbackData, prefix="cart"):
    action: str  # add, minus, rec (рекомендация), show, clear, checkout, noop
    id: int = 0
    where: str = "card"  # card = карточка товара, cart = окно корзины, rec = сообщение с рекомендациями


def cart_keyboard(
    items: list[tuple[Product, int]],
    recommended: list[Product] = (),
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for product, qty in items:
        builder.button(text="➖", callback_data=CartCallback(action="minus", id=product.id, where="cart"))
        builder.button(text=f"{localized(product, 'name')} × {qty}", callback_data=CartCallback(action="noop"))
        builder.button(text="➕", callback_data=CartCallback(action="add", id=product.id, where="cart"))
    # Рекомендации: нажатие кладёт блюдо в корзину и обновляет её
    for product in recommended:
        builder.button(
            text=t("btn_recommend", name=localized(product, "name")),
            callback_data=CartCallback(action="rec", id=product.id, where="cart"),
        )
    builder.button(text=t("btn_checkout"), callback_data=CartCallback(action="checkout"))
    builder.button(text=t("btn_clear"), callback_data=CartCallback(action="clear"))
    builder.adjust(*([3] * len(items)), *([1] * len(recommended)), 1)
    return builder.as_markup()


def recommendation_keyboard(recommended: list[Product]) -> InlineKeyboardMarkup:
    """Кнопки под сообщением «С этим часто берут» после добавления товара."""
    builder = InlineKeyboardBuilder()
    for product in recommended:
        builder.button(
            text=t("btn_recommend", name=localized(product, "name")),
            callback_data=CartCallback(action="rec", id=product.id, where="rec"),
        )
    builder.button(text=t("btn_open_cart"), callback_data=CartCallback(action="show"))
    builder.adjust(1)
    return builder.as_markup()
