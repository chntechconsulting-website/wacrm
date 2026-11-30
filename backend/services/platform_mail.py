"""Minimal SMTP mailer for platform (Super Admin) messages.

If SMTP is not configured, the caller receives False and must not fall back
to returning the message body (which may contain a reset token) to the
browser. Operators can reset a Super Admin password with the bootstrap CLI.
"""

import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr
from typing import Optional

from config import settings

logger = logging.getLogger("wacrm.superadmin.mail")


def smtp_is_configured() -> bool:
    return bool((settings.SUPERADMIN_SMTP_HOST or "").strip())


def send_platform_email(
    to_email: str,
    subject: str,
    text_body: str,
    html_body: Optional[str] = None,
) -> bool:
    if not smtp_is_configured():
        logger.warning(
            "Super Admin SMTP is not configured; message %r was not sent.",
            subject,
        )
        return False
    if not to_email:
        return False

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = formataddr(
        (
            settings.SUPERADMIN_SMTP_FROM_NAME,
            settings.SUPERADMIN_SMTP_FROM_EMAIL,
        )
    )
    message["To"] = to_email
    message.set_content(text_body)
    if html_body:
        message.add_alternative(html_body, subtype="html")

    host = settings.SUPERADMIN_SMTP_HOST.strip()
    port = int(settings.SUPERADMIN_SMTP_PORT)
    try:
        if settings.SUPERADMIN_SMTP_USE_SSL:
            context = ssl.create_default_context()
            with smtplib.SMTP_SSL(host, port, context=context, timeout=20) as server:
                if settings.SUPERADMIN_SMTP_USERNAME:
                    server.login(
                        settings.SUPERADMIN_SMTP_USERNAME,
                        settings.SUPERADMIN_SMTP_PASSWORD,
                    )
                server.send_message(message)
        else:
            with smtplib.SMTP(host, port, timeout=20) as server:
                server.ehlo()
                if settings.SUPERADMIN_SMTP_USE_TLS:
                    server.starttls(context=ssl.create_default_context())
                    server.ehlo()
                if settings.SUPERADMIN_SMTP_USERNAME:
                    server.login(
                        settings.SUPERADMIN_SMTP_USERNAME,
                        settings.SUPERADMIN_SMTP_PASSWORD,
                    )
                server.send_message(message)
        return True
    except Exception:
        logger.exception("Failed to send Super Admin email %r", subject)
        return False


def send_password_reset_email(
    to_email: str, full_name: Optional[str], reset_url: str, expires_minutes: int
) -> bool:
    name = (full_name or "Super Admin").strip()
    text_body = (
        f"Hello {name},\n\n"
        "A password reset was requested for your WA!CRM Super Admin account.\n\n"
        f"Reset your password: {reset_url}\n\n"
        f"This link expires in {expires_minutes} minutes and can be used once.\n"
        "If you did not request this, ignore the email and consider reviewing "
        "your account activity.\n\n"
        "WA!CRM Platform"
    )
    html_body = f"""\
<!doctype html>
<html>
  <body style="font-family:Arial,Helvetica,sans-serif;background:#f4f7fb;padding:24px;">
    <div style="max-width:540px;margin:0 auto;background:#ffffff;border-radius:12px;padding:32px;border:1px solid #e2e8f0;">
      <h2 style="margin:0 0 16px;color:#0f172a;">Reset your Super Admin password</h2>
      <p style="color:#334155;line-height:1.6;">Hello {name},</p>
      <p style="color:#334155;line-height:1.6;">
        A password reset was requested for your WA!CRM Super Admin account.
      </p>
      <p style="margin:28px 0;">
        <a href="{reset_url}" style="background:#1d4ed8;color:#ffffff;text-decoration:none;padding:12px 22px;border-radius:8px;font-weight:700;display:inline-block;">
          Reset password
        </a>
      </p>
      <p style="color:#64748b;font-size:13px;line-height:1.6;">
        This link expires in {expires_minutes} minutes and can be used once.
        If you did not request this, ignore the email.
      </p>
      <p style="color:#94a3b8;font-size:12px;margin-bottom:0;">WA!CRM Platform</p>
    </div>
  </body>
</html>
"""
    return send_platform_email(
        to_email,
        "WA!CRM Super Admin password reset",
        text_body,
        html_body,
    )
