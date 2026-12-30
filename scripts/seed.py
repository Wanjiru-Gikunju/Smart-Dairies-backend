"""Set up Smart Dairies: Margaret's sign-in, branches, prices, Gikunju and fixed costs.

Safe to run again: records have fixed ids, so nothing is added twice.

    python -m scripts.seed --name "Margaret" --phone 0712345678 --start-month 2027-01

The PIN is asked for on the screen (never put it on the command line).
"""
from __future__ import annotations

import argparse
import getpass
import uuid
from datetime import date
from decimal import Decimal

from app.api.auth import normalize_phone
from app.core.database import Base, SessionLocal, engine
from app.core.security import hash_pin
from app.models.database import Branch, Farmer, Price, RecurringExpense, UserAccount

NAMESPACE = uuid.UUID("6c4f9a2e-1b7d-4e55-8a3c-9d0e2f4b5a61")


def fixed_id(kind: str, key: str) -> str:
    return str(uuid.uuid5(NAMESPACE, f"{kind}:{key}"))


BRANCHES = [
    # name, attendant KSh per litre, sells mala, cash cycle
    ("Kahiga", Decimal("5"), True, "daily"),
    ("Subukia Centre", Decimal("0"), True, "daily"),
    ("Mathare", Decimal("5"), False, "weekly"),
]
PRICES = [("milk", Decimal("70")), ("mala", Decimal("80"))]
PRICES_FROM = date(2026, 1, 1)


def upsert(db, model, record_id: str, **values):
    row = db.get(model, record_id)
    if row is None:
        row = model(id=record_id, **values)
        db.add(row)
    else:
        for key, value in values.items():
            setattr(row, key, value)
    return row


def seed(db, start: date, user: tuple[str, str, str] | None = None) -> None:
    branch_ids = {}
    for order, (name, share, mala, cycle) in enumerate(BRANCHES):
        branch_ids[name] = fixed_id("branch", name)
        upsert(
            db,
            Branch,
            branch_ids[name],
            name=name,
            attendant_rate_per_litre=share,
            sells_mala=mala,
            cash_cycle=cycle,
            sort_order=order,
        )
    for product, price in PRICES:
        upsert(
            db,
            Price,
            fixed_id("price", f"{product}:{PRICES_FROM}"),
            product=product,
            price_per_litre=price,
            effective_from=PRICES_FROM,
        )
    upsert(db, Farmer, fixed_id("farmer", "Gikunju"), name="Gikunju", is_own_supply=True, sort_order=0)
    db.flush()

    recurring = [
        ("worker", Decimal("8000"), "Motorbike worker's pay", None),
        ("rent", Decimal("5000"), "Subukia Centre shop rent", branch_ids["Subukia Centre"]),
        ("rent", Decimal("400"), "Kahiga shop rent", branch_ids["Kahiga"]),
    ]
    for category, amount, note, branch_id in recurring:
        upsert(
            db,
            RecurringExpense,
            fixed_id("recurring", note),
            category=category,
            amount=amount,
            note=note,
            branch_id=branch_id,
            starts_on=start,
            active=True,
        )

    if user:
        name, phone, pin = user
        phone = normalize_phone(phone)
        account = db.query(UserAccount).filter(UserAccount.phone == phone).first()
        if account is None:
            db.add(UserAccount(name=name, phone=phone, pin_hash=hash_pin(pin)))
        else:
            account.name = name
            account.pin_hash = hash_pin(pin)
    db.commit()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", help="Name shown in the app, e.g. Margaret")
    parser.add_argument("--phone", help="Phone number used to sign in")
    parser.add_argument(
        "--start-month",
        default=date.today().strftime("%Y-%m"),
        help="First month the fixed costs (worker, rent) are added, YYYY-MM",
    )
    parser.add_argument("--create-tables", action="store_true", help="Create tables (dev only; use Alembic otherwise)")
    args = parser.parse_args()

    if args.create_tables:
        Base.metadata.create_all(engine)

    user = None
    if args.phone:
        normalized = normalize_phone(args.phone)
        if not (len(normalized) == 12 and normalized.startswith(("2547", "2541"))):
            raise SystemExit(f"'{args.phone}' is not a Kenyan phone number. Use the real number, e.g. 0712345678.")
        pin = getpass.getpass("Choose a 4 to 8 digit PIN: ")
        if not (pin.isdigit() and 4 <= len(pin) <= 8):
            raise SystemExit("The PIN must be 4 to 8 digits.")
        if getpass.getpass("Type the PIN again: ") != pin:
            raise SystemExit("The two PINs are different.")
        user = (args.name or "Margaret", args.phone, pin)

    year, month = (int(x) for x in args.start_month.split("-"))
    with SessionLocal() as db:
        seed(db, date(year, month, 1), user)
    print("Done: branches, prices, Gikunju and fixed monthly costs are set up.")
    if user:
        print(f"{user[0]} can sign in with {normalize_phone(user[1])} and the PIN.")


if __name__ == "__main__":
    main()
