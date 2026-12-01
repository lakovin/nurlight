"""Синтетический датасет заказов для модели рекомендаций и проверка её точности.

Настоящих заказов пока мало, поэтому для обучения и демонстрации генерируем
заказы по меню Nurlight с правдоподобными привычками клиентов (к пепперони
чаще берут колу, к Цезарю — морс и т. д.). Данные искусственные: на защите
так и говорим.

Запуск из корня репозитория:
    python -X utf8 -m bot.recommendations_dataset generate   # создать CSV
    python -X utf8 -m bot.recommendations_dataset evaluate   # обучить и оценить

Чтобы бот учился и на этом датасете, в .env: RECOMMENDER_DATASET=bot/data/orders_synthetic.csv
"""
import csv
import random
import sys
from pathlib import Path

from bot.services.db import setup_django

setup_django()

from bot.services.recommendations import LIMIT, recommend_ids, train  # noqa: E402

DATASET = Path(__file__).resolve().parent / "data" / "orders_synthetic.csv"
ORDERS = 1000
SEED = 42  # одинаковый датасет при каждом запуске

# Меню (как в базе): блюдо → категория
MENU = {
    "Маргарита": "Пицца",
    "Пепперони": "Пицца",
    "Четыре сыра": "Пицца",
    "Барбекю с курицей": "Пицца",
    "Картофель фри": "Закуски",
    "Наггетсы, 6 шт.": "Закуски",
    "Луковые кольца": "Закуски",
    "Цезарь с курицей": "Салаты",
    "Греческий": "Салаты",
    "Чизкейк": "Десерты",
    "Айран 0,5 л": "Напитки",
    "Морс клюквенный": "Напитки",
    "Кола 0,5 л": "Напитки",
    "Вода без газа 0,5 л": "Напитки",
}

# Привычки: к какому блюду что берут и с какой вероятностью
PIZZA_DRINK = {
    "Пепперони": [("Кола 0,5 л", 0.7), ("Айран 0,5 л", 0.1)],
    "Маргарита": [("Морс клюквенный", 0.55), ("Кола 0,5 л", 0.15)],
    "Четыре сыра": [("Морс клюквенный", 0.35), ("Айран 0,5 л", 0.3)],
    "Барбекю с курицей": [("Кола 0,5 л", 0.6), ("Айран 0,5 л", 0.15)],
}
SALAD_DRINK = {
    "Цезарь с курицей": [("Морс клюквенный", 0.5), ("Вода без газа 0,5 л", 0.2)],
    "Греческий": [("Вода без газа 0,5 л", 0.6), ("Айран 0,5 л", 0.2)],
}


def _pick(rng: random.Random, weights: dict[str, float]) -> str:
    return rng.choices(list(weights), weights=list(weights.values()))[0]


def _maybe(rng: random.Random, basket: set[str], options: list[tuple[str, float]]) -> None:
    """Добавляет не больше одного блюда из списка (вероятности по очереди)."""
    roll = rng.random()
    for item, chance in options:
        if roll < chance:
            basket.add(item)
            return
        roll -= chance


def generate_order(rng: random.Random) -> set[str]:
    scenario = _pick(rng, {"pizza": 0.45, "lunch": 0.25, "snacks": 0.2, "dessert": 0.1})
    basket: set[str] = set()

    if scenario == "pizza":
        pizzas = {"Маргарита": 0.3, "Пепперони": 0.35, "Четыре сыра": 0.15, "Барбекю с курицей": 0.2}
        for _ in range(1 if rng.random() < 0.7 else 2):
            pizza = _pick(rng, pizzas)
            basket.add(pizza)
            _maybe(rng, basket, PIZZA_DRINK[pizza])
        if "Барбекю с курицей" in basket and rng.random() < 0.5:
            basket.add("Луковые кольца")
        if rng.random() < 0.35:
            basket.add("Картофель фри")
        if rng.random() < 0.2:
            basket.add("Чизкейк")

    elif scenario == "lunch":
        salad = _pick(rng, {"Цезарь с курицей": 0.6, "Греческий": 0.4})
        basket.add(salad)
        _maybe(rng, basket, SALAD_DRINK[salad])
        if rng.random() < 0.15:
            basket.add("Чизкейк")

    elif scenario == "snacks":
        basket.add("Наггетсы, 6 шт.")
        if rng.random() < 0.7:
            basket.add("Картофель фри")
        if rng.random() < 0.3:
            basket.add("Луковые кольца")
        _maybe(rng, basket, [("Кола 0,5 л", 0.6), ("Айран 0,5 л", 0.15)])

    else:
        basket.add("Чизкейк")
        _maybe(rng, basket, [("Морс клюквенный", 0.4), ("Кола 0,5 л", 0.3)])

    # Шум: иногда клиент добавляет случайное блюдо
    if rng.random() < 0.1:
        basket.add(rng.choice(list(MENU)))

    return basket


def generate(path: Path = DATASET, orders: int = ORDERS, seed: int = SEED) -> None:
    rng = random.Random(seed)
    path.parent.mkdir(parents=True, exist_ok=True)

    # utf-8-sig и «;» — чтобы файл правильно открывался в русском Excel
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, delimiter=";")
        writer.writerow(["order_id", "product"])
        for order_id in range(1, orders + 1):
            for product in sorted(generate_order(rng)):
                writer.writerow([order_id, product])

    print(f"Готово: {orders} заказов → {path}")


def read(path: Path = DATASET) -> list[set[str]]:
    orders: dict[str, set[str]] = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle, delimiter=";"):
            orders.setdefault(row["order_id"], set()).add(row["product"])
    return list(orders.values())


def hit_rate(model, test: list[set[str]], use_rules: bool) -> float:
    """Прячем одно блюдо из заказа и смотрим, угадает ли модель его в LIMIT подсказках."""
    hits = total = 0

    for basket in test:
        if len(basket) < 2:
            continue
        for hidden in sorted(basket):
            rest = basket - {hidden}
            if use_rules:
                guess, _ = recommend_ids(model, rest, MENU)
            else:  # базовая линия: просто самые популярные блюда
                guess = [b for b, _ in model.popularity.most_common() if b not in rest][:LIMIT]
            hits += hidden in guess
            total += 1

    return hits / total if total else 0.0


def evaluate(path: Path = DATASET) -> None:
    baskets = read(path)
    random.Random(SEED).shuffle(baskets)
    split = int(len(baskets) * 0.8)
    train_set, test_set = baskets[:split], baskets[split:]
    model = train(train_set)

    rules = sorted(
        (rule for found in model.rules.values() for rule in found),
        key=lambda rule: (-rule.confidence, -rule.lift),
    )
    print(f"Заказов: {len(baskets)} (обучение {len(train_set)}, проверка {len(test_set)})")
    print(f"Найдено правил: {len(rules)}. Лучшие:")
    for rule in rules[:10]:
        print(
            f"  {rule.antecedent} → {rule.consequent}: вместе {rule.support} раз, "
            f"confidence {rule.confidence:.0%}, lift {rule.lift:.2f}"
        )

    ours = hit_rate(model, test_set, use_rules=True)
    baseline = hit_rate(model, test_set, use_rules=False)
    print(f"\nТочность на проверочных заказах (угадано спрятанное блюдо из {LIMIT} подсказок):")
    print(f"  ассоциативные правила: {ours:.1%}")
    print(f"  просто популярные блюда: {baseline:.1%}")


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "evaluate"
    if command == "generate":
        generate()
    elif command == "evaluate":
        evaluate()
    else:
        sys.exit("Команды: generate, evaluate")
