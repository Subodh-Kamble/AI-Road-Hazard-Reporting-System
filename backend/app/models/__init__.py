"""ORM models package. All models are imported here so Alembic discovers every table."""

from app.database.base import Base
from app.models.ai import AIAnalysis, AIDetection
from app.models.auth import Department, PasswordResetToken, RefreshToken, Role, User
from app.models.hazard import HazardCategory, HazardReport, ReportImage
from app.models.verification import CommunityVerification, DuplicateMatch, SeverityRecord
from app.models.workflow import (
    AuditLog,
    AuthorityAssignment,
    Notification,
    ReportStatusHistory,
)

__all__ = [
    "AIAnalysis",
    "AIDetection",
    "AuditLog",
    "AuthorityAssignment",
    "Base",
    "CommunityVerification",
    "Department",
    "DuplicateMatch",
    "HazardCategory",
    "HazardReport",
    "Notification",
    "PasswordResetToken",
    "RefreshToken",
    "ReportImage",
    "ReportStatusHistory",
    "Role",
    "SeverityRecord",
    "User",
]
