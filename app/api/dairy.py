"""Calculated views: Today, farmer slips, monthly report, branch ledger, rates."""
from __future__ import annotations

from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import get_current_user
from app.models.database import Branch, Farmer, FarmerRate, UserAccount
from app.models.schemas import ConfirmRatesRequest, RateChangeRequest
from app.services.branches import branch_ledger
from app.services.common import PriceBook, month_bounds
from app.services.days import today as today_view
from app.services.expenses import ensure_recurring_expenses
from app.services.pay import farmer_statement, month_is_paid, suggested_rates
from app.services.reports import month_report

router = APIRouter(tags=["dairy"], dependencies=[Depends(get_current_user)])

Month = Query(..., ge=1, le=12)
Year = Query(..., ge=2020, le=2100)
EAST_AFRICA = timezone(timedelta(hours=3))


def kenya_today() -> date:
    return datetime.now(EAST_AFRICA).date()


def _farmer(db: Session, farmer_id: str) -> Farmer:
    farmer = db.get(Farmer, farmer_id)
    if farmer is None or farmer.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Farmer not found.")
    return farmer


@router.get("/today")
def get_today(day: date | None = None, db: Session = Depends(get_db)) -> dict:
    day = day or kenya_today()
    ensure_recurring_expenses(db, day.year, day.month)
    return today_view(db, day)


@router.get("/farmers/{farmer_id}/statement")
def get_statement(
    farmer_id: str, year: int = Year, month: int = Month, db: Session = Depends(get_db)
) -> dict:
    return asdict(farmer_statement(db, _farmer(db, farmer_id), year, month))


@router.get("/months/{year}/{month}/statements")
def get_statements(year: int, month: int, db: Session = Depends(get_db)) -> list[dict]:
    prices = PriceBook(db)
    farmers = (
        db.query(Farmer)
        .filter(Farmer.deleted_at.is_(None), Farmer.is_own_supply.is_(False))
        .order_by(Farmer.sort_order, Farmer.name)
        .all()
    )
    out = []
    for farmer in farmers:
        s = farmer_statement(db, farmer, year, month, prices)
        if not (farmer.active or s.total_litres or s.advances_total):
            continue
        out.append(
            {
                "farmer_id": s.farmer_id,
                "farmer_name": s.farmer_name,
                "phone": farmer.phone,
                "total_litres": s.total_litres,
                "gross_amount": s.gross_amount,
                "advances_total": s.advances_total,
                "brought_forward": s.brought_forward,
                "amount_to_pay": s.amount_to_pay,
                "carried_forward": s.carried_forward,
                "missing_rate_days": len(s.missing_rate_days),
                "paid": s.paid,
            }
        )
    return out


@router.get("/months/{year}/{month}/report")
def get_report(year: int, month: int, db: Session = Depends(get_db)) -> dict:
    ensure_recurring_expenses(db, year, month)
    return month_report(db, year, month)


@router.get("/branches/{branch_id}/ledger")
def get_ledger(branch_id: str, start: date, end: date, db: Session = Depends(get_db)) -> dict:
    branch = db.get(Branch, branch_id)
    if branch is None or branch.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Branch not found.")
    if end < start or (end - start).days > 92:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Choose up to 3 months.")
    ledger = branch_ledger(db, branch, start, end)
    return {
        "branch_id": ledger.branch_id,
        "name": ledger.branch_name,
        "days": [asdict(r) for r in ledger.days],
        "totals": ledger.totals(),
    }


@router.get("/months/{year}/{month}/rates")
def get_rates(year: int, month: int, db: Session = Depends(get_db)) -> list[dict]:
    return suggested_rates(db, year, month)


@router.post("/months/{year}/{month}/rates")
def confirm_rates(
    year: int, month: int, body: ConfirmRatesRequest, db: Session = Depends(get_db)
) -> list[dict]:
    """"Confirm rates" on the 1st: one rate per farmer for the whole month."""
    start, _ = month_bounds(year, month)
    for entry in body.rates:
        _farmer(db, entry.farmer_id)
        if month_is_paid(db, entry.farmer_id, start):
            raise HTTPException(status.HTTP_409_CONFLICT, "This month is already paid.")
        _set_rate(db, entry.farmer_id, start, entry.rate_per_litre)
    db.commit()
    return suggested_rates(db, year, month)


@router.post("/farmers/{farmer_id}/rate-change")
def change_rate(farmer_id: str, body: RateChangeRequest, db: Session = Depends(get_db)) -> dict:
    """A mid-month change: the new rate is paid from ``effective_from`` on."""
    _farmer(db, farmer_id)
    if month_is_paid(db, farmer_id, body.effective_from):
        raise HTTPException(status.HTTP_409_CONFLICT, "This month is already paid.")
    rate = _set_rate(db, farmer_id, body.effective_from, body.rate_per_litre)
    db.commit()
    return {"id": rate.id, "effective_from": rate.effective_from, "rate_per_litre": rate.rate_per_litre}


def _set_rate(db: Session, farmer_id: str, day: date, amount) -> FarmerRate:
    rate = (
        db.query(FarmerRate)
        .filter(FarmerRate.farmer_id == farmer_id, FarmerRate.effective_from == day)
        .first()
    )
    if rate is None:
        rate = FarmerRate(farmer_id=farmer_id, effective_from=day, rate_per_litre=amount)
        db.add(rate)
    else:
        rate.rate_per_litre = amount
        rate.deleted_at = None
    db.flush()
    return rate
