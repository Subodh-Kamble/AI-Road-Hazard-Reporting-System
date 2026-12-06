# Audit Log Coverage (B03–B12)

Every mutating **admin** and **authority** endpoint across modules **B03–B11** writes an immutable entry to `audit_logs` via `record_audit_log(...)` inside the same database transaction. Sensitive keys (`password`, `token`, `secret`, `api_key`, `authorization`, `cookie`, and their variants) are stripped recursively on both write and read.

No `POST`, `PATCH`, `PUT`, or `DELETE` endpoints exist for `report_status_history` or `audit_logs`.

## Action-to-Audit-Entry Coverage Table

| Module | HTTP Endpoint | Actor Role | Service Function | `audit_logs.action` | `entity_type` | Details Recorded |
|---|---|---|---|---|---|---|
| **B03** | `POST /api/v1/users` | Admin | `user_service.create_managed_user` | `user.create` | `user` | `email`, `role`, `department_id`, `is_active` *(no password)* |
| **B03** | `PATCH /api/v1/users/{id}` | Admin | `user_service.update_managed_user` | `user.update` | `user` | Updated fields map (`role`, `department_id`, `is_active`) |
| **B03** | `DELETE /api/v1/users/{id}` | Admin | `user_service.soft_delete_user` | `user.delete` | `user` | `deleted_at` |
| **B03** | `POST /api/v1/departments` | Admin | `user_service.create_department` | `department.create` | `department` | `name`, `is_active` |
| **B03** | `PATCH /api/v1/departments/{id}` | Admin | `user_service.update_department` | `department.update` | `department` | Updated fields map (`name`, `is_active`) |
| **B03** | `PATCH /api/v1/categories/{id}` | Admin | `user_service.update_category` | `category.update` | `hazard_category` | Updated fields map (`name`, `base_risk`, `is_active`, etc.) |
| **B06** | `POST /api/v1/reports/{id}/analysis/rerun` | Admin | `analysis_service.queue_analysis_rerun` | `analysis.rerun` | `hazard_report` | `report_id` |
| **B07** | `POST /api/v1/duplicates/{match_id}/decision` (`confirmed`) | Admin | `duplicate_service.decide_duplicate_match` | `duplicate.confirmed` | `duplicate_match` | `primary_report_id`, `duplicate_report_id` |
| **B07** | `POST /api/v1/duplicates/{match_id}/decision` (`dismissed`) | Admin | `duplicate_service.decide_duplicate_match` | `duplicate.dismissed` | `duplicate_match` | `report_id`, `candidate_id` |
| **B07** | `DELETE /api/v1/reports/{id}/duplicate-link` | Admin | `duplicate_service.unlink_duplicate_report` | `report.duplicate_unlinked` | `hazard_report` | `previous_duplicate_of_id` |
| **B08** | `PATCH /api/v1/reports/{id}/location-risk` | Admin | `geospatial_service.update_report_location_risk` | `report.location_risk_updated` | `hazard_report` | `previous_location_risk`, `new_location_risk`, `reason` |
| **B10** | `POST /api/v1/reports/{id}/priority/override` | Admin | `severity_service.set_severity_override` | `priority.override_set` | `hazard_report` | `previous_severity`, `new_severity`, `reason`, `score` |
| **B10** | `DELETE /api/v1/reports/{id}/priority/override` | Admin | `severity_service.delete_severity_override` | `priority.override_removed` | `hazard_report` | `previous_severity`, `restored_severity`, `score` |
| **B11** | `POST /api/v1/reports/{id}/status` | Admin | `assignment_service.admin_transition_status` | `report.status_changed` | `hazard_report` | `from_status`, `to_status`, `remarks` |
| **B11** | `PATCH /api/v1/reports/{id}/category` | Admin | `assignment_service.admin_update_report_category` | `report.category_changed` | `hazard_report` | `previous_category_id`, `new_category_id`, `reason` |
| **B11** | `POST /api/v1/reports/{id}/assignments` (initial) | Admin | `assignment_service.assign_report` | `assignment.created` | `authority_assignment` | `report_id`, `department_id`, `assignee_id`, `previous_assignment_id`, `notes` |
| **B11** | `POST /api/v1/reports/{id}/assignments` (reassign) | Admin | `assignment_service.assign_report` | `assignment.reassigned` | `authority_assignment` | `report_id`, `department_id`, `assignee_id`, `previous_assignment_id`, `notes` |
| **B11** | `DELETE /api/v1/assignments/{id}` | Admin | `assignment_service.unassign_report` | `assignment.unassigned` | `authority_assignment` | `report_id`, `reason` |
| **B11** | `POST /api/v1/authority/reports/{id}/start` | Authority | `assignment_service.start_assigned_report` | `authority.work_started` | `hazard_report` | `remarks` |
| **B11** | `POST /api/v1/authority/reports/{id}/resolve` | Authority | `assignment_service.resolve_assigned_report` | `authority.report_resolved` | `hazard_report` | `resolution_notes` |
