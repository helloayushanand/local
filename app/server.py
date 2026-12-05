"""Minimal local chat UI for Ollama. Run: python app/server.py"""
import json
import sqlite3
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import context
import memory

HERE = Path(__file__).parent
DB = HERE.parent / "data" / "chats.db"
OLLAMA = "http://127.0.0.1:11434"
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
    memory.init(query)
    context.init(query)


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

    def do_GET(self):
        if not self.allowed():
            return self.send({"error": "forbidden"}, status=403)
        if self.path == "/":
            return self.send((HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
        if self.path == "/api/models":
            try:
                with urllib.request.urlopen(f"{OLLAMA}/api/tags", timeout=5) as r:
                    return self.send([m["name"] for m in json.load(r)["models"]])
            except OSError:
                return self.send({"error": "Ollama is not running"}, status=502)
        if self.path == "/api/memories":
            return self.send(memory.items())
        if self.path == "/api/chats":
            rows, _ = query("SELECT id, title FROM chats ORDER BY id DESC")
            return self.send([{"id": i, "title": t} for i, t in rows])
        if self.path.startswith("/api/chats/"):
            cid = self.path.rsplit("/", 1)[1]
            rows, _ = query("SELECT id, role, content, thinking, model, stats FROM messages"
                            " WHERE chat_id=? ORDER BY id", (cid,))
            keys = ("id", "role", "content", "thinking", "model", "stats")
            summary, upto = context.summary_of(cid)
            return self.send({
                "messages": [dict(zip(keys, r)) for r in rows],
                "summary": summary, "summary_upto": upto,
                "context": {"used": context.estimate(context.build(cid, [])),
                            "limit": memory.NUM_CTX, "estimated": True}})
        self.send({"error": "not found"}, status=404)

    def do_DELETE(self):
        if not self.allowed() or not self.path.startswith(("/api/chats/", "/api/memories/")):
            return self.send({"error": "forbidden"}, status=403)
        cid = self.path.rsplit("/", 1)[1]
        if self.path.startswith("/api/memories/"):
            memory.delete(int(cid))
            return self.send({"ok": True})
        query("DELETE FROM messages WHERE chat_id=?", (cid,))
        query("DELETE FROM chats WHERE id=?", (cid,))
        self.send({"ok": True})

    def do_POST(self):
        if not self.allowed() or self.path not in ("/api/chat", "/api/memories"):
            return self.send({"error": "forbidden"}, status=403)
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/memories":
            fact = req.get("content", "").strip()
            if fact:
                memory.add(fact, "preference")  # hand-added facts are always sent
            return self.send({"ok": True})
        cid, model, text = req.get("chat_id"), req["model"], req["message"]
        if not cid:
            _, cid = query("INSERT INTO chats(title) VALUES(?)", (text[:60],))
        query("INSERT INTO messages(chat_id, role, content) VALUES(?,?,?)", (cid, "user", text))
        body = {"model": model, "stream": True, "think": bool(req.get("think")),
                "keep_alive": "30m",  # avoid reloading after short breaks
                "options": {"num_ctx": memory.NUM_CTX}}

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
                count = context.compact(cid, model)
                notify({"compacted": count, "summary": context.summary_of(cid)[0],
                        "context": {"used": context.estimate(context.build(cid, [])),
                                    "limit": memory.NUM_CTX, "estimated": True}})
            except Exception as e:
                print("Summarising failed:", e)
                notify({"warning": f"Summarising failed: {e}"})

        try:
            emit({"chat_id": cid})
            emit({"status": "Searching memory…"})
            used_memories = memory.retrieve(text)
            emit({"memories_used": [m["content"] for m in used_memories]})
            if memory.embed_error:
                emit({"warning": memory.embed_error})
            body["messages"] = context.build(cid, used_memories)
            # A chat that is already too long is summarised before replying.
            if context.needs_compaction(cid, context.estimate(body["messages"])):
                compact()
                body["messages"] = context.build(cid, used_memories)
            if context.estimate(body["messages"]) > context.COMPACT_AT * memory.NUM_CTX:
                emit({"warning": "This is close to or over the context limit; "
                                 "the model may not see all of it."})
            emit({"status": "Waiting for the model (loading it can take a while)…"})
            request = urllib.request.Request(f"{OLLAMA}/api/chat", json.dumps(body).encode(),
                                             {"Content-Type": "application/json"})
            if body["think"]:  # some models reject think=true
                show = urllib.request.Request(f"{OLLAMA}/api/show",
                                              json.dumps({"model": model}).encode())
                with urllib.request.urlopen(show, timeout=30) as r:
                    body["think"] = "thinking" in json.load(r).get("capabilities", [])
                request.data = json.dumps(body).encode()
            with urllib.request.urlopen(request) as r:
                for line in r:
                    part = json.loads(line)
                    if "error" in part:
                        emit({"error": part["error"]})
                        break
                    msg = part.get("message", {})
                    content += msg.get("content", "")
                    thinking += msg.get("thinking", "")
                    if part.get("done"):
                        used = part.get("prompt_eval_count", 0) + part.get("eval_count", 0)
                    if part.get("done") and part.get("eval_duration"):
                        speed = part["eval_count"] / (part["eval_duration"] / 1e9)
                        stats = f"{part['eval_count']} tokens, {speed:.1f} tok/s"
                    emit({"content": msg.get("content", ""), "thinking": msg.get("thinking", ""),
                          "stats": stats})
            if not content and not thinking:
                emit({"error": "Ollama returned an empty reply"})
        except BrowserGone:
            pass  # browser pressed Stop or closed the tab
        except Exception as e:
            detail = (e.read().decode(errors="replace")
                      if isinstance(e, urllib.error.HTTPError) else "")
            error = f"{type(e).__name__}: {e} {detail}"
            print("Chat failed:", error)
            try:
                emit({"error": error})
            except BrowserGone:
                pass
        finally:
            if content or thinking:
                query("INSERT INTO messages(chat_id, role, content, thinking, model, stats)"
                      " VALUES(?,?,?,?,?,?)", (cid, "assistant", content, thinking, model, stats))
            # After the reply, so it doesn't delay it.
            used = used or context.estimate(context.build(cid, []))
            notify({"context": {"used": used, "limit": memory.NUM_CTX}})
            notify({"status": "Updating memory…"})
            notify({"memory_changes": memory.learn(text, model, cid)})
            if context.needs_compaction(cid, used):
                compact()
            notify({"status": ""})


if __name__ == "__main__":
    init_db()
    print(f"Chat UI: http://{HOST}:{PORT}  (Ctrl+C to stop)")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
