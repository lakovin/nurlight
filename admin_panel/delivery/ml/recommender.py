"""Рекомендации «С этим часто берут»: ассоциативные правила по истории заказов.

Метод машинного обучения без учителя — анализ рыночной корзины (market basket analysis).
Каждый заказ — корзина: множество блюд (количество не важно, 2 колы = одно вхождение).

Для пары блюд A и B по всем N корзинам:
- support(A, B)    = доля корзин, где есть и A, и B;
- confidence(A→B)  = support(A, B) / support(A) — как часто к A берут B;
- lift(A→B)        = confidence(A→B) / support(B) — во сколько раз чаще, чем случайно.

Правило A → B сохраняется, если support ≥ MIN_SUPPORT, confidence ≥ MIN_CONFIDENCE и lift > MIN_LIFT.
Рекомендация: для каждого блюда-кандидата складываем confidence × lift по всем правилам
от блюд корзины и берём TOP_K лучших. Если правил нет — запасной вариант (fallback):
популярные блюда сначала из тех же категорий, что в корзине, потом все популярные.

Пока корзин с двумя и более блюдами меньше MIN_MULTI_ORDERS, правила не строятся
(режим fallback) — на таком объёме они были бы случайными.

Модуль без зависимостей от внешних библиотек. Обучение: python manage.py train_recommender
Модель хранится в JSON (artifacts/recommender.json), бот читает её из файла.
"""
import json
import random
import time
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from itertools import permutations
from pathlib import Path

ARTIFACT = Path(__file__).resolve().parent / "artifacts" / "recommender.json"
FORMAT_VERSION = 1

MIN_SUPPORT = 0.01
MIN_CONFIDENCE = 0.1
MIN_LIFT = 1.0
MIN_MULTI_ORDERS = 30  # корзин с 2+ блюдами для построения правил
TOP_K = 3
MAX_ORDERS = 5000  # обучаемся на последних заказах
POPULAR_FOR_COVERAGE = 5  # coverage считаем по блюдам, которые есть в 5+ заказах

RULES = "rules"
FALLBACK = "fallback"


@dataclass(frozen=True)
class Rule:
    antecedent: int
    consequent: int
    support: float
    confidence: float
    lift: float
    count: int  # в скольких корзинах пара встретилась


@dataclass
class Model:
    mode: str = FALLBACK
    rules: dict[int, list[Rule]] = field(default_factory=dict)  # A → правила A → B
    popularity: dict[int, int] = field(default_factory=dict)  # блюдо → число корзин с ним
    categories: dict[int, int] = field(default_factory=dict)  # блюдо → категория
    orders: int = 0
    multi_orders: int = 0
    info: dict = field(default_factory=dict)  # дата, данные, параметры, метрики

    @property
    def rule_count(self) -> int:
        return sum(len(found) for found in self.rules.values())


# ---------- Обучение ----------

def train(baskets: list[set], categories: dict | None = None) -> Model:
    baskets = [set(basket) for basket in baskets if basket]
    total = len(baskets)
    multi = sum(1 for basket in baskets if len(basket) >= 2)
    item_count: Counter = Counter()
    pair_count: Counter = Counter()

    for basket in baskets:
        item_count.update(basket)
        if len(basket) >= 2:
            pair_count.update(permutations(sorted(basket), 2))  # (A, B) и (B, A)

    model = Model(
        popularity=dict(item_count),
        categories=dict(categories or {}),
        orders=total,
        multi_orders=multi,
    )

    if multi < MIN_MULTI_ORDERS:
        return model  # мало данных: только fallback

    rules: dict = defaultdict(list)

    for (a, b), together in pair_count.items():
        support = together / total
        confidence = together / item_count[a]
        lift = confidence / (item_count[b] / total)

        if support >= MIN_SUPPORT and confidence >= MIN_CONFIDENCE and lift > MIN_LIFT:
            rules[a].append(Rule(a, b, support, confidence, lift, together))

    for found in rules.values():
        found.sort(key=lambda rule: (-rule.confidence * rule.lift, rule.consequent))

    model.rules = dict(rules)
    model.mode = RULES if model.rules else FALLBACK
    return model


# ---------- Рекомендация ----------

def recommend(
    model: Model,
    cart: set,
    available: set | None = None,
    limit: int = TOP_K,
) -> tuple[list, bool]:
    """(блюда, по правилам ли). available — доступные блюда; None — все."""
    cart = set(cart)

    if not cart:
        return [], False

    def allowed(item) -> bool:
        return item not in cart and (available is None or item in available)

    scores: dict = defaultdict(float)

    for a in cart:
        for rule in model.rules.get(a, []):
            if allowed(rule.consequent):
                scores[rule.consequent] += rule.confidence * rule.lift

    if scores:
        ranked = sorted(scores, key=lambda item: (-scores[item], str(item)))
        return ranked[:limit], True

    # Fallback: сначала популярное из категорий корзины, потом всё популярное
    cart_categories = {model.categories.get(item) for item in cart} - {None}
    candidates = [item for item in model.popularity if allowed(item)]
    candidates.sort(key=lambda item: (
        model.categories.get(item) not in cart_categories,
        -model.popularity[item],
        str(item),
    ))
    return candidates[:limit], False


def popular_baseline(model: Model, cart: set, limit: int = TOP_K) -> list:
    """Базовая линия для сравнения: самые популярные блюда, без учёта корзины."""
    ranked = sorted(model.popularity, key=lambda item: (-model.popularity[item], str(item)))
    return [item for item in ranked if item not in cart][:limit]


