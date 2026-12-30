"""Sign-in and session helpers.

As in Lishe Poa, sessions use opaque random bearer tokens, and only their
SHA-256 hashes are stored, so a database backup cannot be replayed as a login.
Margaret signs in with her phone number and a PIN. Sessions last long (refresh
tokens rotate on use) so she is not asked to sign in again every day.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models.database import UserAccount, UserSession

ACCESS_TOKEN_TTL = timedelta(hours=12)
REFRESH_TOKEN_TTL = timedelta(days=180)
PIN_HASH_ITERATIONS = 310_000
_bearer_scheme = HTTPBearer(auto_error=False)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _token_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def hash_pin(pin: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, PIN_HASH_ITERATIONS)
    return f"pbkdf2_sha256${PIN_HASH_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_pin(pin: str, stored: str | None) -> bool:
    if not stored:
        return False
    try:
        algorithm, iterations, salt_hex, digest_hex = stored.split("$")
    except ValueError:
        return False
    if algorithm != "pbkdf2_sha256":
        return False
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt_hex), int(iterations))
    return hmac.compare_digest(digest.hex(), digest_hex)


def issue_session(db: Session, user: UserAccount) -> tuple[str, str, int]:
    access_token = secrets.token_urlsafe(32)
    refresh_token = secrets.token_urlsafe(32)
    now = utc_now()
    db.add(
        UserSession(
            user_id=user.id,
            access_token_hash=_token_hash(access_token),
            refresh_token_hash=_token_hash(refresh_token),
            access_expires_at=now + ACCESS_TOKEN_TTL,
            refresh_expires_at=now + REFRESH_TOKEN_TTL,
        )
    )
    db.commit()
    return access_token, refresh_token, int(ACCESS_TOKEN_TTL.total_seconds())


def refresh_session(db: Session, refresh_token: str) -> tuple[UserAccount, str, str, int]:
    session = (
        db.query(UserSession)
        .filter(UserSession.refresh_token_hash == _token_hash(refresh_token))
        .first()
    )
    if not session or session.revoked_at or _aware(session.refresh_expires_at) <= utc_now():
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Please sign in again.")
    session.revoked_at = utc_now()
    db.commit()
    access, refresh, ttl = issue_session(db, session.user)
    return session.user, access, refresh, ttl


def revoke_session(db: Session, access_token: str) -> None:
    session = (
        db.query(UserSession)
        .filter(UserSession.access_token_hash == _token_hash(access_token))
        .first()
    )
    if session and not session.revoked_at:
        session.revoked_at = utc_now()
        db.commit()


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    db: Session = Depends(get_db),
) -> UserAccount:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sign in required.")
    session = (
        db.query(UserSession)
        .filter(UserSession.access_token_hash == _token_hash(credentials.credentials))
        .first()
    )
    if not session or session.revoked_at or _aware(session.access_expires_at) <= utc_now():
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Session expired.")
    return session.user


class LoginRateLimiter:
    """Allows a few PIN attempts per client per window (in-process, single worker)."""

    def __init__(self, attempts: int = 5, window_seconds: int = 300):
        self.attempts = attempts
        self.window = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, request: Request) -> None:
        key = request.client.host if request.client else "unknown"
        now = time.monotonic()
        hits = self._hits[key]
        while hits and now - hits[0] > self.window:
            hits.popleft()
        if len(hits) >= self.attempts:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS, "Too many tries. Wait 5 minutes and try again."
            )
        hits.append(now)

    def reset(self) -> None:
        self._hits.clear()


login_rate_limiter = LoginRateLimiter()
