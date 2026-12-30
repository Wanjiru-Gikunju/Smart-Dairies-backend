import uuid
from datetime import date
from decimal import Decimal as D

from app.models.database import Expense
from app.services.expenses import ensure_recurring_expenses
from tests.conftest import GIKUNJU, KAHIGA, PIN


def uid() -> str:
    return str(uuid.uuid4())


def push(client, *changes):
    response = client.post("/api/v1/sync/push", json={"changes": list(changes)})
    assert response.status_code == 200, response.text
    return response.json()["results"]


def upsert(table, record_id, **data):
    return {"table": table, "op": "upsert", "id": record_id, "data": data}


def test_login_rejects_wrong_pin(client):
    response = client.post("/api/v1/auth/login", json={"phone": "+254712345678", "pin": "0000"})
    assert response.status_code == 401


def test_login_accepts_any_phone_format(client):
    response = client.post("/api/v1/auth/login", json={"phone": "+254 712 345 678", "pin": PIN})
    assert response.status_code == 200


def test_requires_sign_in(db):
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as anonymous:
        assert anonymous.get("/api/v1/today").status_code == 401


def test_push_is_idempotent_and_pull_returns_records(client):
    farmer = uid()
    collection = uid()
    changes = [
        upsert("farmers", farmer, name="Kiiru"),
        upsert("collections", collection, farmer_id=farmer, day="2026-10-06", session="morning", litres="12.5"),
    ]
    assert [r["status"] for r in push(client, *changes)] == ["saved", "saved"]
    assert [r["status"] for r in push(client, *changes)] == ["saved", "saved"]

    pulled = client.get("/api/v1/sync/pull").json()["changes"]
    rows = [c for c in pulled["collections"] if c["id"] == collection]
    assert len(rows) == 1 and D(rows[0]["litres"]) == D("12.5")


def test_same_slot_with_new_id_updates_existing_record(client):
    farmer = uid()
    first, second = uid(), uid()
    push(client, upsert("farmers", farmer, name="Kiiru"))
    push(client, upsert("collections", first, farmer_id=farmer, day="2026-10-06", session="evening", litres="5"))
    result = push(
        client, upsert("collections", second, farmer_id=farmer, day="2026-10-06", session="evening", litres="7")
    )[0]
    assert result["status"] == "saved" and result["server_id"] == first


def test_delete_then_enter_again(client):
    farmer, entry = uid(), uid()
    push(client, upsert("farmers", farmer, name="Kiiru"))
    push(client, upsert("collections", entry, farmer_id=farmer, day="2026-10-06", session="morning", litres="5"))
    assert push(client, {"table": "collections", "op": "delete", "id": entry})[0]["status"] == "deleted"
    again = push(
        client, upsert("collections", uid(), farmer_id=farmer, day="2026-10-06", session="morning", litres="6")
    )[0]
    assert again["status"] == "saved" and again["server_id"] == entry


def test_bad_values_are_rejected_with_a_reason(client):
    farmer = uid()
    push(client, upsert("farmers", farmer, name="Kiiru"))
    result = push(
        client, upsert("collections", uid(), farmer_id=farmer, day="2026-10-06", session="noon", litres="5")
    )[0]
    assert result["status"] == "rejected" and "session" in result["error"]


def test_paid_month_is_locked(client):
    farmer = uid()
    push(
        client,
        upsert("farmers", farmer, name="Kiiru"),
        upsert("farmer_payments", uid(), farmer_id=farmer, year=2026, month=9, amount_paid="100", paid_on="2026-09-30"),
    )
    result = push(
        client, upsert("collections", uid(), farmer_id=farmer, day="2026-09-10", session="morning", litres="5")
    )[0]
    assert result["status"] == "rejected" and "already paid" in result["error"]
    response = client.post(
        f"/api/v1/farmers/{farmer}/rate-change", json={"rate_per_litre": "45", "effective_from": "2026-09-15"}
    )
    assert response.status_code == 409


