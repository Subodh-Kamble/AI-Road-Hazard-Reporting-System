# Project Progress

## Backend Modules
- **B01 — Backend Foundation and Database Schema**: `VERIFIED`
  - FastAPI application factory, typed config, logging with `X-Request-ID`, standardized error handling
  - SQLAlchemy 2 + GeoAlchemy2 PostGIS models (17 tables), Alembic migrations (`0001`, `0002`), idempotent seed script
  - Health endpoints (`/api/v1/health`, `/api/v1/health/ready`) and automated test suite
- **B02 — Authentication and Role-Based Access**: `VERIFIED`
  - Argon2id password hashing, JWT access tokens (15 min, fixed `HS256`), httpOnly `SameSite=Lax` refresh cookies with rotation & reuse revocation
  - Endpoints `/api/v1/auth/{register,login,refresh,logout,me,password/forgot,password/reset}`, `get_current_user` & `require_roles(...)` RBAC guards
  - In-memory sliding-window rate limiter (`5/min` per IP & email, single-process), `python -m app.cli create-admin`, and automated auth/RBAC tests
- **B03 — Profile and User Management**: `VERIFIED`
  - Self-service profile endpoints (`GET/PATCH /api/v1/users/me`, `POST /api/v1/users/me/password` revoking refresh tokens)
  - Admin user management (`/api/v1/users`, role/active/department/search filters, self & last-admin guards, soft delete), departments (`/api/v1/departments`), and hazard categories (`GET /api/v1/categories`, admin `PATCH /api/v1/categories/{id}`)
  - Standardized `{items, total, page, page_size}` pagination and transactional `audit_logs` without sensitive values
- **B04 — Media Uploads and Hazard Reporting API**: `PLANNED`
- **B05 — Duplicate Detection, Community Verification and Severity Scoring**: `PLANNED`
- **B06 — Authority Assignment, Status Workflow and Notifications**: `PLANNED`

## AI Modules
- **AI01 — Hazard Image Classification / Detection Pipeline**: `NOT STARTED`

## Frontend Modules
- **FE01 — Citizen & Authority Web Interface**: `NOT STARTED`
