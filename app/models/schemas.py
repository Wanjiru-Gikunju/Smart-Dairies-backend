"""Request and response shapes.

Each synced table has one input shape. The phone sends whole records; the
server checks them here before saving.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.models import database as m

Id = Annotated[str, StringConstraints(min_length=36, max_length=36)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Phone = Annotated[str, StringConstraints(strip_whitespace=True, max_length=20)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
Litres = Annotated[Decimal, Field(ge=0, le=100000, max_digits=10, decimal_places=2)]
PositiveLitres = Annotated[Decimal, Field(gt=0, le=100000, max_digits=10, decimal_places=2)]
Amount = Annotated[Decimal, Field(ge=0, le=100_000_000, max_digits=12, decimal_places=2)]
PositiveAmount = Annotated[Decimal, Field(gt=0, le=100_000_000, max_digits=12, decimal_places=2)]
Session = Literal["morning", "evening"]
Product = Literal["milk", "mala"]
Method = Literal["cash", "mpesa"]
Category = Literal["worker", "rent", "electricity", "water", "fuel", "cows", "other", "family"]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Id


class FarmerIn(Record):
    name: Name
    phone: Phone | None = None
    is_own_supply: bool = False
    active: bool = True
    sort_order: int = 0


class FarmerRateIn(Record):
    farmer_id: Id
    rate_per_litre: Amount
    effective_from: date


class CollectionIn(Record):
    farmer_id: Id
    day: date
    session: Session
    litres: Litres


class AdvanceIn(Record):
    farmer_id: Id
    day: date
    amount: PositiveAmount
    note: Note | None = None


class FarmerPaymentIn(Record):
    farmer_id: Id
    year: int = Field(ge=2020, le=2100)
    month: int = Field(ge=1, le=12)
    amount_paid: Amount
    paid_on: date


class BranchIn(Record):
    name: Name
    attendant_rate_per_litre: Amount = Decimal("0")
    sells_mala: bool = True
    cash_cycle: Literal["daily", "weekly"] = "daily"
    sort_order: int = 0


class PriceIn(Record):
    product: Product
    price_per_litre: PositiveAmount
    effective_from: date


class DeliveryIn(Record):
    branch_id: Id
    day: date
    session: Session
    litres: Litres


class TransferIn(Record):
    day: date
    from_branch_id: Id
    to_branch_id: Id
    product: Product
    litres: PositiveLitres
    note: Note | None = None


class BranchDayIn(Record):
    branch_id: Id
    day: date
    milk_leftover: Litres = Decimal("0")
    mala_sold: Litres | None = None
    note: Note | None = None


class MoneyReceiptIn(Record):
    branch_id: Id
    day: date
    method: Method
    amount: Amount
    note: Note | None = None


class MalaEventIn(Record):
    branch_id: Id
    day: date
    kind: Literal["discard", "count", "start"]
    litres: Litres
    note: Note | None = None


class HomeUseIn(Record):
    day: date
    session: Session | None = None  # which milking it came from
    litres: PositiveLitres
    note: Note | None = None


class PrepaidCustomerIn(Record):
    name: Name
    phone: Phone | None = None
    branch_id: Id
    daily_litres: PositiveLitres
    active: bool = True


class PrepaidPaymentIn(Record):
    customer_id: Id
    paid_on: date
    amount: PositiveAmount
    method: Method = "cash"
    start_day: date
    end_day: date


class RecurringExpenseIn(Record):
    category: Category
    amount: PositiveAmount
    note: Note | None = None
    branch_id: Id | None = None
    active: bool = True
    starts_on: date


class ExpenseIn(Record):
    day: date
    category: Category
    amount: PositiveAmount
    note: Note | None = None
    branch_id: Id | None = None
    recurring_id: Id | None = None


# table name -> (model, input shape, natural key columns used to match a
# record the phone created again with a new id, e.g. after a reinstall)
SYNC_TABLES: dict[str, tuple[type, type[Record], tuple[str, ...]]] = {
    "farmers": (m.Farmer, FarmerIn, ()),
    "farmer_rates": (m.FarmerRate, FarmerRateIn, ("farmer_id", "effective_from")),
    "collections": (m.Collection, CollectionIn, ("farmer_id", "day", "session")),
    "advances": (m.Advance, AdvanceIn, ()),
    "farmer_payments": (m.FarmerPayment, FarmerPaymentIn, ("farmer_id", "year", "month")),
    "branches": (m.Branch, BranchIn, ()),
    "prices": (m.Price, PriceIn, ("product", "effective_from")),
    "deliveries": (m.Delivery, DeliveryIn, ("branch_id", "day", "session")),
    "transfers": (m.Transfer, TransferIn, ()),
    "branch_days": (m.BranchDay, BranchDayIn, ("branch_id", "day")),
    "money_receipts": (m.MoneyReceipt, MoneyReceiptIn, ()),
    "mala_events": (m.MalaEvent, MalaEventIn, ()),
    "home_use": (m.HomeUse, HomeUseIn, ()),
    "prepaid_customers": (m.PrepaidCustomer, PrepaidCustomerIn, ()),
    "prepaid_payments": (m.PrepaidPayment, PrepaidPaymentIn, ()),
    "recurring_expenses": (m.RecurringExpense, RecurringExpenseIn, ()),
    "expenses": (m.Expense, ExpenseIn, ()),
}


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")

    table: str
    op: Literal["upsert", "delete"]
    id: Id
    data: dict | None = None


class PushRequest(BaseModel):
    changes: list[Change] = Field(max_length=2000)


class ChangeResult(BaseModel):
    table: str
    id: str
    status: Literal["saved", "deleted", "rejected"]
    server_id: str | None = None  # set when the record matched an existing one
    error: str | None = None


class PushResponse(BaseModel):
    results: list[ChangeResult]
    server_time: datetime


class PullResponse(BaseModel):
    changes: dict[str, list[dict]]
    server_time: datetime
    more: bool


# --- Auth -------------------------------------------------------------------


class LoginRequest(BaseModel):
    phone: Phone
    pin: Annotated[str, StringConstraints(min_length=4, max_length=8, pattern=r"^\d+$")]


class RefreshRequest(BaseModel):
    refresh_token: str


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    expires_in: int
    user: dict


# --- Rates -------------------------------------------------------------------


class RateEntry(BaseModel):
    farmer_id: Id
    rate_per_litre: Amount


class ConfirmRatesRequest(BaseModel):
    rates: list[RateEntry]


class RateChangeRequest(BaseModel):
    rate_per_litre: Amount
    effective_from: date