def test_confirm_rates_and_change_mid_month(client):
    farmer = uid()
    push(client, upsert("farmers", farmer, name="Kiiru"))
    response = client.post(
        "/api/v1/months/2026/10/rates", json={"rates": [{"farmer_id": farmer, "rate_per_litre": "43"}]}
    )
    assert response.status_code == 200
    row = next(r for r in response.json() if r["farmer_id"] == farmer)
    assert row["confirmed"] is True

    response = client.post(
        f"/api/v1/farmers/{farmer}/rate-change", json={"rate_per_litre": "45", "effective_from": "2026-10-15"}
    )
    assert response.status_code == 200
    push(
        client,
        upsert("collections", uid(), farmer_id=farmer, day="2026-10-10", session="morning", litres="10"),
        upsert("collections", uid(), farmer_id=farmer, day="2026-10-20", session="morning", litres="10"),
    )
    slip = client.get(f"/api/v1/farmers/{farmer}/statement", params={"year": 2026, "month": 10}).json()
    assert [D(s["rate"]) for s in slip["segments"]] == [D("43"), D("45")]
    assert D(slip["gross_amount"]) == D("880")


def test_today_shows_steps_gauge_and_gaps(client):
    farmer = uid()
    push(
        client,
        upsert("farmers", farmer, name="Kiiru"),
        upsert("collections", uid(), farmer_id=farmer, day="2026-10-06", session="morning", litres="50"),
        upsert("collections", uid(), farmer_id=GIKUNJU, day="2026-10-06", session="morning", litres="20"),
        upsert("deliveries", uid(), branch_id=KAHIGA, day="2026-10-06", session="morning", litres="65"),
        upsert("home_use", uid(), day="2026-10-06", litres="2", note="Grandfather"),
    )
    today = client.get("/api/v1/today", params={"day": "2026-10-06"}).json()
    steps = {s["key"]: s["done"] for s in today["steps"]}
    assert steps["morning_milk"] and steps["morning_delivery"] and not steps["evening_milk"]
    assert today["next_step"] == "evening_milk"
    assert D(today["gauge"]["gap"]) == D("3")
    assert D(today["collected"]["own_supply"]) == D("20")
    assert today["gaps"][0]["kind"] == "collection"


def test_recurring_costs_are_added_once(db):
    ensure_recurring_expenses(db, 2026, 10)
    ensure_recurring_expenses(db, 2026, 10)
    expenses = db.query(Expense).filter(Expense.day == date(2026, 10, 1)).all()
    assert sorted(e.amount for e in expenses) == [D("400"), D("5000"), D("8000")]
    assert ensure_recurring_expenses(db, 2026, 9) == []  # before the start month


def test_month_report_profit(client):
    farmer = uid()
    push(
        client,
        upsert("farmers", farmer, name="Kiiru"),
        upsert("farmer_rates", uid(), farmer_id=farmer, effective_from="2026-10-01", rate_per_litre="40"),
        upsert("collections", uid(), farmer_id=farmer, day="2026-10-06", session="morning", litres="100"),
        upsert("deliveries", uid(), branch_id=KAHIGA, day="2026-10-06", session="morning", litres="100"),
        upsert("branch_days", uid(), branch_id=KAHIGA, day="2026-10-06", milk_leftover="0"),
        upsert("money_receipts", uid(), branch_id=KAHIGA, day="2026-10-06", method="mpesa", amount="6500"),
        upsert("expenses", uid(), day="2026-10-06", category="fuel", amount="300"),
        upsert("expenses", uid(), day="2026-10-07", category="family", amount="3000"),
    )
    report = client.get("/api/v1/months/2026/10/report").json()
    assert D(report["money_in"]["total"]) == D("7000")  # 100 L x 70
    out = {k: D(v) for k, v in report["money_out"].items()}
    assert out["farmers"] == D("4000") and out["attendants"] == D("500") and out["fuel"] == D("300")
    assert out["worker"] == D("8000") and out["rent"] == D("5400")
    assert D(report["profit"]) == D("7000") - D("4000") - D("500") - D("300") - D("8000") - D("5400")
    assert D(report["family_money"]) == D("3000")  # not counted against profit


def test_home_use_records_which_milking(client):
    change = {
        "table": "home_use",
        "op": "upsert",
        "id": "11111111-1111-4111-8111-111111111111",
        "data": {"day": "2026-10-06", "session": "morning", "litres": "2", "note": "Grandfather"},
    }
    response = client.post("/api/v1/sync/push", json={"changes": [change]})
    assert response.json()["results"][0]["status"] == "saved"
    rows = client.get("/api/v1/sync/pull").json()["changes"]["home_use"]
    assert rows[0]["session"] == "morning"
