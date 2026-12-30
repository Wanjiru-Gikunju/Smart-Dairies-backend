"""Offline sync: the phone pushes what Margaret entered and pulls what changed.

Push is idempotent: sending the same record twice saves it once. A record
the phone made again with a new id for the same slot (same farmer, day and
session, for example) updates the existing one, and the server tells the
phone which id to keep. Deletes are soft (``deleted_at``) so they sync too.
Entries in a month that is already paid for a farmer are refused.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from fastapi import APIRouter, Depends, Query
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import get_current_user
from app.models.database import UserAccount
from app.models.schemas import (
    SYNC_TABLES,
    Change,
    ChangeResult,
    PullResponse,
    PushRequest,
    PushResponse,
)
from app.services.pay import month_is_paid

router = APIRouter(prefix="/sync", tags=["sync"])

PULL_LIMIT_PER_TABLE = 5000
_TABLE_ORDER = {name: i for i, name in enumerate(SYNC_TABLES)}
_LOCKED_BY_PAYMENT = {"collections": "day", "advances": "day", "farmer_rates": "effective_from"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def serialize(row) -> dict:
    out = {}
    for column in row.__table__.columns:
        value = getattr(row, column.name)
        if isinstance(value, Decimal):
            value = str(value)
        elif isinstance(value, (date, datetime)):
            value = value.isoformat()
        out[column.name] = value
    return out


def _locked(db: Session, table: str, record: dict, existing) -> str | None:
    field = _LOCKED_BY_PAYMENT.get(table)
    if not field:
        return None
    for source in (record, serialize(existing) if existing is not None else None):
        if not source:
            continue
        day = source.get(field)
        day = date.fromisoformat(day) if isinstance(day, str) else day
        if day and month_is_paid(db, source["farmer_id"], day):
            return "This month is already paid for this farmer, so it can no longer be changed."
    return None


def _apply(db: Session, change: Change) -> ChangeResult:
    if change.table not in SYNC_TABLES:
        return ChangeResult(table=change.table, id=change.id, status="rejected", error="Unknown table.")
    model, shape, natural_key = SYNC_TABLES[change.table]
    existing = db.get(model, change.id)

    if change.op == "delete":
        if existing is None:
            return ChangeResult(table=change.table, id=change.id, status="deleted")
        error = _locked(db, change.table, {}, existing)
        if error:
            return ChangeResult(table=change.table, id=change.id, status="rejected", error=error)
        existing.deleted_at = _now()
        existing.updated_at = _now()
        return ChangeResult(table=change.table, id=change.id, status="deleted")

    try:
        record = shape.model_validate({**(change.data or {}), "id": change.id})
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first["loc"])
        return ChangeResult(
            table=change.table, id=change.id, status="rejected", error=f"{where}: {first['msg']}"
        )
    values = record.model_dump(exclude={"id"})

    server_id = None
    if existing is None and natural_key:
        match = db.query(model).filter(*(getattr(model, k) == values[k] for k in natural_key)).first()
        if match is not None:
            existing, server_id = match, match.id

    error = _locked(db, change.table, values, existing)
    if error:
        return ChangeResult(table=change.table, id=change.id, status="rejected", error=error)

    if existing is None:
        db.add(model(id=change.id, **values))
    else:
        for key, value in values.items():
            setattr(existing, key, value)
        existing.deleted_at = None
        existing.updated_at = _now()
    return ChangeResult(
        table=change.table,
        id=change.id,
        status="saved",
        server_id=server_id if server_id and server_id != change.id else None,
    )


@router.post("/push", response_model=PushResponse)
def push(
    body: PushRequest,
    db: Session = Depends(get_db),
    _: UserAccount = Depends(get_current_user),
) -> PushResponse:
    # Parents before children (farmers before collections, and so on).
    ordered = sorted(body.changes, key=lambda c: _TABLE_ORDER.get(c.table, len(_TABLE_ORDER)))
    results = []
    for change in ordered:
        savepoint = db.begin_nested()
        try:
            result = _apply(db, change)
            db.flush()
            savepoint.commit()
        except IntegrityError:
            savepoint.rollback()
            result = ChangeResult(
                table=change.table,
                id=change.id,
                status="rejected",
                error="This entry clashes with another one or points to something missing.",
            )
        results.append(result)
    db.commit()
    return PushResponse(results=results, server_time=_now())


@router.get("/pull", response_model=PullResponse)
def pull(
    since: datetime | None = Query(None, description="server_time from the last pull"),
    db: Session = Depends(get_db),
    _: UserAccount = Depends(get_current_user),
) -> PullResponse:
    started = _now()
    changes: dict[str, list[dict]] = {}
    cursor = started
    more = False
    for table, (model, _shape, _key) in SYNC_TABLES.items():
        query = db.query(model)
        if since is not None:
            query = query.filter(model.updated_at >= since)
        rows = query.order_by(model.updated_at).limit(PULL_LIMIT_PER_TABLE + 1).all()
        if len(rows) > PULL_LIMIT_PER_TABLE:
            rows = rows[:PULL_LIMIT_PER_TABLE]
            more = True
            cursor = min(cursor, rows[-1].updated_at)
        changes[table] = [serialize(r) for r in rows]
    return PullResponse(changes=changes, server_time=cursor, more=more)
