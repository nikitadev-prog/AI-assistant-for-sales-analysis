from __future__ import annotations

import json
import logging
import time
import uuid
from collections import OrderedDict, defaultdict, deque
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import analytics, assistant
from .data import DataError, Dataset, load_table

ROOT = Path(__file__).resolve().parent.parent
DEMO_FILE = ROOT / "data" / "demo_sales.xlsx"
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_DATASETS = 30
QUESTIONS_PER_MINUTE = 10

load_dotenv(ROOT / ".env")
logging.basicConfig(level=logging.INFO)
app = FastAPI(title="Анализ продаж на маркетплейсах")

# Файлы живут только в памяти процесса: база для мини-дашборда не нужна.
datasets: OrderedDict[str, Dataset] = OrderedDict()
questions: defaultdict[str, deque] = defaultdict(deque)


def _save(ds: Dataset) -> dict:
    dataset_id = uuid.uuid4().hex
    datasets[dataset_id] = ds
    while len(datasets) > MAX_DATASETS:
        datasets.popitem(last=False)
    return {"id": dataset_id, **analytics.dataset_info(ds)}


def _get(dataset_id: str) -> Dataset:
    ds = datasets.get(dataset_id)
    if ds is None:
        raise HTTPException(404, "Данные не найдены: сервер перезапускался. Загрузите файл ещё раз.")
    datasets.move_to_end(dataset_id)
    return ds


@app.get("/api/config")
def config() -> dict:
    cfg = assistant.settings()
    return {"ai_enabled": bool(cfg["api_key"]), "model": cfg["model"]}


@app.post("/api/demo")
def demo() -> dict:
    return _save(load_table(DEMO_FILE.read_bytes(), DEMO_FILE.name))


@app.get("/api/demo.xlsx")
def demo_file() -> FileResponse:
    return FileResponse(DEMO_FILE, filename=DEMO_FILE.name)


@app.post("/api/upload")
def upload(file: UploadFile) -> dict:
    content = file.file.read(MAX_FILE_BYTES + 1)
    if len(content) > MAX_FILE_BYTES:
        raise HTTPException(413, "Файл больше 20 МБ.")
    if not content:
        raise HTTPException(422, "Файл пустой.")
    try:
        return _save(load_table(content, file.filename or "table.csv"))
    except DataError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/datasets/{dataset_id}/overview")
def get_overview(
    dataset_id: str, period: str | None = None, marketplace: str | None = None, category: str | None = None
) -> dict:
    return analytics.overview(_get(dataset_id), period, marketplace, category)


class Message(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=20_000)


class ChatRequest(BaseModel):
    messages: list[Message] = Field(min_length=1, max_length=40)
    period: str | None = None
    marketplace: str | None = None
    category: str | None = None


def _limit(client: str) -> None:
    """Защита ключа от случайного или намеренного перерасхода."""
    recent, now = questions[client], time.monotonic()
    while recent and now - recent[0] > 60:
        recent.popleft()
    if len(recent) >= QUESTIONS_PER_MINUTE:
        raise HTTPException(429, "Слишком много вопросов подряд. Подождите минуту.")
    recent.append(now)


@app.post("/api/datasets/{dataset_id}/chat")
async def chat(dataset_id: str, body: ChatRequest, request: Request) -> StreamingResponse:
    ds = _get(dataset_id)
    if not assistant.settings()["api_key"]:
        raise HTTPException(503, "Ассистент не подключён: добавьте OPENAI_API_KEY или DEEPSEEK_API_KEY в файл .env и перезапустите сервер.")
    _limit(request.client.host if request.client else "")
    defaults = {"period": body.period, "marketplace": body.marketplace, "category": body.category}
    messages = [m.model_dump() for m in body.messages[-12:]]

    async def lines():
        try:
            async for event in assistant.answer(ds, defaults, messages):
                yield json.dumps(event, ensure_ascii=False) + "\n"
        except Exception:
            logging.exception("Chat failed")
            yield json.dumps({"type": "error", "text": "Внутренняя ошибка. Попробуйте ещё раз."}, ensure_ascii=False) + "\n"

    return StreamingResponse(lines(), media_type="application/x-ndjson", headers={"X-Accel-Buffering": "no"})


app.mount("/", StaticFiles(directory=ROOT / "static", html=True), name="static")
