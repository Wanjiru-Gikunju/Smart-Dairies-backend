"""Fixed monthly costs (worker pay, rent) added automatically on the 1st."""
from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from app.models.database import Expense, RecurringExpense
from app.services.common import month_bounds

# Same id for the same cost and month on every device and every run, so a
# monthly cost is never added twice.
_NAMESPACE = uuid.UUID("2f1c6a40-6f0e-4bb4-9c57-1d2ad0f4c0de")


def recurring_expense_id(recurring_id: str, year: int, month: int) -> str:
    return str(uuid.uuid5(_NAMESPACE, f"{recurring_id}:{year:04d}-{month:02d}"))


def ensure_recurring_expenses(db: Session, year: int, month: int) -> list[Expense]:
    start, end = month_bounds(year, month)
    created = []
    recurring = (
        db.query(RecurringExpense)
        .filter(
            RecurringExpense.deleted_at.is_(None),
            RecurringExpense.active.is_(True),
            RecurringExpense.starts_on <= end,
        )
        .all()
    )
    for item in recurring:
        expense_id = recurring_expense_id(item.id, year, month)
        if db.get(Expense, expense_id) is not None:
            continue  # already added (or deleted on purpose this month)
        expense = Expense(
            id=expense_id,
            day=start,
            category=item.category,
            amount=item.amount,
            note=item.note,
            branch_id=item.branch_id,
            recurring_id=item.id,
        )
        db.add(expense)
        created.append(expense)
    if created:
        db.commit()
    return created
