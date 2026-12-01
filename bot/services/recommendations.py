"""Рекомендации «С этим часто берут»: ассоциативные правила по истории заказов.

Это метод машинного обучения без учителя (анализ рыночной корзины, market basket
analysis). Модель учится на заказах из базы: каждый заказ — набор блюд.

Для каждой пары блюд A и B считаем:
- support — в скольких заказах A и B встретились вместе;
- confidence = P(B | A) — какая доля заказов с A содержит и B;
- lift = confidence / P(B) — во сколько раз B берут с A чаще, чем в среднем.

Правило A → B используется, если support >= MIN_SUPPORT и lift > 1.
Клиенту предлагаются блюда из правил с наибольшим confidence по его корзине.
Если правил нет (мало заказов), предлагаются популярные блюда, но с другой подписью.

Модель обучается заново не чаще раза в CACHE_SECONDS, отдельной таблицы не нужно.
Пока настоящих заказов мало, можно добавить синтетический датасет (CSV «order_id;product», UTF-8 с BOM):
в .env RECOMMENDER_DATASET=bot/data/orders_synthetic.csv (генератор: bot/recommendations_dataset.py).
Посмотреть правила: python -X utf8 -m bot.recommendations_report
"""
import asyncio
import csv
import logging
import os
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from itertools import permutations
from pathlib import Path

from asgiref.sync import sync_to_async

from delivery.models import Order, OrderItem, Product

logger = logging.getLogger(__name__)

MIN_SUPPORT = 2  # пара должна встретиться хотя бы в двух заказах
MIN_LIFT = 1.0  # и чаще, чем случайно
MAX_ORDERS = 2000  # обучаемся на последних заказах
CACHE_SECONDS = 600
LIMIT = 2  # сколько блюд предлагать


@dataclass(frozen=True)
class Rule:
    antecedent: int  # A: блюдо в корзине
    consequent: int  # B: что предложить
    support: int
    confidence: float
    lift: float


@dataclass
class Model:
    rules: dict[int, list[Rule]] = field(default_factory=dict)  # A → правила, лучшие первыми
    popularity: Counter = field(default_factory=Counter)  # блюдо → число заказов с ним
    orders: int = 0


@dataclass(frozen=True)
class Recommendation:
    products: list[Product]
    by_rules: bool  # True — «с этим часто берут», False — просто популярное


def train(baskets: list[set[int]]) -> Model:
    """Обучение: правила A → B по наборам блюд в заказах."""
    baskets = [basket for basket in baskets if basket]
    total = len(baskets)
    item_count: Counter = Counter()
    pair_count: Counter = Counter()

    for basket in baskets:
        item_count.update(basket)
        pair_count.update(permutations(sorted(basket), 2))  # и (A, B), и (B, A)

    rules: dict[int, list[Rule]] = defaultdict(list)

    for (a, b), together in pair_count.items():
        if together < MIN_SUPPORT:
            continue

        confidence = together / item_count[a]
        lift = confidence / (item_count[b] / total)

        if lift > MIN_LIFT:
            rules[a].append(Rule(a, b, together, confidence, lift))

    for found in rules.values():
        found.sort(key=lambda rule: (-rule.confidence, -rule.lift, rule.consequent))

    return Model(dict(rules), item_count, total)


def recommend_ids(
    model: Model,
    cart_ids: set[int],
    available: dict[int, int],
    limit: int = LIMIT,
) -> tuple[list[int], bool]:
    """Что предложить к корзине. available: id доступного блюда → id категории.

    Возвращает (id блюд, по правилам ли они найдены).
    """
    scores: dict[int, tuple[float, float]] = {}

    for a in cart_ids:
        for rule in model.rules.get(a, []):
            b = rule.consequent

            if b in cart_ids or b not in available:
                continue

            scores[b] = max(scores.get(b, (0.0, 0.0)), (rule.confidence, rule.lift))

    if scores:
        best = sorted(scores, key=lambda b: (-scores[b][0], -scores[b][1], b))
        return best[:limit], True

    # Правил нет: популярные блюда, сначала из категорий, которых нет в корзине
    # (к пицце логичнее предложить напиток, чем ещё одну пиццу)
    cart_categories = {available[a] for a in cart_ids if a in available}
    candidates = [
        b for b in model.popularity
        if b not in cart_ids and b in available
    ]
    candidates.sort(key=lambda b: (available[b] in cart_categories, -model.popularity[b], b))
    return candidates[:limit], False


# ---------- Данные из базы ----------

def load_baskets() -> list[set[int]]:
    order_ids = list(
        Order.objects
        .exclude(status=Order.Status.CANCELLED)
        .order_by("-id")
        .values_list("id", flat=True)[:MAX_ORDERS]
    )
    baskets: dict[int, set[int]] = defaultdict(set)

    for order_id, product_id in OrderItem.objects.filter(
        order_id__in=order_ids
    ).values_list("order_id", "product_id"):
        baskets[order_id].add(product_id)

    return list(baskets.values()) + load_dataset()


def load_dataset() -> list[set[int]]:
    """Заказы из CSV (RECOMMENDER_DATASET). Блюда ищутся по названию; неизвестные пропускаются."""
    path = os.getenv("RECOMMENDER_DATASET", "").strip()

    if not path:
        return []

    file = Path(path)
    if not file.is_absolute():
        file = Path(__file__).resolve().parents[2] / file  # от корня репозитория

    ids = {name: pk for pk, name in Product.objects.values_list("pk", "name")}
    orders: dict[str, set[int]] = defaultdict(set)

    try:
        with file.open(encoding="utf-8-sig", newline="") as handle:  # файл в формате Excel
            for row in csv.DictReader(handle, delimiter=";"):
                if row.get("product") in ids:
                    orders[row["order_id"]].add(ids[row["product"]])
    except OSError:
        logger.exception("Не удалось прочитать датасет рекомендаций %s", file)
        return []

    return list(orders.values())


_model: Model | None = None
_trained_at = 0.0
_lock = asyncio.Lock()


async def get_model() -> Model:
    """Модель из кэша; раз в CACHE_SECONDS обучается заново."""
    global _model, _trained_at

    async with _lock:
        if _model is None or time.monotonic() - _trained_at > CACHE_SECONDS:
            _model = train(await sync_to_async(load_baskets)())
            _trained_at = time.monotonic()

        return _model


def reset_model() -> None:
    """Сбросить кэш (для тестов)."""
    global _model
    _model = None


async def recommend_for_cart(cart: dict) -> Recommendation:
    """Рекомендации к корзине {id: количество}. Ошибка не мешает корзине: тогда пусто."""
    try:
        model = await get_model()
        available = {
            pk: category
            async for pk, category in Product.objects.filter(
                is_available=True
            ).values_list("pk", "category_id")
        }
        ids, by_rules = recommend_ids(model, {int(pk) for pk in cart}, available)

        if not ids:
            return Recommendation([], False)

        products = {p.pk: p async for p in Product.objects.filter(pk__in=ids)}
        return Recommendation([products[pk] for pk in ids if pk in products], by_rules)

    except Exception:
        logger.exception("Не удалось подобрать рекомендации")
        return Recommendation([], False)
