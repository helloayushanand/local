"""Chat app. Models come from an LLM gateway (see backend.py), reached with an API key.

Run: python app/server.py    then open http://127.0.0.1:8000 and paste the gateway address and key.
Chats and memory are saved on this computer, separately for each gateway user.
"""
import json
import sqlite3
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import backend
import context
import memory

HERE = Path(__file__).parent
DB = HERE.parent / "data" / "chats.db"
HOST, PORT = "127.0.0.1", 8000


def query(sql, args=()):
    con = sqlite3.connect(DB)
    try:
        with con:
            cur = con.execute(sql, args)
            return cur.fetchall(), cur.lastrowid
    finally:
        con.close()


def init_db():
    DB.parent.mkdir(exist_ok=True)
    query("CREATE TABLE IF NOT EXISTS chats(id INTEGER PRIMARY KEY, title TEXT)")
    query("CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY, chat_id INTEGER,"
          " role TEXT, content TEXT, thinking TEXT, model TEXT, stats TEXT)")
    if "owner" not in {row[1] for row in query("PRAGMA table_info(chats)")[0]}:
        query("ALTER TABLE chats ADD COLUMN owner TEXT")  # the gateway user's id
    memory.init(query)
    context.init(query)


def claim_old_data(owner):
    """Chats and memories saved before users existed go to whoever connects to a gateway
    running on this same computer (that is the person who set it up)."""
    query("UPDATE chats SET owner=? WHERE owner IS NULL", (owner,))
    query("UPDATE memories SET owner=? WHERE owner IS NULL", (owner,))


def owns_chat(chat_id, owner):
    return bool(query("SELECT 1 FROM chats WHERE id=? AND owner=?", (chat_id, owner))[0])


def modes_list():
    return [{"id": name, "context_length": mode.get("context_length", 4096)}
            for name, mode in backend.modes.items()]


def connection_info():
    if not backend.connected():
        return {"connected": False}
    return {"connected": True, "url": backend.url, "user": backend.user["name"],
            "modes": modes_list()}


def snippets():
    """Ready-to-copy ways to use the same address and key from code."""
    mode = next(iter(backend.modes), "general")
    texts = [
        ("Python with the OpenAI library (pip install openai)",
         'from openai import OpenAI\n\n'
         'client = OpenAI(base_url="BASE/v1", api_key="YOUR_API_KEY")\n'
         'reply = client.chat.completions.create(\n'
         '    model="MODE",\n'
         '    messages=[{"role": "user", "content": "Hello"}],\n'
         ')\n'
         'print(reply.choices[0].message.content)'),
        ("Python with no packages",
         'import json, urllib.request\n\n'
         'request = urllib.request.Request(\n'
         '    "BASE/v1/chat/completions",\n'
         '    json.dumps({"model": "MODE", "messages": [{"role": "user", "content": "Hello"}]}).encode(),\n'
         '    {"Authorization": "Bearer YOUR_API_KEY", "Content-Type": "application/json"},\n'
         ')\n'
         'print(json.load(urllib.request.urlopen(request))["choices"][0]["message"]["content"])'),
        ("curl (macOS, Linux, Git Bash)",
         'curl BASE/v1/chat/completions \\\n'
         '  -H "Authorization: Bearer YOUR_API_KEY" \\\n'
         '  -H "Content-Type: application/json" \\\n'
         '  -d \'{"model": "MODE", "messages": [{"role": "user", "content": "Hello"}]}\''),
    ]
    return [{"title": title, "code": code.replace("BASE", backend.url).replace("MODE", mode)}
            for title, code in texts] + [{"title": "Modes you can use as the model name",
                                          "code": ", ".join(backend.modes)}]


class BrowserGone(Exception):
    pass


