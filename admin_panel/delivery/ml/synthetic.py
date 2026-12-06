"""Синтетический датасет заказов для модели рекомендаций.

Настоящих заказов пока мало, поэтому для обучения и демонстрации генерируем
заказы по меню Nurlight с правдоподобными привычками клиентов (к пепперони
чаще берут колу, к Цезарю — морс и т. д.). Модели эти привычки не сообщаются:
она должна найти их сама. Данные искусственные — на защите так и говорим.

Готовый файл: data/orders_synthetic.csv (1000 заказов, «order_id;product», открывается в Excel).
Создать заново (из папки admin_panel):  python -X utf8 -m delivery.ml.synthetic
Обучить на нём:                         python manage.py train_recommender --synthetic

В базу эти заказы не записываются.
"""
import csv
import random
from pathlib import Path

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


if __name__ == "__main__":
    generate()
