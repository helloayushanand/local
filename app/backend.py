"""The connection to an LLM gateway. The chat app talks to models only through this module."""
import ipaddress
import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SAVED = Path(__file__).parent.parent / "data" / "connection.json"

url = ""  # gateway address, set by connect()
key = ""
user = None  # {"id": ..., "name": ...} as reported by the gateway
modes = {}  # mode name -> its entry from /v1/models


class GatewayError(Exception):
    def __init__(self, message, status=0):
        super().__init__(message)
        self.status = status


def connected():
    return bool(url and key and user)


def is_private(host):
    """Loopback, LAN and Tailscale addresses: traffic that never crosses the open internet."""
    if host == "localhost":
        return True
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        return False


def is_local():
    return urllib.parse.urlsplit(url).hostname in ("localhost", "127.0.0.1", "::1")


def clean_address(address):
    address = address.strip().rstrip("/")
    if address.endswith("/v1"):
        address = address[:-3]
    parts = urllib.parse.urlsplit(address)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise GatewayError("Enter the full address, such as https://name.ts.net "
                           "or http://127.0.0.1:8001")
    if parts.scheme == "http" and not is_private(parts.hostname):
        raise GatewayError("Use https:// for addresses on the internet, so your key is encrypted")
    return f"{parts.scheme}://{parts.netloc}"


def open_url(path, payload=None, timeout=300):
    """POST (with a payload) or GET to the gateway. Returns the open response."""
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(url + path, data, {
        "Authorization": "Bearer " + key, "Content-Type": "application/json"})
    try:
        return urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as e:
        try:
            message = json.loads(e.read())["error"]["message"]
        except Exception:
            message = f"The gateway answered HTTP {e.code}"
        raise GatewayError(message, e.code) from None
    except OSError as e:
        raise GatewayError(f"Cannot reach the gateway: {e}") from None


def load_modes():
    global modes
    with open_url("/v1/models", timeout=15) as r:
        data = json.load(r)["data"]
    modes = {m["id"]: m for m in data if m.get("type", "chat") == "chat"}


def connect(address, api_key):
    """Check the address and key, then remember them for this session."""
    global url, key, user
    old = url, key, user, modes
    url, key, user = clean_address(address), api_key.strip(), None
    try:
        with open_url("/v1/me", timeout=15) as r:
            user = json.load(r)["user"]
        load_modes()
    except Exception:
        url, key, user = old[:3]
        raise


def disconnect():
    global url, key, user, modes
    url, key, user, modes = "", "", None, {}
    SAVED.unlink(missing_ok=True)


def save():
    SAVED.parent.mkdir(exist_ok=True)
    SAVED.write_text(json.dumps({"url": url, "key": key}), encoding="utf-8")


def restore():
    """Reconnect with the saved address and key, if there are any and they still work."""
    try:
        saved = json.loads(SAVED.read_text(encoding="utf-8"))
        connect(saved["url"], saved["key"])
    except (OSError, ValueError, KeyError, GatewayError) as e:
        if SAVED.exists():
            print("Saved connection not used:", e)


def context_of(mode):
    return modes.get(mode, {}).get("context_length", 4096)


def chat(mode, messages, schema=None, max_tokens=None):
    """One complete reply as text, without thinking."""
    body = {"model": mode, "messages": messages, "think": False}
    if max_tokens:
        body["max_tokens"] = max_tokens
    if schema:
        body["response_format"] = {"type": "json_schema",
                                   "json_schema": {"name": "answer", "schema": schema}}
    with open_url("/v1/chat/completions", body) as r:
        return json.load(r)["choices"][0]["message"].get("content") or ""


def stream(mode, messages, think, tools=None):
    """Yield ("thinking" | "content", text) pieces, ("tool_call", call) for each tool the
    model asks for, and ("usage", totals).
    Closing the generator closes the connection, which stops the model."""
    body = {"model": mode, "messages": messages, "think": think, "stream": True,
            "stream_options": {"include_usage": True}}
    if tools:
        body["tools"] = tools
    with open_url("/v1/chat/completions", body) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                return
            event = json.loads(data)
            if "error" in event:
                raise GatewayError(event["error"]["message"])
            if event.get("usage"):
                yield "usage", event["usage"]
            for choice in event.get("choices", []):
                delta = choice.get("delta", {})
                if delta.get("reasoning"):
                    yield "thinking", delta["reasoning"]
                if delta.get("content"):
                    yield "content", delta["content"]
                for call in delta.get("tool_calls", []):
                    yield "tool_call", {"id": call["id"], "type": "function",
                                        "function": call["function"]}


def embed(text):
    with open_url("/v1/embeddings", {"model": "embed", "input": text}) as r:
        return json.load(r)["data"][0]["embedding"]
