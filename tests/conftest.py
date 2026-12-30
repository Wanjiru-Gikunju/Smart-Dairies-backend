import os
import tempfile
from datetime import date

import pytest

_DB_FILE = os.path.join(tempfile.mkdtemp(prefix="smartdairies-test-"), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_FILE}"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402

from app.core.database import Base, SessionLocal, engine  # noqa: E402
from app.core.security import login_rate_limiter  # noqa: E402
from app.main import app  # noqa: E402
from scripts.seed import fixed_id, seed  # noqa: E402


@event.listens_for(engine, "connect")
def _sqlite_foreign_keys(connection, _record):
    connection.execute("PRAGMA foreign_keys=ON")


KAHIGA = fixed_id("branch", "Kahiga")
SUBUKIA = fixed_id("branch", "Subukia Centre")
MATHARE = fixed_id("branch", "Mathare")
GIKUNJU = fixed_id("farmer", "Gikunju")
PHONE = "0712345678"
PIN = "2468"


@pytest.fixture()
def db():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    login_rate_limiter.reset()
    session = SessionLocal()
    seed(session, date(2026, 10, 1), ("Margaret", PHONE, PIN))
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def client(db):
    with TestClient(app) as test_client:
        response = test_client.post("/api/v1/auth/login", json={"phone": PHONE, "pin": PIN})
        assert response.status_code == 200, response.text
        test_client.headers["Authorization"] = f"Bearer {response.json()['access_token']}"
        yield test_client
