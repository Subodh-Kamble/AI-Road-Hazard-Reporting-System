"""Email delivery service for password reset flows."""

import logging
import smtplib
from email.message import EmailMessage

from app.core.config import Settings, get_settings

logger = logging.getLogger("app.email")


def send_password_reset_email(
    *,
    to_email: str,
    reset_url: str,
    settings: Settings | None = None,
) -> bool:
    """Deliver a password reset email or handle non-SMTP environments safely.

    In development without SMTP settings, logs the reset link.
    In production without SMTP settings, fails safely without logging any token.
    """
    resolved = settings or get_settings()

    if resolved.SMTP_HOST and resolved.SMTP_FROM_EMAIL:
        msg = EmailMessage()
        msg["Subject"] = "Reset your Road Hazard account password"
        msg["From"] = resolved.SMTP_FROM_EMAIL
        msg["To"] = to_email
        msg.set_content(
            "You requested a password reset for your Road Hazard account.\n\n"
            f"Use this link within {resolved.PASSWORD_RESET_TOKEN_EXPIRE_MINUTES} minutes:\n"
            f"{reset_url}\n\n"
            "If you did not request this, you can safely ignore this email."
        )
        try:
            with smtplib.SMTP(resolved.SMTP_HOST, resolved.SMTP_PORT, timeout=10) as smtp:
                if resolved.SMTP_USE_TLS:
                    smtp.starttls()
                if resolved.SMTP_USER and resolved.SMTP_PASSWORD:
                    smtp.login(resolved.SMTP_USER, resolved.SMTP_PASSWORD)
                smtp.send_message(msg)
            return True
        except (OSError, smtplib.SMTPException) as exc:
            logger.error("Failed to send password reset email error_type=%s", type(exc).__name__)
            return False

    if resolved.APP_ENV == "development":
        logger.info("Development password reset link: %s", reset_url)
        return True

    if resolved.APP_ENV == "test":
        return True

    logger.warning(
        "SMTP is not configured for APP_ENV=%s; password reset email could not be sent.",
        resolved.APP_ENV,
    )
    return False
