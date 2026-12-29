"""Panel login: one admin password (only its scrypt hash lives in .env, with ":" separators so Docker Compose does not read "$" as a variable) and server-side sessions."""

import base64
import hashlib
import hmac
import secrets
from datetime import timedelta

from app.config import get_settings
from app.db.models import AdminSession, utcnow
from app.db.session import Database

_N, _R, _P = 2**14, 8, 1


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P)
    return f"scrypt:{_N}:{_R}:{_P}:{base64.b64encode(salt).decode()}:{base64.b64encode(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, digest = stored.split(":")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(digest)
        actual = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(database: Database) -> str:
    token = secrets.token_urlsafe(32)
    with database.write() as session:
        session.add(
            AdminSession(
                token_hash=_token_hash(token),
                expires_at=utcnow() + timedelta(hours=get_settings().admin_session_hours),
            )
        )
    return token


def is_admin(database: Database, token: str | None) -> bool:
    if not token:
        return False
    with database.read() as session:
        found = session.get(AdminSession, _token_hash(token))
        return found is not None and found.expires_at > utcnow()


def end_session(database: Database, token: str | None) -> None:
    if not token:
        return
    with database.write() as session:
        if found := session.get(AdminSession, _token_hash(token)):
            session.delete(found)
