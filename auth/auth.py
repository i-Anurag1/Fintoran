"""
Authentication & Session Tokens
===============================
Multi-user bcrypt auth with sliding-window brute-force rate limiting,
password management, account deletion, and HMAC-signed bearer tokens.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time

import bcrypt

from database import db

USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{3,32}$")
MIN_PASSWORD_LENGTH = 8
MAX_LOGIN_ATTEMPTS = int(os.getenv("MAX_LOGIN_ATTEMPTS", "8"))
LOGIN_WINDOW_SECONDS = int(os.getenv("LOGIN_WINDOW_SECONDS", "300"))
TOKEN_TTL_SECONDS = int(os.getenv("SESSION_TOKEN_TTL_SECONDS", "86400"))

_RUNTIME_SECRET = os.getenv("APP_SECRET_KEY", "").strip() or secrets.token_hex(32)
_login_attempts: dict[str, list[float]] = {}
_rate_lock = threading.Lock()


def _signing_key() -> bytes:
    return (os.getenv("APP_SECRET_KEY", "").strip() or _RUNTIME_SECRET).encode("utf-8")


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def validate_credentials(username: str, password: str) -> str | None:
    """Returns an error message if invalid, else None."""
    if not USERNAME_RE.match((username or "").strip()):
        return "Username must be 3-32 characters: letters, numbers, '.', '_', '-' only."
    if not password or len(password) < MIN_PASSWORD_LENGTH:
        return f"Password must be at least {MIN_PASSWORD_LENGTH} characters."
    return None


def _is_rate_limited(username: str) -> bool:
    key = username.lower()
    now = time.monotonic()
    with _rate_lock:
        recent = [t for t in _login_attempts.get(key, []) if now - t < LOGIN_WINDOW_SECONDS]
        _login_attempts[key] = recent
        return len(recent) >= MAX_LOGIN_ATTEMPTS


def _record_failed_attempt(username: str) -> None:
    key = username.lower()
    now = time.monotonic()
    with _rate_lock:
        recent = [t for t in _login_attempts.get(key, []) if now - t < LOGIN_WINDOW_SECONDS]
        recent.append(now)
        _login_attempts[key] = recent


def _clear_attempts(username: str) -> None:
    with _rate_lock:
        _login_attempts.pop(username.lower(), None)


def create_session_token(user: dict, ttl_seconds: int = TOKEN_TTL_SECONDS) -> str:
    payload = {
        "uid": int(user["id"]),
        "username": str(user["username"]),
        "exp": int(time.time()) + ttl_seconds,
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(_signing_key(), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def verify_session_token(token: str) -> dict | None:
    try:
        b64, sig = (token or "").split(".", 1)
        expected = hmac.new(_signing_key(), b64.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        padded = b64 + "=" * (-len(b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        return {"id": int(payload["uid"]), "username": str(payload["username"])}
    except Exception:
        return None


def signup(username: str, password: str) -> dict:
    """Creates a new user. Returns {"success": bool, "message": str, "user": dict|None}."""
    username = (username or "").strip()
    error = validate_credentials(username, password)
    if error:
        return {"success": False, "message": error, "user": None}

    password_hash = hash_password(password)
    try:
        user_id = db.create_user(username, password_hash)
    except sqlite3.IntegrityError:
        return {"success": False, "message": "That username is already taken.", "user": None}

    user_dict = {"id": user_id, "username": username}
    return {
        "success": True,
        "message": "Account created.",
        "user": user_dict,
        "token": create_session_token(user_dict),
    }


def login(username: str, password: str) -> dict:
    """Verifies credentials with brute-force rate limiting."""
    username = (username or "").strip()
    if not username:
        return {"success": False, "message": "Invalid username or password.", "user": None}
    if _is_rate_limited(username):
        return {
            "success": False,
            "message": "Too many failed login attempts. Please wait a few minutes and try again.",
            "user": None,
        }

    user = db.get_user_by_username(username)
    if not user or not verify_password(password, user["password_hash"]):
        _record_failed_attempt(username)
        return {"success": False, "message": "Invalid username or password.", "user": None}

    _clear_attempts(username)
    user_dict = {"id": user["id"], "username": user["username"]}
    db.log_audit(user["id"], "user_login", "user", str(user["id"]))
    return {
        "success": True,
        "message": "Logged in.",
        "user": user_dict,
        "token": create_session_token(user_dict),
    }


def change_password(user_id: int, current_password: str, new_password: str) -> dict:
    if not new_password or len(new_password) < MIN_PASSWORD_LENGTH:
        return {"success": False, "message": f"New password must be at least {MIN_PASSWORD_LENGTH} characters."}
    user = db.get_user_by_id(user_id)
    if not user or not verify_password(current_password, user["password_hash"]):
        return {"success": False, "message": "Current password is incorrect."}
    db.update_user_password(user_id, hash_password(new_password))
    db.log_audit(user_id, "password_changed", "user", str(user_id))
    return {"success": True, "message": "Password updated."}


def delete_account(user_id: int, password: str) -> dict:
    user = db.get_user_by_id(user_id)
    if not user or not verify_password(password, user["password_hash"]):
        return {"success": False, "message": "Password verification failed."}
    from rag.document_store import reset_user_documents
    from memory.vector_memory import ConversationMemory

    reset_user_documents(user_id)
    try:
        ConversationMemory(user_id).clear()
    except Exception:
        pass
    db.delete_user(user_id)
    return {"success": True, "message": "Account and all associated data deleted."}
