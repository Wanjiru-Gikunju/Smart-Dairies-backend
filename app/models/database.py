"""Database tables for Smart Dairies.

Records Margaret creates on her phone (collections, deliveries, costs...) use a
UUID made on the phone as their id, so entries saved offline can be sent
later without creating duplicates. They are never deleted outright: a delete
sets ``deleted_at`` so other devices learn about it when they sync.

Quantities are Numeric: litres to 0.01 L, money to 0.01 KSh.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

Litres = Numeric(10, 2)
Money = Numeric(12, 2)

SESSIONS = ("morning", "evening")
PRODUCTS = ("milk", "mala")
PAYMENT_METHODS = ("cash", "mpesa")
MALA_EVENT_KINDS = ("discard", "count")
CASH_CYCLES = ("daily", "weekly")
EXPENSE_CATEGORIES = (
    "worker",
    "rent",
    "electricity",
    "water",
    "fuel",
    "cows",
    "other",
    "family",  # money taken out for the family: shown apart, not a business cost
)
PRICE_KEYS = ("milk", "mala")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def new_id() -> str:
    return str(uuid.uuid4())


class Synced:
    """Columns every record made on the phone carries."""

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, onupdate=_utc_now, index=True
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# --- Sign-in -----------------------------------------------------------------


class UserAccount(Base):
    __tablename__ = "user_accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str] = mapped_column(String(20), unique=True)
    pin_hash: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)


class UserSession(Base):
    __tablename__ = "user_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user_accounts.id", ondelete="CASCADE"))
    access_token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    refresh_token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    access_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    refresh_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)

    user: Mapped[UserAccount] = relationship()


# --- Farmers and collection --------------------------------------------------


class Farmer(Synced, Base):
    """A supplier. Gikunju (Margaret's own cows) is a farmer with is_own_supply set."""

    __tablename__ = "farmers"

    name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str | None] = mapped_column(String(20), nullable=True)
    is_own_supply: Mapped[bool] = mapped_column(Boolean, default=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)


class FarmerRate(Synced, Base):
    """The KSh per litre paid to a farmer from ``effective_from`` onward.

    Normally one row per farmer on the 1st of each month ("This month's
    rates"). A mid-month change adds a row on the day the new rate starts.
    """

    __tablename__ = "farmer_rates"
    __table_args__ = (
        UniqueConstraint("farmer_id", "effective_from", name="uq_farmer_rate_day"),
        CheckConstraint("rate_per_litre >= 0", name="ck_rate_not_negative"),
    )

    farmer_id: Mapped[str] = mapped_column(ForeignKey("farmers.id"), index=True)
    rate_per_litre: Mapped[Decimal] = mapped_column(Money)
    effective_from: Mapped[date] = mapped_column(Date)


