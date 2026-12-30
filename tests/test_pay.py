from datetime import date
from decimal import Decimal as D

from app.models.database import Advance, Collection, Farmer, FarmerRate
from app.services.pay import farmer_statement, suggested_rates
from tests.conftest import GIKUNJU


def _farmer(db, name="Kiiru"):
    farmer = Farmer(name=name)
    db.add(farmer)
    db.flush()
    return farmer


def _collect(db, farmer, day, morning=None, evening=None):
    for session, litres in (("morning", morning), ("evening", evening)):
        if litres is not None:
            db.add(Collection(farmer_id=farmer.id, day=day, session=session, litres=D(str(litres))))


def test_month_rate_and_advance(db):
    farmer = _farmer(db)
    db.add(FarmerRate(farmer_id=farmer.id, effective_from=date(2026, 10, 1), rate_per_litre=D("43")))
    _collect(db, farmer, date(2026, 10, 1), 10, 5)
    _collect(db, farmer, date(2026, 10, 2), 8)
    db.add(Advance(farmer_id=farmer.id, day=date(2026, 10, 10), amount=D("300"), note="School fees"))
    db.commit()

    s = farmer_statement(db, farmer, 2026, 10)
    assert s.morning_litres == D("18") and s.evening_litres == D("5")
    assert s.gross_amount == D("989.00")  # 23 L x 43
    assert s.amount_to_pay == D("689.00")
    assert [seg.rate for seg in s.segments] == [D("43")]


def test_mid_month_rate_change_splits_the_slip(db):
    farmer = _farmer(db)
    db.add(FarmerRate(farmer_id=farmer.id, effective_from=date(2026, 9, 1), rate_per_litre=D("40")))
    db.add(FarmerRate(farmer_id=farmer.id, effective_from=date(2026, 9, 15), rate_per_litre=D("43")))
    _collect(db, farmer, date(2026, 9, 1), 10)
    _collect(db, farmer, date(2026, 9, 14), 10)
    _collect(db, farmer, date(2026, 9, 15), 10)
    _collect(db, farmer, date(2026, 9, 30), 10)
    db.commit()

    s = farmer_statement(db, farmer, 2026, 9)
    assert [(seg.start, seg.end, seg.rate, seg.litres) for seg in s.segments] == [
        (date(2026, 9, 1), date(2026, 9, 14), D("40"), D("20")),
        (date(2026, 9, 15), date(2026, 9, 30), D("43"), D("20")),
    ]
    assert s.gross_amount == D("1660.00")  # 20x40 + 20x43


def test_advance_bigger_than_pay_carries_into_next_month(db):
    farmer = _farmer(db)
    db.add(FarmerRate(farmer_id=farmer.id, effective_from=date(2026, 9, 1), rate_per_litre=D("40")))
    _collect(db, farmer, date(2026, 9, 5), 10)  # 400
    db.add(Advance(farmer_id=farmer.id, day=date(2026, 9, 6), amount=D("1000")))
    _collect(db, farmer, date(2026, 10, 5), 50)  # 2000
    db.commit()

    sept = farmer_statement(db, farmer, 2026, 9)
    assert sept.amount_to_pay == D("0.00") and sept.carried_forward == D("600.00")
    octo = farmer_statement(db, farmer, 2026, 10)
    assert octo.brought_forward == D("600.00") and octo.amount_to_pay == D("1400.00")


def test_missing_rate_is_flagged(db):
    farmer = _farmer(db)
    _collect(db, farmer, date(2026, 10, 3), 5)
    db.commit()
    s = farmer_statement(db, farmer, 2026, 10)
    assert s.missing_rate_days == [date(2026, 10, 3)]


def test_gikunju_is_valued_at_selling_price_and_never_paid(db):
    gikunju = db.get(Farmer, GIKUNJU)
    _collect(db, gikunju, date(2026, 10, 1), 6, 4)
    db.commit()
    s = farmer_statement(db, gikunju, 2026, 10)
    assert s.gross_amount == D("700.00")  # 10 L x 70
    assert s.amount_to_pay == D("0")


def test_rates_screen_suggests_last_months_rate(db):
    farmer = _farmer(db)
    db.add(FarmerRate(farmer_id=farmer.id, effective_from=date(2026, 9, 1), rate_per_litre=D("42")))
    db.commit()
    rows = suggested_rates(db, 2026, 10)
    row = next(r for r in rows if r["farmer_id"] == farmer.id)
    assert row["rate"] == D("42") and row["confirmed"] is False
