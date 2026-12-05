"""OpenAI-compatible gateway in front of Ollama.

Run from the repo root:
    uvicorn gateway.main:app --host 127.0.0.1 --port 8001
Create API keys in the portal (gateway/admin.py).
"""
import asyncio
import json
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict
from starlette.exceptions import HTTPException as StarletteHTTPException

from gateway import keys

OLLAMA = "http://127.0.0.1:11434"
MODES_FILE = Path(__file__).with_name("modes.json")

# Limits that protect this machine, whatever the caller asks for.
MAX_BODY_BYTES = 200_000
MAX_OUTPUT_TOKENS = 2048
MAX_SECONDS = 300
MAX_PENDING = 4  # one generating, the rest waiting

OPTION_FIELDS = ("temperature", "top_p", "top_k", "min_p", "repeat_penalty",
                 "presence_penalty", "frequency_penalty", "seed")

keys.init()
# No docs pages: this app is meant to be reachable from the internet.
# telemetry: FastAPI 0.165.1 crashes on every request with opentelemetry-api 1.46
# unless its telemetry logging is off.
app = FastAPI(title="Local LLM gateway", docs_url=None, redoc_url=None, openapi_url=None,
              telemetry={"logs": False})
client = httpx.AsyncClient(base_url=OLLAMA, timeout=httpx.Timeout(MAX_SECONDS, connect=5),
                           trust_env=False)
bearer = HTTPBearer(auto_error=False)
gpu = asyncio.Lock()
pending = 0


class Message(BaseModel):
    role: Literal["system", "developer", "user", "assistant"]
    content: str | list[dict]


class ChatRequest(BaseModel):
    # Unknown fields are rejected, so a setting is never silently ignored.
    model_config = ConfigDict(extra="forbid")

    model: str
    messages: list[Message]
    stream: bool = False
    stream_options: dict | None = None
    user: str | None = None

    temperature: float | None = None
    top_p: float | None = None
    top_k: int | None = None
    min_p: float | None = None
    repeat_penalty: float | None = None
    presence_penalty: float | None = None
    frequency_penalty: float | None = None
    seed: int | None = None
    max_tokens: int | None = None
    max_completion_tokens: int | None = None
    stop: str | list[str] | None = None

    think: bool | None = None
    reasoning_effort: Literal["none", "low", "medium", "high"] | None = None
    response_format: dict | None = None


def error_response(status, message):
    return JSONResponse({"error": {"message": message}}, status_code=status)


@app.middleware("http")
async def limit_body(request: Request, call_next):
    if request.method == "POST":
        length = request.headers.get("content-length", "")
        if not length.isdigit():
            return error_response(411, "Content-Length is required")
        if int(length) > MAX_BODY_BYTES:
            return error_response(413, "Request is too large")
    return await call_next(request)


@app.exception_handler(StarletteHTTPException)
async def http_error(_: Request, exc: StarletteHTTPException):
    return error_response(exc.status_code, str(exc.detail))


@app.exception_handler(keys.Denied)
async def denied(_: Request, exc: keys.Denied):
    return error_response(exc.status, exc.message)


@app.exception_handler(RequestValidationError)
async def validation_error(_: Request, exc: RequestValidationError):
    problems = "; ".join(f"{'.'.join(map(str, e['loc'][1:]))}: {e['msg']}" for e in exc.errors())
    return error_response(400, problems)


@app.exception_handler(httpx.HTTPError)
async def upstream_error(_: Request, exc: httpx.HTTPError):
    return error_response(502, f"Model server error: {type(exc).__name__}")


async def auth(creds: HTTPAuthorizationCredentials | None = Depends(bearer)):
    if not creds:
        raise HTTPException(401, "Missing API key")
    return keys.check(creds.credentials)


def load_modes():
    # Read on every request so edits apply without a restart.
    return json.loads(MODES_FILE.read_text(encoding="utf-8"))


def text_of(content):
    if isinstance(content, str):
        return content
    if any(part.get("type") != "text" for part in content):
        raise HTTPException(400, "Only text content is supported")
    return "".join(part.get("text", "") for part in content)


def build_body(req: ChatRequest):
    """Merge mode defaults with request values; the request wins within the limits."""
    modes = load_modes()
    mode = modes.get(req.model)
    if not mode:  # callers can only use the models you chose in modes.json
        raise HTTPException(404, f"Unknown model. Use one of: {', '.join(modes)}")
    messages = [{"role": "system" if m.role == "developer" else m.role,
                 "content": text_of(m.content)} for m in req.messages]
    if mode.get("system") and not any(m["role"] == "system" for m in messages):
        messages.insert(0, {"role": "system", "content": mode["system"]})

    options = dict(mode.get("options", {}))
    options.update({k: getattr(req, k) for k in OPTION_FIELDS if getattr(req, k) is not None})
    wanted = req.max_completion_tokens or req.max_tokens or MAX_OUTPUT_TOKENS
    options["num_predict"] = max(1, min(wanted, MAX_OUTPUT_TOKENS))
    if req.stop:
        options["stop"] = [req.stop] if isinstance(req.stop, str) else req.stop

    think = mode.get("think", False)
    if req.reasoning_effort:
        think = req.reasoning_effort != "none"
    if req.think is not None:
        think = req.think

    body = {"model": mode["model"], "messages": messages, "options": options,
            "stream": req.stream, "think": think, "keep_alive": "30m"}

    fmt = mode.get("format")
    if req.response_format:
        kind = req.response_format.get("type")
        if kind == "text":
            fmt = None
        elif kind == "json_object":
            fmt = "json"
        elif kind == "json_schema":
            fmt = req.response_format.get("json_schema", {}).get("schema")
            if not fmt:
                raise HTTPException(400, "response_format.json_schema.schema is required")
        else:
            raise HTTPException(400, f"Unsupported response_format type: {kind}")
    if fmt:
        body["format"] = fmt
    return body


