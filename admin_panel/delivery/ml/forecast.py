"""Прогноз потока заказов: сколько заказов придёт в каждый час следующих 7 дней.

Обучение с учителем, регрессия. Объект — один час: признаки (день недели, час, выходной,
праздник), ответ — сколько заказов пришло за этот час. Модель — градиентный бустинг
деревьев решений (scikit-learn, HistGradientBoostingRegressor) с пуассоновской функцией
потерь: число заказов — счётчик, отрицательным не бывает.

Признаки — только календарь, поэтому прогноз на любой день — строка таблицы
«праздник × день недели × час». Эту таблицу (2 × 7 × 24 чисел) и сохраняем в JSON:
панели scikit-learn не нужен, он нужен только для обучения.

Оценка: последние TEST_DAYS дней откладываем, учим на остальных. Baseline — «как на
прошлой неделе»: последняя неделя обучающих данных, повторённая вперёд.

Обучение: python manage.py train_forecast [--synthetic]
"""
import csv
import json
import math
import random
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ML_DIR = Path(__file__).resolve().parent
ARTIFACT = ML_DIR / "artifacts" / "forecast.json"
DATASET = ML_DIR / "data" / "orders_hourly_synthetic.csv"
FORMAT_VERSION = 1

HORIZON_DAYS = 7  # на сколько дней вперёд показываем прогноз
TEST_DAYS = 28  # отложенные для проверки дни
MIN_DAYS = 56  # меньше — на обучение остаётся меньше 4 недель

# Праздники РК с постоянной датой (Курбан айт каждый год в разные дни — не учтён)
HOLIDAYS = {
    (1, 1), (1, 2), (1, 7), (3, 8), (3, 21), (3, 22), (3, 23), (5, 1),
    (5, 7), (5, 9), (7, 6), (8, 30), (10, 25), (12, 16),
}


def is_holiday(day: date) -> bool:
    return (day.month, day.day) in HOLIDAYS


def features(day: date, hour: int) -> list[int]:
    return [day.weekday(), hour, int(day.weekday() >= 5), int(is_holiday(day))]


# ---------- Данные ----------

def full_grid(counts: dict[tuple[date, int], int]) -> list[tuple[date, int, int]]:
    """Каждый час от первого до последнего дня; часы без заказов — нули."""
    if not counts:
        return []
    first = min(day for day, _ in counts)
    last = max(day for day, _ in counts)
    days = (last - first).days + 1
    return [
        (first + timedelta(days=i), hour, counts.get((first + timedelta(days=i), hour), 0))
        for i in range(days)
        for hour in range(24)
    ]


def load_hourly(paid_only: bool = False) -> dict[tuple[date, int], int]:
    """Заказы из базы по часам (время Алматы). Только настоящие заказы, см. data.py."""
    from django.utils import timezone as dj_timezone

    from delivery.ml.data import training_orders

    counts: Counter = Counter()
    for created in training_orders(paid_only).values_list("created_at", flat=True).iterator():
        local = dj_timezone.localtime(created)
        counts[(local.date(), local.hour)] += 1
    return dict(counts)


def load_csv(path: Path = DATASET) -> dict[tuple[date, int], int]:
    """CSV «date;hour;orders» (UTF-8 с BOM, открывается в Excel)."""
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        return {
            (date.fromisoformat(row["date"]), int(row["hour"])): int(row["orders"])
            for row in csv.DictReader(handle, delimiter=";")
        }


# ---------- Обучение и прогноз ----------

def fit_table(rows: list[tuple[date, int, int]]) -> list[list[list[float]]]:
    """Учит модель и возвращает таблицу прогноза table[праздник][день недели][час]."""
    from sklearn.ensemble import HistGradientBoostingRegressor

    model = HistGradientBoostingRegressor(loss="poisson", max_iter=300, learning_rate=0.05, random_state=42)
    model.fit([features(day, hour) for day, hour, _ in rows], [n for _, _, n in rows])

    grid = [[weekday, hour, int(weekday >= 5), holiday] for holiday in (0, 1) for weekday in range(7) for hour in range(24)]
    flat = [max(0.0, round(float(v), 3)) for v in model.predict(grid)]
    return [[flat[(h * 7 + w) * 24:(h * 7 + w + 1) * 24] for w in range(7)] for h in (0, 1)]


