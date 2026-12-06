"""Root router for API v1."""

from fastapi import APIRouter

from app.api.v1.admin import (
    admin_assignments_router,
    admin_queue_router,
    admin_reports_router,
)
from app.api.v1.analysis import router as analysis_router
from app.api.v1.analytics import router as analytics_router
from app.api.v1.audit import (
    admin_audit_router,
    authority_activity_router,
    timeline_router,
)
from app.api.v1.auth import router as auth_router
from app.api.v1.authority import router as authority_router
from app.api.v1.categories import router as categories_router
from app.api.v1.departments import router as departments_router
from app.api.v1.duplicates import duplicates_router, report_duplicates_router
from app.api.v1.geo import geo_router, report_location_router
from app.api.v1.health import router as health_router
from app.api.v1.notifications import router as notifications_router
from app.api.v1.priority import router as priority_router
from app.api.v1.reports import router as reports_router
from app.api.v1.users import router as users_router
from app.api.v1.verifications import report_verifications_router, verifications_router

api_v1_router = APIRouter()
api_v1_router.include_router(health_router)
api_v1_router.include_router(auth_router)
api_v1_router.include_router(users_router)
api_v1_router.include_router(departments_router)
api_v1_router.include_router(categories_router)
api_v1_router.include_router(geo_router)
api_v1_router.include_router(duplicates_router)
api_v1_router.include_router(verifications_router)
api_v1_router.include_router(admin_queue_router)
api_v1_router.include_router(admin_assignments_router)
api_v1_router.include_router(admin_audit_router)
api_v1_router.include_router(authority_activity_router)
api_v1_router.include_router(authority_router)
api_v1_router.include_router(reports_router)
api_v1_router.include_router(admin_reports_router)
api_v1_router.include_router(timeline_router)
api_v1_router.include_router(report_location_router)
api_v1_router.include_router(report_duplicates_router)
api_v1_router.include_router(report_verifications_router)
api_v1_router.include_router(priority_router)
api_v1_router.include_router(analysis_router)
api_v1_router.include_router(analytics_router)
api_v1_router.include_router(notifications_router)
