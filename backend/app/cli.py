"""Management CLI commands (e.g., creating administrator accounts)."""

import argparse
import getpass
import sys

from app.core.exceptions import AppError
from app.database.session import get_session_factory
from app.services.analysis_service import reprocess_stale_pending_analyses
from app.services.auth_service import create_admin_user
from app.services.duplicate_service import backfill_missing_phashes
from app.services.severity_service import recalculate_all_priorities


def _run_create_admin(name: str | None, email: str | None) -> int:
    """Prompt for admin details and password without echo, then create admin user."""
    resolved_name = (name if name is not None else input("Admin name: ")).strip()
    resolved_email = (email if email is not None else input("Admin email: ")).strip()
    password = getpass.getpass("Password: ")
    confirm = getpass.getpass("Confirm password: ")

    if password != confirm:
        print("Error: Passwords do not match.", file=sys.stderr)
        return 1

    try:
        with get_session_factory()() as db:
            admin = create_admin_user(
                db,
                name=resolved_name,
                email=resolved_email,
                password=password,
            )
    except (AppError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Created admin user {admin.email} (id={admin.id})")
    return 0


def _run_reprocess(older_than_minutes: int | None) -> int:
    """Reconcile stale pending AI analyses older than the configured threshold."""
    with get_session_factory()() as db:
        count = reprocess_stale_pending_analyses(db, older_than_minutes=older_than_minutes)
    print(f"Reprocessed {count} stale pending analyses.")
    return 0


def _run_backfill_phash() -> int:
    """Compute and store 64-bit pHash for report_images where phash is NULL."""
    with get_session_factory()() as db:
        count = backfill_missing_phashes(db)
    print(f"Backfilled pHash for {count} report images.")
    return 0


def _run_recalc_priority() -> int:
    """Recalculate priority scores across all active unresolved hazard reports."""
    with get_session_factory()() as db:
        processed, inserted = recalculate_all_priorities(db)
    print(f"Recalculated priority for {processed} active reports ({inserted} records inserted).")
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for `python -m app.cli`."""
    parser = argparse.ArgumentParser(prog="app.cli", description="Backend management CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    create_admin_parser = subparsers.add_parser(
        "create-admin",
        help="Create an administrator account (prompts securely for password)",
    )
    create_admin_parser.add_argument("--name", default=None, help="Admin full name")
    create_admin_parser.add_argument("--email", default=None, help="Admin email address")

    reprocess_parser = subparsers.add_parser(
        "reprocess",
        help="Reconcile stale pending AI analyses older than threshold minutes",
    )
    reprocess_parser.add_argument(
        "--older-than-minutes",
        type=int,
        default=None,
        help="Minimum age in minutes for pending analyses to reprocess (default: 10)",
    )
    subparsers.add_parser(
        "backfill-phash",
        help="Compute 64-bit perceptual hashes for report images missing phash",
    )
    subparsers.add_parser(
        "recalc-priority",
        help="Recalculate priority scores and severity for all active unresolved reports",
    )

    args = parser.parse_args(argv)
    if args.command == "create-admin":
        return _run_create_admin(args.name, args.email)
    if args.command == "reprocess":
        return _run_reprocess(args.older_than_minutes)
    if args.command == "backfill-phash":
        return _run_backfill_phash()
    if args.command == "recalc-priority":
        return _run_recalc_priority()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
