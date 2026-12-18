"""User credentials, session lookup and source group authorization."""
import hashlib
import hmac
import json
import secrets
import sqlite3
import time

from .service import Problem, encoded, uid


_PASSWORD_SCHEME = "pbkdf2_sha256"
_ITERATIONS = 600_000
_ROLES = {"admin", "reviewer", "reader", "agent"}


def digest(token: str) -> str:
    """Only for high-entropy tokens, never passwords."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _derive(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _ITERATIONS)


def _hash_password(password):
    salt = secrets.token_bytes(16)
    key = _derive(password, salt)
    return f"{_PASSWORD_SCHEME}${_ITERATIONS}${salt.hex()}${key.hex()}"


def verify_password(password, stored):
    if not isinstance(password, str) or not isinstance(stored, str):
        return False
    try:
        scheme, rounds, salt, key = stored.split("$")
        if scheme != _PASSWORD_SCHEME or rounds != str(_ITERATIONS):
            return False
        if len(salt) != 32 or len(key) != 64 or len(password) > 256:
            return False
        return hmac.compare_digest(_derive(password, bytes.fromhex(salt)), bytes.fromhex(key))
    except ValueError:
        return False


def _groups(record):
    # SQL projections carry groups_json, public principals carry groups.
    try:
        groups = (json.loads(record["groups_json"]) if "groups_json" in record.keys()
                  else record["groups"])
    except (KeyError, IndexError, TypeError, ValueError, RecursionError):
        return None
    if isinstance(groups, list) and all(isinstance(g, str) and g.strip() for g in groups):
        return groups
    return None


def create_user(db, username, password, role="reader", groups=None):
    if not isinstance(username, str) or not username.strip() or len(username) > 64:
        raise Problem("用户名必须为 1 到 64 个字符。")
    if not isinstance(password, str) or not 12 <= len(password) <= 256:
        raise Problem("密码长度必须为 12 到 256 个字符。")
    if groups is None:
        groups = ["team"]
    if role not in _ROLES or _groups({"groups": groups}) is None:
        raise Problem("角色或用户组无效。")
    key = uid()
    result = db.execute(
        """INSERT INTO users(id,username,password,role,groups_json) VALUES(?,?,?,?,?)
           ON CONFLICT(username) DO NOTHING""",
        (key, username, _hash_password(password), role, encoded(groups)),
    )
    if result.rowcount != 1:
        raise Problem("用户名已存在。", 409)
    return key


def principal(row):
    if row is None or row["role"] not in _ROLES:
        raise Problem("身份已失效。", 401)
    return {"id": row["id"], "username": row["username"], "role": row["role"],
            "groups": _groups(row) or []}


def session_user(store, token=None, *, api_key=None):
    """Look up a single credential and reload role and groups on each request."""
    if (api_key is None) == (token is None):
        return None
    value = api_key if api_key is not None else token
    if not isinstance(value, str) or not value.strip():
        return None
    if api_key is not None:
        row = store.one(
            "SELECT id,username,role,groups_json FROM users WHERE api_hash=?",
            (digest(api_key),),
        )
    else:
        row = store.one(
            """SELECT u.id,u.username,u.role,u.groups_json
               FROM sessions s JOIN users u ON u.id=s.user_id
               WHERE s.token_hash=? AND s.expires>?""",
            (digest(token), time.time()),
        )
    return principal(row) if row else None


def can_read(actor, source):
    """All roles require a group match. Callers check enabled for content access.

    Administrative policy views also use this check for paused sources.
    """
    if not isinstance(actor, (dict, sqlite3.Row)) or not isinstance(source, (dict, sqlite3.Row)):
        return False
    memberships = _groups(actor)
    allowed = _groups(source)
    return bool(memberships and allowed and not set(memberships).isdisjoint(allowed))
