"""The Today screen: the day path, the milk gauge and the day's gaps."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.database import (
    Branch,
    BranchDay,
    Collection,
    Delivery,
    Expense,
    Farmer,
    HomeUse,
    MoneyReceipt,
)
from app.services.branches import branch_ledger
from app.services.common import ZERO, PriceBook, d, money, week_bounds


def _sum(db: Session, column, model, *filters) -> Decimal:
    value = db.query(func.coalesce(func.sum(column), 0)).filter(
        model.deleted_at.is_(None), *filters
    ).scalar()
    return d(value)


def collection_totals(db: Session, day: date) -> dict:
    out = {}
    for session in ("morning", "evening"):
        out[session] = _sum(
            db, Collection.litres, Collection, Collection.day == day, Collection.session == session
        )
    own = (
        db.query(func.coalesce(func.sum(Collection.litres), 0))
        .join(Farmer, Farmer.id == Collection.farmer_id)
        .filter(Collection.deleted_at.is_(None), Collection.day == day, Farmer.is_own_supply.is_(True))
        .scalar()
    )
    out["own_supply"] = d(own)
    out["total"] = out["morning"] + out["evening"]
    return out


def collection_gap(db: Session, day: date) -> dict:
    """Milk collected compared with milk delivered to branches plus home use."""
    collected = collection_totals(db, day)["total"]
    delivered = _sum(db, Delivery.litres, Delivery, Delivery.day == day)
    home = _sum(db, HomeUse.litres, HomeUse, HomeUse.day == day)
    return {
        "collected": collected,
        "delivered": delivered,
        "home_use": home,
        "accounted": delivered + home,
        "gap": collected - delivered - home,  # positive = milk not delivered anywhere
    }


def today(db: Session, day: date) -> dict:
    prices = PriceBook(db)
    totals = collection_totals(db, day)
    gauge = collection_gap(db, day)

    def entered(model, *filters) -> bool:
        return (
            db.query(model.id).filter(model.deleted_at.is_(None), model.day == day, *filters).first()
            is not None
        )

    branches = (
        db.query(Branch).filter(Branch.deleted_at.is_(None)).order_by(Branch.sort_order).all()
    )
    branch_cards = []
    gaps = []
    for branch in branches:
        ledger = branch_ledger(db, branch, day, day, prices)
        row = ledger.days[0] if ledger.days else None
        reported = entered(BranchDay, BranchDay.branch_id == branch.id)
        money_in = entered(MoneyReceipt, MoneyReceipt.branch_id == branch.id)
        week_start, week_end = week_bounds(day)
        card = {
            "branch_id": branch.id,
            "name": branch.name,
            "cash_cycle": branch.cash_cycle,
            "reported": reported,
            "money_entered": money_in,
            "delivered": row.delivered if row else ZERO,
            "milk_sold": row.milk_sold if row else ZERO,
            "milk_leftover": row.milk_leftover if row else ZERO,
            "mala_ready": row.mala_ready if row else ZERO,
            "mala_setting": row.mala_setting if row else ZERO,
            "money_gap": row.money_gap if row else None,
            "money_due_on": week_end if branch.cash_cycle == "weekly" else day,
            "warnings": row.warnings if row else [],
        }
        branch_cards.append(card)
        if row and row.money_gap is not None and reported and row.money_gap < 0:
            gaps.append(
                {
                    "kind": "money",
                    "branch_id": branch.id,
                    "message": f"{branch.name}: KSh {money(-row.money_gap):,.0f} missing"
                    + (" this week" if branch.cash_cycle == "weekly" else " today"),
                    "amount": money(row.money_gap),
                }
            )
        if row and row.mala_count_difference is not None and row.mala_count_difference < 0:
            gaps.append(
                {
                    "kind": "mala",
                    "branch_id": branch.id,
                    "message": f"{branch.name}: {-row.mala_count_difference:.1f} L of mala not accounted for",
                    "litres": row.mala_count_difference,
                }
            )

    if gauge["gap"] > 0 and gauge["delivered"] > 0:
        gaps.insert(
            0,
            {
                "kind": "collection",
                "message": f"Today: {gauge['gap']:.1f} L collected but not delivered",
                "litres": gauge["gap"],
            },
        )

    daily_branches = [b for b in branch_cards if b["cash_cycle"] == "daily"]
    steps = [
        {"key": "morning_milk", "title": "Morning milk", "done": entered(Collection, Collection.session == "morning")},
        {"key": "morning_delivery", "title": "Morning delivery", "done": entered(Delivery, Delivery.session == "morning")},
        {"key": "evening_milk", "title": "Evening milk", "done": entered(Collection, Collection.session == "evening")},
        {"key": "evening_delivery", "title": "Evening delivery", "done": entered(Delivery, Delivery.session == "evening")},
        {
            "key": "branches",
            "title": "End of day at branches",
            "done": all(b["reported"] for b in branch_cards) and all(b["money_entered"] for b in daily_branches),
        },
        {"key": "money_out", "title": "Money out", "done": entered(Expense), "optional": True},
    ]
    next_step = next((s["key"] for s in steps if not s["done"] and not s.get("optional")), None)

    return {
        "day": day,
        "collected": totals,
        "gauge": gauge,
        "steps": steps,
        "next_step": next_step,
        "branches": branch_cards,
        "gaps": gaps,
        "milk_price": prices.price("milk", day),
        "mala_price": prices.price("mala", day),
    }