def usage_of(part):
    prompt, output = part.get("prompt_eval_count", 0), part.get("eval_count", 0)
    return {"prompt_tokens": prompt, "completion_tokens": output, "total_tokens": prompt + output}


def finish_of(part):
    return "length" if part.get("done_reason") == "length" else "stop"


def message_of(message):
    out = {}
    if message.get("content"):
        out["content"] = message["content"]
    if message.get("thinking"):
        out["reasoning"] = message["thinking"]
    return out


@asynccontextmanager
async def turn():
    """One generation at a time, with a short queue."""
    global pending
    if pending >= MAX_PENDING:
        raise keys.Denied(429, "Server is busy, try again shortly")
    pending += 1
    try:
        async with gpu:
            yield
    finally:
        pending -= 1


async def prepare(body):
    if body["think"]:  # some models reject think=true
        show = await client.post("/api/show", json={"model": body["model"]})
        if show.is_success:
            body["think"] = "thinking" in show.json().get("capabilities", [])


async def stream_events(body, base, include_usage, usage_id):
    def event(choices, **extra):
        data = {**base, "object": "chat.completion.chunk", "choices": choices, **extra}
        return f"data: {json.dumps(data)}\n\n"

    def choice(delta, finish=None):
        return [{"index": 0, "delta": delta, "finish_reason": finish}]

    def failure(message):
        return f"data: {json.dumps({'error': {'message': message}})}\n\n"

    chunks, final = 0, None
    try:
        async with turn():
            await prepare(body)
            deadline = time.monotonic() + MAX_SECONDS
            # Leaving this block closes the connection, which stops generation.
            async with client.stream("POST", "/api/chat", json=body) as upstream:
                if upstream.is_error:
                    yield failure("The model could not handle this request")
                    return
                yield event(choice({"role": "assistant"}))
                async for line in upstream.aiter_lines():
                    if not line:
                        continue
                    part = json.loads(line)
                    if "error" in part:
                        yield failure(part["error"])
                        return
                    delta = message_of(part.get("message", {}))
                    if delta:
                        chunks += 1
                        yield event(choice(delta))
                    if part.get("done"):
                        final = part
                        yield event(choice({}, finish_of(part)))
                        if include_usage:
                            yield event([], usage=usage_of(part))
                    elif time.monotonic() > deadline:
                        yield failure("Time limit reached")
                        return
        yield "data: [DONE]\n\n"
    except keys.Denied as e:
        yield failure(e.message)
    except httpx.HTTPError as e:
        yield failure(f"Model server error: {type(e).__name__}")
    finally:
        # An interrupted reply has no totals, so count roughly one token per chunk.
        counts = usage_of(final) if final else {"prompt_tokens": 0, "completion_tokens": chunks}
        keys.finish_request(usage_id, counts["prompt_tokens"], counts["completion_tokens"])


@app.post("/v1/chat/completions")
async def chat(req: ChatRequest, key=Depends(auth)):
    body = build_body(req)
    usage_id = keys.start_request(key, req.model)
    base = {"id": f"chatcmpl-{uuid.uuid4().hex}", "created": int(time.time()),
            "model": req.model}
    if req.stream:
        include_usage = bool((req.stream_options or {}).get("include_usage"))
        return StreamingResponse(stream_events(body, base, include_usage, usage_id),
                                 media_type="text/event-stream")

    async with turn():
        await prepare(body)
        upstream = await client.post("/api/chat", json=body)
    if upstream.is_error:
        return error_response(502, "The model could not handle this request")
    part = upstream.json()
    usage = usage_of(part)
    keys.finish_request(usage_id, usage["prompt_tokens"], usage["completion_tokens"])
    message = {"role": "assistant", "content": "", **message_of(part.get("message", {}))}
    return {**base, "object": "chat.completion", "usage": usage,
            "choices": [{"index": 0, "message": message, "finish_reason": finish_of(part)}]}


@app.get("/v1/models", dependencies=[Depends(auth)])
async def models():
    return {"object": "list",
            "data": [{"id": n, "object": "model", "owned_by": "local"} for n in load_modes()]}


@app.get("/health")
async def health():
    (await client.get("/api/version")).raise_for_status()
    return {"status": "ok"}
