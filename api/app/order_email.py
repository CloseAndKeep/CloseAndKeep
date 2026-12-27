"""Transactional emails for gift orders (Resend)."""

from __future__ import annotations

import base64
import html
import logging
from typing import Any

import resend

from .config import settings
from .money import format_money

logger = logging.getLogger(__name__)

_SENDER_PHOTO_CID = "sender-photo"
_AVATAR_CONTENT_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})
_AVATAR_EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}


def _resend_ready() -> tuple[str, str] | None:
    """Return (api_key, from_addr) when Resend can send, else None."""
    key = (settings.resend_api_key or "").strip()
    if not key:
        logger.warning("RESEND_API_KEY is not set; skipping email.")
        return None
    from_addr = (settings.resend_from or "").strip()
    if not from_addr:
        logger.warning("RESEND_FROM is empty; skipping email.")
        return None
    return key, from_addr


def _lines(**fields: str) -> str:
    return "\n".join(f"{k}: {v}" for k, v in fields.items())


def _sender_avatar_attachment(
    *,
    data: bytes | None,
    content_type: str | None,
) -> dict[str, Any] | None:
    """Build a Resend inline CID attachment for the buyer's profile photo."""
    if not data:
        return None
    ct = (content_type or "").strip().lower()
    if ct not in _AVATAR_CONTENT_TYPES:
        return None
    return {
        "filename": f"sender.{_AVATAR_EXT[ct]}",
        "content": base64.b64encode(data).decode("ascii"),
        "content_type": ct,
        "content_id": _SENDER_PHOTO_CID,
    }


def _sender_photo_html(*, alt: str) -> str:
    return (
        f"<p style='margin:0 0 16px'>"
        f"<img src='cid:{_SENDER_PHOTO_CID}' alt='{html.escape(alt)}' width='72' height='72' "
        f"style='border-radius:50%;width:72px;height:72px;object-fit:cover;"
        f"display:block;border:1px solid #e7e5e4'/>"
        f"</p>"
    )


def _send(
    *,
    to: str | list[str],
    subject: str,
    text_body: str,
    html_body: str,
    context: str,
    attachments: list[dict[str, Any]] | None = None,
) -> bool:
    """Send via Resend. Returns True when Resend accepts the message."""
    ready = _resend_ready()
    if not ready:
        return False
    recipients = (
        [addr.strip().lower() for addr in to if addr and addr.strip()]
        if isinstance(to, list)
        else [to.strip().lower()]
        if to and to.strip()
        else []
    )
    if not recipients:
        logger.warning("No recipients; skipping email (%s).", context)
        return False
    key, from_addr = ready
    resend.api_key = key
    payload: dict[str, Any] = {
        "from": from_addr,
        "to": recipients,
        "subject": subject,
        "text": text_body,
        "html": html_body,
    }
    if attachments:
        payload["attachments"] = attachments
    try:
        resend.Emails.send(payload)
        logger.info("Email accepted by Resend (%s) to=%s", context, recipients)
        return True
    except Exception:
        logger.exception("Failed to send email (%s) to=%s", context, recipients)
        return False


def _button_email(*, paragraphs: list[str], button: str, url: str) -> tuple[str, str]:
    """A short email with one button, as text and HTML."""
    esc = html.escape
    text_body = "\n\n".join([*paragraphs, f"{button}: {url}"]) + "\n"
    html_body = (
        "<!DOCTYPE html><html><body style='font-family:system-ui,sans-serif;font-size:14px;line-height:1.5'>"
        + "".join(
            f"<p>{esc(paragraph).replace(chr(10), '<br/>')}</p>" for paragraph in paragraphs
        )
        + f"<p><a href='{esc(url)}' style='display:inline-block;padding:10px 16px;"
        "background:#8B5E3C;color:#fff;text-decoration:none;border-radius:8px'>"
        f"{esc(button)}</a></p></body></html>"
    )
    return text_body, html_body


