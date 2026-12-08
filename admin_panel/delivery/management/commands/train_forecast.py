"""Обучает модель прогноза потока заказов и сохраняет её в JSON.

    python manage.py train_forecast               # заказы из базы
    python manage.py train_forecast --synthetic   # синтетический датасет (183 дня) вместо базы
    python manage.py train_forecast --paid-only   # только оплаченные заказы

Нужен scikit-learn: pip install -r requirements-ml.txt. База только читается.
Панель подхватывает новый файл модели сама.
"""
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from delivery.ml import forecast as ml
from delivery.ml.data import describe


class Command(BaseCommand):
    help = "Обучает модель прогноза потока заказов для статистики в панели"

    def add_arguments(self, parser):
        parser.add_argument("--synthetic", action="store_true", help="синтетический датасет вместо базы")
        parser.add_argument("--dataset", type=Path, help="свой CSV «date;hour;orders» вместо базы")
        parser.add_argument("--paid-only", action="store_true", help="только оплаченные заказы")
        parser.add_argument("--output", type=Path, default=ml.ARTIFACT, help="куда сохранить модель")

    def handle(self, *args, **options):
        try:
            import sklearn  # noqa: F401
        except ImportError:
            raise CommandError("Нет scikit-learn: pip install -r requirements-ml.txt")

        dataset = options["dataset"] or (ml.DATASET if options["synthetic"] else None)
        if dataset:
            if not Path(dataset).exists():
                raise CommandError(f"Файл не найден: {dataset}")
            counts, source = ml.load_csv(dataset), Path(dataset).name
        else:
            counts, source = ml.load_hourly(options["paid_only"]), describe(options["paid_only"])

        rows = ml.full_grid(counts)
        days = len(rows) // 24
        if days < ml.MIN_DAYS:
            raise CommandError(
                f"Мало данных: {days} дн., нужно хотя бы {ml.MIN_DAYS}. Для демонстрации: --synthetic"
            )

        metrics = ml.evaluate(rows)
        table = ml.fit_table(rows)  # итоговая модель — на всех данных
        info = {
            "trained_at": ml.now_iso(),
            "data": source,
            "days": days,
            "period": [rows[0][0].isoformat(), rows[-1][0].isoformat()],
            "orders": sum(n for _, _, n in rows),
            "metrics": metrics,
        }
        path = ml.save(table, info, options["output"])
        self.report(info, metrics, path)

    def report(self, info, metrics, path):
        out = self.stdout.write
        out(f"Данные: {info['data']}, {info['days']} дн. ({info['period'][0]} — {info['period'][1]}), "
            f"заказов: {info['orders']}")
        out(f"Оценка: обучение {metrics['train_days']} дн., проверка {metrics['test_days']} дн.")
        out(f"{'':28}{'MAE/час':>10}{'RMSE/час':>10}{'MAE/день':>10}{'ошибка/день':>13}")
        for title, key in (("модель", "model"), ("прошлая неделя (baseline)", "baseline")):
            row = metrics[key]
            out(f"{title:28}{row['mae_hour']:>10.2f}{row['rmse_hour']:>10.2f}{row['mae_day']:>10.1f}"
                f"{row['mape_day']:>13.1%}")
        out(self.style.SUCCESS(f"\nМодель сохранена: {path}"))
