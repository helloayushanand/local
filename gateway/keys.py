"""Users, API keys and usage, stored in data/gateway.db. Only key hashes are saved.

A user owns keys. Disabling a user stops all of their keys at once.
"""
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
    query("CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, uid TEXT UNIQUE, name TEXT,"
          " created TEXT, disabled INTEGER DEFAULT 0)")
    query("CREATE TABLE IF NOT EXISTS keys(id INTEGER PRIMARY KEY, name TEXT, hash TEXT UNIQUE,"
          " hint TEXT, created TEXT, expires TEXT, revoked INTEGER DEFAULT 0,"
          " per_minute INTEGER, daily_tokens INTEGER)")
    query("CREATE TABLE IF NOT EXISTS usage(id INTEGER PRIMARY KEY, key_id INTEGER, time TEXT,"
          " model TEXT, prompt_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0)")
    if "user_id" not in {row[1] for row in query("PRAGMA table_info(keys)")[0]}:
        query("ALTER TABLE keys ADD COLUMN user_id INTEGER")
    # Keys made before users existed: one user per key name. Their labels stay as they were.
    for (name,) in query("SELECT MIN(name) FROM keys WHERE user_id IS NULL"
                         " GROUP BY lower(name)")[0]:
        user_id = create_user(name)
        query("UPDATE keys SET user_id=? WHERE user_id IS NULL AND lower(name)=lower(?)",
              (user_id, name))


def digest(key):
    return hashlib.sha256(key.encode()).hexdigest()


# ---- users ----

def create_user(name):
    """Return the new user's id. The uid is the stable identity the chat UI uses."""
    return query("INSERT INTO users(uid, name, created) VALUES(?,?,datetime('now'))",
                 ("u_" + secrets.token_hex(8), name))[1]


def find_user(name):
    rows, _ = query("SELECT id FROM users WHERE lower(name)=lower(?)", (name,))
    return rows[0][0] if rows else None


def get_user(user_id):
    rows, _ = query("SELECT id, name, disabled FROM users WHERE id=?", (user_id,))
    return dict(zip(("id", "name", "disabled"), rows[0])) if rows else None


def set_disabled(user_id, disabled):
    query("UPDATE users SET disabled=? WHERE id=?", (int(disabled), user_id))


def users():
    rows, _ = query(
        "SELECT us.id, us.name, us.created, us.disabled,"
        " (SELECT COUNT(*) FROM keys k WHERE k.user_id = us.id AND k.revoked = 0"
        "  AND k.expires > datetime('now')),"
        " COUNT(u.id),"
        " COALESCE(SUM(CASE WHEN u.time > datetime('now','-1 day')"
        "  THEN u.prompt_tokens + u.output_tokens END), 0), MAX(u.time)"
        " FROM users us LEFT JOIN keys k2 ON k2.user_id = us.id"
        " LEFT JOIN usage u ON u.key_id = k2.id GROUP BY us.id ORDER BY us.id DESC")
    names = ("id", "name", "created", "disabled", "active_keys", "requests",
             "tokens_today", "last_used")
    return [dict(zip(names, r)) for r in rows]


# ---- keys ----

def create(user_id, label, days, per_minute, daily_tokens):
    """Return the new key. This is the only time it exists in readable form."""
    key = "llm-" + secrets.token_urlsafe(32)
    query("INSERT INTO keys(user_id, name, hash, hint, created, expires, per_minute, daily_tokens)"
          " VALUES(?,?,?,?,datetime('now'),datetime('now', ?),?,?)",
          (user_id, label, digest(key), key[-4:], f"+{days} days", per_minute, daily_tokens))
    return key


def revoke(key_id):
    query("UPDATE keys SET revoked=1 WHERE id=?", (key_id,))


