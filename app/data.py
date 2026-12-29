"""Загрузка таблицы продаж и приведение её к единому виду.

На входе — CSV или Excel с произвольными русскими/английскими заголовками,
на выходе — DataFrame с фиксированными колонками (суммы в рублях за строку).
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field

import pandas as pd

EXPENSES = ["cogs", "commission", "logistics", "ads", "storage", "other"]
EXPENSE_LABELS = {
    "cogs": "Себестоимость",
    "commission": "Комиссия",
    "logistics": "Логистика",
    "ads": "Реклама",
    "storage": "Хранение",
    "other": "Прочее",
}
MAX_ROWS = 300_000

# Порядок важен: «Категория товара» — это категория, а «Цена закупки» — себестоимость.
FIELD_PATTERNS: list[tuple[str, str]] = [
    ("ignore", r"прибыл|марж|рентаб|дрр|profit|margin|остат|stock"),
    ("date", r"\bдата\b|\bdate\b|\bнеделя\b|\bмесяц\b|\bпериод\b|\bдень\b|\bweek\b|\bmonth\b|\bday\b"),
    ("marketplace", r"маркетплейс|площадк|marketplace|\bканал|channel"),
    ("category", r"категор|category|\bпредмет\b"),
    ("commission", r"комисси|commission|\bfee\b"),
    ("logistics", r"логист|доставк|logistic|shipping|delivery"),
    ("storage", r"хранен|storage"),
    ("ads", r"реклам|продвижен|\bads?\b|advert|marketing|маркетинг"),
    ("cogs", r"себестоим|закуп|cogs|\bcost\b"),
    ("other", r"проч|налог|штраф|эквайр|упаковк|\bother\b|\btax"),
    ("revenue", r"выручк|revenue|оборот|сумма продаж|\bsales\b"),
    ("units", r"количеств|кол во|продано|\bunits?\b|\bqty\b|quantity|\bпродажи\b|\bштук\b"),
    ("price", r"\bцена\b|\bprice\b"),
    ("sku", r"артикул|\bsku\b"),
    ("product", r"товар|наименован|назван|номенклатур|product|\bitem\b"),
]
PER_UNIT = re.compile(r"за ед|за шт|на ед|на шт|/\s*(шт|ед)|per unit|unit cost|закупочная цена|цена закуп")


class DataError(ValueError):
    """Ошибка в файле, текст которой можно показать пользователю."""


@dataclass
class Dataset:
    name: str
    df: pd.DataFrame
    notes: list[str] = field(default_factory=list)


def _header(value: object) -> str:
    return str(value).lower().replace("ё", "е").strip()


def match_field(header: object) -> str | None:
    text = re.sub(r"[^\w%]+", " ", _header(header).replace("_", " ")).strip()
    return next((name for name, pattern in FIELD_PATTERNS if re.search(pattern, text)), None)


def to_number(series: pd.Series) -> pd.Series:
    """«1 234,56 ₽» и «1,234.56» → 1234.56; нечисловое → NaN."""
    if pd.api.types.is_numeric_dtype(series):
        return series.astype(float)

    def parse(value: object) -> float:
        if value is None or (isinstance(value, float) and value != value):
            return float("nan")
        if isinstance(value, (int, float)):
            return float(value)
        text = re.sub(r"[^\d,.\-]", "", str(value).replace("−", "-")).strip(".")
        if "," in text and "." in text:
            thousands = "," if text.rfind(".") > text.rfind(",") else "."
            text = text.replace(thousands, "")
        elif text.count(",") > 1:
            text = text.replace(",", "")
        try:
            return float(text.replace(",", "."))
        except ValueError:
            return float("nan")

    return series.map(parse).astype(float)


def to_date(series: pd.Series) -> pd.Series:
    def parse(value: object) -> pd.Timestamp:
        if value is None or value is pd.NaT or (isinstance(value, float) and value != value):
            return pd.NaT
        if isinstance(value, (int, float)):  # серийная дата Excel
            return pd.Timestamp("1899-12-30") + pd.Timedelta(days=int(value)) if 30_000 < value < 80_000 else pd.NaT
        if isinstance(value, str):
            iso = re.match(r"\s*\d{4}-\d{1,2}", value)
            return pd.to_datetime(value.strip(), dayfirst=not iso, errors="coerce")
        return pd.to_datetime(value, errors="coerce")

    cache = {value: parse(value) for value in series.unique()}
    parsed = pd.to_datetime(series.map(cache), errors="coerce", utc=True)
    return parsed.dt.tz_localize(None).dt.normalize()


def _read_raw(content: bytes, filename: str) -> list[pd.DataFrame]:
    suffix = filename.lower().rsplit(".", 1)[-1]
    if suffix in ("xlsx", "xlsm"):
        try:
            sheets = pd.read_excel(io.BytesIO(content), sheet_name=None, header=None, dtype=object)
        except Exception as exc:
            raise DataError("Не удалось прочитать Excel-файл. Проверьте, что он не повреждён и не защищён паролем.") from exc
        return list(sheets.values())
    if suffix in ("csv", "tsv", "txt"):
        for encoding in ("utf-8-sig", "cp1251"):
            try:
                text = content.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise DataError("Не удалось определить кодировку CSV. Сохраните файл в UTF-8.")
        head = text[:5000]
        # Запятая бывает и десятичной, поэтому «;» и табуляция важнее
        sep = "," if not (";" in head or "\t" in head) else max(";\t", key=head.count)
        try:
            # Строки бывают разной длины: над таблицей часто стоит название отчёта
            rows = [row for row in csv.reader(io.StringIO(text, newline=""), delimiter=sep) if any(row)]
        except csv.Error as exc:
            raise DataError("Не удалось разобрать CSV: проверьте разделители и кавычки.") from exc
        width = max(map(len, rows), default=0)
        rows = [row + [""] * (width - len(row)) for row in rows]
        return [pd.DataFrame(rows, dtype=object).replace("", None)]
    raise DataError("Поддерживаются файлы .xlsx и .csv.")


def _find_table(sheets: list[pd.DataFrame]) -> pd.DataFrame:
    """Ищет лист и строку заголовков: в выгрузках сверху часто бывает «шапка»."""
    best_score, best = 0, None
    for sheet in sheets:
        for index in range(min(15, len(sheet))):
            fields = {match_field(v) for v in sheet.iloc[index] if isinstance(v, str)} - {None, "ignore"}
            if len(fields) > best_score:
                best_score, best = len(fields), (sheet, index)
    if best is None or best_score < 3:
        raise DataError(
            "Не нашёл в файле таблицу продаж. Нужны колонки: дата, товар, количество, "
            "выручка (или цена) и себестоимость."
        )
    sheet, index = best
    table = sheet.iloc[index + 1 :].copy()
    table.columns = range(table.shape[1])
    table.attrs["headers"] = [str(v) if pd.notna(v) else "" for v in sheet.iloc[index]]
    return table.dropna(how="all").reset_index(drop=True)


def _looks_per_unit(values: pd.Series, units: pd.Series, product: pd.Series) -> bool:
    """Себестоимость без уточнения: за штуку она почти не меняется от строки к строке, а за партию — растёт с продажами."""
    ok = (units > 0) & (values > 0)
    if not ok.any():
        return False

    def spread(s: pd.Series) -> float:
        groups = s[ok].groupby(product[ok])
        return float((groups.std() / groups.mean()).mean())

    raw, divided = spread(values), spread(values / units)
    return raw == raw and divided == divided and raw < divided


def load_table(content: bytes, filename: str) -> Dataset:
    table = _find_table(_read_raw(content, filename))
    if len(table) > MAX_ROWS:
        raise DataError(f"Слишком большой файл: больше {MAX_ROWS} строк.")
    headers: list[str] = table.attrs["headers"]
    notes: list[str] = []

    columns: dict[str, list[int]] = {}
    for position, header in enumerate(headers):
        name = match_field(header)
        if name and name != "ignore":
            columns.setdefault(name, []).append(position)

    missing = [
        label
        for label, options in {
            "дата": ("date",),
            "товар (или артикул)": ("product", "sku"),
            "количество": ("units",),
            "выручка (или цена)": ("revenue", "price"),
            "себестоимость": ("cogs",),
        }.items()
        if not any(option in columns for option in options)
    ]
    if missing:
        raise DataError("В таблице не хватает колонок: " + ", ".join(missing) + ".")

    def first(name: str) -> pd.Series:
        return table[columns[name][0]]

    def text(name: str, default: str) -> pd.Series:
        if name not in columns:
            return pd.Series(default, index=table.index)
        cleaned = first(name).map(lambda v: re.sub(r"\s+", " ", str(v)).strip() if pd.notna(v) else "")
        return cleaned.where(cleaned != "", default)

    df = pd.DataFrame(index=table.index)
    df["date"] = to_date(first("date"))
    sku = text("sku", "")
    df["product"] = text("product", "")
    df["product"] = df["product"].where(df["product"] != "", sku)
    df["marketplace"] = text("marketplace", "Без площадки")
    df["category"] = text("category", "Без категории")

    bad_cells = 0

    def number(position: int) -> pd.Series:
        nonlocal bad_cells
        raw = table[position]
        parsed = to_number(raw)
        filled = raw.map(lambda v: pd.notna(v) and str(v).strip() not in ("", "-", "—"))
        bad_cells += int((parsed.isna() & filled & df["date"].notna()).sum())
        return parsed.fillna(0.0)

    df["units"] = number(columns["units"][0])
    if "revenue" in columns:
        position = columns["revenue"][0]
        df["revenue"] = number(position)
        if PER_UNIT.search(_header(headers[position])):
            df["revenue"] *= df["units"]
    else:
        df["revenue"] = number(columns["price"][0]) * df["units"]
        notes.append("Колонки с выручкой нет — считаю её как цена × количество.")

    for name in EXPENSES:
        total = pd.Series(0.0, index=table.index)
        for position in columns.get(name, []):
            header = _header(headers[position])
            values = number(position)
            if values.sum() < 0:  # в части отчётов расходы записаны с минусом
                values = -values
            if "%" in header:
                # Excel хранит 15% как 0.15, а в CSV обычно написано 15
                share = values if values.abs().max() <= 1 else values / 100
                values = share * df["revenue"]
            elif PER_UNIT.search(header):
                values = values * df["units"]
            elif name == "cogs" and _looks_per_unit(values, df["units"], df["product"]):
                values = values * df["units"]
                notes.append(f"Колонку «{headers[position]}» понял как себестоимость одной штуки.")
            total += values
        df[name] = total

    absent = [EXPENSE_LABELS[n].lower() for n in ("commission", "logistics", "ads") if n not in columns]
    if absent:
        notes.append("В файле нет расходов: " + ", ".join(absent) + ". Реальная прибыль ниже показанной.")

    valid = df["date"].notna() & (df["product"] != "")
    if not valid.any():
        raise DataError("Не удалось распознать ни одной строки с датой и товаром.")
    if skipped := int((~valid).sum()):
        notes.append(f"Пропущено строк без даты или товара: {skipped}.")
    if bad_cells:
        notes.append(f"Нечисловых значений в числовых колонках: {bad_cells}. Они посчитаны как 0.")

    df = df[valid].reset_index(drop=True)
    if df["revenue"].sum() <= 0:
        raise DataError("Суммарная выручка в файле не больше нуля — проверьте колонки с выручкой и ценой.")
    df["profit"] = df["revenue"] - df[EXPENSES].sum(axis=1)
    return Dataset(name=filename, df=df, notes=notes)
