from datetime import date
from decimal import Decimal as D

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
from app.services.branches import branch_ledger
from tests.conftest import KAHIGA, MATHARE, SUBUKIA

DAY = date(2026, 10, 6)  # a Tuesday


def _deliver(db, branch, day, litres, session="morning"):
    db.add(Delivery(branch_id=branch, day=day, session=session, litres=D(str(litres))))


def _money(db, branch, day, amount, method="cash"):
    db.add(MoneyReceipt(branch_id=branch, day=day, method=method, amount=D(str(amount))))


def _ledger(db, branch_id, start, end=None):
    return branch_ledger(db, db.get(Branch, branch_id), start, end or start)


def test_kahiga_money_check_with_attendant_share(db):
    _deliver(db, KAHIGA, DAY, 65)
    db.add(BranchDay(branch_id=KAHIGA, day=DAY, milk_leftover=D("5")))
    # 60 L sold: 60 x 70 = 4200, attendant keeps 60 x 5 = 300, hands over 3900.
    _money(db, KAHIGA, DAY, 2000, "mpesa")
    _money(db, KAHIGA, DAY, 1550, "cash")
    db.commit()

    r = _ledger(db, KAHIGA, DAY).days[0]
    assert r.milk_sold == D("60")
    assert r.attendant_share == D("300.00")
    assert r.expected_money == D("3900.00")
    assert r.money_gap == D("-350.00")  # KSh 350 missing


def test_leftover_becomes_mala_after_two_days_when_container_empty(db):
    _deliver(db, SUBUKIA, DAY, 30, "evening")
    db.add(BranchDay(branch_id=SUBUKIA, day=DAY, milk_leftover=D("4")))
    db.commit()

    days = _ledger(db, SUBUKIA, DAY, date(2026, 10, 8)).days
    assert (days[0].mala_setting, days[0].mala_ready) == (D("4"), D("0"))
    assert days[1].mala_setting == D("4")  # still setting the next day
    assert days[2].mala_ready == D("4")  # ready after 2 days


def test_leftover_added_to_existing_mala_is_ready_next_day(db):
    db.add(Transfer(day=DAY, from_branch_id=KAHIGA, to_branch_id=SUBUKIA, product="mala", litres=D("3")))
    db.add(BranchDay(branch_id=SUBUKIA, day=DAY, milk_leftover=D("2")))
    db.commit()

    days = _ledger(db, SUBUKIA, DAY, date(2026, 10, 7)).days
    assert days[0].mala_ready == D("3") and days[0].mala_setting == D("2")
    assert days[1].mala_ready == D("5")


def test_mala_sold_is_worked_out_from_the_money(db):
    # 10 L of ready mala at Subukia (no attendant share there).
    db.add(Transfer(day=DAY, from_branch_id=KAHIGA, to_branch_id=SUBUKIA, product="mala", litres=D("10")))
    next_day = date(2026, 10, 7)
    _deliver(db, SUBUKIA, next_day, 20, "evening")
    db.add(BranchDay(branch_id=SUBUKIA, day=next_day, milk_leftover=D("0")))
    _money(db, SUBUKIA, next_day, 20 * 70 + 3 * 80)  # 20 L milk + 3 L mala
    db.commit()

    r = _ledger(db, SUBUKIA, next_day).days[0]
    assert r.mala_sold == D("3.00") and r.mala_sold_source == "worked_out"
    assert r.money_gap == D("0.00")
    assert r.mala_ready == D("7.00")


def test_mala_count_shows_missing_mala(db):
    db.add(Transfer(day=DAY, from_branch_id=KAHIGA, to_branch_id=SUBUKIA, product="mala", litres=D("9")))
    db.add(MalaEvent(branch_id=SUBUKIA, day=DAY, kind="count", litres=D("6")))
    db.commit()

    r = _ledger(db, SUBUKIA, DAY).days[0]
    assert r.mala_count_difference == D("-3")
    assert r.mala_ready == D("6")