def listing():
    rows, _ = query(
        "SELECT k.id, us.name, k.name, k.hint, k.created, k.expires, k.per_minute, k.daily_tokens,"
        " CASE WHEN us.disabled THEN 'user disabled' WHEN k.revoked THEN 'revoked'"
        " WHEN k.expires <= datetime('now') THEN 'expired' ELSE 'active' END,"
        " COUNT(u.id), COALESCE(SUM(CASE WHEN u.time > datetime('now','-1 day')"
        " THEN u.prompt_tokens + u.output_tokens END), 0), MAX(u.time)"
        " FROM keys k JOIN users us ON us.id = k.user_id LEFT JOIN usage u ON u.key_id = k.id"
        " GROUP BY k.id ORDER BY k.id DESC")
    names = ("id", "user", "label", "hint", "created", "expires", "per_minute", "daily_tokens",
             "state", "requests", "tokens_today", "last_used")
    return [dict(zip(names, r)) for r in rows]


def report(key_id=None, days=14, user_id=None):
    """Usage by day, by model and recent requests, for one key, one user or everything."""
    where = "u.time > datetime('now', ?)"
    args = [f"-{days} days"]
    if key_id is not None:
        where += " AND u.key_id = ?"
        args.append(key_id)
    if user_id is not None:
        where += " AND u.key_id IN (SELECT id FROM keys WHERE user_id = ?)"
        args.append(user_id)

    def table(names, sql):
        return [dict(zip(names, r)) for r in query(sql, args)[0]]

    sums = "COUNT(*), SUM(u.prompt_tokens), SUM(u.output_tokens)"
    totals = ("requests", "prompt_tokens", "output_tokens")
    return {
        "days": table(("day", *totals), f"SELECT date(u.time), {sums} FROM usage u"
                      f" WHERE {where} GROUP BY 1 ORDER BY 1 DESC"),
        "models": table(("model", *totals), f"SELECT u.model, {sums} FROM usage u"
                        f" WHERE {where} GROUP BY 1 ORDER BY 2 DESC"),
        "recent": table(("time", "user", "key", "model", "prompt_tokens", "output_tokens"),
                        "SELECT u.time, us.name, k.name, u.model, u.prompt_tokens, u.output_tokens"
                        " FROM usage u JOIN keys k ON k.id = u.key_id"
                        f" JOIN users us ON us.id = k.user_id WHERE {where}"
                        " ORDER BY u.id DESC LIMIT 50"),
    }


# ---- checking a request ----

def check(key):
    """Return the key's details as a dict if it is valid and its user is not disabled."""
    rows, _ = query(
        "SELECT k.id, k.per_minute, k.daily_tokens, k.expires, us.uid, us.name FROM keys k"
        " JOIN users us ON us.id = k.user_id"
        " WHERE k.hash=? AND k.revoked=0 AND us.disabled=0 AND k.expires > datetime('now')",
        (digest(key),))
    if not rows:
        raise Denied(401, "Invalid, expired or revoked API key")
    return dict(zip(("id", "per_minute", "daily_tokens", "expires", "uid", "user"), rows[0]))


def tokens_today(key_id):
    (used, ), = query("SELECT COALESCE(SUM(prompt_tokens + output_tokens), 0) FROM usage"
                      " WHERE key_id=? AND time > datetime('now','-1 day')", (key_id,))[0]
    return used


def status(row):
    return {"per_minute": row["per_minute"], "daily_tokens": row["daily_tokens"],
            "tokens_today": tokens_today(row["id"]), "expires": row["expires"]}


def start_request(row, model):
    """Enforce the key's limits and record the request. Returns the usage id."""
    (recent, ), = query("SELECT COUNT(*) FROM usage WHERE key_id=?"
                        " AND time > datetime('now','-1 minute')", (row["id"],))[0]
    if recent >= row["per_minute"]:
        raise Denied(429, "Rate limit reached, try again in a minute")
    if tokens_today(row["id"]) >= row["daily_tokens"]:
        raise Denied(429, "Daily token limit reached")
    return query("INSERT INTO usage(key_id, time, model) VALUES(?,datetime('now'),?)",
                 (row["id"], model))[1]


def finish_request(usage_id, prompt_tokens, output_tokens):
    query("UPDATE usage SET prompt_tokens=?, output_tokens=? WHERE id=?",
          (prompt_tokens, output_tokens, usage_id))
