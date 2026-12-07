import html
import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, Message

from bot.keyboards.cart import CartCallback, cart_keyboard
from bot.i18n import localized, t
from bot.keyboards.main_menu import CART_BUTTONS
from bot.services.cart import get_cart_items
from bot.services.catalog import get_product, get_product_any
from bot.handlers.catalog import render_product_card

router = Router()
logger = logging.getLogger(__name__)


def cart_text(items) -> str:
    lines = [t("cart_title")]
    total = 0

    for product, qty in items:
        subtotal = product.price * qty
        total += subtotal

        lines.append(
            f"{html.escape(localized(product, 'name'))}: "
            f"{qty} × {product.price:.0f} = {subtotal:.0f} ₸"
        )

    lines.append("\n" + t("cart_total", total=f"{total:.0f}"))
    return "\n".join(lines)


async def render_cart(cart: dict, items) -> tuple[str, object]:
    """Текст и кнопки корзины. Рекомендации показываются в карточке блюда, не здесь."""
    return cart_text(items), cart_keyboard(items)


@router.message(Command("cart"))
@router.message(F.text.in_(CART_BUTTONS))
async def show_cart(message: Message, state: FSMContext):
    data = await state.get_data()
    cart = data.get("cart", {})
    items = await get_cart_items(cart)

    if not items:
        await message.answer(t("cart_empty"))
        return

    text, keyboard = await render_cart(cart, items)
    await message.answer(text, reply_markup=keyboard)


@router.callback_query(CartCallback.filter(F.action == "show"))
async def show_cart_callback(
    callback: CallbackQuery,
    state: FSMContext,
):
    data = await state.get_data()
    cart = data.get("cart", {})
    items = await get_cart_items(cart)

    if not items:
        await callback.answer(t("cart_empty_alert"), show_alert=True)
        return

    text, keyboard = await render_cart(cart, items)
    await callback.message.answer(text, reply_markup=keyboard)
    await callback.answer()


@router.callback_query(
    CartCallback.filter(F.action.in_({"add", "minus", "rec"}))
)
async def change_quantity(
    callback: CallbackQuery,
    callback_data: CartCallback,
    state: FSMContext,
):
    data = await state.get_data()
    cart = dict(data.get("cart", {}))

    key = str(callback_data.id)
    qty = cart.get(key, 0)

    if callback_data.action == "rec":
        # Для CTR: клик по рекомендации (показы пишет bot/services/recommendations.py)
        logger.info("event=rec_click where=%s product=%s", callback_data.where, callback_data.id)

    added = None  # блюдо, добавленное по рекомендации: о нём сообщаем клиенту

    if callback_data.action in ("add", "rec"):
        product = await get_product(callback_data.id)

        if product is None:
            await callback.answer(
                t("product_unavailable_alert"),
                show_alert=True,
            )
            return

        qty += 1

        if callback_data.action == "rec":
            added = product

    else:
        if qty == 0:
            await callback.answer()
            return

        qty -= 1

    if qty > 0:
        cart[key] = qty
    else:
        cart.pop(key, None)

    await state.update_data(cart=cart)

    if callback_data.where == "cart":
        items = await get_cart_items(cart)

        if not items:
            await callback.message.edit_text(t("cart_empty"))
        else:
            text, keyboard = await render_cart(cart, items)
            await callback.message.edit_text(text, reply_markup=keyboard)

    else:
        # Карточка блюда: подсказки «С этим часто берут» прямо в ней, отдельного сообщения нет.
        # При клике по подсказке в карточке остаётся то же блюдо (callback_data.card)
        card = await get_product_any(callback_data.card or callback_data.id)

        if card is not None:
            text, keyboard = await render_product_card(card, cart, added=added)
            try:
                await callback.message.edit_text(text, reply_markup=keyboard)
            except TelegramBadRequest as error:
                if "message is not modified" not in str(error):
                    raise

    # После клика по рекомендации — короткое уведомление, что блюдо добавлено
    await callback.answer(t("rec_added", name=localized(added, "name")) if added else None)


@router.callback_query(CartCallback.filter(F.action == "clear"))
async def clear_cart(
    callback: CallbackQuery,
    state: FSMContext,
):
    await state.update_data(cart={})

    await callback.message.edit_text(t("cart_cleared"))
    await callback.answer()


@router.callback_query(CartCallback.filter(F.action == "noop"))
async def noop(callback: CallbackQuery):
    await callback.answer()