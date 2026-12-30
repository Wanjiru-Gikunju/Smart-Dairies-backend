"""Import the monthly Excel workbooks (June to September 2026) into the database.

Each month folder (e.g. "6. June") holds several copies of the same workbook,
one sheet per farmer, saved at different times. For every farmer the copy
with the most milk entered is used, and the script reports any copies that
disagree. Rows 3 onward are days 1, 2, 3... of the month: column B is the
morning, C the evening. The rate comes from the pay formula (=B35*40) and
row 38 holds a deduction (an advance), entered as a negative number.

Run it after scripts.seed. Safe to run again: records have fixed ids.

    python -m scripts.import_excel "/path/to/milk-records/2026" --year 2026
    python -m scripts.import_excel "/path/to/milk-records/2026" --year 2026 --dry-run
"""
from __future__ import annotations

import argparse
import calendar
import re
import sys
import uuid
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook

from app.core.database import SessionLocal
from app.models.database import Advance, Collection, Farmer, FarmerPayment, FarmerRate
from app.services.pay import farmer_statement

NAMESPACE = uuid.UUID("0b8f3c1e-5a9d-4c27-b6e4-71d2a9f0c3b8")
MONTHS = {name.lower(): i for i, name in enumerate(calendar.month_name) if name}
RATE_FORMULA = re.compile(r"^=\s*B35\s*\*\s*(\d+(?:\.\d+)?)\s*$", re.IGNORECASE)


def fixed_id(*parts) -> str:
    return str(uuid.uuid5(NAMESPACE, ":".join(str(p) for p in parts)))


@dataclass
class SheetData:
    farmer: str
    source: str
    litres: dict[tuple[int, str], Decimal] = field(default_factory=dict)
    rate: Decimal | None = None
    deduction: Decimal = Decimal("0")
    excel_gross: Decimal | None = None

    @property
    def total(self) -> Decimal:
        return sum(self.litres.values(), Decimal("0"))


def _number(value) -> Decimal | None:
    if value is None or isinstance(value, str):
        return None  # "N/A" or blank: no milk
    return Decimal(str(value)).quantize(Decimal("0.01"))


def read_workbook(path: Path, days_in_month: int) -> list[SheetData]:
    formulas = load_workbook(path, data_only=False)
    values = load_workbook(path, data_only=True)
    sheets = []
    for ws in formulas.worksheets:
        cached = values[ws.title]
        data = SheetData(farmer=ws.title.strip().title(), source=path.name)
        for day in range(1, days_in_month + 1):
            row = day + 2
            for column, session in (("B", "morning"), ("C", "evening")):
                litres = _number(ws[f"{column}{row}"].value)
                if litres is not None and litres > 0:
                    data.litres[(day, session)] = litres
        formula = ws["B37"].value
        if isinstance(formula, str):
            match = RATE_FORMULA.match(formula)
            if match:
                data.rate = Decimal(match.group(1))
        deduction = _number(ws["B38"].value)
        if deduction is not None:
            data.deduction = -deduction if deduction < 0 else deduction
        gross = _number(cached["B39"].value)
        data.excel_gross = gross
        sheets.append(data)
    return sheets


def collect_month(folder: Path, days_in_month: int) -> tuple[dict[str, SheetData], list[str]]:
    best: dict[str, SheetData] = {}
    notes: list[str] = []
    seen: dict[str, list[SheetData]] = {}
    for path in sorted(folder.glob("*.xlsx")):
        for sheet in read_workbook(path, days_in_month):
            seen.setdefault(sheet.farmer, []).append(sheet)
    for farmer, copies in seen.items():
        filled = [c for c in copies if c.total > 0]
        if not filled:
            continue
        chosen = max(filled, key=lambda c: c.total)
        best[farmer] = chosen
        different = {c.total for c in filled if c.total != chosen.total}
        if different:
            notes.append(
                f"{farmer}: copies disagree ({', '.join(f'{t} L' for t in sorted(different))}); "
                f"used {chosen.source} with {chosen.total} L"
            )
    return best, notes


def find_month_folders(root: Path) -> list[tuple[int, Path]]:
    found = []
    for folder in root.iterdir():
        if not folder.is_dir():
            continue
        words = re.findall(r"[A-Za-z]+", folder.name)
        month = next((MONTHS[w.lower()] for w in words if w.lower() in MONTHS), None)
        if month:
            found.append((month, folder))
    return sorted(found)


