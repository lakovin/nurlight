import html
import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.keyboards.cart import CartCallback, cart_keyboard, recommendation_keyboard
from bot.keyboards.catalog import product_keyboard
from bot.i18n import localized, t
from bot.keyboards.main_menu import CART_BUTTONS
from bot.services.cart import get_cart_items
from bot.services.catalog import get_product
from bot.services.recommendations import Recommendation, get_recommendations
from bot.services.validation import format_money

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


def recommendation_text(recommendation: Recommendation) -> str:
    """Блок «С этим часто берут»: заголовок и блюда с ценами."""
    lines = [t("rec_together" if recommendation.by_rules else "rec_popular")]
    for product in recommendation.products:
        lines.append(t(
            "rec_line",
            name=html.escape(localized(product, "name")),
            price=format_money(product.price),
        ))
    return "\n".join(lines)


async def render_cart(cart: dict, items) -> tuple[str, object]:
    """Текст и кнопки корзины вместе с рекомендациями."""
    recommendation = await get_recommendations(cart, where="cart")
    text = cart_text(items)

    if recommendation.products:
        text += "\n\n" + recommendation_text(recommendation)

    return text, cart_keyboard(items, recommendation.products)


async def render_recommendations(cart: dict, items) -> tuple[str, object, bool]:
    """Сообщение после добавления товара: итог корзины и рекомендации.

    Третье значение — есть ли что рекомендовать.
    """
    recommendation = await get_recommendations(cart, where="added")
    count = sum(qty for _, qty in items)
    total = sum(product.price * qty for product, qty in items)
    text = t("rec_cart_summary", count=count, total=format_money(total))

    if recommendation.products:
        text += "\n\n" + recommendation_text(recommendation)

    return text, recommendation_keyboard(recommendation.products), bool(recommendation.products)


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

    if callback_data.action in ("add", "rec"):
        product = await get_product(callback_data.id)

        if product is None:
            await callback.answer(
                t("product_unavailable_alert"),
                show_alert=True,
            )
            return

        qty += 1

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

    elif callback_data.where == "rec":
        items = await get_cart_items(cart)
        text, keyboard, _ = await render_recommendations(cart, items)
        await callback.message.edit_text(text, reply_markup=keyboard)

    else:
        product = await get_product(callback_data.id)

        if product is not None:
            await callback.message.edit_reply_markup(
                reply_markup=product_keyboard(product, qty)
            )

        # Первое добавление блюда: подсказать, что к нему обычно берут.
        # Только при первом, чтобы не присылать сообщение на каждое нажатие ➕
        if callback_data.action == "add" and qty == 1:
            items = await get_cart_items(cart)
            text, keyboard, found = await render_recommendations(cart, items)
            if found:
                await callback.message.answer(text, reply_markup=keyboard)

    await callback.answer()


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