def send_ready_to_fulfill(
    *,
    order_id: int,
    gift_label: str,
    recipient_name: str,
    shipping_address: str,
    note: str,
    placed_by_email: str,
    is_paid: bool,
    admin_url: str,
) -> bool:
    """Tell the team a gift can be sent. Returns True when Resend accepts the message."""
    to = list(settings.order_notification_to or [])
    if not to:
        logger.warning("ORDER_NOTIFICATION_TO is empty; skipping ready-to-fulfill email.")
        return False
    next_step = (
        "It's already paid, so don't charge it again. Place the order."
        if is_paid
        else "It isn't charged yet. Open it, press Charge card, then place the order."
    )
    text_body, html_body = _button_email(
        paragraphs=[
            f"Order #{order_id} is ready to fulfill. {next_step}",
            f"Gift: {gift_label}\nRecipient: {recipient_name}\nNote: {note}\n"
            f"Ordered by: {placed_by_email}",
            f"Ship to:\n{shipping_address}",
        ],
        button="Open the gift",
        url=admin_url,
    )
    return _send(
        to=to,
        subject=f"Ready to fulfill: order #{order_id}, {gift_label} for {recipient_name}",
        text_body=text_body,
        html_body=html_body,
        context=f"ready-to-fulfill order_id={order_id}",
    )


_CARD_PROBLEMS = {
    "declined": (
        "Your card was declined",
        "Your card was declined, so we haven't sent it and you haven't been charged. "
        "Use another card within 7 days, or the gift is canceled.",
        "Use another card",
    ),
    "approval": (
        "Your bank needs you to approve a payment",
        "Your bank wants you to approve the charge before we can send it. You haven't been "
        "charged. Approve it or use another card within 7 days, or the gift is canceled.",
        "Approve the payment",
    ),
    "removed": (
        "Your order needs a card",
        "The card for this order was removed, so we haven't sent it and you haven't been "
        "charged. Add another card within 7 days, or the gift is canceled.",
        "Add a card",
    ),
}


def send_card_problem(
    *,
    order_id: int,
    seller_email: str,
    problem: str,
    gift_label: str,
    recipient_name: str,
    amount_cents: int,
    currency: str,
    fix_url: str,
) -> bool:
    """Ask the seller to fix the card for an order."""
    subject, explanation, button = _CARD_PROBLEMS[problem]
    text_body, html_body = _button_email(
        paragraphs=[
            f"Order #{order_id}: {gift_label} for {recipient_name}, "
            f"{format_money(amount_cents, currency)}.",
            explanation,
        ],
        button=button,
        url=fix_url,
    )
    return _send(
        to=seller_email,
        subject=f"{subject} — gift for {recipient_name}",
        text_body=text_body,
        html_body=html_body,
        context=f"card-problem order_id={order_id}",
    )


def send_order_to_place(
    *, order_id: int, seller_email: str, gift_label: str, recipient_name: str, review_url: str
) -> None:
    """Ask the seller to place an older order whose recipient just sent an address."""
    text_body, html_body = _button_email(
        paragraphs=[
            f"{recipient_name} sent the address for order #{order_id}: {gift_label}.",
            "Review and place the order so we can send it. Your card is charged when we send the "
            "gift, not now.",
        ],
        button="Review order",
        url=review_url,
    )
    _send(
        to=seller_email,
        subject=f"Place your order — we have the address for {recipient_name}",
        text_body=text_body,
        html_body=html_body,
        context=f"order-to-place order_id={order_id}",
    )


def send_ops_payment_alert(*, subject: str, details: dict[str, str], context: str) -> bool:
    """Tell the team about money that needs a person to look at it."""
    to = list(settings.order_notification_to or [])
    if not to:
        logger.warning("ORDER_NOTIFICATION_TO is empty; skipping payment alert (%s).", context)
        return False
    rows = "".join(
        f"<tr><th align='left' style='padding:4px 12px 4px 0;vertical-align:top'>"
        f"{html.escape(label)}</th><td>{html.escape(value)}</td></tr>"
        for label, value in details.items()
    )
    return _send(
        to=to,
        subject=subject,
        text_body=_lines(**details),
        html_body=(
            "<!DOCTYPE html><html><body style='font-family:system-ui,sans-serif;font-size:14px'>"
            f"<h2 style='margin:0 0 12px'>{html.escape(subject)}</h2>"
            f"<table style='border-collapse:collapse'>{rows}</table></body></html>"
        ),
        context=context,
    )


