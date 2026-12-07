"""Обучает модель рекомендаций «С этим часто берут» и сохраняет её в JSON.

    python manage.py train_recommender               # заказы из базы
    python manage.py train_recommender --synthetic   # + синтетический датасет (1000 заказов)
    python manage.py train_recommender --paid-only   # только оплаченные заказы

Из базы берутся только заказы со статусом «Принят» и дальше (без брошенных и отменённых).
База только читается. Бот подхватывает новый файл модели сам, перезапуск не нужен.
"""
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from delivery.ml import recommender as ml
from delivery.ml.data import describe
from delivery.ml.synthetic import DATASET
from delivery.models import Product


class Command(BaseCommand):
    help = "Обучает модель рекомендаций для корзины бота"

    def add_arguments(self, parser):
        parser.add_argument("--synthetic", action="store_true", help="добавить синтетический датасет")
        parser.add_argument("--dataset", type=Path, help="свой CSV «order_id;product» вместо синтетического")
        parser.add_argument("--paid-only", action="store_true", help="только оплаченные заказы")
        parser.add_argument("--output", type=Path, default=ml.ARTIFACT, help="куда сохранить модель")

    def handle(self, *args, **options):
        paid_only = options["paid_only"]
        baskets = ml.load_baskets(paid_only)
        sources = {"database": len(baskets)}

        dataset = options["dataset"] or (DATASET if options["synthetic"] else None)
        if dataset:
            if not Path(dataset).exists():
                raise CommandError(f"Файл не найден: {dataset}")
            extra, unknown = ml.load_csv_baskets(dataset)
            baskets += extra
            sources["synthetic"] = len(extra)
            sources["synthetic_file"] = Path(dataset).name
            if unknown:
                self.stdout.write(self.style.WARNING(
                    "Нет в меню, пропущены: " + ", ".join(sorted(unknown))
                ))

        categories = ml.product_categories()
        metrics = ml.evaluate(baskets, categories)
        model = ml.train(baskets, categories)  # итоговая модель — на всех данных
        model.info = {
            "trained_at": ml.now_iso(),
            "data": describe(paid_only),
            "sources": sources,
            "params": {
                "min_support": ml.MIN_SUPPORT,
                "min_confidence": ml.MIN_CONFIDENCE,
                "min_lift": ml.MIN_LIFT,
                "min_multi_orders": ml.MIN_MULTI_ORDERS,
                "top_k": ml.TOP_K,
            },
            "metrics": metrics,
        }
        path = ml.save(model, options["output"])

        self.report(model, metrics, path)

    def report(self, model, metrics, path):
        names = dict(Product.objects.values_list("pk", "name"))
        out = self.stdout.write

        out(f"Корзин: {model.orders} (из них с 2+ блюдами: {model.multi_orders})")
        out(f"Источники: {model.info['sources']}")

        if model.mode == ml.FALLBACK:
            out(self.style.WARNING(
                f"Режим fallback: правил нет (нужно хотя бы {ml.MIN_MULTI_ORDERS} корзин с 2+ блюдами "
                "и пары выше порогов). Бот покажет популярные блюда."
            ))
        else:
            out(f"Правил: {model.rule_count}. Лучшие:")
            best = sorted(
                (rule for found in model.rules.values() for rule in found),
                key=lambda rule: -rule.confidence * rule.lift,
            )
            for rule in best[:10]:
                out(
                    f"  {names.get(rule.antecedent)} → {names.get(rule.consequent)}: "
                    f"support {rule.support:.1%}, confidence {rule.confidence:.0%}, lift {rule.lift:.2f}"
                )

        k = metrics["k"]
        out(f"\nОценка: обучение {metrics['train_orders']}, проверка {metrics['test_orders']} корзин, "
            f"{metrics['cases']} случаев")
        out(f"{'':22}{'precision@' + str(k):>14}{'recall@' + str(k):>12}{'hit_rate@' + str(k):>13}")
        for title, key in (("модель", "model"), ("популярные (baseline)", "baseline")):
            row = metrics[key]
            out(f"{title:22}{row['precision']:>14.1%}{row['recall']:>12.1%}{row['hit_rate']:>13.1%}")
        out(f"coverage: {metrics['coverage']:.0%}, время рекомендации: {metrics['inference_ms']} мс")
        out(self.style.SUCCESS(f"\nМодель сохранена: {path}"))