class Handler(BaseHTTPRequestHandler):
    def allowed(self):
        # Reject other websites and DNS rebinding from reading or writing chats.
        local = {f"{HOST}:{PORT}", f"localhost:{PORT}"}
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in local and (
            origin is None or origin.removeprefix("http://") in local)

    def send(self, body, ctype="application/json", status=200):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def gate(self):
        """Return the signed-in user's id, or send an error and return None."""
        if not self.allowed():
            self.send({"error": "forbidden"}, status=403)
        elif not backend.connected():
            self.send({"error": "not connected"}, status=401)
        else:
            return backend.user["id"]

    def do_GET(self):
        if not self.allowed():
            return self.send({"error": "forbidden"}, status=403)
        if self.path == "/":
            return self.send((HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
        if self.path == "/api/connection":
            return self.send(connection_info())
        owner = self.gate()
        if not owner:
            return
        if self.path == "/api/modes":
            try:
                backend.load_modes()  # the gateway owner may have changed them
            except backend.GatewayError as e:
                if e.status == 401:
                    return self.send({"error": "not connected"}, status=401)
            return self.send(modes_list())
        if self.path == "/api/snippets":
            return self.send(snippets())
        if self.path == "/api/memories":
            return self.send(memory.items(owner))
        if self.path == "/api/chats":
            rows, _ = query("SELECT id, title FROM chats WHERE owner=? ORDER BY id DESC", (owner,))
            return self.send([{"id": i, "title": t} for i, t in rows])
        if self.path.startswith("/api/chats/"):
            cid = self.path.rsplit("/", 1)[1]
            if not owns_chat(cid, owner):
                return self.send({"error": "not found"}, status=404)
            rows, _ = query("SELECT id, role, content, thinking, model, stats FROM messages"
                            " WHERE chat_id=? ORDER BY id", (cid,))
            columns = ("id", "role", "content", "thinking", "model", "stats")
            summary, upto = context.summary_of(cid)
            last = next((m for m in reversed(rows) if m[1] == "assistant" and m[4]), None)
            limit = backend.context_of(last[4]) if last else 4096
            return self.send({
                "messages": [dict(zip(columns, r)) for r in rows],
                "summary": summary, "summary_upto": upto,
                "context": {"used": context.estimate(context.build(cid, [])),
                            "limit": limit, "estimated": True}})
        self.send({"error": "not found"}, status=404)

    def do_DELETE(self):
        owner = self.gate()
        if not owner:
            return
        if not self.path.startswith(("/api/chats/", "/api/memories/")):
            return self.send({"error": "forbidden"}, status=403)
        item = self.path.rsplit("/", 1)[1]
        if self.path.startswith("/api/memories/"):
            memory.delete(owner, int(item))
            return self.send({"ok": True})
        if owns_chat(item, owner):
            query("DELETE FROM messages WHERE chat_id=?", (item,))
            query("DELETE FROM chats WHERE id=?", (item,))
        self.send({"ok": True})

    def do_POST(self):
        if not self.allowed() or self.path not in (
                "/api/chat", "/api/memories", "/api/connect", "/api/disconnect"):
            return self.send({"error": "forbidden"}, status=403)
        try:
            req = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            return self.send({"error": "bad request"}, status=400)

        if self.path == "/api/connect":
            try:
                backend.connect(req.get("url", ""), req.get("key", ""))
            except backend.GatewayError as e:
                return self.send({"error": str(e)}, status=400)
            if backend.is_local():
                claim_old_data(backend.user["id"])
            if req.get("remember"):
                backend.save()
            else:
                backend.SAVED.unlink(missing_ok=True)
            return self.send(connection_info())
        if self.path == "/api/disconnect":
            backend.disconnect()
            return self.send({"ok": True})

        owner = self.gate()
        if not owner:
            return
        if self.path == "/api/memories":
            fact = req.get("content", "").strip()
            if fact:
                memory.add(owner, fact, "preference")  # hand-added facts are always sent
            return self.send({"ok": True})
        self.chat(owner, req)

    def chat(self, owner, req):
        mode, text, cid = req.get("mode"), req.get("message", ""), req.get("chat_id")
        if mode not in backend.modes:
            return self.send({"error": f"Unknown mode: {mode}"}, status=400)
        if cid and not owns_chat(cid, owner):
            return self.send({"error": "not found"}, status=404)
        if not cid:
            _, cid = query("INSERT INTO chats(title, owner) VALUES(?,?)", (text[:60], owner))
        query("INSERT INTO messages(chat_id, role, content) VALUES(?,?,?)", (cid, "user", text))
        limit = backend.context_of(mode)
        think = bool(req.get("think"))

        # Stream newline-delimited JSON to the browser; connection close ends it.
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        content, thinking, stats, used = "", "", "", 0

        def emit(obj):
            try:
                self.wfile.write((json.dumps(obj) + "\n").encode())
                self.wfile.flush()
            except ConnectionError:
                raise BrowserGone

        def notify(obj):
            """Like emit, but the work carries on if the browser has gone."""
            try:
                emit(obj)
            except BrowserGone:
                pass

        def compact():
            notify({"status": "Context is getting full: summarising older messages…"})
            try:
                count = context.compact(cid, mode, limit)
                notify({"compacted": count, "summary": context.summary_of(cid)[0],
                        "context": {"used": context.estimate(context.build(cid, [])),
                                    "limit": limit, "estimated": True}})
            except Exception as e:
                print("Summarising failed:", e)
                notify({"warning": f"Summarising failed: {e}"})

        try:
            emit({"chat_id": cid})
            emit({"status": "Searching memory…"})
            used_memories = memory.retrieve(owner, text)
            emit({"memories_used": [m["content"] for m in used_memories]})
            if memory.embed_error:
                emit({"warning": memory.embed_error})
            messages = context.build(cid, used_memories)
            # A chat that is already too long is summarised before replying.
            if context.needs_compaction(cid, context.estimate(messages), limit):
                compact()
                messages = context.build(cid, used_memories)
            if context.estimate(messages) > context.COMPACT_AT * limit:
                emit({"warning": "This is close to or over the context limit; "
                                 "the model may not see all of it."})
            emit({"status": "Waiting for the model (loading it can take a while)…"})
            usage, started = {}, None
            with closing(backend.stream(mode, messages, think)) as events:
                for kind, value in events:
                    if kind == "usage":
                        usage = value
                        continue
                    started = started or time.monotonic()
                    if kind == "content":
                        content += value
                    else:
                        thinking += value
                    emit({"content": value if kind == "content" else "",
                          "thinking": value if kind == "thinking" else "", "stats": ""})
            tokens = usage.get("completion_tokens", 0)
            used = usage.get("prompt_tokens", 0) + tokens
            if started and tokens and time.monotonic() - started > 0.2:
                stats = f"{tokens} tokens, {tokens / (time.monotonic() - started):.1f} tok/s"
                emit({"stats": stats})
            if not content and not thinking:
                emit({"error": "The model returned an empty reply"})
        except BrowserGone:
            pass  # browser pressed Stop or closed the tab
        except Exception as e:
            print("Chat failed:", e)
            try:
                emit({"error": str(e) if isinstance(e, backend.GatewayError)
                      else f"{type(e).__name__}: {e}"})
            except BrowserGone:
                pass
        finally:
            if content or thinking:
                query("INSERT INTO messages(chat_id, role, content, thinking, model, stats)"
                      " VALUES(?,?,?,?,?,?)", (cid, "assistant", content, thinking, mode, stats))
            # After the reply, so it doesn't delay it.
            used = used or context.estimate(context.build(cid, []))
            notify({"context": {"used": used, "limit": limit}})
            if content or thinking:  # nothing to learn from a failed request
                notify({"status": "Updating memory…"})
                notify({"memory_changes": memory.learn(owner, text, mode, cid)})
            if context.needs_compaction(cid, used, limit):
                compact()
            notify({"status": ""})


if __name__ == "__main__":
    init_db()
    backend.restore()
    print(f"Chat app: http://{HOST}:{PORT}  (Ctrl+C to stop)")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