def _send_recipient_gift_email(
    *,
    reminder: bool,
    recipient_name: str,
    recipient_email: str,
    address_form_url: str,
    redeem_url: str,
    redeem_code: str,
    gift_label: str,
    note: str,
    sender_name: str | None,
    sender_company: str | None,
    sender_avatar_data: bytes | None,
    sender_avatar_content_type: str | None,
    support_email: str,
) -> bool:
    """Ask the gift recipient for a shipping address (first email or reminder)."""
    context = "recipient-address-followup" if reminder else "recipient-address-request"
    to = recipient_email.strip().lower()
    if not to:
        logger.warning("Recipient email empty; skipping %s email.", context)
        return False

    first_name = (recipient_name or "").strip().split()[0] if (recipient_name or "").strip() else "there"
    sender = (sender_name or "").strip()
    company = (sender_company or "").strip()
    if sender and company:
        who = f"{sender} from {company}"
    elif sender:
        who = sender
    elif company:
        who = f"Someone from {company}"
    else:
        who = "Someone"
    subject = f"{'Reminder: ' if reminder else ''}{who} sent you cookies"
    if reminder:
        intro = (
            f"Just a quick reminder — {who} has sent you cookies through Close & Keep, "
            "but we need your delivery address."
        )
        ask = "No payment is required, and you will not be added to a mailing list."
    else:
        intro = f"{who} has sent you cookies through Close & Keep!"
        ask = (
            "Please enter your delivery address by visiting the link below. No payment is "
            "required, and you will not be added to a mailing list."
        )

    avatar = _sender_avatar_attachment(
        data=sender_avatar_data,
        content_type=sender_avatar_content_type,
    )

    text_body = (
        f"Hi {first_name},\n\n"
        f"{intro}\n\n"
        f"“{note}”\n\n"
        f"{ask}\n\n"
        f"View your gift: {address_form_url}\n\n"
        f"Prefer not to click the button? Visit CloseAndKeep.com/redeem and enter code "
        f"{redeem_code}.\n\n"
        f"Not expecting this gift? You can decline it or contact {support_email}.\n"
    )
    esc = html.escape
    photo_html = _sender_photo_html(alt=sender or who) if avatar else ""
    html_body = (
        "<!DOCTYPE html><html><body style='font-family:system-ui,sans-serif;font-size:14px;"
        "line-height:1.5;color:#1c1917'>"
        f"{photo_html}"
        f"<p>Hi {esc(first_name)},</p>"
        f"<p>{esc(intro)}</p>"
        f"<p style='margin:0 0 1em;padding:12px 16px;border-left:3px solid #8B5E3C;"
        f"background:#faf7f2;font-style:italic'>“{esc(note)}”</p>"
        f"<p>{esc(ask)}</p>"
        f"<p><a href='{esc(address_form_url)}' style='display:inline-block;padding:10px 16px;"
        "background:#8B5E3C;color:#fff;text-decoration:none;border-radius:8px'>"
        "View your gift</a></p>"
        f"<p style='color:#57534e;font-size:13px'>Prefer not to click the button? Visit "
        f"<a href='{esc(redeem_url)}' style='color:#8B5E3C'>CloseAndKeep.com/redeem</a> "
        f"and enter code <strong>{esc(redeem_code)}</strong>.</p>"
        f"<p style='color:#57534e;font-size:13px'>Gift: {esc(gift_label)}</p>"
        f"<p style='color:#57534e;font-size:13px'>Not expecting this gift? You can decline it "
        f"on the redeem page or contact "
        f"<a href='mailto:{esc(support_email)}' style='color:#8B5E3C'>{esc(support_email)}</a>."
        "</p>"
        "</body></html>"
    )
    return _send(
        to=to,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        context=context,
        attachments=[avatar] if avatar else None,
    )


def send_recipient_address_request(
    *,
    recipient_name: str,
    recipient_email: str,
    address_form_url: str,
    redeem_url: str,
    redeem_code: str,
    gift_label: str,
    note: str,
    sender_name: str | None,
    sender_company: str | None,
    sender_avatar_data: bytes | None = None,
    sender_avatar_content_type: str | None = None,
    support_email: str = "Agent@closeandkeep.com",
) -> bool:
    """Ask the gift recipient to view the gift and share a shipping address. Returns True when accepted."""
    return _send_recipient_gift_email(
        reminder=False,
        recipient_name=recipient_name,
        recipient_email=recipient_email,
        address_form_url=address_form_url,
        redeem_url=redeem_url,
        redeem_code=redeem_code,
        gift_label=gift_label,
        note=note,
        sender_name=sender_name,
        sender_company=sender_company,
        sender_avatar_data=sender_avatar_data,
        sender_avatar_content_type=sender_avatar_content_type,
        support_email=support_email,
    )


