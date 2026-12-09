"""Context management: keep a chat inside the window with a rolling summary."""
import backend

COMPACT_AT = 0.7  # summarise when this share of the window is used
KEEP_RECENT = 4  # newest messages always sent word for word
SUMMARY_TOKENS = 700
PROMPT = """Update the running summary of a conversation so it can be continued later.
Keep goals, decisions, facts, names, numbers, important code details and open questions.
Be concise: under 400 words. Reply with the summary only.

Current summary:
{summary}

Newer messages:
{messages}"""

query = None  # set by init()


def init(db_query):
    global query
    query = db_query
    have = {row[1] for row in query("PRAGMA table_info(chats)")[0]}
    for column, kind in (("summary", "TEXT DEFAULT ''"), ("summary_upto", "INTEGER DEFAULT 0")):
        if column not in have:
            query(f"ALTER TABLE chats ADD COLUMN {column} {kind}")


def summary_of(chat_id):
    rows, _ = query("SELECT summary, summary_upto FROM chats WHERE id=?", (chat_id,))
    return (rows[0][0] or "", rows[0][1] or 0) if rows else ("", 0)


def unsummarised(chat_id):
    return query("SELECT id, role, content FROM messages WHERE chat_id=? AND id>? ORDER BY id",
                 (chat_id, summary_of(chat_id)[1]))[0]


def build(chat_id, memories):
    """What the model receives: one system message (memories, summary), then recent turns."""
    system = []
    if memories:
        system.append("What you remember about the user. Use only when relevant.\n"
                      + "\n".join(f"- {m['content']}" for m in memories))
    summary = summary_of(chat_id)[0]
    if summary:
        system.append("Summary of the earlier part of this conversation:\n" + summary)
    messages = [{"role": r, "content": c} for _, r, c in unsummarised(chat_id)]
    if system:
        messages.insert(0, {"role": "system", "content": "\n\n".join(system)})
    return messages


def estimate(messages):
    """Rough token count (4 characters per token)."""
    return sum(len(m["content"]) for m in messages) // 4


def needs_compaction(chat_id, used, limit):
    return used > COMPACT_AT * limit and len(unsummarised(chat_id)) > KEEP_RECENT


def compact(chat_id, mode, limit):
    """Fold all but the newest messages into the summary. Originals stay in the database.
    Each batch is sized so the prompt, the old summary and the new one fit the window."""
    batch_chars = max(2000, (limit - 1500) * 4 // 2)
    old = unsummarised(chat_id)[:-KEEP_RECENT]
    summary = summary_of(chat_id)[0]
    count = len(old)
    while old:
        batch, size = [], 0
        while old and (not batch or size + len(old[0][2]) <= batch_chars):
            message_id, role, content = old.pop(0)
            batch.append(f"{role}: {content[:batch_chars]}")
            size += len(content)
        reply = backend.chat(mode, [{"role": "user", "content": PROMPT.format(
            summary=summary or "(none)", messages="\n\n".join(batch))}],
            max_tokens=SUMMARY_TOKENS)
        summary = reply.strip()
        if not summary:
            raise ValueError("the model returned an empty summary")
        # Saved per batch, so a later failure keeps the progress made.
        query("UPDATE chats SET summary=?, summary_upto=? WHERE id=?",
              (summary, message_id, chat_id))
    return count