class Collection(Synced, Base):
    """Litres collected from one farmer in one session of one day."""

    __tablename__ = "collections"
    __table_args__ = (
        UniqueConstraint("farmer_id", "day", "session", name="uq_collection_slot"),
        CheckConstraint("litres >= 0", name="ck_collection_litres"),
        CheckConstraint("session IN ('morning', 'evening')", name="ck_collection_session"),
    )

    farmer_id: Mapped[str] = mapped_column(ForeignKey("farmers.id"), index=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    session: Mapped[str] = mapped_column(String(10))
    litres: Mapped[Decimal] = mapped_column(Litres)


class Advance(Synced, Base):
    """Money given to a farmer ahead of month-end pay; taken off that month's slip."""

    __tablename__ = "advances"
    __table_args__ = (CheckConstraint("amount > 0", name="ck_advance_amount"),)

    farmer_id: Mapped[str] = mapped_column(ForeignKey("farmers.id"), index=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    amount: Mapped[Decimal] = mapped_column(Money)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class FarmerPayment(Synced, Base):
    """Marks a farmer's month as paid; after this the month's rates are locked."""

    __tablename__ = "farmer_payments"
    __table_args__ = (UniqueConstraint("farmer_id", "year", "month", name="uq_farmer_month_paid"),)

    farmer_id: Mapped[str] = mapped_column(ForeignKey("farmers.id"), index=True)
    year: Mapped[int] = mapped_column(Integer)
    month: Mapped[int] = mapped_column(Integer)
    amount_paid: Mapped[Decimal] = mapped_column(Money)
    paid_on: Mapped[date] = mapped_column(Date)


# --- Branches, sales and mala ------------------------------------------------


class Branch(Synced, Base):
    __tablename__ = "branches"

    name: Mapped[str] = mapped_column(String(80))
    # KSh per litre of milk or mala sold that the attendant keeps (0 = none).
    attendant_rate_per_litre: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    sells_mala: Mapped[bool] = mapped_column(Boolean, default=True)
    cash_cycle: Mapped[str] = mapped_column(String(10), default="daily")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)


class Price(Synced, Base):
    """Selling price per litre (milk 70, mala 80) from ``effective_from`` onward."""

    __tablename__ = "prices"
    __table_args__ = (UniqueConstraint("product", "effective_from", name="uq_price_day"),)

    product: Mapped[str] = mapped_column(String(10))
    price_per_litre: Mapped[Decimal] = mapped_column(Money)
    effective_from: Mapped[date] = mapped_column(Date)


class Delivery(Synced, Base):
    """Milk taken to a branch in one session."""

    __tablename__ = "deliveries"
    __table_args__ = (
        UniqueConstraint("branch_id", "day", "session", name="uq_delivery_slot"),
        CheckConstraint("litres >= 0", name="ck_delivery_litres"),
    )

    branch_id: Mapped[str] = mapped_column(ForeignKey("branches.id"), index=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    session: Mapped[str] = mapped_column(String(10))
    litres: Mapped[Decimal] = mapped_column(Litres)


class Transfer(Synced, Base):
    """Milk or mala moved from one branch to another."""

    __tablename__ = "transfers"
    __table_args__ = (
        CheckConstraint("litres > 0", name="ck_transfer_litres"),
        CheckConstraint("from_branch_id <> to_branch_id", name="ck_transfer_branches"),
    )

    day: Mapped[date] = mapped_column(Date, index=True)
    from_branch_id: Mapped[str] = mapped_column(ForeignKey("branches.id"))
    to_branch_id: Mapped[str] = mapped_column(ForeignKey("branches.id"))
    product: Mapped[str] = mapped_column(String(10))
    litres: Mapped[Decimal] = mapped_column(Litres)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class BranchDay(Synced, Base):
    """What a branch reported at the end of a day.

    ``milk_leftover`` becomes mala at branches that sell mala. ``mala_sold``
    is optional: when the attendant can say it, the money check is exact;
    otherwise the app works it out from the money.
    """

    __tablename__ = "branch_days"
    __table_args__ = (UniqueConstraint("branch_id", "day", name="uq_branch_day"),)

    branch_id: Mapped[str] = mapped_column(ForeignKey("branches.id"), index=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    milk_leftover: Mapped[Decimal] = mapped_column(Litres, default=Decimal("0"))
    mala_sold: Mapped[Decimal | None] = mapped_column(Litres, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class MoneyReceipt(Synced, Base):
    """Money that reached Margaret from a branch, by cash or M-Pesa."""

    __tablename__ = "money_receipts"
    __table_args__ = (CheckConstraint("amount >= 0", name="ck_receipt_amount"),)

    branch_id: Mapped[str] = mapped_column(ForeignKey("branches.id"), index=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    method: Mapped[str] = mapped_column(String(10))
    amount: Mapped[Decimal] = mapped_column(Money)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class MalaEvent(Synced, Base):
    """Mala thrown away (``discard``), a real end-of-day count (``count``), or
    mala already in the container at the start of the day (``start``)."""

    __tablename__ = "mala_events"
    __table_args__ = (CheckConstraint("litres >= 0", name="ck_mala_event_litres"),)

    branch_id: Mapped[str] = mapped_column(ForeignKey("branches.id"), index=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    kind: Mapped[str] = mapped_column(String(10))
    litres: Mapped[Decimal] = mapped_column(Litres)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class HomeUse(Synced, Base):
    __tablename__ = "home_use"
    __table_args__ = (CheckConstraint("litres > 0", name="ck_home_use_litres"),)

    day: Mapped[date] = mapped_column(Date, index=True)
    session: Mapped[str | None] = mapped_column(String(10), nullable=True)  # morning / evening
    litres: Mapped[Decimal] = mapped_column(Litres)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class PrepaidCustomer(Synced, Base):
    __tablename__ = "prepaid_customers"

    name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str | None] = mapped_column(String(20), nullable=True)
    branch_id: Mapped[str] = mapped_column(ForeignKey("branches.id"))
    daily_litres: Mapped[Decimal] = mapped_column(Litres)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class PrepaidPayment(Synced, Base):
    """A prepaid customer paying ahead for the days from start_day to end_day."""

    __tablename__ = "prepaid_payments"
    __table_args__ = (CheckConstraint("end_day >= start_day", name="ck_prepaid_period"),)

    customer_id: Mapped[str] = mapped_column(ForeignKey("prepaid_customers.id"), index=True)
    paid_on: Mapped[date] = mapped_column(Date)
    amount: Mapped[Decimal] = mapped_column(Money)
    method: Mapped[str] = mapped_column(String(10), default="cash")
    start_day: Mapped[date] = mapped_column(Date)
    end_day: Mapped[date] = mapped_column(Date)


# --- Money out -----------------------------------------------------------------


class RecurringExpense(Synced, Base):
    """A fixed monthly cost (worker pay, rent) added automatically on the 1st."""

    __tablename__ = "recurring_expenses"

    category: Mapped[str] = mapped_column(String(20))
    amount: Mapped[Decimal] = mapped_column(Money)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    branch_id: Mapped[str | None] = mapped_column(ForeignKey("branches.id"), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    starts_on: Mapped[date] = mapped_column(Date)


class Expense(Synced, Base):
    __tablename__ = "expenses"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_expense_amount"),
        # One generated copy of a recurring cost per month.
        Index(
            "uq_expense_recurring_month",
            "recurring_id",
            "day",
            unique=True,
        ),
    )

    day: Mapped[date] = mapped_column(Date, index=True)
    category: Mapped[str] = mapped_column(String(20))
    amount: Mapped[Decimal] = mapped_column(Money)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    branch_id: Mapped[str | None] = mapped_column(ForeignKey("branches.id"), nullable=True)
    recurring_id: Mapped[str | None] = mapped_column(
        ForeignKey("recurring_expenses.id"), nullable=True
    )
