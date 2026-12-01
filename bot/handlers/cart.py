import html

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.keyboards.cart import CartCallback, cart_keyboard
from bot.keyboards.catalog import product_keyboard
from bot.i18n import localized, t
from bot.keyboards.main_menu import CART_BUTTONS
from bot.services.cart import get_cart_items
from bot.services.catalog import get_product
from bot.services.recommendations import recommend_for_cart

router = Router()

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
    """Текст и кнопки корзины вместе с рекомендациями «С этим часто берут»."""
    recommendation = await recommend_for_cart(cart)
    text = cart_text(items)

    if recommendation.products:
        text += "\n\n" + t("rec_together" if recommendation.by_rules else "rec_popular")

    return text, cart_keyboard(items, recommendation.products)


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
    CartCallback.filter(F.action.in_({"add", "minus"}))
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

    if callback_data.action == "add":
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

    else:
        product = await get_product(callback_data.id)

        if product is not None:
            await callback.message.edit_reply_markup(
                reply_markup=product_keyboard(product, qty)
            )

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