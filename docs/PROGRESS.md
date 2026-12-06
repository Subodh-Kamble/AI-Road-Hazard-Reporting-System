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
- **B04 — Secure Image Storage**: `VERIFIED`
  - `StorageBackend` interface (`save`, `open`, `delete`, `exists`) and `LocalStorageBackend` with strict path-traversal protection and atomic writes under `UPLOAD_DIR`
  - `image_service` supporting JPEG/PNG/WebP by content decoding, chunked `MAX_IMAGE_MB` enforcement, `MAX_IMAGE_PIXELS` and `>= 320x320` checks, EXIF orientation transpose + full metadata stripping, server-generated `YYYY/MM/<uuid>.<ext>` keys, SHA-256 hashing, and rollback cleanup
- **B05 — Hazard Reports and Status Engine**: `VERIFIED`
  - Multipart report submission (`POST /api/v1/reports`, 1–3 photos, coordinate & active category checks, PostGIS `POINT(lon lat)`, 24h submission rate limit, atomic rollback cleanup)
  - Report retrieval, `/api/v1/reports/mine` filtering/pagination, owner edit/soft-delete locks while `submitted`, visibility matrix, chronological history, and authorized image streaming
  - Centralized `status_service.transition` engine with `SELECT ... FOR UPDATE` row locking, role/assignee authorization, mandatory remarks, and `resolved_at` lifecycle
- **B06 — AI Detection Interface and Analysis Pipeline**: `VERIFIED`
  - `HazardDetector` contract (`Detection`, `DetectionResult`, `DetectorUnavailable`), honest `NullDetector`, factory (`AI_DETECTOR=none`), and OpenCV/NumPy image preprocessing + quality checks (`is_blurry`, `is_too_dark`, `is_too_bright`)
  - Background analysis pipeline via FastAPI `BackgroundTasks` with isolated DB sessions, `match`/`mismatch`/`uncertain`/`unavailable` verdicts, ordered `post_analysis_hooks`, and `python -m app.cli reprocess`
  - Visibility-enforced `GET /api/v1/reports/{id}/analysis` and admin `POST /api/v1/reports/{id}/analysis/rerun` (`202 Accepted`)
- **B07 — Duplicate Report Detection**: `VERIFIED`
  - 64-bit `imagehash.phash` calculation on upload + `python -m app.cli backfill-phash`, `duplicate_matches.factors` migration (`0003`)
  - Configurable weighted candidate scoring (`50m`, `90d`, `0.40 distance + 0.35 image + 0.15 category + 0.10 time`, rescaled when `image_score` missing, `exact_copy` SHA-256 flag, threshold `0.75`) via idempotent `post_analysis` hook
  - Admin review APIs (`GET /api/v1/duplicates`, `GET /api/v1/reports/{id}/duplicates`, `POST /api/v1/duplicates/{id}/decision`, `DELETE /api/v1/reports/{id}/duplicate-link`) with earliest-primary linking, chain/cycle prevention, assignment blocking, primary status visibility, and audit logging
- **B08 — Geospatial and Map APIs**: `VERIFIED`
  - PostGIS `ST_DWithin` / `ST_Distance` nearby search (`GET /api/v1/geo/nearby`, default `1000m`, max `10000m`, nearest-first paginated `NearbyReportOut`)
  - Spatial-index-backed (`ix_hazard_reports_location`) bounding-box map endpoint (`GET /api/v1/geo/map`, lightweight `MapMarkerOut` capped at 500 with `truncated` flag)
  - Role-based geospatial visibility (citizen non-deleted/non-rejected without reporter identity, assigned authority scope, admin full non-deleted visibility) and admin `PATCH /api/v1/reports/{id}/location-risk` (`0..1`) with atomic audit log
- **B09 — Community Verification**: `VERIFIED`
  - Nearby citizen eligibility (`GET /api/v1/verifications/eligible`), immutable `confirm`/`dispute` voting (`POST /api/v1/reports/{id}/verifications`), and aggregate summary (`GET /api/v1/reports/{id}/verifications`)
  - Configurable eligibility & abuse controls (`submitted`/`under_review`/`verified`, not own/deleted/duplicate, `200 m` server-side PostGIS distance without storing voter coordinates, `10 min` min account age, `20/24h` cap, `409 ALREADY_VOTED` unique-constraint guard)
  - Laplace confidence `(confirms+1)/(confirms+disputes+2)`, voter identity privacy for non-admins, `post_verification_hooks` priority hook list, and README browser-GPS spoofing disclosure
- **B10 — Severity and Priority**: `VERIFIED`
  - Configurable `backend/app/core/priority_rules.yaml` (`rules_version: 1.0.0`, weights `0.35/0.20/0.15/0.20/0.10`, bands `75/55/35`) validated strictly at application startup
  - Explainable `severity_service` computing score from category `base_risk`, `location_risk`, AI confidence (with automatic rescaling when unavailable or unsupported), B09 community confidence, and age (frozen at resolution/rejection), inserting `severity_records` only on score/version changes
  - Automatic recalculation on analysis, vote, location-risk, category change, and reopen, plus `python -m app.cli recalc-priority`, visibility-enforced `GET /api/v1/reports/{id}/priority`, and audited admin manual severity overrides (`POST`/`DELETE /api/v1/reports/{id}/priority/override`)
