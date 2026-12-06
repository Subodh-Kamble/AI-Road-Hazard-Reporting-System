"""Configurable priority scoring, severity banding, override management, and history."""

import math
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.core.config import BACKEND_DIR, Settings, get_settings
from app.core.exceptions import ConflictError, NotFoundError
from app.models.ai import AIAnalysis
from app.models.auth import User
from app.models.hazard import HazardReport
from app.models.verification import CommunityVerification, SeverityRecord
from app.models.workflow import ReportStatusHistory
from app.schemas.priority import (
    PriorityOut,
    PriorityOverrideOut,
    SeverityRecordHistoryOut,
)
from app.services.audit_service import record_audit_log
from app.services.report_service import _assert_can_view_report
from app.services.verification_service import (
    compute_confidence,
    register_post_verification_hook,
)

_DEFAULT_RULES_PATH = BACKEND_DIR / "app" / "core" / "priority_rules.yaml"
_REQUIRED_WEIGHT_KEYS = frozenset({"category", "location_risk", "ai", "community", "age"})
_REQUIRED_BAND_KEYS = frozenset({"critical", "high", "medium"})


@dataclass(frozen=True, slots=True)
class PriorityRules:
    """Validated priority scoring rules loaded from YAML."""

    rules_version: str
    age_max_days: float
    weights: dict[str, float]
    bands: dict[str, float]


def resolve_rules_path(settings: Settings | None = None) -> Path:
    """Resolve configured YAML rules path relative to backend/ when needed."""
    resolved = settings or get_settings()
    if resolved.PRIORITY_RULES_PATH and resolved.PRIORITY_RULES_PATH.strip():
        candidate = Path(resolved.PRIORITY_RULES_PATH.strip())
        if not candidate.is_absolute():
            candidate = BACKEND_DIR / candidate
        return candidate
    return _DEFAULT_RULES_PATH


def load_priority_rules(path: Path | None = None) -> PriorityRules:
    """Load and strictly validate priority scoring weights and severity bands."""
    target = path or _DEFAULT_RULES_PATH
    if not target.is_file():
        raise RuntimeError(f"Priority rules file not found: {target}")

    with target.open("r", encoding="utf-8") as handle:
        raw = yaml.safe_load(handle)

    if not isinstance(raw, dict):
        raise RuntimeError("Priority rules YAML must be a mapping.")

    rules_version = str(raw.get("rules_version", "")).strip()
    if not rules_version or len(rules_version) > 32:
        raise RuntimeError(
            "Priority rules 'rules_version' must be a non-empty string (<=32 chars)."
        )

    try:
        age_max_days = float(raw["age_max_days"])
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("Priority rules 'age_max_days' must be a positive number.") from exc
    if not math.isfinite(age_max_days) or age_max_days <= 0.0:
        raise RuntimeError("Priority rules 'age_max_days' must be greater than zero.")

    raw_weights = raw.get("weights")
    if not isinstance(raw_weights, dict) or set(raw_weights.keys()) != _REQUIRED_WEIGHT_KEYS:
        raise RuntimeError(
            "Priority rules 'weights' must define exact keys: "
            f"{sorted(_REQUIRED_WEIGHT_KEYS)}."
        )

    weights: dict[str, float] = {}
    for key, val in raw_weights.items():
        try:
            num = float(val)
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"Priority weight '{key}' must be numeric.") from exc
        if not math.isfinite(num) or num < 0.0 or num > 1.0:
            raise RuntimeError(f"Priority weight '{key}' must be between 0.0 and 1.0.")
        weights[str(key)] = num

    if abs(sum(weights.values()) - 1.0) > 1e-6:
        raise RuntimeError(
            f"Priority weights must sum to 1.0 (got {sum(weights.values()):.6f})."
        )
    non_ai_sum = (
        weights["category"] + weights["location_risk"] + weights["community"] + weights["age"]
    )
    if non_ai_sum <= 0:
        raise RuntimeError("Non-AI priority weights must sum to a positive number.")

    raw_bands = raw.get("bands")
    if not isinstance(raw_bands, dict) or set(raw_bands.keys()) != _REQUIRED_BAND_KEYS:
        raise RuntimeError(
            f"Priority rules 'bands' must define exact keys: {sorted(_REQUIRED_BAND_KEYS)}."
        )
    bands: dict[str, float] = {}
    for key, val in raw_bands.items():
        try:
            num = float(val)
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"Priority band '{key}' must be numeric.") from exc
        if not math.isfinite(num):
            raise RuntimeError(f"Priority band '{key}' must be finite.")
        bands[str(key)] = num

    if not (0.0 <= bands["medium"] < bands["high"] < bands["critical"] <= 100.0):
        raise RuntimeError(
            "Priority bands must satisfy 0 <= medium < high < critical <= 100."
        )

    return PriorityRules(
        rules_version=rules_version,
        age_max_days=age_max_days,
        weights=weights,
        bands=bands,
    )


