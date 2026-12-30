"""Sign in with phone number and PIN."""
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import (
    get_current_user,
    issue_session,
    login_rate_limiter,
    refresh_session,
    revoke_session,
    verify_pin,
)
from app.models.database import UserAccount
from app.models.schemas import LoginRequest, RefreshRequest, TokenResponse

router = APIRouter(prefix="/auth", tags=["auth"])
_bearer = HTTPBearer(auto_error=False)


def normalize_phone(phone: str) -> str:
    """0712345678, +254712345678 and 254712345678 all become 254712345678."""
    digits = "".join(ch for ch in phone if ch.isdigit())
    if digits.startswith("0") and len(digits) == 10:
        digits = "254" + digits[1:]
    return digits


def _user_payload(user: UserAccount) -> dict:
    return {"id": user.id, "name": user.name, "phone": user.phone}


@router.post("/login", response_model=TokenResponse)
def login(body: LoginRequest, request: Request, db: Session = Depends(get_db)) -> TokenResponse:
    login_rate_limiter.check(request)
    user = db.query(UserAccount).filter(UserAccount.phone == normalize_phone(body.phone)).first()
    if not user or not verify_pin(body.pin, user.pin_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong phone number or PIN.")
    access, refresh, ttl = issue_session(db, user)
    return TokenResponse(
        access_token=access, refresh_token=refresh, expires_in=ttl, user=_user_payload(user)
    )


@router.post("/refresh", response_model=TokenResponse)
def refresh(body: RefreshRequest, db: Session = Depends(get_db)) -> TokenResponse:
    user, access, new_refresh, ttl = refresh_session(db, body.refresh_token)
    return TokenResponse(
        access_token=access, refresh_token=new_refresh, expires_in=ttl, user=_user_payload(user)
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: Session = Depends(get_db),
) -> None:
    if credentials:
        revoke_session(db, credentials.credentials)


@router.get("/me")
def me(user: UserAccount = Depends(get_current_user)) -> dict:
    return _user_payload(user)
