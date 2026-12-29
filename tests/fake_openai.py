"""Заглушка OpenAI Responses API: сначала вызывает функции, затем отвечает текстом."""

import json

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI()
requests: list[dict] = []


def _call(n: int, name: str, args: dict) -> dict:
    return {"type": "function_call", "id": f"fc_{n}", "call_id": f"call_{n}", "name": name,
            "arguments": json.dumps(args, ensure_ascii=False), "status": "completed"}


@app.post("/v1/responses")
@app.post("/responses")
async def responses(request: Request):
    body = await request.json()
    requests.append(body)
    if request.headers.get("authorization") == "Bearer bad":
        return JSONResponse({"error": {"message": "bad key", "type": "invalid_request_error"}}, 401)

    if request.headers.get("authorization") == "Bearer poor":
        return JSONResponse({"error": {"message": "Insufficient Balance"}}, 402)

    outputs = [json.loads(i["output"]) for i in body["input"] if i.get("type") == "function_call_output"]
    if not outputs:
        output = [
            {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "abc"},
            _call(1, "explain_profit_change", {}),
            _call(2, "simulate_change", {"product": "Коврик для йоги", "ads_pct": -30}),
            _call(3, "simulate_change", {"product": "Нет такого"}),
        ]
        text = ""
    else:
        text = (f"**ТЕСТОВЫЙ ОТВЕТ ЗАГЛУШКИ.** Прибыль изменилась на {outputs[0]['change']:.0f} ₽.\n\n"
                "| Шаг | Эффект |\n|---|---|\n"
                f"| Реклама −30% | {outputs[1]['profit_change']:.0f} ₽ |\n\n<img src=x onerror=\"window.hacked=1\">")
        output = [{"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
                   "content": [{"type": "output_text", "text": text, "annotations": []}]}]
    final = {"id": "resp_1", "object": "response", "created_at": 0, "model": body["model"], "status": "completed",
             "output": output, "parallel_tool_calls": True, "tool_choice": "auto", "tools": []}

    def events():
        for start in range(0, len(text), 15):
            yield {"type": "response.output_text.delta", "item_id": "msg_1", "output_index": 0,
                   "content_index": 0, "delta": text[start : start + 15], "logprobs": []}
        yield {"type": "response.completed", "response": final}

    stream = (f"event: {e['type']}\ndata: {json.dumps({**e, 'sequence_number': n}, ensure_ascii=False)}\n\n"
              for n, e in enumerate(events()))
    return StreamingResponse(stream, media_type="text/event-stream")