def validate_priority_rules(settings: Settings | None = None) -> PriorityRules:
    """Validate priority rules for application startup."""
    return load_priority_rules(resolve_rules_path(settings))


def band_for_score(score: Decimal | float, rules: PriorityRules) -> str:
    """Map a 0..100 priority score into critical/high/medium/low band."""
    val = float(score)
    if val >= rules.bands["critical"]:
        return "critical"
    if val >= rules.bands["high"]:
        return "high"
    if val >= rules.bands["medium"]:
        return "medium"
    return "low"


def _compute_ai_factor(db: Session, report: HazardReport) -> float | None:
    """Compute AI factor from latest completed image analyses, or None if unavailable."""
    if not report.category.ai_supported:
        return None

    target_code = report.category.code.strip().lower()
    latest_completed: list[AIAnalysis] = []
    for img in report.images:
        latest = db.scalar(
            select(AIAnalysis)
            .options(joinedload(AIAnalysis.detections))
            .where(AIAnalysis.image_id == img.id)
            .order_by(AIAnalysis.created_at.desc(), AIAnalysis.id.desc())
        )
        if latest is not None and latest.state == "completed":
            latest_completed.append(latest)

    if not latest_completed:
        return None

    matching_confidences: list[float] = []
    saw_evaluated_non_match = False
    for analysis in latest_completed:
        if analysis.verdict == "match":
            for det in analysis.detections:
                if det.class_label.strip().lower() == target_code:
                    matching_confidences.append(float(det.confidence))
            if not matching_confidences:
                saw_evaluated_non_match = True
        elif analysis.verdict in ("mismatch", "uncertain"):
            saw_evaluated_non_match = True

    if matching_confidences:
        return max(0.0, min(1.0, max(matching_confidences)))
    if saw_evaluated_non_match:
        return 0.0
    return None


def _compute_age_factor(
    db: Session,
    *,
    report: HazardReport,
    age_max_days: float,
    now: datetime,
) -> float:
    """Compute submission age factor, frozen at resolution or rejection timestamp."""
    if report.status in ("resolved", "rejected"):
        freeze_ts: datetime | None = report.resolved_at if report.status == "resolved" else None
        if freeze_ts is None:
            freeze_ts = db.scalar(
                select(ReportStatusHistory.created_at)
                .where(
                    ReportStatusHistory.report_id == report.id,
                    ReportStatusHistory.to_status == report.status,
                )
                .order_by(ReportStatusHistory.created_at.desc(), ReportStatusHistory.id.desc())
            )
        ref_ts = freeze_ts or now
    else:
        ref_ts = now

    created = report.created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    if ref_ts.tzinfo is None:
        ref_ts = ref_ts.replace(tzinfo=UTC)

    days_open = max(0.0, (ref_ts - created).total_seconds() / 86400.0)
    return min(days_open / age_max_days, 1.0)


def _compute_community_factor(db: Session, report_id: uuid.UUID) -> float:
    rows = db.scalars(
        select(CommunityVerification.vote).where(CommunityVerification.report_id == report_id)
    ).all()
    confirms = sum(1 for v in rows if v == "confirm")
    disputes = sum(1 for v in rows if v == "dispute")
    return compute_confidence(confirms=confirms, disputes=disputes)


