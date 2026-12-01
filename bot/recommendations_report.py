"""Правила модели рекомендаций по заказам из базы (только чтение).

Запуск из корня репозитория: python -X utf8 -m bot.recommendations_report
"""
from bot.services.db import setup_django

setup_django()

from delivery.models import Product  # noqa: E402

from bot.services.recommendations import MIN_SUPPORT, load_baskets, train  # noqa: E402


def report() -> str:
    """Правила модели текстом: для проверки и показа на защите."""
    model = train(load_baskets())
    names = dict(Product.objects.values_list("pk", "name"))
    lines = [f"Заказов для обучения: {model.orders}", ""]
    rules = sorted(
        (rule for found in model.rules.values() for rule in found),
        key=lambda rule: (-rule.confidence, -rule.lift),
    )

    if not rules:
        lines.append(f"Правил нет: нужна пара блюд хотя бы в {MIN_SUPPORT} заказах.")

    for rule in rules:
        lines.append(
            f"{names.get(rule.antecedent)} → {names.get(rule.consequent)}: "
            f"вместе {rule.support} раз, confidence {rule.confidence:.0%}, lift {rule.lift:.2f}"
        )

    lines += ["", "Популярные: " + ", ".join(
        f"{names.get(pk)} ({count})" for pk, count in model.popularity.most_common(5)
    )]
    return "\n".join(lines)


if __name__ == "__main__":
    print(report())
