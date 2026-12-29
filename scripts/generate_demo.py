"""Создаёт data/demo_sales.xlsx — вымышленные продажи за 24 недели.

В данных заложена ситуация из задания: выручка растёт, а прибыль падает.
Запуск: python scripts/generate_demo.py
"""

import random
from datetime import date, timedelta
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

random.seed(7)
WEEKS = 24
LAST = date(2026, 12, 21)

# артикул, товар, категория, цена, себестоимость, продаж в неделю, доля рекламы,
# что меняется во второй половине: спрос, цена, себестоимость, доля рекламы
PRODUCTS = [
    ("KH-101", "Термокружка 500 мл", "Кухня", 1290, 430, 95, 0.08, 1.55, 0.86, 1.00, 0.17),
    ("KH-102", "Набор контейнеров, 6 шт", "Кухня", 1690, 690, 60, 0.07, 1.15, 1.00, 1.16, 0.09),
    ("KH-103", "Нож шеф-повара", "Кухня", 2190, 760, 38, 0.06, 0.80, 1.00, 1.00, 0.06),
    ("DM-201", "Органайзер для белья", "Дом", 890, 310, 85, 0.09, 1.30, 0.93, 1.00, 0.16),
    ("DM-202", "Ночник с датчиком движения", "Дом", 990, 340, 55, 0.08, 1.05, 1.00, 1.05, 0.09),
    ("DM-203", "Плед флисовый 150×200", "Дом", 1590, 640, 48, 0.07, 1.50, 1.04, 1.00, 0.07),
    ("SP-301", "Коврик для йоги", "Спорт", 1890, 740, 42, 0.10, 1.25, 0.92, 1.08, 0.21),
    ("SP-302", "Набор фитнес-резинок", "Спорт", 790, 190, 70, 0.08, 0.95, 1.00, 1.00, 0.09),
]
# доля продаж, комиссия до/после, логистика на штуку до/после, хранение на штуку
MARKETS = {
    "Wildberries": (0.55, 0.19, 0.205, 95, 128, 9),
    "Ozon": (0.33, 0.18, 0.18, 105, 112, 11),
    "Яндекс Маркет": (0.12, 0.15, 0.15, 118, 120, 8),
}
HEADERS = [
    "Дата", "Маркетплейс", "Артикул", "Товар", "Категория", "Количество, шт", "Выручка, ₽",
    "Себестоимость за единицу, ₽", "Комиссия, ₽", "Логистика, ₽", "Реклама, ₽", "Хранение, ₽",
]


def main() -> None:
    book = Workbook()
    sheet = book.active
    sheet.title = "Продажи"
    sheet.append(HEADERS)
    for week in range(WEEKS):
        day = LAST - timedelta(weeks=WEEKS - 1 - week)
        # изменения нарастают плавно, начиная с середины периода
        k = min(1.0, max(0.0, (week - 11) / 5))
        for sku, name, category, price, cost, units, ads, d_units, d_price, d_cost, ads_after in PRODUCTS:
            for market, (share, fee0, fee1, log0, log1, storage) in MARKETS.items():
                sold = max(1, round(units * share * (1 + (d_units - 1) * k) * random.uniform(0.9, 1.1)))
                revenue = round(sold * price * (1 + (d_price - 1) * k) * random.uniform(0.985, 1.015))
                sheet.append([
                    day, market, sku, name, category, sold, revenue,
                    round(cost * (1 + (d_cost - 1) * k)),
                    round(revenue * (fee0 + (fee1 - fee0) * k)),
                    round(sold * (log0 + (log1 - log0) * k)),
                    round(revenue * (ads + (ads_after - ads) * k) * random.uniform(0.93, 1.07)),
                    round(sold * storage),
                ])

    for cell in sheet[1]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="E7E7E7")
    for index, header in enumerate(HEADERS, 1):
        sheet.column_dimensions[get_column_letter(index)].width = 28 if header == "Товар" else max(13, len(header) + 2)
    for row in sheet.iter_rows(min_row=2):
        row[0].number_format = "DD.MM.YYYY"
        for cell in row[6:]:
            cell.number_format = "#,##0"
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    path = Path(__file__).resolve().parent.parent / "data" / "demo_sales.xlsx"
    book.save(path)
    print(f"{path}: {sheet.max_row - 1} строк")


if __name__ == "__main__":
    main()