def _build_factors_payload(
    db: Session,
    *,
    report: HazardReport,
    rules: PriorityRules,
    now: datetime,
    manual_override: dict[str, Any] | None = None,
) -> tuple[Decimal, str, dict[str, Any]]:
    """Compute score, severity band, and reproducible factors payload."""
    cat_factor = max(0.0, min(1.0, float(report.category.base_risk)))
    loc_factor = max(0.0, min(1.0, float(report.location_risk)))
    ai_factor = _compute_ai_factor(db, report)
    comm_factor = _compute_community_factor(db, report.id)
    age_factor = _compute_age_factor(
        db,
        report=report,
        age_max_days=rules.age_max_days,
        now=now,
    )

    factor_values: dict[str, float | None] = {
        "category": round(cat_factor, 6),
        "location_risk": round(loc_factor, 6),
        "ai": round(ai_factor, 6) if ai_factor is not None else None,
        "community": round(comm_factor, 6),
        "age": round(age_factor, 6),
    }

    if ai_factor is not None:
        weights_used = dict(rules.weights)
        rescaled = False
    else:
        non_ai_sum = (
            rules.weights["category"]
            + rules.weights["location_risk"]
            + rules.weights["community"]
            + rules.weights["age"]
        )
        weights_used = {
            "category": round(rules.weights["category"] / non_ai_sum, 8),
            "location_risk": round(rules.weights["location_risk"] / non_ai_sum, 8),
            "ai": 0.0,
            "community": round(rules.weights["community"] / non_ai_sum, 8),
            "age": round(rules.weights["age"] / non_ai_sum, 8),
        }
        rescaled = True

    contributions: dict[str, float] = {}
    weighted_sum = 0.0
    for key in ("category", "location_risk", "ai", "community", "age"):
        val = factor_values[key]
        if val is None:
            contributions[key] = 0.0
            continue
        contrib = 100.0 * weights_used[key] * float(val)
        contributions[key] = round(contrib, 6)
        weighted_sum += contrib

    score_float = max(0.0, min(100.0, round(weighted_sum, 2)))
    score_dec = Decimal(f"{score_float:.2f}")
    computed_band = band_for_score(score_dec, rules)

    factors_doc: dict[str, Any] = {
        "factors": factor_values,
        "weights": weights_used,
        "contributions": contributions,
        "rescaled": rescaled,
        "manual_override": manual_override,
    }
    return score_dec, computed_band, factors_doc


def _extract_stored_override(record: SeverityRecord | None) -> dict[str, Any] | None:
    if record is None or not isinstance(record.factors, dict):
        return None
    override = record.factors.get("manual_override")
    return override if isinstance(override, dict) else None


def _next_record_timestamp(db: Session, report_id: uuid.UUID) -> datetime:
    """Return a strictly increasing timestamp so SeverityRecord history order is deterministic."""
    latest_ts = db.scalar(
        select(func.max(SeverityRecord.created_at)).where(
            SeverityRecord.report_id == report_id
        )
    )
    entry_ts = datetime.now(UTC)
    if latest_ts is not None:
        if latest_ts.tzinfo is None:
            latest_ts = latest_ts.replace(tzinfo=UTC)
        if entry_ts <= latest_ts:
            entry_ts = latest_ts + timedelta(microseconds=1)
    return entry_ts


def recalculate_priority(
    db: Session,
    report_id: uuid.UUID,
    *,
    rules: PriorityRules | None = None,
    settings: Settings | None = None,
    commit: bool = True,
    now: datetime | None = None,
) -> tuple[HazardReport | None, bool]:
    """Recalculate priority score & severity; insert severity_records only if score/version changed.

    Returns `(updated_report, inserted_record)`.
    """
    resolved_rules = rules or validate_priority_rules(settings)
    report = db.scalar(
        select(HazardReport)
        .options(joinedload(HazardReport.category), joinedload(HazardReport.images))
        .where(HazardReport.id == report_id, HazardReport.deleted_at.is_(None))
        .execution_options(populate_existing=True)
    )
    if report is None:
        return None, False

    latest = db.scalar(
        select(SeverityRecord)
        .where(SeverityRecord.report_id == report.id)
        .order_by(SeverityRecord.created_at.desc(), SeverityRecord.id.desc())
    )
    active_override = _extract_stored_override(latest)

    score_dec, computed_band, factors_doc = _build_factors_payload(
        db,
        report=report,
        rules=resolved_rules,
        now=now or datetime.now(UTC),
        manual_override=active_override,
    )
    effective_severity = (
        str(active_override["severity"]) if active_override is not None else computed_band
    )

    previous_severity = report.severity
    report.priority_score = score_dec
    report.severity = effective_severity

    changed = (
        latest is None
        or latest.score != score_dec
        or latest.rules_version != resolved_rules.rules_version
    )
    if changed:
        db.add(
            SeverityRecord(
                report_id=report.id,
                score=score_dec,
                severity=effective_severity,
                factors=factors_doc,
                rules_version=resolved_rules.rules_version,
                created_at=_next_record_timestamp(db, report.id),
            )
        )

    if (
        previous_severity != "critical"
        and effective_severity == "critical"
        and report.status not in ("resolved", "rejected")
    ):
        from app.services.notification_service import notify_critical_report

        notify_critical_report(db, report_id=report.id)

    if commit:
        db.commit()
    else:
        db.flush()

    return report, changed