def test_discarded_mala_leaves_the_stock(db):
    db.add(Transfer(day=DAY, from_branch_id=KAHIGA, to_branch_id=SUBUKIA, product="mala", litres=D("5")))
    db.add(MalaEvent(branch_id=SUBUKIA, day=DAY, kind="discard", litres=D("2")))
    db.commit()
    r = _ledger(db, SUBUKIA, DAY).days[0]
    assert r.mala_discarded == D("2") and r.mala_ready == D("3")


def test_prepaid_customers_milk_is_not_a_gap(db):
    customer = PrepaidCustomer(name="Wanjiku", branch_id=SUBUKIA, daily_litres=D("0.75"))
    db.add(customer)
    db.flush()
    db.add(
        PrepaidPayment(
            customer_id=customer.id,
            paid_on=date(2026, 10, 1),
            amount=D("1575"),
            start_day=date(2026, 10, 1),
            end_day=date(2026, 10, 30),
        )
    )
    _deliver(db, SUBUKIA, DAY, 10.75, "evening")
    db.add(BranchDay(branch_id=SUBUKIA, day=DAY, milk_leftover=D("0")))
    _money(db, SUBUKIA, DAY, 700)
    db.commit()

    r = _ledger(db, SUBUKIA, DAY).days[0]
    assert r.prepaid_litres == D("0.75")
    assert r.milk_sold == D("10.00")
    assert r.money_gap == D("0.00")


def test_mathare_is_checked_weekly(db):
    monday = date(2026, 10, 5)
    for offset in range(7):
        day = date(2026, 10, 5 + offset)
        _deliver(db, MATHARE, day, 15, "evening")
        db.add(BranchDay(branch_id=MATHARE, day=day, milk_leftover=D("0")))
    # 105 L x (70 - 5) = 6825 expected for the week, handed over on Sunday.
    _money(db, MATHARE, date(2026, 10, 11), 6825)
    db.commit()

    days = _ledger(db, MATHARE, monday, date(2026, 10, 11)).days
    assert all(r.money_gap is None for r in days[:-1])
    sunday = days[-1]
    assert sunday.period_start == monday
    assert sunday.expected_money == D("6825.00")
    assert sunday.money_gap == D("0.00")


def test_milk_moved_between_branches(db):
    _deliver(db, KAHIGA, DAY, 40)
    _deliver(db, SUBUKIA, DAY, 30, "evening")
    db.add(Transfer(day=DAY, from_branch_id=SUBUKIA, to_branch_id=KAHIGA, product="milk", litres=D("10")))
    db.add(BranchDay(branch_id=KAHIGA, day=DAY, milk_leftover=D("0")))
    db.add(BranchDay(branch_id=SUBUKIA, day=DAY, milk_leftover=D("0")))
    db.commit()
    assert _ledger(db, KAHIGA, DAY).days[0].milk_sold == D("50")
    assert _ledger(db, SUBUKIA, DAY).days[0].milk_sold == D("20")


def test_mala_already_here_is_the_starting_stock(db):
    # Margaret's test: 10 L already at Kahiga, 1 L sold, 10 L moved in from
    # Subukia in the evening. All of it adds up: 19 L, and no gap.
    db.add(MalaEvent(branch_id=KAHIGA, day=DAY, kind="start", litres=D("10")))
    db.add(BranchDay(branch_id=KAHIGA, day=DAY, milk_leftover=D("0"), mala_sold=D("1")))
    db.add(Transfer(day=DAY, from_branch_id=SUBUKIA, to_branch_id=KAHIGA, product="mala", litres=D("10")))
    db.commit()

    r = _ledger(db, KAHIGA, DAY).days[0]
    assert r.mala_start == D("10")
    assert r.mala_ready == D("19")
    assert r.mala_count_difference is None
    assert not any("More mala" in w for w in r.warnings)


def test_mala_already_here_replaces_the_estimate_later_on(db):
    db.add(Transfer(day=DAY, from_branch_id=SUBUKIA, to_branch_id=KAHIGA, product="mala", litres=D("4")))
    next_day = date(2026, 10, 7)
    db.add(MalaEvent(branch_id=KAHIGA, day=next_day, kind="start", litres=D("6")))
    db.commit()

    days = _ledger(db, KAHIGA, DAY, next_day).days
    assert days[0].mala_ready == D("4")
    assert days[1].mala_ready == D("6") and days[1].mala_count_difference is None

