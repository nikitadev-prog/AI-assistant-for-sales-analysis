"""Расчёт показателей. Все цифры дашборда и ассистента берутся отсюда."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from .data import EXPENSE_LABELS, EXPENSES, Dataset

FACTOR_LABELS = {
    "volume": "Объём продаж",
    "mix": "Структура продаж",
    "price": "Цены",
    "assortment": "Новые и ушедшие товары",
    **EXPENSE_LABELS,
}
SUMS = ["units", "revenue", *EXPENSES, "profit"]


@dataclass(frozen=True)
class Period:
    id: str
    label: str
    start: pd.Timestamp
    end: pd.Timestamp
    prev_start: pd.Timestamp | None = None
    prev_end: pd.Timestamp | None = None

    def current(self, df: pd.DataFrame) -> pd.DataFrame:
        return df[df["date"].between(self.start, self.end)]

    def previous(self, df: pd.DataFrame) -> pd.DataFrame | None:
        if self.prev_start is None:
            return None
        return df[df["date"].between(self.prev_start, self.prev_end)]

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "label": self.label,
            "start": _iso(self.start),
            "end": _iso(self.end),
            "prev_start": _iso(self.prev_start),
            "prev_end": _iso(self.prev_end),
        }


def _iso(value: pd.Timestamp | None) -> str | None:
    return None if value is None else value.strftime("%Y-%m-%d")


def _round(value: float | None, digits: int = 0) -> float | None:
    if value is None or value != value or value in (float("inf"), float("-inf")):
        return None
    return round(float(value), digits) + 0.0


def _ratio(a: float, b: float) -> float | None:
    return a / b * 100 if b > 0 else None


def _change(now: float, before: float) -> float | None:
    return (now / before - 1) * 100 if before > 0 else None


def granularity(df: pd.DataFrame) -> str:
    dates = pd.Series(sorted(df["date"].unique()))
    gap = dates.diff().dt.days.median()
    if gap != gap or gap < 5:
        return "day"
    return "week" if gap < 20 else "month"


def periods(df: pd.DataFrame) -> list[Period]:
    """Периоды, для которых в файле есть полный предыдущий период такой же длины."""
    first, last = df["date"].min(), df["date"].max()
    step = granularity(df)
    result = []
    day = pd.Timedelta(days=1)
    if step == "month":
        end = last + pd.offsets.MonthEnd(0)
        begin = first.replace(day=1)
        for n in (1, 3, 6, 12):
            start = end + day - pd.DateOffset(months=n)
            prev = start - pd.DateOffset(months=n)
            if prev >= begin:
                label = "Последний месяц" if n == 1 else f"Последние {n} мес."
                result.append(Period(f"m{n}", label, start, end, prev, start - day))
    else:
        begin = first - pd.Timedelta(days=6) if step == "week" else first
        for weeks in (1, 4, 8, 12, 26):
            length = pd.Timedelta(weeks=weeks)
            start = last - length + day
            prev = start - length
            if prev >= begin:
                label = "Последняя неделя" if weeks == 1 else f"Последние {weeks} нед."
                result.append(Period(f"w{weeks}", label, start, last, prev, start - day))
    result.append(Period("all", "Всё время", first, last))
    return result


def pick_period(df: pd.DataFrame, period_id: str | None) -> Period:
    available = periods(df)
    chosen = next((p for p in available if p.id == period_id), None)
    if chosen:
        return chosen
    comparable = [p for p in available if p.prev_start is not None]
    return comparable[-1] if comparable else available[-1]


def apply_filters(
    df: pd.DataFrame, marketplace: str | None = None, category: str | None = None, product: str | None = None
) -> pd.DataFrame:
    for column, value in (("marketplace", marketplace), ("category", category), ("product", product)):
        if value:
            df = df[df[column] == value]
    return df


def totals(df: pd.DataFrame) -> dict:
    sums = {name: float(df[name].sum()) for name in SUMS}
    return {
        **{name: _round(value) for name, value in sums.items()},
        "margin": _round(_ratio(sums["profit"], sums["revenue"]), 1),
        "ad_share": _round(_ratio(sums["ads"], sums["revenue"]), 1),
        "avg_price": _round(sums["revenue"] / sums["units"]) if sums["units"] > 0 else None,
        "profit_per_unit": _round(sums["profit"] / sums["units"], 1) if sums["units"] > 0 else None,
    }


def _effects(cur: pd.DataFrame, prev: pd.DataFrame) -> pd.DataFrame:
    """Вклад факторов в изменение прибыли по каждой паре товар × площадка.

    Последовательная подстановка: сначала количество (при прежней прибыли с штуки),
    затем цена (за вычетом комиссии с неё), затем каждый вид расходов на штуку.
    Сумма факторов в точности равна изменению прибыли.
    """
    key = ["product", "marketplace"]
    a = prev.groupby(key)[SUMS].sum()
    b = cur.groupby(key)[SUMS].sum()
    index = a.index.union(b.index)
    a, b = a.reindex(index, fill_value=0.0), b.reindex(index, fill_value=0.0)

    out = pd.DataFrame(0.0, index=index, columns=["units", "price", *EXPENSES, "assortment"])
    both = (a["units"] > 0) & (b["units"] > 0) & (a["revenue"] > 0) & (b["revenue"] > 0)
    out.loc[~both, "assortment"] = (b["profit"] - a["profit"])[~both]
    a, b = a[both], b[both]
    price0, price1 = a["revenue"] / a["units"], b["revenue"] / b["units"]
    rate0, rate1 = a["commission"] / a["revenue"], b["commission"] / b["revenue"]
    out.loc[both, "units"] = (b["units"] - a["units"]) * a["profit"] / a["units"]
    out.loc[both, "price"] = b["units"] * (price1 - price0) * (1 - rate0)
    out.loc[both, "commission"] = -b["revenue"] * (rate1 - rate0)
    for name in EXPENSES:
        if name != "commission":
            out.loc[both, name] = -b["units"] * (b[name] / b["units"] - a[name] / a["units"])
    return out


def explain_profit(cur: pd.DataFrame, prev: pd.DataFrame) -> dict:
    """Раскладывает изменение прибыли между периодами на факторы в рублях."""
    effects = _effects(cur, prev)
    sums = effects.sum()

    # Эффект количества делим на общий рост продаж и сдвиг между товарами с разной прибылью.
    kept = effects.index[effects["assortment"] == 0]
    key = ["product", "marketplace"]
    before = prev.groupby(key)[["units", "profit"]].sum().reindex(kept).dropna()
    after = cur.groupby(key)["units"].sum().reindex(before.index).fillna(0)
    volume = 0.0
    if before["units"].sum() > 0:
        volume = (after.sum() - before["units"].sum()) * before["profit"].sum() / before["units"].sum()

    values = {"volume": volume, "mix": sums["units"] - volume}
    values.update({name: sums[name] for name in ("price", *EXPENSES, "assortment")})
    factors = [
        {"id": name, "label": FACTOR_LABELS[name], "effect": _round(value)}
        for name, value in values.items()
        if abs(value) >= 1
    ]
    factors.sort(key=lambda f: f["effect"])
    before_profit, after_profit = float(prev["profit"].sum()), float(cur["profit"].sum())
    return {
        "profit_before": _round(before_profit),
        "profit_after": _round(after_profit),
        "change": _round(after_profit - before_profit),
        "factors": factors,
    }


def breakdown(cur: pd.DataFrame, prev: pd.DataFrame | None, by: str) -> list[dict]:
    """Показатели в разрезе товара, площадки или категории со сравнением и главной причиной."""
    reasons: dict[str, dict] = {}
    if prev is not None and by == "product":
        grouped = _effects(cur, prev).groupby(level="product").sum()
        for name, row in grouped.iterrows():
            factor = row.idxmin() if row.sum() < 0 else row.idxmax()
            label = "Объём продаж" if factor == "units" else FACTOR_LABELS[factor]
            reasons[name] = {"label": label, "effect": _round(row[factor])}

    names = set(cur[by].unique()) | (set(prev[by].unique()) if prev is not None else set())
    rows = []
    cur_groups = dict(list(cur.groupby(by)))
    prev_groups = dict(list(prev.groupby(by))) if prev is not None else {}
    for name in names:
        now = totals(cur_groups.get(name, cur.iloc[:0]))
        row = {"name": name, **now}
        if prev is not None:
            was = totals(prev_groups.get(name, prev.iloc[:0]))
            row["prev"] = was
            row["revenue_change_pct"] = _round(_change(now["revenue"], was["revenue"]), 1)
            row["profit_change"] = _round(now["profit"] - was["profit"])
            if now["margin"] is not None and was["margin"] is not None:
                row["margin_change_pp"] = _round(now["margin"] - was["margin"], 1)
            row["main_factor"] = reasons.get(name)
        rows.append(row)
    return sorted(rows, key=lambda r: -r["revenue"])


def trend(df: pd.DataFrame, period: Period) -> list[dict]:
    """Динамика за текущий и предыдущий периоды. Дневные данные сворачиваются в недели."""
    start = period.prev_start if period.prev_start is not None else period.start
    df = df[df["date"].between(start, period.end)]
    if df.empty:
        return []
    step = granularity(df)
    days = (period.end - start).days + 1
    if step == "month":
        bucket = df["date"].dt.to_period("M").dt.start_time
    elif step == "day" and days <= 35:
        bucket = df["date"]
    else:
        # Недели отсчитываются от конца периода, чтобы последняя точка была полной.
        back = (period.end - df["date"]).dt.days // 7
        if step == "day" and days % 7 and days > 7:
            df, back = df[back < days // 7], back[back < days // 7]
        bucket = df["date"].groupby(back).transform("min")
    points = []
    for date, group in df.groupby(bucket):
        t = totals(group)
        points.append(
            {
                "date": _iso(date),
                "current": bool(group["date"].max() >= period.start),
                **{k: t[k] for k in ("units", "revenue", "profit", "margin", "ads")},
            }
        )
    return points


def cost_structure(cur: pd.DataFrame, prev: pd.DataFrame | None) -> list[dict]:
    now = cur["revenue"].sum()
    was = prev["revenue"].sum() if prev is not None else 0
    rows = []
    for name in EXPENSES:
        amount = float(cur[name].sum())
        before = float(prev[name].sum()) if prev is not None else 0.0
        if amount or before:
            rows.append(
                {
                    "id": name,
                    "label": EXPENSE_LABELS[name],
                    "amount": _round(amount),
                    "share": _round(_ratio(amount, now), 1),
                    "prev_amount": _round(before) if prev is not None else None,
                    "prev_share": _round(_ratio(before, was), 1) if prev is not None else None,
                }
            )
    return rows


def simulate(
    df: pd.DataFrame,
    price_pct: float = 0,
    units_pct: float = 0,
    ads_pct: float = 0,
    cogs_pct: float = 0,
    logistics_pct: float = 0,
) -> dict:
    """Сценарий «что если» на данных текущего периода.

    Комиссия и прочие расходы следуют за выручкой, себестоимость, логистика и хранение —
    за количеством, рекламный бюджет меняется только явно.
    """
    s = {name: float(df[name].sum()) for name in SUMS}
    price, units, ads = 1 + price_pct / 100, 1 + units_pct / 100, s["ads"] * (1 + ads_pct / 100)
    # Прибыль до рекламы при неизменном количестве — линейна по количеству.
    contribution = (
        (s["revenue"] - s["commission"] - s["other"]) * price
        - s["cogs"] * (1 + cogs_pct / 100)
        - s["logistics"] * (1 + logistics_pct / 100)
        - s["storage"]
    )
    revenue = s["revenue"] * price * units
    profit = contribution * units - ads
    break_even = ((s["profit"] + ads) / contribution - 1) * 100 if contribution > 0 else None
    return {
        "before": {"revenue": _round(s["revenue"]), "profit": _round(s["profit"]), "margin": _round(_ratio(s["profit"], s["revenue"]), 1), "ad_share": _round(_ratio(s["ads"], s["revenue"]), 1)},
        "after": {"revenue": _round(revenue), "profit": _round(profit), "margin": _round(_ratio(profit, revenue), 1), "ad_share": _round(_ratio(ads, revenue), 1)},
        "profit_change": _round(profit - s["profit"]),
        "units_change_pct_that_keeps_profit_unchanged": _round(break_even, 1),
    }


def _headline(kpi: dict, prev: dict, explanation: dict) -> dict:
    revenue = _change(kpi["revenue"], prev["revenue"])
    delta = kpi["profit"] - prev["profit"]

    def verb(value: float, up: str, down: str) -> str:
        return up if value > 0 else down

    parts = []
    if revenue is not None:
        parts.append(
            f"Выручка {verb(revenue, 'выросла', 'снизилась')} на {abs(revenue):.0f}%"
            if abs(revenue) >= 1
            else "Выручка почти не изменилась"
        )
    profit = _change(kpi["profit"], prev["profit"])
    if profit is not None and kpi["profit"] >= 0:
        parts.append(
            f"прибыль {verb(profit, 'выросла', 'снизилась')} на {abs(profit):.0f}%"
            if abs(profit) >= 1
            else "прибыль почти не изменилась"
        )
    elif kpi["profit"] < 0:
        parts.append("продажи убыточны")
    else:
        parts.append(f"прибыль {verb(delta, 'выросла', 'снизилась')}")
    down = [f for f in explanation["factors"] if f["effect"] < 0]
    up = [f for f in reversed(explanation["factors"]) if f["effect"] > 0]
    text = ", ".join(parts) + "."
    return {
        "text": text[0].upper() + text[1:],
        "tone": "bad" if delta < 0 else "good",
        "drivers": (down if delta < 0 else up)[:3],
    }


def overview(ds: Dataset, period_id: str | None = None, marketplace: str | None = None, category: str | None = None) -> dict:
    period = pick_period(ds.df, period_id)
    df = apply_filters(ds.df, marketplace, category)
    cur, prev = period.current(df), period.previous(df)
    if prev is not None and prev.empty:
        prev = None
    kpi = totals(cur)
    # В недельных данных границы окна могут не совпадать с датами в файле — показываем даты из файла.
    shown = period.as_dict()
    for prefix, rows in (("", period.current(ds.df)), ("prev_", period.previous(ds.df))):
        if granularity(ds.df) == "week" and rows is not None and not rows.empty:
            shown[prefix + "start"], shown[prefix + "end"] = _iso(rows["date"].min()), _iso(rows["date"].max())
    result = {
        "period": shown,
        "kpi": kpi,
        "prev": None,
        "explanation": None,
        "headline": None,
        "trend": trend(df, period),
        "costs": cost_structure(cur, prev),
        "products": breakdown(cur, prev, "product"),
    }
    if prev is not None:
        was = totals(prev)
        result["prev"] = was
        result["change"] = {
            "revenue_pct": _round(_change(kpi["revenue"], was["revenue"]), 1),
            "profit_pct": _round(_change(kpi["profit"], was["profit"]), 1),
            "ads_pct": _round(_change(kpi["ads"], was["ads"]), 1),
        }
        result["explanation"] = explain_profit(cur, prev)
        result["headline"] = _headline(kpi, was, result["explanation"])
    return result


def dataset_info(ds: Dataset) -> dict:
    df = ds.df
    return {
        "name": ds.name,
        "rows": len(df),
        "date_from": _iso(df["date"].min()),
        "date_to": _iso(df["date"].max()),
        "products": int(df["product"].nunique()),
        "marketplaces": sorted(df["marketplace"].unique()),
        "categories": sorted(df["category"].unique()),
        "periods": [p.as_dict() for p in periods(df)],
        "default_period": pick_period(df, None).id,
        "notes": ds.notes,
    }
