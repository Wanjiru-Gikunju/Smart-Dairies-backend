"""Farmer month statements: what each farmer is owed, as on their slip.

Rates are set once a month (on the 1st). A mid-month change starts on a day
and splits the month into segments, each paid at its own rate. Advances are
taken off. If advances ever exceed the month's pay, the balance is carried
into the next month instead of showing a negative payment.

Gikunju (Margaret's own cows) gets a statement too, valued at the milk selling
price; it is never paid out.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from sqlalchemy.orm import Session

from app.models.database import Advance, Collection, Farmer, FarmerPayment, FarmerRate
from app.services.common import (
    ZERO,
    PriceBook,
    d,
    days_between,
    effective_on,
    money,
    month_bounds,
    previous_month,
)


@dataclass
class DayLine:
    day: date
    morning: Decimal | None
    evening: Decimal | None


@dataclass
class RateSegment:
    start: date
    end: date
    rate: Decimal | None
    litres: Decimal
    amount: Decimal


@dataclass
class FarmerStatement:
    farmer_id: str
    farmer_name: str
    is_own_supply: bool
    year: int
    month: int
    days: list[DayLine]
    morning_litres: Decimal
    evening_litres: Decimal
    total_litres: Decimal
    segments: list[RateSegment]
    gross_amount: Decimal
    advances: list[dict]
    advances_total: Decimal
    brought_forward: Decimal  # advances left over from earlier months
    amount_to_pay: Decimal
    carried_forward: Decimal  # owed back, taken off next month
    missing_rate_days: list[date] = field(default_factory=list)
    paid: dict | None = None


def _rates_for(db: Session, farmer_id: str) -> list[FarmerRate]:
    return (
        db.query(FarmerRate)
        .filter(FarmerRate.farmer_id == farmer_id, FarmerRate.deleted_at.is_(None))
        .order_by(FarmerRate.effective_from)
        .all()
    )


def _first_activity(db: Session, farmer_id: str) -> date | None:
    first_collection = (
        db.query(Collection.day)
        .filter(Collection.farmer_id == farmer_id, Collection.deleted_at.is_(None))
        .order_by(Collection.day)
        .first()
    )
    first_advance = (
        db.query(Advance.day)
        .filter(Advance.farmer_id == farmer_id, Advance.deleted_at.is_(None))
        .order_by(Advance.day)
        .first()
    )
    days = [row[0] for row in (first_collection, first_advance) if row]
    return min(days) if days else None


def farmer_statement(
    db: Session, farmer: Farmer, year: int, month: int, prices: PriceBook | None = None
) -> FarmerStatement:
    prices = prices or PriceBook(db)
    brought_forward = _carry_into(db, farmer, year, month, prices)
    return _statement(db, farmer, year, month, prices, brought_forward)


def _carry_into(db: Session, farmer: Farmer, year: int, month: int, prices: PriceBook) -> Decimal:
    """Balance still owed by the farmer at the start of the given month."""
    if farmer.is_own_supply:
        return ZERO
    first = _first_activity(db, farmer.id)
    if first is None or (first.year, first.month) >= (year, month):
        return ZERO
    carry = ZERO
    y, m = first.year, first.month
    while (y, m) < (year, month):
        carry = _statement(db, farmer, y, m, prices, carry).carried_forward
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return carry


def _statement(
    db: Session,
    farmer: Farmer,
    year: int,
    month: int,
    prices: PriceBook,
    brought_forward: Decimal,
) -> FarmerStatement:
    start, end = month_bounds(year, month)
    collections = (
        db.query(Collection)
        .filter(
            Collection.farmer_id == farmer.id,
            Collection.day >= start,
            Collection.day <= end,
            Collection.deleted_at.is_(None),
        )
        .all()
    )
    by_slot = {(c.day, c.session): d(c.litres) for c in collections}
    rates = _rates_for(db, farmer.id)

    days: list[DayLine] = []
    segments: list[RateSegment] = []
    missing: list[date] = []
    morning_total = evening_total = ZERO
    for day in days_between(start, end):
        morning = by_slot.get((day, "morning"))
        evening = by_slot.get((day, "evening"))
        days.append(DayLine(day, morning, evening))
        litres = d(morning) + d(evening)
        morning_total += d(morning)
        evening_total += d(evening)

        if farmer.is_own_supply:
            rate = prices.price("milk", day) if litres else None
        else:
            row = effective_on(rates, day)
            rate = d(row.rate_per_litre) if row else None
        if litres and rate is None:
            missing.append(day)

        if segments and segments[-1].rate == rate:
            seg = segments[-1]
            seg.end = day
            seg.litres += litres
        else:
            segments.append(RateSegment(day, day, rate, litres, ZERO))

    segments = [s for s in segments if s.litres or s.rate is not None]
    # Merge away empty stretches so a slip shows one line per rate actually used.
    merged: list[RateSegment] = []
    for seg in segments:
        if merged and merged[-1].rate == seg.rate:
            merged[-1].end = seg.end
            merged[-1].litres += seg.litres
        else:
            merged.append(seg)
    for seg in merged:
        seg.amount = money(seg.litres * (seg.rate or ZERO))
    used = [s for s in merged if s.litres]
    gross = money(sum((s.amount for s in used), ZERO))

    advances = (
        db.query(Advance)
        .filter(
            Advance.farmer_id == farmer.id,
            Advance.day >= start,
            Advance.day <= end,
            Advance.deleted_at.is_(None),
        )
        .order_by(Advance.day)
        .all()
    )
    advance_rows = [
        {"id": a.id, "day": a.day, "amount": money(d(a.amount)), "note": a.note} for a in advances
    ]
    advances_total = money(sum((d(a.amount) for a in advances), ZERO))

    if farmer.is_own_supply:
        to_pay, carried = ZERO, ZERO
    else:
        balance = gross - advances_total - brought_forward
        to_pay = money(max(balance, ZERO))
        carried = money(max(-balance, ZERO))

    payment = (
        db.query(FarmerPayment)
        .filter(
            FarmerPayment.farmer_id == farmer.id,
            FarmerPayment.year == year,
            FarmerPayment.month == month,
            FarmerPayment.deleted_at.is_(None),
        )
        .first()
    )
    return FarmerStatement(
        farmer_id=farmer.id,
        farmer_name=farmer.name,
        is_own_supply=farmer.is_own_supply,
        year=year,
        month=month,
        days=days,
        morning_litres=morning_total,
        evening_litres=evening_total,
        total_litres=morning_total + evening_total,
        segments=used,
        gross_amount=gross,
        advances=advance_rows,
        advances_total=advances_total,
        brought_forward=money(brought_forward),
        amount_to_pay=to_pay,
        carried_forward=carried,
        missing_rate_days=missing,
        paid=(
            {"amount_paid": money(d(payment.amount_paid)), "paid_on": payment.paid_on}
            if payment
            else None
        ),
    )


def month_is_paid(db: Session, farmer_id: str, day: date) -> bool:
    return (
        db.query(FarmerPayment.id)
        .filter(
            FarmerPayment.farmer_id == farmer_id,
            FarmerPayment.year == day.year,
            FarmerPayment.month == day.month,
            FarmerPayment.deleted_at.is_(None),
        )
        .first()
        is not None
    )


def suggested_rates(db: Session, year: int, month: int) -> list[dict]:
    """This month's rates screen: each active farmer with the rate to confirm.

    ``rate`` is this month's rate if already set on the 1st, otherwise the
    rate that was in force on the last day of the previous month.
    """
    start, _ = month_bounds(year, month)
    py, pm = previous_month(year, month)
    _, prev_end = month_bounds(py, pm)
    farmers = (
        db.query(Farmer)
        .filter(Farmer.deleted_at.is_(None), Farmer.active.is_(True), Farmer.is_own_supply.is_(False))
        .order_by(Farmer.sort_order, Farmer.name)
        .all()
    )
    out = []
    for farmer in farmers:
        rates = _rates_for(db, farmer.id)
        this_month = next((r for r in rates if r.effective_from == start), None)
        previous = effective_on(rates, prev_end)
        changes = [
            {"effective_from": r.effective_from, "rate": d(r.rate_per_litre)}
            for r in rates
            if start < r.effective_from <= month_bounds(year, month)[1]
        ]
        out.append(
            {
                "farmer_id": farmer.id,
                "farmer_name": farmer.name,
                "confirmed": this_month is not None,
                "rate": d(this_month.rate_per_litre) if this_month else (
                    d(previous.rate_per_litre) if previous else None
                ),
                "last_month_rate": d(previous.rate_per_litre) if previous else None,
                "mid_month_changes": changes,
            }
        )
    return out
