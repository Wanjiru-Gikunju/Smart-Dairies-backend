"""Small shared helpers for the calculation services."""
from __future__ import annotations

import calendar
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Iterable, Sequence, TypeVar

from sqlalchemy.orm import Session

from app.models.database import Price

ZERO = Decimal("0")
CENT = Decimal("0.01")
T = TypeVar("T")


def d(value) -> Decimal:
    """Decimal from a DB value or number (None -> 0)."""
    if value is None:
        return ZERO
    return value if isinstance(value, Decimal) else Decimal(str(value))


def money(value: Decimal) -> Decimal:
    return d(value).quantize(CENT, rounding=ROUND_HALF_UP)


def month_bounds(year: int, month: int) -> tuple[date, date]:
    last = calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last)


def previous_month(year: int, month: int) -> tuple[int, int]:
    return (year - 1, 12) if month == 1 else (year, month - 1)


def days_between(start: date, end: date) -> Iterable[date]:
    day = start
    while day <= end:
        yield day
        day += timedelta(days=1)


def week_bounds(day: date) -> tuple[date, date]:
    """Monday to Sunday week containing ``day``."""
    start = day - timedelta(days=day.weekday())
    return start, start + timedelta(days=6)


def effective_on(rows: Sequence[T], day: date, attr: str = "effective_from") -> T | None:
    """The row with the latest ``effective_from`` on or before ``day``.

    ``rows`` must be sorted by that attribute, oldest first.
    """
    found = None
    for row in rows:
        if getattr(row, attr) <= day:
            found = row
        else:
            break
    return found


class PriceBook:
    """Selling prices (milk, mala) as they stood on any day."""

    def __init__(self, db: Session):
        rows = (
            db.query(Price)
            .filter(Price.deleted_at.is_(None))
            .order_by(Price.effective_from)
            .all()
        )
        self._by_product: dict[str, list[Price]] = {"milk": [], "mala": []}
        for row in rows:
            self._by_product.setdefault(row.product, []).append(row)

    def price(self, product: str, day: date) -> Decimal:
        row = effective_on(self._by_product.get(product, []), day)
        if row is None:
            raise ValueError(f"No {product} price is set for {day.isoformat()}.")
        return d(row.price_per_litre)