- **B11 — Admin and Authority Management**: `VERIFIED`
  - Admin work queue & unified case inspection (`GET /api/v1/admin/reports` with status/severity/category/department/date/search/has_pending_duplicate/priority|created sort; `GET /api/v1/admin/reports/{id}` aggregating report, reporter, analysis, duplicates, votes, priority, assignments, history)
  - Audited admin status transitions (`POST /api/v1/reports/{id}/status` via `status_service`), category corrections (`PATCH /api/v1/reports/{id}/category` recalculating priority), atomic assignment/reassignment with row locking & historical retention (`POST /api/v1/reports/{id}/assignments`, linked-duplicate block, active same-department assignee check), and unassign (`DELETE /api/v1/assignments/{id}`)
  - Scoped authority workflow (`GET /api/v1/authority/reports`, `GET /api/v1/authority/reports/{id}`, `POST /api/v1/authority/reports/{id}/start`, `POST /api/v1/authority/reports/{id}/resolve` with mandatory `resolution_notes >= 10`) completing `submitted -> resolved` end-to-end through the API
- **B12 — Status History and Audit Views**: `VERIFIED`
  - Read-only chronological report timeline (`GET /api/v1/reports/{id}/timeline`) with role-scoped visibility (`actor_name` restricted to admins; actor role/department, public remarks, rejection reason, and resolution notes preserved for authorized viewers)
  - Read-only admin audit log explorer (`GET /api/v1/admin/audit-logs` with actor/action/entity/date filters and pagination) with key-based sensitive field redaction via `sanitize_audit_details`
  - Read-only authority workload & activity endpoints (`GET /api/v1/admin/authorities/{user_id}/activity` for admins, `GET /api/v1/authority/activity` for authority users), plus full B03–B11 mutation audit verification documented in `docs/AUDIT_COVERAGE.md`
- **B13 — Analytics APIs**: `VERIFIED`
  - SQL-aggregated admin analytics (`/api/v1/analytics/{overview,categories,severity,trends,locations,resolution,authorities}`) and authority-scoped `/api/v1/analytics/my-department` with shared `from`, `to`, `category`, and `department` filters
  - `Asia/Kolkata` date/period grouping with zero-filled empty week/month buckets, `pending = submitted + under_review`, soft-delete exclusion, separate `linked_duplicates` counting, and `null` averages when no resolved data exists
  - PostGIS `EPSG:3857` grid snapping (`cell_m`, default `500m`) transformed to WGS84 cell centres (`count`, `unresolved`, `critical`), SQL `percentile_cont(0.5)` medians, open age buckets, and deterministic fixture + timezone + permission tests
- **B14 — In-App Notifications**: `VERIFIED`
  - Migration `0004_notification_event_key` adding `notifications.event_key` with partial unique index `uq_notifications_user_event_key` for DB-enforced retry idempotency (`ON CONFLICT DO NOTHING`)
  - In-transaction event triggers: owner status change (`status_service.transition`), owner duplicate linked (`duplicate_service.decide_duplicate_match`), authority assignment/reassignment (`assignment_service.assign_report`), and admins new critical report (`severity_service`)
  - User-scoped APIs (`GET /api/v1/notifications` paginated with `unread` filter, `GET /api/v1/notifications/unread-count`, `POST /api/v1/notifications/{id}/read`, `POST /api/v1/notifications/read-all`) enforcing `404` isolation on foreign notifications

## AI Modules
- **A01 — Dataset Research, Acquisition and Audit**: `VERIFIED`
  - Isolated Python `3.12.12` ML environment (`ml/.venv`, `ml/requirements.txt`) on `E:` drive (`92.5 GB` free, `NVIDIA GeForce RTX 3050 6GB Laptop GPU`); authenticated Kaggle & Roboflow verification without printing secrets
  - Audited 26 public candidates across all 7 categories (`docs/LICENCE_LOG.md`, `ml/configs/sources.yaml`), rejected unsuitable/non-commercial/stock-watermarked/daytime-unlit sources, and acquired 7 approved sources (`rdd2022_india`, `bharatpothole`, 4 `CC BY 4.0` waterlogging sets, auxiliary `epdcl_pd_defect`) with SHA-256 checksums
  - Unified YOLO conversion (`18,672` images, `24,215` boxes, `8,358` negatives, `0` unmapped/invalid/corrupt) and duplicate/blur/night audit (`ml/reports/audit_summary.json` + 20 overlays per populated class); verdicts & team gaps in `docs/DATASET.md` (`PARTIAL` for `pothole`, `damaged_road`, `waterlogging`; `NONE` for `broken_streetlight`, `damaged_traffic_signal`, `fallen_utility_pole`; `NO AI` for `other`) and 4-member team protocol in `docs/COLLECTION_PROTOCOL.md` *(Note: 0 local phone photos collected yet — team field collection via `docs/COLLECTION_PROTOCOL.md` is required before starting A02)*
- **AI01 — Hazard Image Classification / Detection Pipeline**: `NOT STARTED`

## Frontend Modules
- **FE01 — Citizen & Authority Web Interface**: `NOT STARTED`
