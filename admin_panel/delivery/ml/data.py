"""Какие заказы считаются настоящими при обучении моделей.

Заказ создаётся до оплаты и до подтверждения, поэтому «Новые» могут быть брошенными
корзинами, а «Отменённые» покупками не стали. Учим только заказы, которые оператор
принял (статус «Принят» и дальше). Правило общее для всех ML-моделей проекта.
"""
from delivery.models import Order

TRAINING_STATUSES = (
    Order.Status.ACCEPTED,
    Order.Status.COOKING,
    Order.Status.PACKING,
    Order.Status.READY,
    Order.Status.HANDED_TO_COURIER,
    Order.Status.IN_TRANSIT,
    Order.Status.DELIVERED,
)


def training_orders(paid_only: bool = False):
    """Заказы для обучения. paid_only — только оплаченные."""
    orders = Order.objects.filter(status__in=TRAINING_STATUSES)

    if paid_only:
        orders = orders.filter(payment_status=Order.PaymentStatus.PAID)

    return orders


def describe(paid_only: bool) -> str:
    """Какой набор данных выбран: записывается в файл модели."""
    statuses = "статус «Принят» и дальше, без отменённых"
    return statuses + (", только оплаченные" if paid_only else "")