def predict_hour(table, day: date, hour: int) -> float:
    return table[int(is_holiday(day))][day.weekday()][hour]


def evaluate(rows: list[tuple[date, int, int]]) -> dict:
    """Учим на всём, кроме последних TEST_DAYS дней; сравниваем с baseline «как на прошлой неделе»."""
    split = rows[-1][0] - timedelta(days=TEST_DAYS - 1)
    train = [r for r in rows if r[0] < split]
    test = [r for r in rows if r[0] >= split]
    table = fit_table(train)

    last_week = {(day.weekday(), hour): n for day, hour, n in train[-7 * 24:]}
    model_hourly = [predict_hour(table, day, hour) for day, hour, _ in test]
    base_hourly = [last_week[(day.weekday(), hour)] for day, hour, _ in test]
    actual_hourly = [n for _, _, n in test]

    def by_day(values):
        totals: Counter = Counter()
        for (day, _, _), value in zip(test, values):
            totals[day] += value
        return [totals[day] for day in sorted(totals)]

    def scores(predicted):
        actual_daily, predicted_daily = by_day(actual_hourly), by_day(predicted)
        return {
            "mae_hour": round(mae(actual_hourly, predicted), 3),
            "rmse_hour": round(math.sqrt(sum((a - p) ** 2 for a, p in zip(actual_hourly, predicted)) / len(predicted)), 3),
            "mae_day": round(mae(actual_daily, predicted_daily), 2),
            "mape_day": round(mae(actual_daily, predicted_daily) / (sum(actual_daily) / len(actual_daily)), 4),
        }

    return {
        "train_days": len(train) // 24,
        "test_days": len(test) // 24,
        "model": scores(model_hourly),
        "baseline": scores(base_hourly),
    }


def mae(actual, predicted) -> float:
    return sum(abs(a - p) for a, p in zip(actual, predicted)) / len(actual)


def forecast(table, start: date, days: int = HORIZON_DAYS) -> list[dict]:
    """Прогноз по дням: всего заказов, по часам и самый загруженный час."""
    result = []
    for i in range(days):
        day = start + timedelta(days=i)
        hours = [predict_hour(table, day, hour) for hour in range(24)]
        peak = max(range(24), key=hours.__getitem__)
        result.append({
            "day": day,
            "total": round(sum(hours)),
            "hours": hours,
            "peak_hour": peak,
            "peak_orders": round(hours[peak], 1),
            "holiday": is_holiday(day),
        })
    return result


# ---------- Файл модели ----------

def save(table, info: dict, path: Path = ARTIFACT) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    data = {"version": FORMAT_VERSION, "info": info, "table": table}
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    temporary.replace(path)
    return path


def load(path: Path = ARTIFACT) -> dict | None:
    """{"info", "table"} из файла; None — файла нет или он испорчен."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if data.get("version") != FORMAT_VERSION:
        return None
    return data


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------- Синтетический датасет ----------

START, DAYS, SEED = date(2026, 6, 1), 183, 42
# Средний поток в будний день по часам (кухня 10:00–23:00): пики в обед и вечером
HOURLY = {10: 0.6, 11: 1.4, 12: 2.6, 13: 3.0, 14: 1.8, 15: 1.0, 16: 1.0, 17: 1.6,
          18: 2.8, 19: 3.6, 20: 3.4, 21: 2.2, 22: 1.2}
WEEKDAY = [0.9, 0.9, 1.0, 1.0, 1.25, 1.4, 1.3]  # пн … вс
HOLIDAY = 1.5


def poisson(rng: random.Random, mean: float) -> int:
    """Случайное число заказов со средним mean (алгоритм Кнута)."""
    limit, k, p = math.exp(-mean), 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


def generate(path: Path = DATASET) -> Path:
    rng = random.Random(SEED)
    with Path(path).open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, delimiter=";")
        writer.writerow(["date", "hour", "orders"])
        for i in range(DAYS):
            day = START + timedelta(days=i)
            factor = WEEKDAY[day.weekday()] * (HOLIDAY if is_holiday(day) else 1)
            for hour in range(24):
                writer.writerow([day.isoformat(), hour, poisson(rng, HOURLY.get(hour, 0) * factor)])
    return Path(path)


if __name__ == "__main__":  # python -X utf8 -m delivery.ml.forecast — пересоздать CSV
    print(generate())
