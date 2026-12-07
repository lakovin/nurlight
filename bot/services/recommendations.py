"""Рекомендации «С этим часто берут» в боте.

Модель обучает панель: python manage.py train_recommender (admin_panel/delivery/ml/recommender.py).
Бот только читает готовый файл модели и перечитывает его, когда файл обновился,
поэтому после переобучения перезапускать бота не нужно.

Если файла модели нет, бот строит запасной вариант по заказам из базы (популярные блюда)
и пишет в лог, что модель нужно обучить.
"""
import html
import logging
import time
from dataclasses import dataclass

from asgiref.sync import sync_to_async

from bot.i18n import localized, t
from bot.services.validation import format_money
from delivery.ml import recommender as ml
from delivery.models import Product

logger = logging.getLogger(__name__)

LIVE_FALLBACK_SECONDS = 600  # как часто пересчитывать запасной вариант без файла модели


@dataclass(frozen=True)
class Recommendation:
    products: list[Product]
    by_rules: bool  # True — «с этим часто берут», False — популярное (fallback)


_model: ml.Model | None = None
_source: float | None = None  # время изменения файла, из которого загружена модель; None — без файла
_checked: float | None = None  # последний файл, который уже пробовали прочитать
_live_until = 0.0


def _artifact_mtime() -> float | None:
    try:
        return ml.ARTIFACT.stat().st_mtime
    except OSError:
        return None


def _live_model() -> ml.Model:
    """Без файла модели: обучение «на лету» по базе (обычно получится fallback)."""
    return ml.train(ml.load_baskets(), ml.product_categories())


async def get_model() -> ml.Model:
    global _model, _source, _checked, _live_until

    mtime = _artifact_mtime()

    if mtime is not None and mtime == _source:
        return _model

    if mtime is not None and mtime != _checked:
        _checked = mtime
        loaded = await sync_to_async(ml.load)(ml.ARTIFACT)

        if loaded is not None:
            _model, _source = loaded, mtime
            logger.info("Модель рекомендаций загружена: %s, правил %s, корзин %s",
                        loaded.mode, loaded.rule_count, loaded.orders)
            return _model

        logger.warning("Файл модели рекомендаций испорчен, нужен train_recommender")

    # Файла нет или он испорчен: запасной вариант по базе, пересчёт раз в LIVE_FALLBACK_SECONDS
    if _model is None or _source is not None or time.monotonic() > _live_until:
        if _model is None or _source is not None:
            logger.warning("Нет модели рекомендаций: запустите python manage.py train_recommender")
        _model = await sync_to_async(_live_model)()
        _source = None
        _live_until = time.monotonic() + LIVE_FALLBACK_SECONDS

    return _model


def reset_model() -> None:
    """Сбросить кэш (для тестов)."""
    global _model, _source, _checked, _live_until
    _model = _source = _checked = None
    _live_until = 0.0


async def get_recommendations(product_ids, limit: int = ml.TOP_K, where: str = "cart") -> Recommendation:
    """До limit доступных блюд к корзине. Ошибка не мешает корзине: тогда пусто."""
    cart = {int(pk) for pk in product_ids}

    if not cart:
        return Recommendation([], False)

    try:
        model = await get_model()
        known = set(model.popularity) | {
            rule.consequent for found in model.rules.values() for rule in found
        }
        available = {
            product.pk: product
            async for product in Product.objects.filter(pk__in=known - cart, is_available=True)
        }
        ids, by_rules = ml.recommend(model, cart, set(available), limit)
    except Exception:
        logger.exception("Не удалось подобрать рекомендации")
        return Recommendation([], False)

    if ids:
        # Для CTR: показы и клики (bot/handlers/cart.py). Без данных клиента
        logger.info(
            "event=rec_show where=%s mode=%s cart=%s shown=%s",
            where, "rules" if by_rules else "fallback", sorted(cart), ids,
        )

    return Recommendation([available[pk] for pk in ids], by_rules)


def recommendation_text(recommendation: Recommendation) -> str:
    """Блок «С этим часто берут»: заголовок и блюда с ценами (для корзины и карточки)."""
    lines = [t("rec_together" if recommendation.by_rules else "rec_popular")]
    for product in recommendation.products:
        lines.append(t(
            "rec_line",
            name=html.escape(localized(product, "name")),
            price=format_money(product.price),
        ))
    return "\n".join(lines)