def send_recipient_address_followup(
    *,
    recipient_name: str,
    recipient_email: str,
    address_form_url: str,
    redeem_url: str,
    redeem_code: str,
    gift_label: str,
    note: str,
    sender_name: str | None,
    sender_company: str | None,
    sender_avatar_data: bytes | None = None,
    sender_avatar_content_type: str | None = None,
    support_email: str = "Agent@closeandkeep.com",
) -> None:
    """Remind the gift recipient to share a shipping address (after ~72 hours)."""
    _send_recipient_gift_email(
        reminder=True,
        recipient_name=recipient_name,
        recipient_email=recipient_email,
        address_form_url=address_form_url,
        redeem_url=redeem_url,
        redeem_code=redeem_code,
        gift_label=gift_label,
        note=note,
        sender_name=sender_name,
        sender_company=sender_company,
        sender_avatar_data=sender_avatar_data,
        sender_avatar_content_type=sender_avatar_content_type,
        support_email=support_email,
    )


def send_orderer_gift_declined(
    *,
    order_id: int,
    orderer_email: str,
    recipient_name: str,
    order_url: str,
) -> None:
    """Notify the buyer that the recipient declined the gift."""
    to = orderer_email.strip().lower()
    if not to:
        logger.warning("Orderer email empty; skipping gift-declined notice.")
        return

    subject = f"Gift declined — order #{order_id}"
    text_body = (
        f"{recipient_name} declined the cookie gift for order #{order_id}.\n\n"
        "Your card was not charged and the order has been canceled.\n"
        f"View order: {order_url}\n"
    )
    esc = html.escape
    html_body = (
        "<!DOCTYPE html><html><body style='font-family:system-ui,sans-serif;font-size:14px;line-height:1.5'>"
        f"<p><strong>{esc(recipient_name)}</strong> declined the cookie gift for order #{order_id}.</p>"
        "<p>Your card was not charged and the order has been canceled.</p>"
        f"<p><a href='{esc(order_url)}' style='display:inline-block;padding:10px 16px;"
        "background:#8B5E3C;color:#fff;text-decoration:none;border-radius:8px'>"
        "View order</a></p>"
        "</body></html>"
    )
    _send(
        to=to,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        context=f"orderer-gift-declined order_id={order_id}",
    )


def send_orderer_receipt(
    *,
    order_id: int,
    orderer_email: str,
    gift_label: str,
    recipient_name: str,
    shipping_address: str | None,
    amount_cents: int,
    currency: str,
    card_name: str | None,
    order_url: str,
) -> None:
    """Send the seller a receipt once their card is charged for a gift."""
    amount = format_money(amount_cents, currency)
    text_body, html_body = _button_email(
        paragraphs=[
            f"We charged {card_name or 'your card'} {amount} and are sending your gift now.",
            f"Order: #{order_id}\nGift: {gift_label}\nRecipient: {recipient_name}",
            f"Shipping address:\n{(shipping_address or '').strip()}",
            f"Your card statement shows ORDER {order_id}.",
        ],
        button="View order",
        url=order_url,
    )
    _send(
        to=orderer_email,
        subject=f"Receipt — order #{order_id}, {amount}",
        text_body=text_body,
        html_body=html_body,
        context=f"orderer-receipt order_id={order_id}",
    )


def send_auto_order_started(
    *,
    to_email: str,
    prospect_name: str,
    gift_label: str,
    review_url: str,
) -> None:
    """Tell the owner that a CRM stage started a cookie order that needs their review."""
    to = to_email.strip().lower()
    if not to:
        return
    subject = f"Review your order — cookies for {prospect_name}"
    text_body = (
        f"We automatically started a cookie order for {prospect_name} ({gift_label}).\n\n"
        f"Review it: {review_url}\n"
    )
    esc = html.escape
    html_body = (
        "<!DOCTYPE html><html><body style='font-family:system-ui,sans-serif;font-size:14px;line-height:1.5'>"
        f"<p>We automatically started a cookie order for <strong>{esc(prospect_name)}</strong> "
        f"({esc(gift_label)}).</p>"
        f"<p><a href='{esc(review_url)}' style='display:inline-block;padding:10px 16px;"
        "background:#8B5E3C;color:#fff;text-decoration:none;border-radius:8px'>"
        "Review order</a></p>"
        "</body></html>"
    )
    _send(
        to=to,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        context="auto-order-started",
    )


