"""Модель рекомендаций (admin_panel/delivery/ml/recommender.py) и её работа в боте."""
import csv
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from asgiref.sync import sync_to_async
from django.core.management import call_command
from delivery.ml import recommender as ml
from delivery.ml.data import training_orders
from delivery.ml.synthetic import DATASET, MENU
from delivery.models import Category, Order

from bot.handlers.cart import change_quantity, render_cart
from bot.handlers.catalog import render_product_card
from bot.i18n import current_lang
from bot.keyboards.cart import CartCallback
from bot.services import recommendations as service
from bot.services.cart import get_cart_items
from bot.services.orders import create_order
from bot.tests.helpers import TG_ID, BotTestCase


def baskets(*groups):
    """baskets((30, {1, 2}), (10, {3})) → 30 корзин {1, 2} и 10 корзин {3}."""
    return [set(items) for count, items in groups for _ in range(count)]


class TrainTests(unittest.TestCase):
    def test_support_confidence_lift(self):
        # 50 корзин: пицца+кола ×30, салат+чай ×10, кола ×10
        model = ml.train(baskets((30, {1, 2}), (10, {3, 4}), (10, {2})))
        self.assertEqual(model.mode, ml.RULES)
        self.assertEqual((model.orders, model.multi_orders), (50, 40))

        rule = next(r for r in model.rules[1] if r.consequent == 2)
        self.assertAlmostEqual(rule.support, 0.6)  # 30 / 50
        self.assertAlmostEqual(rule.confidence, 1.0)  # 30 / 30
        self.assertAlmostEqual(rule.lift, 1.25)  # 1 / (40 / 50)

        back = next(r for r in model.rules[2] if r.consequent == 1)
        self.assertAlmostEqual(back.confidence, 0.75)  # 30 / 40

        salad = model.rules[3][0]
        self.assertAlmostEqual(salad.lift, 5.0)  # чай только с салатом: 1 / (10 / 50)

    def test_too_few_orders_means_fallback(self):
        model = ml.train(baskets((29, {1, 2}), (10, {3})))  # 29 корзин с 2+ блюдами
        self.assertEqual(model.mode, ml.FALLBACK)
        self.assertEqual(model.rules, {})
        self.assertEqual(model.popularity[1], 29)

    def test_confidence_threshold(self):
        # A в 100 корзинах, B — в 5 из них: confidence(A→B) = 5 % < 10 %
        model = ml.train(baskets((95, {"A", "X"}), (5, {"A", "B"}), (100, {"Y", "Z"})))
        self.assertNotIn("B", [r.consequent for r in model.rules["A"]])
        b_to_a = model.rules["B"][0]
        self.assertEqual(b_to_a.consequent, "A")  # обратное правило сильное: 100 %, lift 2
        self.assertAlmostEqual(b_to_a.lift, 2.0)

    def test_support_threshold(self):
        # пара встретилась 1 раз из 200: support 0,5 % < 1 %
        model = ml.train(baskets((1, {"A", "B"}), (99, {"A", "X"}), (100, {"Y", "Z"})))
        self.assertNotIn("B", [r.consequent for r in model.rules.get("A", [])])
        self.assertNotIn("B", model.rules)

    def test_lift_threshold(self):
        # кола в каждой корзине: с пиццей её берут не чаще обычного, lift = 1
        model = ml.train(baskets((20, {"pizza", "cola"}), (20, {"salad", "cola"})))
        self.assertNotIn("cola", [r.consequent for r in model.rules.get("pizza", [])])


class RecommendTests(unittest.TestCase):
    def setUp(self):
        rule = lambda a, b, c, lift: ml.Rule(a, b, 0.1, c, lift, 10)  # noqa: E731
        self.model = ml.Model(
            mode=ml.RULES,
            rules={1: [rule(1, 3, 0.5, 2.0)], 2: [rule(2, 3, 0.5, 2.0), rule(2, 4, 0.9, 1.5)]},
            popularity={1: 50, 2: 40, 3: 30, 4: 20, 5: 60, 6: 10},
            categories={1: 10, 2: 10, 3: 20, 4: 30, 5: 40, 6: 10},
        )

    def test_scores_are_summed_over_cart(self):
        # 3: 0,5×2 + 0,5×2 = 2,0; 4: 0,9×1,5 = 1,35
        self.assertEqual(ml.recommend(self.model, {1, 2}), ([3, 4], True))

    def test_cart_and_unavailable_are_excluded(self):
        self.assertEqual(ml.recommend(self.model, {2, 3}), ([4], True))
        self.assertEqual(ml.recommend(self.model, {1, 2}, available={4, 5}), ([4], True))

    def test_fallback_same_category_first(self):
        # у блюда 6 правил нет: сначала популярное из его категории (1, 2), потом остальное (5)
        self.assertEqual(ml.recommend(self.model, {6}), ([1, 2, 5], False))
        self.assertEqual(ml.recommend(self.model, {6}, available={2, 5}), ([2, 5], False))

    def test_empty_cart(self):
        self.assertEqual(ml.recommend(self.model, set()), ([], False))

    def test_limit(self):
        self.assertEqual(len(ml.recommend(self.model, {6}, limit=3)[0]), 3)


