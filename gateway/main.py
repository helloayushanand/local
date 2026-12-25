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
MAX_PER_KEY = 2  # so one key cannot fill the whole queue
MAX_BAD_KEYS = 10  # failed key attempts allowed per address per minute
EMBED_MODEL = "nomic-embed-text"  # served to callers as "embed"
MAX_EMBED_INPUTS = 16
MAX_EMBED_CHARS = 8000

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
inflight = {}  # key id -> requests waiting or running
bad_keys = {}  # address -> times of recent failed key checks


class Message(BaseModel):
    role: Literal["system", "developer", "user", "assistant", "tool"]
    content: str | list[dict] | None = None
    tool_calls: list[dict] | None = None  # on assistant messages: tools it asked for
    tool_call_id: str | None = None  # on tool messages: which request this answers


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
    tools: list[dict] | None = None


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


def caller_address(request: Request):
    """Behind a tunnel every request comes from localhost; the tunnel adds the real
    address at the end of X-Forwarded-For (earlier entries can be faked by the caller)."""
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded and request.client and request.client.host in ("127.0.0.1", "::1"):
        return forwarded.split(",")[-1].strip()
    return request.client.host if request.client else "unknown"


async def auth(request: Request, creds: HTTPAuthorizationCredentials | None = Depends(bearer)):
    address = caller_address(request)
    now = time.monotonic()
    recent = [t for t in bad_keys.get(address, []) if now - t < 60]
    if len(recent) >= MAX_BAD_KEYS:
        bad_keys[address] = recent
        raise HTTPException(429, "Too many failed attempts, wait a minute")
    try:
        if not creds:
            raise HTTPException(401, "Missing API key")
        return keys.check(creds.credentials)
    except (HTTPException, keys.Denied):
        bad_keys[address] = recent + [now]
        if len(bad_keys) > 1000:  # forget quiet addresses
            for a in [a for a, ts in bad_keys.items() if now - ts[-1] > 60]:
                del bad_keys[a]
        raise


def load_modes():
    # Read on every request so edits apply without a restart.
    return json.loads(MODES_FILE.read_text(encoding="utf-8"))


def text_of(content):
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if any(part.get("type") != "text" for part in content):
        raise HTTPException(400, "Only text content is supported")
    return "".join(part.get("text", "") for part in content)


def ollama_messages(messages):
    """OpenAI sends tool arguments as a JSON string and links results by id.
    Ollama wants the arguments as an object and links results by tool name."""
    out, names = [], {}  # names: tool call id -> tool name
    for m in messages:
        item = {"role": "system" if m.role == "developer" else m.role,
                "content": text_of(m.content)}
        if m.tool_calls:
            calls = []
            for call in m.tool_calls:
                try:
                    name = call["function"]["name"]
                    arguments = json.loads(call["function"]["arguments"] or "{}")
                except (KeyError, TypeError, ValueError):
                    raise HTTPException(400, "Invalid tool call in messages") from None
                names[call.get("id")] = name
                calls.append({"function": {"name": name, "arguments": arguments}})
            item["tool_calls"] = calls
        if m.role == "tool":
            item["tool_name"] = names.get(m.tool_call_id, "")
        out.append(item)
    return out


def build_body(req: ChatRequest):
    """Merge mode defaults with request values; the request wins within the limits."""
    modes = load_modes()
    mode = modes.get(req.model)
    if not mode:  # callers can only use the models you chose in modes.json
        raise HTTPException(404, f"Unknown model. Use one of: {', '.join(modes)}")
    messages = ollama_messages(req.messages)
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
    if req.tools:
        body["tools"] = req.tools
    return body


def usage_of(part):
    prompt, output = part.get("prompt_eval_count", 0), part.get("eval_count", 0)
    return {"prompt_tokens": prompt, "completion_tokens": output, "total_tokens": prompt + output}


def finish_of(part, called_tools=False):
    if called_tools:
        return "tool_calls"
    return "length" if part.get("done_reason") == "length" else "stop"


def message_of(message, first_index=0):
    """An Ollama message in OpenAI's shape. first_index numbers tool calls across chunks."""
    out = {}
    if message.get("tool_calls"):
        out["tool_calls"] = [
            {"index": first_index + i, "id": f"call_{uuid.uuid4().hex[:12]}", "type": "function",
             "function": {"name": call["function"]["name"],
                          "arguments": json.dumps(call["function"].get("arguments", {}))}}
            for i, call in enumerate(message["tool_calls"])]
    if message.get("content"):
        out["content"] = message["content"]
    if message.get("thinking"):
        out["reasoning"] = message["thinking"]
    return out


