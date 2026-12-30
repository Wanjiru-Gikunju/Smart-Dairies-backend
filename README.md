# Smart Dairies Backend

FastAPI + PostgreSQL backend for the Smart Dairies mobile app: milk collection,
farmer pay, branch sales, mala, money in and out, profit and gap checks. It
follows the Lishe Poa backend layout. The full design is in the
"Smart Dairies app design" doc.

## Layout

| Folder | What is there |
| --- | --- |
| `app/api` | Routes: `auth` (phone + PIN), `sync` (offline push/pull), `dairy` (Today, slips, report, ledger, rates) |
| `app/core` | Database session, sign-in tokens and rate limiting |
| `app/models` | Tables (`database.py`) and request shapes (`schemas.py`) |
| `app/services` | The calculations: `pay`, `branches` (money check + mala), `days` (Today), `reports`, `expenses` |
| `scripts` | `seed.py` (first setup), `import_excel.py` (June to September 2026 history) |
| `tests` | Pytest suite (SQLite, no Docker needed) |

## Run locally

```bash
python3 -m venv .venv
./.venv/bin/pip install -r requirements.txt
cp .env.example .env

docker compose up -d postgres          # PostgreSQL on localhost:5435
./.venv/bin/alembic upgrade head       # create the tables
./.venv/bin/python -m scripts.seed --name "Margaret" --phone 07XXXXXXXX --start-month 2027-01
./.venv/bin/python -m scripts.import_excel "/path/to/milk-records/2026" --year 2026 --dry-run
./.venv/bin/python -m scripts.import_excel "/path/to/milk-records/2026" --year 2026
./.venv/bin/uvicorn app.main:app --reload
```

API docs: http://localhost:8000/docs. Or run everything in Docker:
`docker compose up -d --build` (migrations run on start).

## Tests

```bash
./.venv/bin/python -m pytest -q
```

## Main endpoints (all under `/api/v1`)

| Endpoint | Purpose |
| --- | --- |
| `POST /auth/login` | Phone + PIN, returns access and refresh tokens |
| `POST /sync/push`, `GET /sync/pull?since=` | Offline sync of every record Margaret enters |
| `GET /today?day=` | Day path steps, milk gauge, branch cards, gaps |
| `GET /months/{y}/{m}/rates`, `POST` same | This month's rates screen, confirm rates on the 1st |
| `POST /farmers/{id}/rate-change` | Mid-month rate change from a chosen day |
| `GET /farmers/{id}/statement?year=&month=` | One farmer's slip |
| `GET /months/{y}/{m}/statements` | Month-end list of all farmers |
| `GET /months/{y}/{m}/report` | Monthly report and profit |
| `GET /branches/{id}/ledger?start=&end=` | Branch money check and mala stock, day by day |

## Rules worth knowing

- Records made on the phone carry an id made on the phone, so a retry never
  duplicates. Deletes are soft (`deleted_at`) so they sync.
- A month marked as paid for a farmer can no longer be changed.
- Branch money is checked daily (Kahiga, Subukia Centre) or weekly
  (Mathare). When mala sold is not reported it is worked out from the money,
  so a shortfall shows up as missing mala at the next mala count.
- Fixed monthly costs (worker KSh 8,000, Subukia rent KSh 5,000, Kahiga rent
  KSh 400) are added automatically from the `--start-month` given to the seed.
