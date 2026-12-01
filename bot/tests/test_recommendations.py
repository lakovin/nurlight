import os
import unittest
from unittest.mock import patch

from delivery.models import Category, Order

from bot.handlers.cart import render_cart
from bot.services import recommendations as rec
from bot.services.cart import get_cart_items
from bot.services.orders import create_order
from bot.tests.helpers import TG_ID, BotTestCase

PIZZA, COLA, SALAD, TEA = 1, 2, 3, 4


class TrainTests(unittest.TestCase):
    """Математика модели на маленьком наборе заказов."""

    def setUp(self):
        # Пицца с колой — 3 раза, салат с чаем — 2 раза, кола одна — 1 раз
        self.model = rec.train([
            {PIZZA, COLA}, {PIZZA, COLA}, {PIZZA, COLA},
            {SALAD, TEA}, {SALAD, TEA},
            {COLA},
        ])

    def test_support_confidence_lift(self):
        rule = self.model.rules[PIZZA][0]
        self.assertEqual(rule.consequent, COLA)
        self.assertEqual(rule.support, 3)
        self.assertAlmostEqual(rule.confidence, 1.0)  # все 3 заказа с пиццей — с колой
        self.assertAlmostEqual(rule.lift, 1.5)  # кола в 4 из 6 заказов: 1 / (4/6)

        back = self.model.rules[COLA][0]
        self.assertAlmostEqual(back.confidence, 0.75)  # пицца в 3 из 4 заказов с колой

    def test_rare_pairs_are_ignored(self):
        model = rec.train([{PIZZA, TEA}, {PIZZA}, {TEA}])
        self.assertEqual(model.rules, {})  # пара встретилась один раз

    def test_recommends_by_rules(self):
        available = {PIZZA: 10, COLA: 20, SALAD: 30, TEA: 20}
        self.assertEqual(rec.recommend_ids(self.model, {PIZZA}, available), ([COLA], True))
        self.assertEqual(rec.recommend_ids(self.model, {SALAD}, available), ([TEA], True))

    def test_skips_cart_items_and_unavailable(self):
        available = {PIZZA: 10, SALAD: 30, TEA: 20}  # колы нет в наличии
        ids, by_rules = rec.recommend_ids(self.model, {PIZZA}, available)
        self.assertNotIn(COLA, ids)
        self.assertFalse(by_rules)

    def test_popular_fallback_prefers_other_categories(self):
        model = rec.train([{PIZZA}, {PIZZA}, {SALAD}, {COLA}, {COLA}, {COLA}])
        available = {PIZZA: 10, SALAD: 10, COLA: 20}
        # у пиццы правил нет: сначала напиток (другая категория), потом салат
        self.assertEqual(rec.recommend_ids(model, {PIZZA}, available), ([COLA, SALAD], False))

    def test_empty_history(self):
        self.assertEqual(rec.recommend_ids(rec.train([]), {PIZZA}, {PIZZA: 1}), ([], False))


class CartRecommendationTests(BotTestCase):
    """Модель обучается на заказах из базы и показывается в корзине."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        rec.reset_model()
        drinks = await Category.objects.acreate(name="Напитки")
        self.mors = await self.make_product("Морс", "600")
        await type(self.mors).objects.filter(pk=self.mors.pk).aupdate(category=drinks)

    async def order(self, *products, status=None):
        order = await create_order(
            telegram_id=TG_ID,
            cart={str(p.pk): 1 for p in products},
            address="",
            comment="",
            latitude=43.2,
            longitude=76.9,
        )
        if status:
            await Order.objects.filter(pk=order.pk).aupdate(status=status)

    async def test_cart_shows_often_ordered_together(self):
        await self.make_client(TG_ID)
        await self.order(self.pizza, self.mors)
        await self.order(self.pizza, self.mors)
        await self.order(self.big)

        cart = {str(self.pizza.pk): 1}
        text, keyboard = await render_cart(cart, await get_cart_items(cart))

        self.assertIn("С этим часто берут", text)
        buttons = [b for row in keyboard.inline_keyboard for b in row]
        self.assertTrue(any(b.text.startswith("➕ Морс") for b in buttons))

    async def test_cancelled_orders_are_not_learned(self):
        await self.make_client(TG_ID)
        await self.order(self.pizza, self.mors, status=Order.Status.CANCELLED)
        await self.order(self.pizza, self.mors, status=Order.Status.CANCELLED)

        result = await rec.recommend_for_cart({str(self.pizza.pk): 1})
        self.assertFalse(result.by_rules)
        self.assertEqual(result.products, [])  # других заказов нет, популярного тоже

    async def test_synthetic_dataset_is_learned(self):
        from bot.recommendations_dataset import DATASET

        # В тестовой базе нет блюд из датасета: создаём два с теми же названиями
        cola = await self.make_product("Кола 0,5 л", "600")
        pepperoni = await self.make_product("Пепперони", "3400")

        with patch.dict(os.environ, {"RECOMMENDER_DATASET": str(DATASET)}):
            result = await rec.recommend_for_cart({str(pepperoni.pk): 1})

        self.assertTrue(result.by_rules)
        self.assertEqual(result.products[0].pk, cola.pk)

    async def test_missing_dataset_is_ignored(self):
        with patch.dict(os.environ, {"RECOMMENDER_DATASET": "нет/такого.csv"}):
            result = await rec.recommend_for_cart({str(self.pizza.pk): 1})
        self.assertFalse(result.by_rules)

    async def test_no_history_keeps_cart_working(self):
        cart = {str(self.pizza.pk): 2}
        text, keyboard = await render_cart(cart, await get_cart_items(cart))
        self.assertNotIn("💡", text)
        buttons = [b for row in keyboard.inline_keyboard for b in row]
        self.assertFalse(any(b.text.startswith("➕ ") for b in buttons))
        self.assertEqual(len(buttons), 5)  # ➖, товар, ➕, оформить, очистить
