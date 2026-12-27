"""Auth transactional emails (Resend)."""

from __future__ import annotations

import html
import logging

from .order_email import _send

logger = logging.getLogger(__name__)


def _code_html(code: str) -> str:
    return (
        "<p style='font-size:28px;font-weight:600;letter-spacing:6px;margin:16px 0'>"
        f"{html.escape(code)}</p>"
    )


def send_magic_link(
    *, to_email: str, link_url: str, code: str, ttl_minutes: int, is_signup: bool = False
) -> bool:
    """Send a one-time login code and link. Returns True if Resend accepted it.

    On signup the same email is worded as verifying the email, which it also does.
    """
    if is_signup:
        subject, button = "Verify your Close & Keep email", "Verify email"
        intro = "Enter this code to finish creating your Close & Keep account:"
    else:
        subject, button = "Your Close & Keep login code", "Log in"
        intro = "Enter this code to log in to Close & Keep:"
    expiry = f"The code and link work once and expire in {ttl_minutes} minutes."
    warning = (
        "Never share this code. We will not ask you for it. "
        "If you did not ask for this email, you can ignore it."
    )
    text_body = f"{intro}\n\n{code}\n\nOr open this link:\n\n{link_url}\n\n{expiry} {warning}\n"
    html_body = (
        "<!DOCTYPE html><html><body style='font-family:system-ui,sans-serif;font-size:14px;"
        "line-height:1.5;color:#1c1917'>"
        f"<p>{html.escape(intro)}</p>"
        f"{_code_html(code)}"
        "<p>Or use this button:</p>"
        f"<p><a href='{html.escape(link_url)}' style='display:inline-block;padding:10px 16px;"
        "background:#8B5E3C;color:#fff;text-decoration:none;border-radius:8px'>"
        f"{button}</a></p>"
        f"<p style='color:#57534e;font-size:13px'>{expiry} {warning}</p>"
        "</body></html>"
    )
    return _send(
        to=to_email,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        context="magic-link",
    )


def send_microsoft_code(*, to_email: str, code: str, ttl_minutes: int) -> bool:
    """Send the code that proves a Microsoft user owns this email. It has no link."""
    intro = "Enter this code to finish signing in to Close & Keep with Microsoft:"
    note = (
        f"The code works once and expires in {ttl_minutes} minutes. Never share this code. "
        "We will not ask you for it. If you did not ask for this email, you can ignore it."
    )
    return _send(
        to=to_email,
        subject="Your Close & Keep login code",
        text_body=f"{intro}\n\n{code}\n\n{note}\n",
        html_body=(
            "<!DOCTYPE html><html><body style='font-family:system-ui,sans-serif;font-size:14px;"
            "line-height:1.5;color:#1c1917'>"
            f"<p>{html.escape(intro)}</p>{_code_html(code)}"
            f"<p style='color:#57534e;font-size:13px'>{note}</p></body></html>"
        ),
        context="microsoft-code",
    )


def send_sign_in_notice(*, to_email: str, provider: str, added: bool, contact_url: str) -> bool:
    """Tell the user that Google or Microsoft was added to or removed from their account."""
    change = f"{provider} sign-in was {'added to' if added else 'removed from'}"
    text = f"{change} your Close & Keep account."
    warning = "If this was not you, contact us right away:"
    return _send(
        to=to_email,
        subject=f"{change} your account",
        text_body=f"{text}\n\n{warning} {contact_url}\n",
        html_body=(
            "<!DOCTYPE html><html><body style='font-family:system-ui,sans-serif;font-size:14px;"
            f"line-height:1.5;color:#1c1917'><p>{html.escape(text)}</p>"
            f"<p>{warning} <a href='{html.escape(contact_url)}'>{html.escape(contact_url)}</a></p>"
            "</body></html>"
        ),
        context="sign-in-notice",
    )


def send_email_verification(
    *,
    to_email: str,
    verify_url: str,
    name: str | None = None,
) -> bool:
    """Send the signup email-verification link. Returns True if Resend accepted it."""
    to = (to_email or "").strip().lower()
    if not to:
        logger.warning("Verification email empty; skipping.")
        return False

    first = (name or "").strip().split()[0] if (name or "").strip() else "there"
    subject = "Verify your Close & Keep email"
    text_body = (
        f"Hi {first},\n\n"
        "Thanks for signing up for Close & Keep. Confirm your email address to "
        "activate your account:\n\n"
        f"{verify_url}\n\n"
        "This link expires in 24 hours. If you did not create an account, you can "
        "ignore this message.\n"
    )
    esc = html.escape
    html_body = (
        "<!DOCTYPE html><html><body style='font-family:system-ui,sans-serif;font-size:14px;"
        "line-height:1.5;color:#1c1917'>"
        f"<p>Hi {esc(first)},</p>"
        "<p>Thanks for signing up for Close &amp; Keep. Confirm your email address to "
        "activate your account:</p>"
        f"<p><a href='{esc(verify_url)}' style='display:inline-block;padding:10px 16px;"
        "background:#8B5E3C;color:#fff;text-decoration:none;border-radius:8px'>"
        "Verify email</a></p>"
        "<p style='color:#57534e;font-size:13px'>This link expires in 24 hours. If you "
        "did not create an account, you can ignore this message.</p>"
        "</body></html>"
    )
    return _send(
        to=to,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        context="email-verification",
    )
