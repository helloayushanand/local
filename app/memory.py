"""Memory engine: extract facts, reconcile with old ones, retrieve the relevant ones."""
import json
import math
import threading
import urllib.request

# Every chat-model call must use the same value, or Ollama reloads the model.
NUM_CTX = 8192
embed_error = ""  # last embedding failure, shown in the UI

OLLAMA = "http://127.0.0.1:11434"
EMBED_MODEL = "nomic-embed-text"
CORE = ("identity", "preference")  # always sent; other kinds only when relevant
TOP_K = 5
MIN_SCORE = 0.55  # untested starting value
MAX_CORE = 20

KINDS = ["identity", "preference", "project", "other"]
SCHEMA = {
    "type": "object",
    "properties": {"operations": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["add", "update", "delete"]},
            "id": {"type": "integer"},
            "kind": {"type": "string", "enum": KINDS},
            "content": {"type": "string"},
        },
        "required": ["action"],
    }}},
    "required": ["operations"],
}
PROMPT = """You maintain long-term memory about a user. Read their new message and decide what changes.
Save only lasting facts the user states about themselves, their preferences or their projects.
Do not save questions, one-off tasks, small talk, passwords, keys or other secrets.
- add: a new fact (give kind and content)
- update: an existing memory changed (give id, kind and the new content)
- delete: the user says an existing memory is wrong or asks to forget it (give id)
Write each fact as one short sentence starting with "User". Never repeat an existing memory.
Most messages need no change: then return an empty list.

Existing memories:
{existing}

New message:
{message}"""

query = None  # set by init()
lock = threading.Lock()  # one extraction at a time


def init(db_query):
    global query
    query = db_query
    query("CREATE TABLE IF NOT EXISTS memories(id INTEGER PRIMARY KEY, content TEXT)")
    have = {row[1] for row in query("PRAGMA table_info(memories)")[0]}
    for column, kind in (("kind", "TEXT DEFAULT 'other'"), ("embedding", "TEXT"),
                         ("source_chat", "INTEGER"), ("created", "TEXT"),
                         ("active", "INTEGER DEFAULT 1"), ("replaces", "INTEGER")):
        if column not in have:
            query(f"ALTER TABLE memories ADD COLUMN {column} {kind}")


def api(path, body):
    request = urllib.request.Request(OLLAMA + path, json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=300) as r:
        return json.load(r)


def embed(text, prefix):
    """Return a vector, or None if the embedding model is unavailable."""
    global embed_error
    try:
        vector = api("/api/embed", {"model": EMBED_MODEL, "input": f"{prefix}: {text}",
                                    "keep_alive": "30m"})["embeddings"][0]
        embed_error = ""
        return vector
    except Exception as e:
        embed_error = f"Embedding failed (run: ollama pull {EMBED_MODEL}): {e}"
        print(embed_error)
        return None


def cosine(a, b):
    norm = math.hypot(*a) * math.hypot(*b)
    return sum(x * y for x, y in zip(a, b)) / norm if norm else 0.0


def items():
    rows, _ = query("SELECT id, kind, content FROM memories WHERE active=1 ORDER BY id")
    return [{"id": i, "kind": k, "content": c} for i, k, c in rows]


def add(content, kind="other", source_chat=None, replaces=None):
    vector = embed(content, "search_document")
    query("INSERT INTO memories(content, kind, embedding, source_chat, created, replaces)"
          " VALUES(?,?,?,?,datetime('now'),?)",
          (content, kind, json.dumps(vector) if vector else None, source_chat, replaces))


def delete(memory_id):
    """User-requested delete: remove the memory and its older versions for good."""
    while memory_id is not None:
        rows, _ = query("SELECT replaces FROM memories WHERE id=?", (memory_id,))
        query("DELETE FROM memories WHERE id=?", (memory_id,))
        memory_id = rows[0][0] if rows else None


def retrieve(text):
    """Core memories plus the others most similar to the text."""
    rows, _ = query("SELECT id, kind, content, embedding FROM memories"
                    " WHERE active=1 ORDER BY id DESC")
    if not rows:
        return []
    core = [r for r in rows if r[1] in CORE][:MAX_CORE]
    rest = [r for r in rows if r[1] not in CORE]
    vector = embed(text, "search_query") if rest else None
    if vector:
        scored = []
        for r in rest:
            stored = json.loads(r[3]) if r[3] else embed(r[2], "search_document")
            if stored and not r[3]:  # fill in memories saved without a vector
                query("UPDATE memories SET embedding=? WHERE id=?", (json.dumps(stored), r[0]))
            if stored:
                scored.append((cosine(vector, stored), r))
        scored.sort(key=lambda s: s[0], reverse=True)
        rest = [r for score, r in scored[:TOP_K] if score >= MIN_SCORE]
    else:
        rest = rest[:TOP_K]  # no embeddings: newest ones
    return [{"id": r[0], "kind": r[1], "content": r[2]} for r in core + rest]


def learn(message, model, chat_id):
    """Ask the model what to change, apply it, and return a description of the changes."""
    changes = []
    with lock:
        try:
            # Core memories too, so a changed preference updates instead of duplicating.
            known = {m["id"]: m for m in retrieve(message)}
            existing = "\n".join(f"{i}: {m['content']}" for i, m in known.items()) or "(none)"
            reply = api("/api/chat", {
                "model": model, "stream": False, "think": False, "format": SCHEMA,
                "keep_alive": "30m", "options": {"num_ctx": NUM_CTX},
                "messages": [{"role": "user", "content":
                              PROMPT.format(existing=existing, message=message)}]})
            for op in json.loads(reply["message"]["content"])["operations"]:
                action, old = op.get("action"), op.get("id")
                content = (op.get("content") or "").strip()
                kind = op.get("kind") if op.get("kind") in KINDS else "other"
                if action == "add" and content:
                    if content.lower() not in {m["content"].lower() for m in items()}:
                        add(content, kind, chat_id)
                    else:
                        continue
                elif action == "update" and old in known and content:
                    query("UPDATE memories SET active=0 WHERE id=?", (old,))
                    add(content, kind, chat_id, replaces=old)
                elif action == "delete" and old in known:
                    content = known[old]["content"]
                    delete(old)
                else:
                    continue
                changes.append(f"{ {'add': 'Saved', 'update': 'Updated', 'delete': 'Forgot'}[action]}: {content}")
                print("Memory:", changes[-1])
        except Exception as e:
            changes.append(f"Memory extraction failed: {type(e).__name__}: {e}")
            print(changes[-1])
    return changes