def recalculate_priority_hook(db: Session, report: HazardReport) -> None:
    """Hook entrypoint for post-analysis and post-verification priority recalculation."""
    recalculate_priority(db, report.id, commit=True)


def recalculate_all_priorities(
    db: Session,
    *,
    settings: Settings | None = None,
) -> tuple[int, int]:
    """Recalculate priorities for all active unresolved reports (CLI age refresh)."""
    rules = validate_priority_rules(settings)
    report_ids = db.scalars(
        select(HazardReport.id).where(
            HazardReport.deleted_at.is_(None),
            HazardReport.status.notin_(("resolved", "rejected")),
        )
    ).all()

    inserted_count = 0
    for rid in report_ids:
        _, inserted = recalculate_priority(db, rid, rules=rules, commit=False)
        if inserted:
            inserted_count += 1
    db.commit()
    return len(report_ids), inserted_count


def _format_override(
    raw_override: dict[str, Any] | None,
    *,
    include_actor: bool,
) -> PriorityOverrideOut | None:
    if not isinstance(raw_override, dict):
        return None
    actor_val = raw_override.get("overridden_by")
    return PriorityOverrideOut(
        severity=raw_override["severity"],
        reason=raw_override["reason"],
        overridden_by=uuid.UUID(str(actor_val)) if (include_actor and actor_val) else None,
        overridden_at=str(raw_override["overridden_at"]),
    )


def _record_to_history_out(record: SeverityRecord) -> SeverityRecordHistoryOut:
    doc = record.factors or {}
    return SeverityRecordHistoryOut(
        id=record.id,
        score=record.score,
        severity=record.severity,  # type: ignore[arg-type]
        rules_version=record.rules_version,
        factors=doc.get("factors", {}),
        weights=doc.get("weights", {}),
        contributions=doc.get("contributions", {}),
        rescaled=bool(doc.get("rescaled", False)),
        manual_override=_format_override(
            doc.get("manual_override"),
            include_actor=True,
        ),
        created_at=record.created_at,
    )


def get_report_priority(
    db: Session,
    *,
    report_id: uuid.UUID,
    viewer: User,
    settings: Settings | None = None,
) -> PriorityOut:
    """Return explainable priority breakdown, enforcing report visibility rules."""
    report = db.scalar(
        select(HazardReport)
        .options(joinedload(HazardReport.category), joinedload(HazardReport.images))
        .where(HazardReport.id == report_id)
        .execution_options(populate_existing=True)
    )
    if report is None:
        raise NotFoundError("Hazard report not found.")
    _assert_can_view_report(db, report, viewer)

    rules = validate_priority_rules(settings)
    is_admin = viewer.role is not None and viewer.role.name == "admin"

    records = db.scalars(
        select(SeverityRecord)
        .where(SeverityRecord.report_id == report.id)
        .order_by(SeverityRecord.created_at.desc(), SeverityRecord.id.desc())
    ).all()

    latest = records[0] if records else None
    if latest is not None and isinstance(latest.factors, dict) and "factors" in latest.factors:
        doc = latest.factors
        score_dec = latest.score
        raw_override = _extract_stored_override(latest)
        computed_band = band_for_score(score_dec, rules)
        effective_severity = latest.severity
        rules_version = latest.rules_version
    else:
        score_dec, computed_band, doc = _build_factors_payload(
            db,
            report=report,
            rules=rules,
            now=datetime.now(UTC),
            manual_override=None,
        )
        raw_override = None
        effective_severity = report.severity or computed_band
        rules_version = rules.rules_version

    return PriorityOut(
        report_id=report.id,
        priority_score=score_dec,
        severity=effective_severity,  # type: ignore[arg-type]
        computed_severity=computed_band,  # type: ignore[arg-type]
        is_overridden=raw_override is not None,
        override=_format_override(raw_override, include_actor=is_admin),
        rules_version=rules_version,
        factors=doc.get("factors", {}),
        weights=doc.get("weights", {}),
        contributions=doc.get("contributions", {}),
        rescaled=bool(doc.get("rescaled", False)),
        history=[_record_to_history_out(r) for r in records] if is_admin else None,
    )