@asynccontextmanager
async def turn(key_id):
    """One generation at a time, with a short queue and a share per key."""
    global pending
    if pending >= MAX_PENDING:
        raise keys.Denied(429, "Server is busy, try again shortly")
    if inflight.get(key_id, 0) >= MAX_PER_KEY:
        raise keys.Denied(429, f"Only {MAX_PER_KEY} simultaneous requests per key")
    pending += 1
    inflight[key_id] = inflight.get(key_id, 0) + 1
    try:
        async with gpu:
            yield
    finally:
        pending -= 1
        inflight[key_id] -= 1
        if not inflight[key_id]:
            del inflight[key_id]


async def prepare(body):
    if body["think"]:  # some models reject think=true
        show = await client.post("/api/show", json={"model": body["model"]})
        if show.is_success:
            body["think"] = "thinking" in show.json().get("capabilities", [])


async def stream_events(body, base, include_usage, usage_id, key_id):
    def event(choices, **extra):
        data = {**base, "object": "chat.completion.chunk", "choices": choices, **extra}
        return f"data: {json.dumps(data)}\n\n"

    def choice(delta, finish=None):
        return [{"index": 0, "delta": delta, "finish_reason": finish}]

    def failure(message):
        return f"data: {json.dumps({'error': {'message': message}})}\n\n"

    chunks, final, tool_count = 0, None, 0
    try:
        async with turn(key_id):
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
                    delta = message_of(part.get("message", {}), tool_count)
                    tool_count += len(delta.get("tool_calls", []))
                    if delta:
                        chunks += 1
                        yield event(choice(delta))
                    if part.get("done"):
                        final = part
                        yield event(choice({}, finish_of(part, tool_count > 0)))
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
        return StreamingResponse(stream_events(body, base, include_usage, usage_id, key["id"]),
                                 media_type="text/event-stream")

    async with turn(key["id"]):
        await prepare(body)
        upstream = await client.post("/api/chat", json=body)
    if upstream.is_error:
        return error_response(502, "The model could not handle this request")
    part = upstream.json()
    usage = usage_of(part)
    keys.finish_request(usage_id, usage["prompt_tokens"], usage["completion_tokens"])
    message = {"role": "assistant", "content": "", **message_of(part.get("message", {}))}
    return {**base, "object": "chat.completion", "usage": usage,
            "choices": [{"index": 0, "message": message,
                         "finish_reason": finish_of(part, "tool_calls" in message)}]}


class EmbedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str = "embed"
    input: str | list[str]
    encoding_format: Literal["float"] | None = None
    user: str | None = None


@app.post("/v1/embeddings")
async def embeddings(req: EmbedRequest, key=Depends(auth)):
    if req.model != "embed":
        raise HTTPException(404, "Unknown model. Use: embed")
    texts = [req.input] if isinstance(req.input, str) else req.input
    if not texts or len(texts) > MAX_EMBED_INPUTS or not all(
            t.strip() and len(t) <= MAX_EMBED_CHARS for t in texts):
        raise HTTPException(400, f"Send 1 to {MAX_EMBED_INPUTS} non-empty texts of at most "
                                 f"{MAX_EMBED_CHARS} characters")
    usage_id = keys.start_request(key, "embed")
    tokens = 0
    try:
        async with turn(key["id"]):
            upstream = await client.post("/api/embed", json={
                "model": EMBED_MODEL, "input": texts, "keep_alive": "30m"})
        if upstream.is_error:
            return error_response(502, "The embedding model is not available")
        part = upstream.json()
        tokens = part.get("prompt_eval_count", 0)
        return {"object": "list", "model": "embed",
                "data": [{"object": "embedding", "index": i, "embedding": v}
                         for i, v in enumerate(part["embeddings"])],
                "usage": {"prompt_tokens": tokens, "total_tokens": tokens}}
    finally:
        keys.finish_request(usage_id, tokens, 0)


@app.get("/v1/models", dependencies=[Depends(auth)])
async def models():
    data = [{"id": name, "object": "model", "owned_by": "local", "type": "chat",
             "context_length": mode.get("options", {}).get("num_ctx", 4096)}
            for name, mode in load_modes().items()]
    data.append({"id": "embed", "object": "model", "owned_by": "local", "type": "embedding"})
    return {"object": "list", "data": data}


@app.get("/v1/me")
async def me(key=Depends(auth)):
    """Who the key belongs to, and its limits. Chat clients use this to keep users apart."""
    return {"user": {"id": key["uid"], "name": key["user"]}, "key": keys.status(key)}


@app.get("/health")
async def health():
    (await client.get("/api/version")).raise_for_status()
    return {"status": "ok"}
