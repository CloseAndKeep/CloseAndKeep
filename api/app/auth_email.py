"""Auth transactional emails (Resend)."""

from __future__ import annotations

import html
import logging

from .order_email import _send

logger = logging.getLogger(__name__)


def send_magic_link(
    *, to_email: str, link_url: str, code: str, ttl_minutes: int
) -> bool:
    """Send a one-time login code and link. Returns True if Resend accepted it."""
    subject = "Your Close & Keep login code"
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
        "<p style='font-size:28px;font-weight:600;letter-spacing:6px;margin:16px 0'>"
        f"{html.escape(code)}</p>"
        "<p>Or use this button:</p>"
        f"<p><a href='{html.escape(link_url)}' style='display:inline-block;padding:10px 16px;"
        "background:#8B5E3C;color:#fff;text-decoration:none;border-radius:8px'>"
        "Log in</a></p>"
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
