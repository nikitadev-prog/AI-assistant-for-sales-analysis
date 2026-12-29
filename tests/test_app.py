import io
import json
import socket
import threading
import time

import pandas as pd
import pytest
import uvicorn
from fastapi.testclient import TestClient

from app import analytics, assistant, main
from app.data import DataError, load_table
from tests import fake_openai

DEMO = main.DEMO_FILE.read_bytes()


@pytest.fixture(scope="module")
def demo():
    return load_table(DEMO, "demo.xlsx")


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    main.questions.clear()
    return TestClient(main.app)


def csv(text: str, encoding="utf-8"):
    return load_table(text.encode(encoding), "sales.csv")


# --- Загрузка ---

def test_profit_and_margin():
    ds = csv("Дата;Товар;Количество;Выручка;Себестоимость за шт;Комиссия;Логистика;Реклама\n"
             "01.02.2026;Чашка;10;1000;30;150;100;50\n")
    t = analytics.totals(ds.df)
    assert (t["revenue"], t["cogs"], t["profit"], t["margin"]) == (1000, 300, 400, 40.0)
    assert ds.df["date"][0] == pd.Timestamp("2026-02-01")


def test_messy_russian_csv():
    ds = csv("Отчёт за январь\n\n"
             "Дата;Наименование товара;Кол-во, шт;Цена, руб;Цена закупки;Комиссия, %\n"
             "05.01.2026;Чашка;2;1 500,50;500;10\n"
             "06.01.2026;Чашка;ошибка;1000;500;10\n"
             "Итого;;2;;;\n", "cp1251")
    assert len(ds.df) == 2
    assert ds.df["revenue"][0] == pytest.approx(3001)
    assert ds.df["commission"][0] == pytest.approx(300.1)
    assert ds.df["cogs"][0] == 1000
    text = " ".join(ds.notes)
    assert "Пропущено строк" in text and "Нечисловых значений" in text and "логистика" in text


def test_ambiguous_cost_is_detected():
    head = "date,product,units,revenue,cost\n"
    unit = csv(head + "2026-01-01,A,10,1000,30\n2026-01-08,A,40,4000,31\n")
    total = csv(head + "2026-01-01,A,10,1000,300\n2026-01-08,A,40,4000,1240\n")
    assert unit.df["cogs"].tolist() == total.df["cogs"].tolist() == [300, 1240]


def test_negative_expenses_are_costs():
    ds = csv("date,product,units,revenue,cogs per unit,logistics\n2026-01-01,A,1,100,40,-10\n")
    assert ds.df["profit"][0] == 50


@pytest.mark.parametrize("name,content", [
    ("a.csv", b"foo,bar\n1,2\n"), ("a.xlsx", b"not excel"), ("a.pdf", b"x"),
    ("a.csv", "Дата;Товар;Количество;Выручка\n01.01.2026;A;1;100\n".encode()),
])
def test_bad_files_give_clear_error(name, content):
    with pytest.raises(DataError):
        load_table(content, name)


# --- Аналитика ---

@pytest.mark.parametrize("marketplace", [None, "Ozon"])
def test_factors_sum_to_profit_change(demo, marketplace):
    for period in analytics.periods(demo.df):
        if period.prev_start is None:
            continue
        df = analytics.apply_filters(demo.df, marketplace)
        cur, prev = period.current(df), period.previous(df)
        result = analytics.explain_profit(cur, prev)
        assert sum(f["effect"] for f in result["factors"]) == pytest.approx(result["change"], abs=6)


def test_factors_with_new_and_removed_products():
    ds = csv("date,product,units,revenue,unit cost,ads\n"
             "2026-01-01,A,10,1000,30,50\n2026-01-01,Old,5,500,30,0\n"
             "2026-01-02,A,20,1800,35,300\n2026-01-02,New,5,900,30,0\n")
    first, second = (ds.df[ds.df["date"] == d] for d in ("2026-01-01", "2026-01-02"))
    result = analytics.explain_profit(second, first)
    effects = {f["id"]: f["effect"] for f in result["factors"]}
    assert effects == {"assortment": 400, "volume": 650, "price": -200, "cogs": -100, "ads": -200}
    assert sum(effects.values()) == result["change"]


def test_demo_tells_the_story(demo):
    view = analytics.overview(demo)
    assert view["change"]["revenue_pct"] > 0 > view["change"]["profit_pct"]
    assert (view["period"]["start"], view["period"]["prev_start"]) == ("2026-10-05", "2026-07-13")
    json.dumps(view, allow_nan=False)


def test_periods_are_equal_and_adjacent(demo):
    for p in analytics.periods(demo.df)[:-1]:
        assert p.end - p.start == p.prev_end - p.prev_start
        assert p.start - p.prev_end == pd.Timedelta(days=1)


def test_monthly_data():
    rows = "".join(f"2025-{m:02},A,{m},{m * 100},50\n" for m in range(1, 13))
    ds = csv("month,product,units,revenue,unit cost\n" + rows)
    period = analytics.pick_period(ds.df, "m3")
    assert period.current(ds.df)["units"].sum() == 33 and period.previous(ds.df)["units"].sum() == 24
    assert len(analytics.overview(ds, "m3")["trend"]) == 6