def send_auto_order_held_junk(
    *,
    to_email: str,
    prospect_name: str,
    crm_name: str,
    order_url: str,
) -> None:
    """Tell the AE that CRM auto-order was held for a junk/missing contact email."""
    to = to_email.strip().lower()
    if not to:
        logger.warning("Salesperson email empty; skipping auto-order held notice.")
        return

    crm = (crm_name or "CRM").strip() or "CRM"
    subject = f"Auto-order held — fix contact for {prospect_name}"
    text_body = (
        f"We did not auto-create a cookie order for {prospect_name}.\n\n"
        f"The {crm} contact email is missing or looks unusable, and we do not have "
        "a shipping address. We cannot email the recipient to ask for one.\n\n"
        "Update the contact email in your CRM, or send cookies yourself from "
        "Close & Keep.\n"
        f"Send cookies: {order_url}\n"
    )
    esc = html.escape
    html_body = (
        "<!DOCTYPE html><html><body style='font-family:system-ui,sans-serif;font-size:14px;line-height:1.5'>"
        f"<p>We did not auto-create a cookie order for <strong>{esc(prospect_name)}</strong>.</p>"
        f"<p>The {esc(crm)} contact email is missing or looks unusable, and we do not "
        "have a shipping address. We cannot email the recipient to ask for one.</p>"
        "<p>Update the contact email in your CRM, or send cookies yourself from "
        "Close &amp; Keep.</p>"
        f"<p><a href='{esc(order_url)}' style='display:inline-block;padding:10px 16px;"
        "background:#8B5E3C;color:#fff;text-decoration:none;border-radius:8px'>"
        "Send cookies</a></p>"
        "</body></html>"
    )
    _send(
        to=to,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        context="auto-order-held-junk",
    )


def send_cookie_reminder(
    *,
    to_email: str,
    prospect_name: str,
    stage_name: str,
    order_url: str,
    crm_name: str = "Salesforce",
) -> None:
    """Remind the salesperson to order cookies after a CRM demo stage change."""
    to = to_email.strip().lower()
    if not to:
        logger.warning("Salesperson email empty; skipping cookie reminder.")
        return

    crm = (crm_name or "CRM").strip() or "CRM"
    deal_word = "deal" if crm.casefold() == "hubspot" else "opportunity"
    subject = f"Demo done — send cookies to {prospect_name}?"
    text_body = (
        f"Your {crm} {deal_word} for {prospect_name} "
        f"moved to “{stage_name}”.\n\n"
        "Order cookies while the pitch is fresh — and add a personal note on the gift "
        "so they remember you.\n\n"
        f"Order cookies: {order_url}\n"
    )
    esc = html.escape
    html_body = (
        "<!DOCTYPE html><html><body style='font-family:system-ui,sans-serif;font-size:14px;line-height:1.5'>"
        f"<p>Your {esc(crm)} {esc(deal_word)} for <strong>{esc(prospect_name)}</strong>"
        f" moved to "
        f"<strong>{esc(stage_name)}</strong>.</p>"
        "<p>Order cookies while the pitch is fresh — and "
        "<strong>add a personal note</strong> on the gift so they remember you.</p>"
        f"<p><a href='{esc(order_url)}' style='display:inline-block;padding:10px 16px;"
        "background:#8B5E3C;color:#fff;text-decoration:none;border-radius:8px'>"
        "Order cookies</a></p>"
        "</body></html>"
    )
    _send(
        to=to,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        context=f"cookie-reminder-{crm.casefold().replace(' ', '-')}",
    )


def _seller_view_order_html(order_url: str) -> str:
    esc = html.escape
    return (
        f"<p><a href='{esc(order_url)}' style='display:inline-block;padding:10px 16px;"
        "background:#8B5E3C;color:#fff;text-decoration:none;border-radius:8px'>"
        "View order</a></p>"
    )