class ArtifactAndMetricsTests(unittest.TestCase):
    def test_json_roundtrip(self):
        model = ml.train(baskets((30, {1, 2}), (10, {3, 4})), {1: 1, 2: 2, 3: 1, 4: 2})
        model.info = {"trained_at": "2026-12-06T00:00:00+00:00"}

        with tempfile.TemporaryDirectory() as folder:
            path = ml.save(model, Path(folder) / "m.json")
            loaded = ml.load(path)

        self.assertEqual(loaded.rules, model.rules)
        self.assertEqual(loaded.popularity, model.popularity)
        self.assertEqual(loaded.categories, model.categories)
        self.assertEqual(loaded.info, model.info)
        self.assertEqual(ml.recommend(loaded, {1}), ml.recommend(model, {1}))

    def test_broken_or_missing_file(self):
        with tempfile.TemporaryDirectory() as folder:
            broken = Path(folder) / "m.json"
            broken.write_text("{не json", encoding="utf-8")
            self.assertIsNone(ml.load(broken))
            self.assertIsNone(ml.load(Path(folder) / "нет.json"))

    def test_model_beats_baseline_on_synthetic_data(self):
        with DATASET.open(encoding="utf-8-sig", newline="") as handle:
            orders: dict = {}
            for row in csv.DictReader(handle, delimiter=";"):
                orders.setdefault(row["order_id"], set()).add(row["product"])

        metrics = ml.evaluate(list(orders.values()), MENU)

        for key in ("precision", "recall", "hit_rate"):
            self.assertGreater(metrics["model"][key], metrics["baseline"][key], key)
        self.assertGreaterEqual(metrics["coverage"], 0.5)
        self.assertLess(metrics["inference_ms"], 100)
        self.assertEqual(metrics["k"], 3)


