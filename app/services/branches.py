"""Branch ledger: milk sold, mala stock, and the money check, day by day.

For each branch and day:

    milk sold = delivered + milk transferred in - milk transferred out
                - milk left over - prepaid customers' milk

Money is checked once per cash period: every day at Kahiga and Subukia
Centre, every Monday-to-Sunday week at Mathare. For a period:

    expected money = milk sold x (milk price - attendant share)
                   + mala sold x (mala price - attendant share)

When nobody reported how much mala was sold, mala sold is worked out from
the money (whatever is left after paying for the milk), capped at the mala
that was ready to sell. So on those days the money balances, and any
shortfall shows up later as missing mala when the container is counted.

Mala stock: leftover milk becomes mala that is "setting". It is ready the
next day if it was added to mala already there, or after 2 days if the
container was empty. Mala moved in from another branch is ready at once.
Sales take the oldest ready mala first. A real count (taken at the end of
the day, after sales and moves) resets the stock and the difference is
recorded as a mala gap. "Mala already here" (``start``) sets the stock at the
start of the day, before sales and moves, without a gap: it is how a branch's
existing mala is entered when the app is first used.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy.orm import Session

from app.models.database import (
    Branch,
    BranchDay,
    Delivery,
    MalaEvent,
    MoneyReceipt,
    PrepaidCustomer,
    PrepaidPayment,
    Transfer,
)
from app.services.common import ZERO, PriceBook, d, days_between, money, week_bounds

READY_NEXT_DAY = timedelta(days=1)
READY_FRESH = timedelta(days=2)


@dataclass
class MalaBatch:
    litres: Decimal
    ready_on: date


@dataclass
class BranchDayResult:
    day: date
    reported: bool
    delivered: Decimal = ZERO
    milk_in: Decimal = ZERO
    milk_out: Decimal = ZERO
    milk_leftover: Decimal = ZERO
    prepaid_litres: Decimal = ZERO
    milk_sold: Decimal = ZERO
    milk_price: Decimal = ZERO
    mala_price: Decimal = ZERO
    mala_start: Decimal | None = None  # "mala already here" at the start of the day
    mala_in: Decimal = ZERO
    mala_out: Decimal = ZERO
    mala_made: Decimal = ZERO
    mala_sold: Decimal = ZERO
    mala_sold_source: str = "none"  # reported | worked_out | none
    mala_discarded: Decimal = ZERO
    mala_count_difference: Decimal | None = None  # negative = mala missing
    mala_ready: Decimal = ZERO  # end of day
    mala_setting: Decimal = ZERO  # end of day
    money_cash: Decimal = ZERO
    money_mpesa: Decimal = ZERO
    # Filled on the last day of a cash period (every day for daily branches):
    period_start: date | None = None
    expected_money: Decimal | None = None
    money_received: Decimal | None = None
    attendant_share: Decimal | None = None
    money_gap: Decimal | None = None  # negative = money missing
    warnings: list[str] = field(default_factory=list)


@dataclass
class BranchLedger:
    branch_id: str
    branch_name: str
    days: list[BranchDayResult]

    def totals(self) -> dict:
        def total(attr: str) -> Decimal:
            return sum((d(getattr(r, attr)) for r in self.days if getattr(r, attr) is not None), ZERO)

        return {
            "delivered": total("delivered"),
            "milk_sold": total("milk_sold"),
            "milk_leftover": total("milk_leftover"),
            "prepaid_litres": total("prepaid_litres"),
            "mala_made": total("mala_made"),
            "mala_sold": total("mala_sold"),
            "mala_discarded": total("mala_discarded"),
            "mala_count_difference": total("mala_count_difference"),
            "money_cash": total("money_cash"),
            "money_mpesa": total("money_mpesa"),
            "expected_money": total("expected_money"),
            "money_received": total("money_received"),
            "attendant_share": total("attendant_share"),
            "money_gap": total("money_gap"),
            "milk_value": money(sum((r.milk_sold * r.milk_price for r in self.days), ZERO)),
            "mala_value": money(sum((r.mala_sold * r.mala_price for r in self.days), ZERO)),
        }


def _alive(query, model):
    return query.filter(model.deleted_at.is_(None))


def _first_day(db: Session, branch_id: str) -> date | None:
    candidates = []
    for model, col in (
        (Delivery, Delivery.branch_id),
        (BranchDay, BranchDay.branch_id),
        (MoneyReceipt, MoneyReceipt.branch_id),
        (MalaEvent, MalaEvent.branch_id),
    ):
        row = _alive(db.query(model.day), model).filter(col == branch_id).order_by(model.day).first()
        if row:
            candidates.append(row[0])
    row = (
        _alive(db.query(Transfer.day), Transfer)
        .filter((Transfer.from_branch_id == branch_id) | (Transfer.to_branch_id == branch_id))
        .order_by(Transfer.day)
        .first()
    )
    if row:
        candidates.append(row[0])
    return min(candidates) if candidates else None


def _period_end(branch: Branch, day: date) -> date:
    return week_bounds(day)[1] if branch.cash_cycle == "weekly" else day


def branch_ledger(
    db: Session, branch: Branch, start: date, end: date, prices: PriceBook | None = None
) -> BranchLedger:
    """Day-by-day ledger for ``start``..``end``.

    Mala stock depends on everything before ``start``, so the simulation runs
    from the branch's first recorded day and only the requested days are
    returned. A weekly branch's money check is reported on the week's last day.
    """
    prices = prices or PriceBook(db)
    first = _first_day(db, branch.id)
    sim_start = min(start, first) if first else start
    sim_end = max(end, _period_end(branch, end))

    def by_day(model, *filters):
        rows = (
            _alive(db.query(model), model)
            .filter(model.day >= sim_start, model.day <= sim_end, *filters)
            .all()
        )
        grouped = defaultdict(list)
        for row in rows:
            grouped[row.day].append(row)
        return grouped

    deliveries = by_day(Delivery, Delivery.branch_id == branch.id)
    reports = {r.day: r for rows in by_day(BranchDay, BranchDay.branch_id == branch.id).values() for r in rows}
    receipts = by_day(MoneyReceipt, MoneyReceipt.branch_id == branch.id)
    mala_events = by_day(MalaEvent, MalaEvent.branch_id == branch.id)
    transfers = by_day(
        Transfer, (Transfer.from_branch_id == branch.id) | (Transfer.to_branch_id == branch.id)
    )

    customers = (
        _alive(db.query(PrepaidCustomer), PrepaidCustomer)
        .filter(PrepaidCustomer.branch_id == branch.id)
        .all()
    )
    customer_ids = {c.id: c for c in customers}
    payments = (
        _alive(db.query(PrepaidPayment), PrepaidPayment)
        .filter(PrepaidPayment.customer_id.in_(list(customer_ids)))
        .all()
        if customer_ids
        else []
    )

    def prepaid_litres(day: date) -> Decimal:
        covered = {
            p.customer_id for p in payments if p.start_day <= day <= p.end_day
        }
        return sum((d(customer_ids[c].daily_litres) for c in covered), ZERO)

    share = d(branch.attendant_rate_per_litre)
    batches: list[MalaBatch] = []
    results: list[BranchDayResult] = []
    period: list[BranchDayResult] = []

    def stock(day: date) -> tuple[Decimal, Decimal]:
        ready = sum((b.litres for b in batches if b.ready_on <= day), ZERO)
        setting = sum((b.litres for b in batches if b.ready_on > day), ZERO)
        return ready, setting

    def take(litres: Decimal, day: date | None) -> Decimal:
        """Remove up to ``litres`` (ready batches only when ``day`` is given)."""
        taken = ZERO
        for batch in batches:
            if litres - taken <= 0:
                break
            if day is not None and batch.ready_on > day:
                continue
            portion = min(batch.litres, litres - taken)
            batch.litres -= portion
            taken += portion
        batches[:] = [b for b in batches if b.litres > 0]
        return taken

    for day in days_between(sim_start, sim_end):
        report = reports.get(day)
        r = BranchDayResult(day=day, reported=report is not None)
        try:
            r.milk_price = prices.price("milk", day)
            r.mala_price = prices.price("mala", day)
        except ValueError as exc:
            r.warnings.append(str(exc))

        events = mala_events.get(day, [])
        starts = [e for e in events if e.kind == "start"]
        if starts:
            # Mala already in the container this morning: replaces the
            # estimate, is ready to sell, and is not a gap.
            r.mala_start = d(starts[-1].litres)
            batches.clear()
            if r.mala_start > 0:
                batches.append(MalaBatch(r.mala_start, day))

        r.delivered = sum((d(x.litres) for x in deliveries.get(day, [])), ZERO)
        for t in transfers.get(day, []):
            incoming = t.to_branch_id == branch.id
            if t.product == "milk":
                if incoming:
                    r.milk_in += d(t.litres)
                else:
                    r.milk_out += d(t.litres)
            elif incoming:
                r.mala_in += d(t.litres)
            else:
                r.mala_out += d(t.litres)
        r.milk_leftover = d(report.milk_leftover) if report else ZERO
        r.prepaid_litres = prepaid_litres(day)
        r.milk_sold = r.delivered + r.milk_in - r.milk_out - r.milk_leftover - r.prepaid_litres
        if r.milk_sold < 0:
            # Something was not entered (a delivery or transfer). Selling a
            # negative amount would make money appear, so count none sold.
            r.warnings.append("More milk was left over than the branch received.")
            r.milk_sold = ZERO
        for receipt in receipts.get(day, []):
            if receipt.method == "mpesa":
                r.money_mpesa += d(receipt.amount)
            else:
                r.money_cash += d(receipt.amount)

        # Mala moved in is ready at once; moved out leaves from the oldest mala.
        if r.mala_in:
            batches.append(MalaBatch(r.mala_in, day))
        if r.mala_out:
            moved = take(r.mala_out, None)
            if moved < r.mala_out:
                r.warnings.append("More mala was sent away than the app thinks was there.")

        # Mala sold: reported, or worked out when the cash period closes.
        if report is not None and report.mala_sold is not None:
            r.mala_sold = d(report.mala_sold)
            r.mala_sold_source = "reported"
            sold = take(r.mala_sold, day)
            if sold < r.mala_sold:
                r.warnings.append("More mala was sold than was ready.")

        for event in (e for e in events if e.kind == "discard"):
            r.mala_discarded += d(event.litres)
            take(d(event.litres), None)

        period.append(r)
        if day == _period_end(branch, day):
            _close_period(branch, period, share, take, stock)
            period = []

        # Leftover milk becomes mala (only where mala is sold).
        if branch.sells_mala and r.milk_leftover > 0:
            ready_now, setting_now = stock(day)
            has_mala = (ready_now + setting_now) > 0
            ready_on = day + (READY_NEXT_DAY if has_mala else READY_FRESH)
            batches.append(MalaBatch(r.milk_leftover, ready_on))
            r.mala_made = r.milk_leftover
        elif not branch.sells_mala and r.milk_leftover > 0:
            r.warnings.append("Leftover milk here should be moved to a branch that makes mala.")

        # A real count overrides the estimate.
        counts = [e for e in events if e.kind == "count"]
        if counts:
            counted = d(counts[-1].litres)
            ready_now, setting_now = stock(day)
            difference = counted - (ready_now + setting_now)
            r.mala_count_difference = difference
            if difference < 0:
                take(-difference, None)
            elif difference > 0:
                batches.append(MalaBatch(difference, day))

        r.mala_ready, r.mala_setting = stock(day)
        r.mala_ready = r.mala_ready if r.mala_ready > 0 else ZERO
        results.append(r)

    wanted = [r for r in results if start <= r.day <= end]
    return BranchLedger(branch.id, branch.name, wanted)


def _close_period(branch, period, share, take, stock) -> None:
    """Money check for one cash period, written onto its last day."""
    last = period[-1]
    received = sum((r.money_cash + r.money_mpesa for r in period), ZERO)
    milk_due = sum((r.milk_sold * (r.milk_price - share) for r in period), ZERO)
    known_mala_due = sum(
        (r.mala_sold * (r.mala_price - share) for r in period if r.mala_sold_source == "reported"),
        ZERO,
    )
    unknown = [r for r in period if r.mala_sold_source != "reported"]

    if branch.sells_mala and unknown:
        net_mala_price = last.mala_price - share
        leftover_money = received - milk_due - known_mala_due
        if leftover_money > 0 and net_mala_price > 0:
            ready, _ = stock(last.day)
            worked_out = min(leftover_money / net_mala_price, ready)
            worked_out = worked_out.quantize(Decimal("0.01"))
            if worked_out > 0:
                take(worked_out, last.day)
                last.mala_sold += worked_out
                last.mala_sold_source = "worked_out"

    mala_due = sum((r.mala_sold * (r.mala_price - share) for r in period), ZERO)
    litres_sold = sum((r.milk_sold + r.mala_sold for r in period), ZERO)
    last.period_start = period[0].day
    last.attendant_share = money(litres_sold * share)
    last.expected_money = money(milk_due + mala_due)
    last.money_received = money(received)
    last.money_gap = money(received - milk_due - mala_due)