def send_seller_order_shipped(
    *,
    order_id: int,
    seller_email: str,
    recipient_name: str,
    gift_label: str,
    tracking_number: str | None,
    order_url: str,
) -> None:
    """Notify the AE that admin marked the gift shipped."""
    to = seller_email.strip().lower()
    if not to:
        logger.warning("Seller email empty; skipping shipped notice.")
        return

    tracking = (tracking_number or "").strip()
    subject = f"Cookies shipped — order #{order_id}"
    text_parts = [
        f"Your cookie gift for {recipient_name} ({gift_label}) has shipped.",
        "",
        f"Order #{order_id}",
    ]
    if tracking:
        text_parts.extend(["", f"Tracking number: {tracking}"])
    text_parts.extend(["", f"View order: {order_url}", ""])
    text_body = "\n".join(text_parts)

    esc = html.escape
    tracking_html = (
        f"<p><strong>Tracking number:</strong> {esc(tracking)}</p>" if tracking else ""
    )
    html_body = (
        "<!DOCTYPE html><html><body style='font-family:system-ui,sans-serif;font-size:14px;line-height:1.5'>"
        f"<p>Your cookie gift for <strong>{esc(recipient_name)}</strong> "
        f"({esc(gift_label)}) has shipped.</p>"
        f"<p>Order <strong>#{order_id}</strong>.</p>"
        f"{tracking_html}"
        f"{_seller_view_order_html(order_url)}"
        "</body></html>"
    )
    _send(
        to=to,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        context=f"seller-order-shipped order_id={order_id}",
    )


def send_seller_order_delivered(
    *,
    order_id: int,
    seller_email: str,
    recipient_name: str,
    gift_label: str,
    tracking_number: str | None,
    order_url: str,
) -> None:
    """Notify the AE that admin marked the gift delivered."""
    to = seller_email.strip().lower()
    if not to:
        logger.warning("Seller email empty; skipping delivered notice.")
        return

    tracking = (tracking_number or "").strip()
    subject = f"Cookies delivered — order #{order_id}"
    text_parts = [
        f"Your cookie gift for {recipient_name} ({gift_label}) was delivered.",
        "",
        f"Order #{order_id}",
    ]
    if tracking:
        text_parts.extend(["", f"Tracking number: {tracking}"])
    text_parts.extend(["", f"View order: {order_url}", ""])
    text_body = "\n".join(text_parts)

    esc = html.escape
    tracking_html = (
        f"<p><strong>Tracking number:</strong> {esc(tracking)}</p>" if tracking else ""
    )
    html_body = (
        "<!DOCTYPE html><html><body style='font-family:system-ui,sans-serif;font-size:14px;line-height:1.5'>"
        f"<p>Your cookie gift for <strong>{esc(recipient_name)}</strong> "
        f"({esc(gift_label)}) was delivered.</p>"
        f"<p>Order <strong>#{order_id}</strong>.</p>"
        f"{tracking_html}"
        f"{_seller_view_order_html(order_url)}"
        "</body></html>"
    )
    _send(
        to=to,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        context=f"seller-order-delivered order_id={order_id}",
    )


def send_crm_reconnect(
    *,
    to_email: str,
    provider_label: str,
    integrations_url: str,
) -> bool:
    """Ask the owner to reconnect Salesforce or HubSpot after a failed token refresh."""
    to = to_email.strip().lower()
    if not to:
        logger.warning("Owner email empty; skipping CRM reconnect notice.")
        return False

    crm = (provider_label or "CRM").strip() or "CRM"
    subject = f"Reconnect {crm} to keep cookie orders flowing"
    text_body = (
        f"Close & Keep could not refresh your {crm} login, so automatic cookie "
        "orders and reminders are paused until you reconnect.\n\n"
        f"Reconnect {crm}: {integrations_url}\n"
    )
    esc = html.escape
    html_body = (
        "<!DOCTYPE html><html><body style='font-family:system-ui,sans-serif;font-size:14px;line-height:1.5'>"
        f"<p>Close &amp; Keep could not refresh your <strong>{esc(crm)}</strong> login, "
        "so automatic cookie orders and reminders are paused until you reconnect.</p>"
        f"<p><a href='{esc(integrations_url)}' style='display:inline-block;padding:10px 16px;"
        "background:#8B5E3C;color:#fff;text-decoration:none;border-radius:8px'>"
        f"Reconnect {esc(crm)}</a></p>"
        "</body></html>"
    )
    return _send(
        to=to,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        context=f"crm-reconnect-{crm.casefold().replace(' ', '-')}",
    )