class RecommendationCase(BotTestCase):
    """Общая подготовка: свой файл модели, напитки и клиент."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        patcher = patch.object(ml, "ARTIFACT", Path(self.folder.name) / "recommender.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        service.reset_model()
        self.addCleanup(service.reset_model)

        drinks = await Category.objects.acreate(name="Напитки")
        self.cola = await self.make_product("Кола", "600")
        self.tea = await self.make_product("Чай", "400")
        for product in (self.cola, self.tea):
            product.category = drinks
            await product.asave()
        await self.make_client(TG_ID)

    async def order(self, *products, status=Order.Status.DELIVERED):
        order = await create_order(
            telegram_id=TG_ID, cart={str(p.pk): 1 for p in products},
            address="", comment="", latitude=43.2, longitude=76.9,
        )
        await Order.objects.filter(pk=order.pk).aupdate(status=status)
        return order

    async def train_from_csv(self, rows):
        """Обучение командой на CSV (в базу ничего не пишется)."""
        await sync_to_async(self._train_from_csv)(rows)

    def _train_from_csv(self, rows):
        dataset = Path(self.folder.name) / "orders.csv"
        with dataset.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle, delimiter=";")
            writer.writerow(["order_id", "product"])
            for order_id, names in enumerate(rows):
                for name in names:
                    writer.writerow([order_id, name])
        call_command("train_recommender", dataset=dataset, output=ml.ARTIFACT, stdout=MagicMock())


class BotRecommendationTests(RecommendationCase):
    """Модель на заказах из базы и её показ в боте."""

    async def test_training_uses_only_accepted_orders(self):
        await self.order(self.pizza, self.cola)
        await self.order(self.pizza, self.cola, status=Order.Status.NEW)
        await self.order(self.pizza, self.cola, status=Order.Status.CANCELLED)
        self.assertEqual(await training_orders().acount(), 1)
        self.assertEqual(await training_orders(paid_only=True).acount(), 0)

    async def test_command_saves_artifact(self):
        await self.train_from_csv([["Маргарита", "Кола"]] * 30 + [["Большая", "Чай"]] * 10)
        model = ml.load(ml.ARTIFACT)

        self.assertEqual(model.mode, ml.RULES)
        self.assertGreater(model.rule_count, 0)
        self.assertEqual(model.orders, 40)
        self.assertIn("trained_at", model.info)
        self.assertIn("Принят", model.info["data"])
        self.assertIn("metrics", model.info)

    async def test_card_shows_rules_and_skips_unavailable(self):
        await self.train_from_csv(
            [["Маргарита", "Кола", "Чай"]] * 20 + [["Маргарита", "Кола"]] * 20 + [["Большая"]] * 20
        )
        cart = {str(self.pizza.pk): 1}
        text, keyboard = await render_product_card(self.pizza, cart)

        self.assertIn("С этим часто берут", text)
        self.assertIn("• Кола: 600 ₸", text)
        buttons = [b for row in keyboard.inline_keyboard for b in row]
        self.assertIn("➕ Кола", [b.text for b in buttons])

        self.tea.is_available = False
        await self.tea.asave()
        result = await service.get_recommendations(cart)
        self.assertNotIn(self.tea.pk, [p.pk for p in result.products])
        self.assertNotIn(self.pizza.pk, [p.pk for p in result.products])

    async def test_without_artifact_bot_shows_popular(self):
        for _ in range(3):
            await self.order(self.cola)
        result = await service.get_recommendations({str(self.pizza.pk): 1})
        self.assertFalse(result.by_rules)
        self.assertEqual(result.products[0].pk, self.cola.pk)

        text, _ = await render_product_card(self.pizza, {str(self.pizza.pk): 1})
        self.assertIn("Популярное у наших клиентов", text)

    async def test_empty_history_and_empty_cart(self):
        self.assertEqual((await service.get_recommendations({})).products, [])
        text, keyboard = await render_product_card(self.pizza, {str(self.pizza.pk): 1})
        self.assertNotIn("💡", text)
        self.assertNotIn("➕ ", [b.text[:2] for row in keyboard.inline_keyboard for b in row])

    async def test_cart_has_no_suggestions(self):
        await self.train_from_csv([["Маргарита", "Кола"]] * 40 + [["Большая"]] * 10)
        cart = {str(self.pizza.pk): 1}
        text, keyboard = await render_cart(cart, await get_cart_items(cart))
        self.assertNotIn("💡", text)
        self.assertEqual(len([b for row in keyboard.inline_keyboard for b in row]), 5)  # ➖ товар ➕ оформить очистить

    async def test_block_is_translated(self):
        await self.train_from_csv([["Маргарита", "Кола"]] * 40 + [["Большая"]] * 10)
        token = current_lang.set("kk")
        try:
            text, _ = await render_product_card(self.pizza, {str(self.pizza.pk): 1})
        finally:
            current_lang.reset(token)
        self.assertIn("Мұнымен бірге жиі алады", text)


class FakeState:
    def __init__(self, cart):
        self.data = {"cart": cart}

    async def get_data(self):
        return dict(self.data)

    async def update_data(self, **values):
        self.data.update(values)


class ClickTests(RecommendationCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        # кола есть не во всех заказах, иначе lift = 1 и правила не будет
        await self.train_from_csv([["Маргарита", "Кола"]] * 40 + [["Большая"]] * 10)

    async def press(self, state, action, product, where, card=0):
        callback = AsyncMock()
        data = CartCallback(action=action, id=product.pk, where=where, card=card)
        await change_quantity(callback, data, state)
        return callback

    async def test_card_shows_suggestions_without_extra_message(self):
        state = FakeState({})

        callback = await self.press(state, "add", self.pizza, "card")
        callback.message.answer.assert_not_called()  # отдельного сообщения нет
        callback.answer.assert_called_once_with(None)  # обычное ➕ без уведомления
        text = callback.message.edit_text.call_args.args[0]
        keyboard = callback.message.edit_text.call_args.kwargs["reply_markup"]
        self.assertIn("<b>Маргарита</b>", text)  # та же карточка
        self.assertIn("С этим часто берут", text)
        self.assertIn("• Кола: 600 ₸", text)
        buttons = [b.text for row in keyboard.inline_keyboard for b in row]
        self.assertIn("1 шт", buttons)
        self.assertIn("➕ Кола", buttons)

    async def test_card_without_item_has_no_suggestions(self):
        state = FakeState({str(self.pizza.pk): 1})
        callback = await self.press(state, "minus", self.pizza, "card")
        text = callback.message.edit_text.call_args.args[0]
        self.assertNotIn("💡", text)  # блюда в корзине больше нет

    async def test_click_in_card_keeps_card_open(self):
        state = FakeState({str(self.pizza.pk): 1})

        with self.assertLogs("bot.handlers.cart", "INFO") as logs:
            callback = await self.press(state, "rec", self.cola, "card", card=self.pizza.pk)

        self.assertEqual(state.data["cart"], {str(self.pizza.pk): 1, str(self.cola.pk): 1})
        text = callback.message.edit_text.call_args.args[0]
        keyboard = callback.message.edit_text.call_args.kwargs["reply_markup"]
        self.assertIn("<b>Маргарита</b>", text)
        self.assertIn("✅ Добавлено в корзину: Кола", text)  # понятно, что блюдо добавилось
        self.assertNotIn("• Кола", text)  # кола уже в корзине
        callback.answer.assert_called_once_with("✅ Добавлено в корзину: Кола")
        self.assertIn("1 шт", [b.text for row in keyboard.inline_keyboard for b in row])  # количество пиццы
        self.assertIn("event=rec_click where=card", logs.output[0])
