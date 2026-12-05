"""API keys and usage, stored in data/gateway.db. Only key hashes are saved."""
import hashlib
import secrets
import sqlite3
from pathlib import Path

DB = Path(__file__).parent.parent / "data" / "gateway.db"


class Denied(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


def query(sql, args=()):
    con = sqlite3.connect(DB, timeout=10)
    try:
        with con:
            cur = con.execute(sql, args)
            return cur.fetchall(), cur.lastrowid
    finally:
        con.close()


def init():
    DB.parent.mkdir(exist_ok=True)
    query("CREATE TABLE IF NOT EXISTS keys(id INTEGER PRIMARY KEY, name TEXT, hash TEXT UNIQUE,"
          " hint TEXT, created TEXT, expires TEXT, revoked INTEGER DEFAULT 0,"
          " per_minute INTEGER, daily_tokens INTEGER)")
    query("CREATE TABLE IF NOT EXISTS usage(id INTEGER PRIMARY KEY, key_id INTEGER, time TEXT,"
          " model TEXT, prompt_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0)")


def digest(key):
    return hashlib.sha256(key.encode()).hexdigest()


def create(name, days, per_minute, daily_tokens):
    """Return the new key. This is the only time it exists in readable form."""
    key = "llm-" + secrets.token_urlsafe(32)
    query("INSERT INTO keys(name, hash, hint, created, expires, per_minute, daily_tokens)"
          " VALUES(?,?,?,datetime('now'),datetime('now', ?),?,?)",
          (name, digest(key), key[-4:], f"+{days} days", per_minute, daily_tokens))
    return key


def revoke(key_id):
    query("UPDATE keys SET revoked=1 WHERE id=?", (key_id,))


def listing():
    rows, _ = query(
        "SELECT k.id, k.name, k.hint, k.created, k.expires, k.per_minute, k.daily_tokens,"
        " CASE WHEN k.revoked THEN 'revoked' WHEN k.expires <= datetime('now') THEN 'expired'"
        " ELSE 'active' END,"
        " COUNT(u.id), COALESCE(SUM(CASE WHEN u.time > datetime('now','-1 day')"
        " THEN u.prompt_tokens + u.output_tokens END), 0), MAX(u.time)"
        " FROM keys k LEFT JOIN usage u ON u.key_id = k.id GROUP BY k.id ORDER BY k.id DESC")
    names = ("id", "name", "hint", "created", "expires", "per_minute", "daily_tokens",
             "state", "requests", "tokens_today", "last_used")
    return [dict(zip(names, r)) for r in rows]


def report(key_id=None, days=14):
    """Usage by day, by model and recent requests, for one key or all of them."""
    where = "u.time > datetime('now', ?)"
    args = [f"-{days} days"]
    if key_id is not None:
        where += " AND u.key_id = ?"
        args.append(key_id)

    def table(names, sql):
        return [dict(zip(names, r)) for r in query(sql, args)[0]]

    sums = "COUNT(*), SUM(u.prompt_tokens), SUM(u.output_tokens)"
    totals = ("requests", "prompt_tokens", "output_tokens")
    return {
        "days": table(("day", *totals), f"SELECT date(u.time), {sums} FROM usage u"
                      f" WHERE {where} GROUP BY 1 ORDER BY 1 DESC"),
        "models": table(("model", *totals), f"SELECT u.model, {sums} FROM usage u"
                        f" WHERE {where} GROUP BY 1 ORDER BY 2 DESC"),
        "recent": table(("time", "name", "model", "prompt_tokens", "output_tokens"),
                        "SELECT u.time, k.name, u.model, u.prompt_tokens, u.output_tokens"
                        f" FROM usage u JOIN keys k ON k.id = u.key_id WHERE {where}"
                        " ORDER BY u.id DESC LIMIT 50"),
    }


def check(key):
    """Return the key's row (id, per_minute, daily_tokens) if it is valid."""
    rows, _ = query("SELECT id, per_minute, daily_tokens FROM keys WHERE hash=?"
                    " AND revoked=0 AND expires > datetime('now')", (digest(key),))
    if not rows:
        raise Denied(401, "Invalid, expired or revoked API key")
    return rows[0]


def start_request(row, model):
    """Enforce the key's limits and record the request. Returns the usage id."""
    key_id, per_minute, daily_tokens = row
    (recent, ), = query("SELECT COUNT(*) FROM usage WHERE key_id=?"
                        " AND time > datetime('now','-1 minute')", (key_id,))[0]
    if recent >= per_minute:
        raise Denied(429, "Rate limit reached, try again in a minute")
    (used, ), = query("SELECT COALESCE(SUM(prompt_tokens + output_tokens), 0) FROM usage"
                      " WHERE key_id=? AND time > datetime('now','-1 day')", (key_id,))[0]
    if used >= daily_tokens:
        raise Denied(429, "Daily token limit reached")
    return query("INSERT INTO usage(key_id, time, model) VALUES(?,datetime('now'),?)",
                 (key_id, model))[1]


def finish_request(usage_id, prompt_tokens, output_tokens):
    query("UPDATE usage SET prompt_tokens=?, output_tokens=? WHERE id=?",
          (prompt_tokens, output_tokens, usage_id))
