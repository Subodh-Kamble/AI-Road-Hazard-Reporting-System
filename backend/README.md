# AI-Based Road Hazard Reporting and Verification System — Backend

B.E. Computer Engineering Final-Year Project — Modular Monolith Backend (Python 3.12, FastAPI, PostgreSQL + PostGIS, SQLAlchemy 2, Alembic).

## Prerequisites

- **Python 3.12**
- **Docker** & **Docker Compose** (for PostgreSQL 17 + PostGIS 3.5)

## Quickstart (Windows PowerShell)

1. **Create a virtual environment and install dependencies**
   ```powershell
   cd backend
   py -3.12 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt -r requirements-dev.txt
   ```
   *(If you manage Python 3.12 with `uv`, run `uv venv .venv --python 3.12 --seed` instead of `py -3.12 -m venv .venv`.)*

2. **Create environment configuration**
   ```powershell
   Copy-Item .env.example .env
   ```

3. **Start PostgreSQL + PostGIS (from repository root)**
   ```powershell
   cd ..
   docker compose up -d db
   ```
   Wait until the container is healthy (`docker compose ps`). The init script automatically creates `roadhazard_test` with PostGIS enabled.

4. **Run database migrations and seed reference data**
   ```powershell
   cd backend
   alembic upgrade head
   python -m app.seed
   ```

5. **Lint and run tests**
   ```powershell
   ruff check .
   pytest -v
   ```

6. **Start the API server**
   ```powershell
   uvicorn app.main:app --reload
   ```
   Verify endpoints in another PowerShell window:
   ```powershell
   Invoke-RestMethod http://127.0.0.1:8000/api/v1/health
   Invoke-RestMethod http://127.0.0.1:8000/api/v1/health/ready
   ```
   Interactive OpenAPI documentation is available at `http://127.0.0.1:8000/docs`.

## Architecture

- **API prefix**: `/api/v1`
- **Layout**: `backend/app/core/` (config, logging, error envelope), `backend/app/database/` (base, session), `backend/app/models/` (17 SQLAlchemy 2 models), `backend/app/schemas/`, `backend/app/services/`, `backend/app/api/v1/`.
- **Database**: PostgreSQL 17 + PostGIS 3.5 (`postgis/postgis:17-3.5`) on `127.0.0.1:5432`.
- **Duplicate detection note**: Default duplicate-scoring parameters (`DUPLICATE_RADIUS_M=50.0`, `DUPLICATE_WINDOW_DAYS=90`, `DUPLICATE_THRESHOLD=0.75`, and weights `0.40 / 0.35 / 0.15 / 0.10`) are **untuned** baseline settings and should be calibrated against field reports before production tuning.
- **Community verification GPS note**: Client/browser GPS coordinates (`latitude`, `longitude`) can be spoofed by callers; proximity enforcement (`VERIFICATION_RADIUS_M=200.0`) relies on server-side `ST_Distance` computation (without storing exact voter coordinates) alongside account-age (`10 min`), one-vote-per-report, and 24h vote caps (`20/day`).