def test_simulation(demo):
    same = analytics.simulate(demo.df)
    assert same["profit_change"] == 0 and same["units_change_pct_that_keeps_profit_unchanged"] == 0
    assert same["before"] == same["after"]
    raised = analytics.simulate(demo.df, price_pct=10)
    drop = raised["units_change_pct_that_keeps_profit_unchanged"]
    assert drop < 0
    kept = analytics.simulate(demo.df, price_pct=10, units_pct=drop)
    assert abs(kept["profit_change"]) < demo.df["revenue"].sum() * 0.001


# --- Функции ассистента ---

def test_tools(demo):
    for tool in assistant.TOOLS:
        result = assistant.run_tool(demo, {}, tool["name"], {"by": "product", "marketplace": "ozon"})
        assert result["scope"]["marketplace"] == "Ozon"
        json.dumps(result, allow_nan=False)
    assert assistant.run_tool(demo, {}, "get_trend", {"product": "йоги"})["scope"]["product"] == "Коврик для йоги"
    for args in ({"product": "Набор"}, {"product": "Телевизор"}, {"period": "zzz"}, {"price_pct": 9999}):
        with pytest.raises(assistant.ToolError):
            assistant.run_tool(demo, {}, "simulate_change", args)


# --- API ---

def test_api_flow(client):
    info = client.post("/api/upload", files={"file": ("d.xlsx", io.BytesIO(DEMO))}).json()
    view = client.get(f"/api/datasets/{info['id']}/overview", params={"marketplace": "Ozon", "period": "w4"}).json()
    assert view["period"]["id"] == "w4" and view["kpi"]["revenue"] > 0
    empty = client.get(f"/api/datasets/{info['id']}/overview", params={"marketplace": "нет такой"})
    assert empty.status_code == 200 and empty.json()["products"] == []
    chat = client.post(f"/api/datasets/{info['id']}/chat", json={"messages": [{"role": "user", "content": "?"}]})
    assert chat.status_code == 503 and "OPENAI_API_KEY" in chat.json()["detail"]
    assert client.get("/api/datasets/nope/overview").status_code == 404
    assert client.post("/api/upload", files={"file": ("a.csv", b"a,b\n1,2")}).status_code == 422


@pytest.fixture(scope="module")
def openai_url():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(fake_openai.app, port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}/v1"
    server.should_exit = True
    thread.join(5)


def ask(client):
    dataset_id = client.post("/api/demo").json()["id"]
    response = client.post(f"/api/datasets/{dataset_id}/chat", json={"messages": [{"role": "user", "content": "Почему?"}]})
    assert response.status_code == 200
    return [json.loads(line) for line in response.text.splitlines()]


def test_chat_calls_functions_and_streams_answer(client, monkeypatch, openai_url, demo):
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setenv("OPENAI_BASE_URL", openai_url)
    fake_openai.requests.clear()
    events = ask(client)
    assert [e["type"] for e in events[:3]] == ["step", "step", "delta"] and events[-1]["type"] == "done"
    text = "".join(e.get("text", "") for e in events if e["type"] == "delta")
    assert f"{analytics.overview(demo)['explanation']['change']:.0f}" in text

    first, second = fake_openai.requests
    assert first["store"] is False and "Сводка по данным" in first["instructions"]
    assert [i.get("type") for i in second["input"][1:]] == ["reasoning"] + ["function_call"] * 3 + ["function_call_output"] * 3
    assert "не найден" in json.loads(second["input"][-1]["output"])["error"]


def test_chat_reports_bad_key(client, monkeypatch, openai_url):
    monkeypatch.setenv("OPENAI_API_KEY", "bad")
    monkeypatch.setenv("OPENAI_BASE_URL", openai_url)
    assert ask(client)[-1] == {"type": "error", "text": "OpenAI не принял API-ключ. Проверьте OPENAI_API_KEY в файле .env."}


def test_deepseek(client, monkeypatch, openai_url):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test")
    monkeypatch.setenv("DEEPSEEK_MODEL", "")
    monkeypatch.setattr(assistant, "DEEPSEEK_URL", openai_url.removesuffix("/v1"))
    assert client.get("/api/config").json() == {"ai_enabled": True, "model": "deepseek-flash"}
    fake_openai.requests.clear()
    dataset_id = client.post("/api/demo").json()["id"]
    dialog = [{"role": "user", "content": "Первый"}, {"role": "assistant", "content": "Ответ"}, {"role": "user", "content": "Второй"}]
    response = client.post(f"/api/datasets/{dataset_id}/chat", json={"messages": dialog})
    assert json.loads(response.text.splitlines()[-1]) == {"type": "done"}
    first, second = fake_openai.requests
    assert first["model"] == "deepseek-flash" and [m["role"] for m in first["input"]] == ["user"]
    assert all(m["content"] in first["input"][0]["content"] for m in dialog)
    assert second["input"][1]["type"] == "reasoning"

    monkeypatch.setenv("DEEPSEEK_API_KEY", "poor")
    assert "На балансе DeepSeek закончились деньги" in ask(client)[-1]["text"]
    monkeypatch.setenv("OPENAI_API_KEY", "both")
    assert assistant.settings()["provider"] == "OpenAI"


def test_chat_rate_limit(client, monkeypatch, openai_url):
    monkeypatch.setenv("OPENAI_API_KEY", "bad")
    monkeypatch.setenv("OPENAI_BASE_URL", openai_url)
    for _ in range(main.QUESTIONS_PER_MINUTE):
        ask(client)
    dataset_id = client.post("/api/demo").json()["id"]
    body = {"messages": [{"role": "user", "content": "?"}]}
    assert client.post(f"/api/datasets/{dataset_id}/chat", json=body).status_code == 429