def import_all(root: Path, year: int, dry_run: bool, mark_paid: bool) -> int:
    if not root.is_dir():
        print(f"Folder not found: {root}\nGive the folder that holds the month folders, in quotes.")
        return 1
    months = find_month_folders(root)
    if not months:
        print(f"No month folders found in {root}")
        return 1
    db = SessionLocal()
    try:
        farmers = {f.name.lower(): f for f in db.query(Farmer).filter(Farmer.deleted_at.is_(None))}
        imported_months = []
        latest_farmers: set[str] = set()
        seen_farmers: set[str] = set()  # everyone in any imported month
        for month, folder in months:
            days = calendar.monthrange(year, month)[1]
            data, notes = collect_month(folder, days)
            label = f"{calendar.month_name[month]} {year}"
            if not data:
                print(f"\n{label}: no milk entered in {folder.name}; skipped.")
                continue
            imported_months.append(month)
            latest_farmers = set(data)
            seen_farmers |= {name.lower() for name in data}
            print(f"\n{label} ({folder.name})")
            for note in notes:
                print(f"  note: {note}")
            for name, sheet in sorted(data.items()):
                farmer = farmers.get(name.lower())
                if farmer is None:
                    farmer = Farmer(id=fixed_id("farmer", name), name=name, sort_order=10 + len(farmers))
                    db.add(farmer)
                    # Save the farmer before their milk: PostgreSQL checks the
                    # link at once, and the rows below are merged separately.
                    db.flush()
                    farmers[name.lower()] = farmer
                if sheet.rate is None:
                    print(f"  {name}: no rate formula found in B37; month skipped")
                    continue
                first = date(year, month, 1)
                db.merge(
                    FarmerRate(
                        id=fixed_id("rate", farmer.id, first),
                        farmer_id=farmer.id,
                        rate_per_litre=sheet.rate,
                        effective_from=first,
                    )
                )
                for (day, session), litres in sheet.litres.items():
                    db.merge(
                        Collection(
                            id=fixed_id("collection", farmer.id, date(year, month, day), session),
                            farmer_id=farmer.id,
                            day=date(year, month, day),
                            session=session,
                            litres=litres,
                        )
                    )
                if sheet.deduction:
                    db.merge(
                        Advance(
                            id=fixed_id("advance", farmer.id, year, month),
                            farmer_id=farmer.id,
                            day=date(year, month, days),
                            amount=sheet.deduction,
                            note=f"Imported from Excel ({label})",
                        )
                    )
                db.flush()
                statement = farmer_statement(db, farmer, year, month)
                check = "matches Excel" if statement.amount_to_pay == sheet.excel_gross else (
                    f"Excel said {sheet.excel_gross}"
                )
                print(
                    f"  {name:<10} {statement.total_litres:>8} L x {sheet.rate:>4} "
                    f"- advances {statement.advances_total:>8} = KSh {statement.amount_to_pay:>10}  ({check})"
                )
                if mark_paid:
                    db.merge(
                        FarmerPayment(
                            id=fixed_id("payment", farmer.id, year, month),
                            farmer_id=farmer.id,
                            year=year,
                            month=month,
                            amount_paid=statement.amount_to_pay,
                            paid_on=date(year, month, days),
                        )
                    )
        # Farmers in the Excel files but missing from the latest imported month
        # have stopped supplying. Farmers added in the app are left alone.
        latest_lower = {name.lower() for name in latest_farmers}
        for key, farmer in farmers.items():
            if not farmer.is_own_supply and key in seen_farmers and key not in latest_lower:
                farmer.active = False
                print(f"\n{farmer.name} is not in the latest month, so is marked as no longer supplying.")
        if dry_run:
            db.rollback()
            print("\nDry run: nothing was saved.")
        else:
            db.commit()
            print(f"\nSaved {len(imported_months)} months.")
        return 0
    finally:
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("root", type=Path, help="Folder holding the month folders")
    parser.add_argument("--year", type=int, required=True)
    parser.add_argument("--dry-run", action="store_true", help="Show what would be imported")
    parser.add_argument(
        "--not-paid", action="store_true", help="Do not mark the imported months as paid"
    )
    args = parser.parse_args()
    sys.exit(import_all(args.root, args.year, args.dry_run, mark_paid=not args.not_paid))


if __name__ == "__main__":
    main()
