"""The monthly report: milk in and out, mala, money in and out, profit, gaps."""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from sqlalchemy.orm import Session

from app.models.database import (
    Branch,
    Expense,
    Farmer,
    HomeUse,
    PrepaidPayment,
)
from app.services.branches import branch_ledger
from app.services.common import ZERO, PriceBook, d, days_between, money, month_bounds
from app.services.days import collection_gap
from app.services.pay import farmer_statement

ATTENDANT = "attendants"


def month_report(db: Session, year: int, month: int) -> dict:
    start, end = month_bounds(year, month)
    prices = PriceBook(db)

    farmers = db.query(Farmer).filter(Farmer.deleted_at.is_(None)).order_by(Farmer.sort_order).all()
    statements = [farmer_statement(db, f, year, month, prices) for f in farmers]
    statements = [s for s in statements if s.total_litres or s.advances_total or s.carried_forward]
    supplied = [s for s in statements if not s.is_own_supply]
    own = [s for s in statements if s.is_own_supply]

    branches = db.query(Branch).filter(Branch.deleted_at.is_(None)).order_by(Branch.sort_order).all()
    branch_rows = []
    gaps = []
    for branch in branches:
        ledger = branch_ledger(db, branch, start, end, prices)
        totals = ledger.totals()
        branch_rows.append({"branch_id": branch.id, "name": branch.name, **totals})
        for r in ledger.days:
            if r.money_gap is not None and r.money_gap < 0:
                gaps.append({"day": r.day, "kind": "money", "branch": branch.name, "amount": r.money_gap})
            if r.mala_count_difference is not None and r.mala_count_difference < 0:
                gaps.append(
                    {"day": r.day, "kind": "mala", "branch": branch.name, "litres": r.mala_count_difference}
                )
    for day in days_between(start, end):
        g = collection_gap(db, day)
        if g["gap"] > 0 and g["delivered"] > 0:
            gaps.append({"day": day, "kind": "collection", "litres": g["gap"]})

    home = (
        db.query(HomeUse)
        .filter(HomeUse.deleted_at.is_(None), HomeUse.day >= start, HomeUse.day <= end)
        .all()
    )
    prepaid = (
        db.query(PrepaidPayment)
        .filter(
            PrepaidPayment.deleted_at.is_(None),
            PrepaidPayment.paid_on >= start,
            PrepaidPayment.paid_on <= end,
        )
        .all()
    )
    expenses = (
        db.query(Expense)
        .filter(Expense.deleted_at.is_(None), Expense.day >= start, Expense.day <= end)
        .all()
    )

    money_out: dict[str, Decimal] = defaultdict(lambda: ZERO)
    money_out["farmers"] = money(sum((s.gross_amount for s in supplied), ZERO))
    money_out[ATTENDANT] = money(sum((b["attendant_share"] for b in branch_rows), ZERO))
    family = ZERO
    for e in expenses:
        if e.category == "family":
            family += d(e.amount)
        else:
            money_out[e.category] += d(e.amount)

    sales_received = sum((b["money_received"] for b in branch_rows), ZERO)
    prepaid_in = sum((d(p.amount) for p in prepaid), ZERO)
    # Branches hand over money after taking the attendants' share, so add it
    # back: the share is shown as a cost under money out.
    money_in = sales_received + money_out[ATTENDANT] + prepaid_in
    total_out = sum(money_out.values(), ZERO)

    collected_farmers = sum((s.total_litres for s in supplied), ZERO)
    collected_own = sum((s.total_litres for s in own), ZERO)
    return {
        "year": year,
        "month": month,
        "milk": {
            "from_farmers": collected_farmers,
            "from_own_cows": collected_own,
            "total_collected": collected_farmers + collected_own,
            "home_use": sum((d(h.litres) for h in home), ZERO),
        },
        "branches": branch_rows,
        "money_in": {
            "branch_sales": money(sales_received + money_out[ATTENDANT]),
            "prepaid_customers": money(prepaid_in),
            "total": money(money_in),
        },
        "money_out": {k: money(v) for k, v in money_out.items()},
        "money_out_total": money(total_out),
        "profit": money(money_in - total_out),
        "family_money": money(family),
        "own_cows": {
            "litres": collected_own,
            "value": money(sum((s.gross_amount for s in own), ZERO)),
        },
        "farmers": [
            {
                "farmer_id": s.farmer_id,
                "name": s.farmer_name,
                "litres": s.total_litres,
                "gross": s.gross_amount,
                "advances": s.advances_total,
                "to_pay": s.amount_to_pay,
                "paid": s.paid is not None,
            }
            for s in supplied
        ],
        "gaps": sorted(gaps, key=lambda g: g["day"]),
    }