# ---------- Оценка ----------

def evaluate(baskets: list[set], categories: dict | None = None, seed: int = 42,
             test_share: float = 0.2, limit: int = TOP_K) -> dict:
    """Офлайн-оценка: обучение на 80 % корзин, проверка на 20 %.

    Для каждой проверочной корзины с 2+ блюдами по очереди «знаем» одно блюдо и
    просим limit рекомендаций; остальные блюда корзины — правильные ответы.
    precision@k = угадано / k, recall@k = угадано / число правильных,
    hit_rate@k = доля случаев, где угадано хотя бы одно.
    """
    baskets = [set(basket) for basket in baskets if basket]
    shuffled = baskets[:]
    random.Random(seed).shuffle(shuffled)
    split = int(len(shuffled) * (1 - test_share))
    model = train(shuffled[:split], categories)
    test = [basket for basket in shuffled[split:] if len(basket) >= 2]

    sums = {name: {"precision": 0.0, "recall": 0.0, "hit_rate": 0.0} for name in ("model", "baseline")}
    cases = 0
    started = time.perf_counter()

    for basket in test:
        for known in sorted(basket, key=str):
            answer = basket - {known}
            guesses = {
                "model": recommend(model, {known}, limit=limit)[0],
                "baseline": popular_baseline(model, {known}, limit),
            }
            for name, guess in guesses.items():
                hits = len(answer & set(guess))
                sums[name]["precision"] += hits / limit
                sums[name]["recall"] += hits / len(answer)
                sums[name]["hit_rate"] += 1 if hits else 0
            cases += 1

    elapsed = time.perf_counter() - started
    metrics = {
        name: {key: round(value / cases, 4) if cases else 0.0 for key, value in values.items()}
        for name, values in sums.items()
    }

    frequent = [item for item, count in model.popularity.items() if count >= POPULAR_FOR_COVERAGE]
    covered = [item for item in frequent if model.rules.get(item)]

    metrics.update({
        "k": limit,
        "cases": cases,
        "train_orders": split,
        "test_orders": len(shuffled) - split,
        "coverage": round(len(covered) / len(frequent), 4) if frequent else 0.0,
        "inference_ms": round(elapsed / cases / 2 * 1000, 3) if cases else 0.0,
        "mode_on_train": model.mode,
    })
    return metrics


# ---------- Сохранение ----------

def to_dict(model: Model) -> dict:
    return {
        "version": FORMAT_VERSION,
        "mode": model.mode,
        "orders": model.orders,
        "multi_orders": model.multi_orders,
        "rule_count": model.rule_count,
        "info": model.info,
        "popularity": {str(item): count for item, count in model.popularity.items()},
        "categories": {str(item): category for item, category in model.categories.items()},
        "rules": [asdict(rule) for found in model.rules.values() for rule in found],
    }


def from_dict(data: dict) -> Model:
    rules: dict = defaultdict(list)
    for raw in data.get("rules", []):
        rule = Rule(**raw)
        rules[rule.antecedent].append(rule)

    return Model(
        mode=data.get("mode", FALLBACK),
        rules=dict(rules),
        popularity={int(item): count for item, count in data.get("popularity", {}).items()},
        categories={int(item): category for item, category in data.get("categories", {}).items()},
        orders=data.get("orders", 0),
        multi_orders=data.get("multi_orders", 0),
        info=data.get("info", {}),
    )


def save(model: Model, path: Path = ARTIFACT) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(to_dict(model), ensure_ascii=False, indent=1), encoding="utf-8")
    temporary.replace(path)  # бот не прочитает недописанный файл
    return path


def load(path: Path = ARTIFACT) -> Model | None:
    """Модель из файла; None — файла нет или он испорчен."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None

    if data.get("version") != FORMAT_VERSION:
        return None

    return from_dict(data)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------- Данные из базы ----------

def load_baskets(paid_only: bool = False, max_orders: int = MAX_ORDERS) -> list[set[int]]:
    """Корзины из базы: последние max_orders настоящих заказов (см. data.py)."""
    from delivery.ml.data import training_orders
    from delivery.models import OrderItem

    order_ids = list(
        training_orders(paid_only).order_by("-id").values_list("id", flat=True)[:max_orders]
    )
    baskets: dict = defaultdict(set)

    for order_id, product_id in OrderItem.objects.filter(order_id__in=order_ids).values_list(
        "order_id", "product_id"
    ):
        baskets[order_id].add(product_id)

    return list(baskets.values())


def product_categories() -> dict[int, int]:
    from delivery.models import Product

    return dict(Product.objects.values_list("pk", "category_id"))


def load_csv_baskets(path: Path) -> tuple[list[set[int]], set[str]]:
    """Корзины из CSV «order_id;product» (UTF-8 с BOM, как сохраняет Excel).

    Блюда ищутся в базе по названию. Возвращает (корзины, названия, которых нет в базе).
    """
    import csv

    from delivery.models import Product

    ids = {name: pk for pk, name in Product.objects.values_list("pk", "name")}
    baskets: dict = defaultdict(set)
    unknown: set[str] = set()

    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle, delimiter=";"):
            name = row.get("product", "")
            if name in ids:
                baskets[row["order_id"]].add(ids[name])
            else:
                unknown.add(name)

    return list(baskets.values()), unknown