def set_severity_override(
    db: Session,
    *,
    report_id: uuid.UUID,
    severity: str,
    reason: str,
    admin: User,
    settings: Settings | None = None,
) -> PriorityOut:
    """Apply an admin manual severity override persisted in severity_records.factors."""
    rules = validate_priority_rules(settings)
    report = db.scalar(
        select(HazardReport)
        .options(selectinload(HazardReport.category), selectinload(HazardReport.images))
        .where(HazardReport.id == report_id, HazardReport.deleted_at.is_(None))
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    if report is None:
        raise NotFoundError("Hazard report not found.")

    now = datetime.now(UTC)
    previous_severity = report.severity
    override_payload = {
        "severity": severity,
        "reason": reason,
        "overridden_by": str(admin.id),
        "overridden_at": now.isoformat(),
    }

    score_dec, _computed_band, factors_doc = _build_factors_payload(
        db,
        report=report,
        rules=rules,
        now=now,
        manual_override=override_payload,
    )
    report.priority_score = score_dec
    report.severity = severity

    db.add(
        SeverityRecord(
            report_id=report.id,
            score=score_dec,
            severity=severity,
            factors=factors_doc,
            rules_version=rules.rules_version,
            created_at=_next_record_timestamp(db, report.id),
        )
    )
    record_audit_log(
        db,
        actor_id=admin.id,
        action="priority.override_set",
        entity_type="hazard_report",
        entity_id=report.id,
        details={
            "previous_severity": previous_severity,
            "new_severity": severity,
            "reason": reason,
            "score": str(score_dec),
        },
    )
    if (
        previous_severity != "critical"
        and severity == "critical"
        and report.status not in ("resolved", "rejected")
    ):
        from app.services.notification_service import notify_critical_report

        notify_critical_report(db, report_id=report.id)
    db.commit()
    return get_report_priority(db, report_id=report.id, viewer=admin, settings=settings)


def delete_severity_override(
    db: Session,
    *,
    report_id: uuid.UUID,
    admin: User,
    settings: Settings | None = None,
) -> PriorityOut:
    """Remove an admin manual severity override and restore band severity from computed score."""
    rules = validate_priority_rules(settings)
    report = db.scalar(
        select(HazardReport)
        .options(selectinload(HazardReport.category), selectinload(HazardReport.images))
        .where(HazardReport.id == report_id, HazardReport.deleted_at.is_(None))
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    if report is None:
        raise NotFoundError("Hazard report not found.")

    latest = db.scalar(
        select(SeverityRecord)
        .where(SeverityRecord.report_id == report.id)
        .order_by(SeverityRecord.created_at.desc(), SeverityRecord.id.desc())
    )
    active_override = _extract_stored_override(latest)
    if active_override is None:
        raise ConflictError(
            "Report does not have an active severity override.",
            code="NO_ACTIVE_OVERRIDE",
        )

    score_dec, computed_band, factors_doc = _build_factors_payload(
        db,
        report=report,
        rules=rules,
        now=datetime.now(UTC),
        manual_override=None,
    )
    previous_severity = report.severity
    report.priority_score = score_dec
    report.severity = computed_band

    db.add(
        SeverityRecord(
            report_id=report.id,
            score=score_dec,
            severity=computed_band,
            factors=factors_doc,
            rules_version=rules.rules_version,
            created_at=_next_record_timestamp(db, report.id),
        )
    )
    record_audit_log(
        db,
        actor_id=admin.id,
        action="priority.override_removed",
        entity_type="hazard_report",
        entity_id=report.id,
        details={
            "previous_severity": previous_severity,
            "restored_severity": computed_band,
            "score": str(score_dec),
        },
    )
    if (
        previous_severity != "critical"
        and computed_band == "critical"
        and report.status not in ("resolved", "rejected")
    ):
        from app.services.notification_service import notify_critical_report

        notify_critical_report(db, report_id=report.id)
    db.commit()
    return get_report_priority(db, report_id=report.id, viewer=admin, settings=settings)


def _register_priority_hooks() -> None:
    """Register priority recalculation on analysis and community verification hooks."""
    from app.services.analysis_service import register_post_analysis_hook

    register_post_analysis_hook(recalculate_priority_hook)
    register_post_verification_hook(recalculate_priority_hook)


_register_priority_hooks()
