"""Transactional emails for gift orders (Resend)."""

from __future__ import annotations

import base64
import html
import logging
from datetime import datetime
from typing import Any

import resend

from .config import settings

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


MISSING_SHIPPING_ADDRESS_LABEL = (
    "(no shipping address yet — waiting on recipient)"
)


def format_ops_shipping_address(shipping_address: str | None) -> str:
    """Return the ship-to for ops mail, or a clear missing-address marker."""
    text = (shipping_address or "").strip()
    return text if text else MISSING_SHIPPING_ADDRESS_LABEL


def _ops_order_has_address(shipping_address: str | None) -> bool:
    return bool((shipping_address or "").strip())


def send_new_order_notification(
    *,
    order_id: int,
    requested_at: datetime,
    gift_id: str,
    recipient_name: str,
    shipping_address: str,
    note: str,
    status: str,
    prospect_name: str,
    prospect_email: str,
    prospect_deal_status: str,
    placed_by_email: str,
    payment_status: str | None = None,
) -> bool:
    """Email ops about a new order. Returns True when Resend accepts the message."""
    to = list(settings.order_notification_to or [])
    if not to:
        logger.warning("ORDER_NOTIFICATION_TO is empty; skipping new-order notification email.")
        return False

    missing_address = not _ops_order_has_address(shipping_address)
    address_display = format_ops_shipping_address(shipping_address)
    if missing_address:
        subject = f"New cookie order #{order_id} — no shipping address yet"
    else:
        subject = f"New cookie order #{order_id}"
    when = requested_at.isoformat(timespec="seconds")

    text_fields: dict[str, str] = {
        "Order_ID": str(order_id),
        "Requested_at": when,
        "Status": status,
        "Placed_by_account": placed_by_email,
        "Gift_or_pack_id": gift_id,
        "Prospect_name": prospect_name,
        "Prospect_email": prospect_email,
        "Prospect_deal_status": prospect_deal_status,
        "Recipient_name": recipient_name,
        "Shipping_address": address_display,
        "Gift_note": note,
    }
    if payment_status:
        text_fields["Payment_status"] = payment_status
    if missing_address:
        text_fields["Address_status"] = "MISSING — do not place bakery order yet"
    text_body = _lines(**text_fields)

    esc = html.escape
    rows_parts: list[str] = []

    def row(label: str, value: str, *, html_multiline: bool = False) -> None:
        v_esc = esc(value)
        if html_multiline:
            v_html = v_esc.replace("\n", "<br/>")
        else:
            v_html = v_esc
        rows_parts.append(
            f"<tr><th align='left' style='padding:4px 12px 4px 0;vertical-align:top'>{esc(label)}</th>"
            f"<td style='padding:4px 0;{ 'white-space:pre-wrap' if html_multiline else '' }'>{v_html}</td></tr>"
        )

    row("Order ID", str(order_id))
    row("Requested at", when)
    row("Status", status)
    if payment_status:
        row("Payment status", payment_status)
    row("Placed by (account)", placed_by_email)
    row("Gift / pack ID", gift_id)
    row("Prospect name", prospect_name)
    row("Prospect email", prospect_email)
    row("Prospect deal status", prospect_deal_status)
    row("Recipient name", recipient_name)
    if missing_address:
        row("Address status", "MISSING — do not place bakery order yet")
    row("Shipping address", address_display, html_multiline=True)
    row("Gift note", note, html_multiline=True)

    rows = "".join(rows_parts)
    if missing_address:
        heading = "New cookie order — no shipping address yet"
    else:
        heading = "New cookie order"
    banner = (
        "<p style='margin:0 0 12px;padding:10px 12px;background:#fff7ed;border:1px solid #fdba74;"
        "border-radius:8px;color:#9a3412'>"
        "<strong>No shipping address yet.</strong> Waiting on the recipient — "
        "do not place the bakery order until an address arrives."
        "</p>"
        if missing_address
        else ""
    )
    html_body = (
        "<!DOCTYPE html><html><body style='font-family:system-ui,sans-serif;font-size:14px'>"
        f"<h2 style='margin:0 0 12px'>{html.escape(heading)}</h2>"
        f"{banner}"
        "<table style='border-collapse:collapse'>"
        f"{rows}"
        "</table></body></html>"
    )

    return _send(
        to=to,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        context=f"ops-new-order order_id={order_id}",
    )


def send_ops_paid_after_cancel(
    *,
    order_id: int,
    placed_by_email: str,
    payment_intent_id: str | None,
) -> bool:
    """Email ops that a canceled order was paid, so they can refund it."""
    to = list(settings.order_notification_to or [])
    if not to:
        logger.warning("ORDER_NOTIFICATION_TO is empty; skipping paid-after-cancel email.")
        return False
    subject = f"Refund needed — order #{order_id} was paid after it was canceled"
    fields = {
        "Order_ID": str(order_id),
        "Placed_by_account": placed_by_email,
        "Stripe_PaymentIntent": payment_intent_id or "unknown",
        "Action": "Refund this payment in Stripe. Do not place the bakery order.",
    }
    esc = html.escape
    rows = "".join(
        f"<tr><th align='left' style='padding:4px 12px 4px 0'>{esc(label)}</th>"
        f"<td style='padding:4px 0'>{esc(value)}</td></tr>"
        for label, value in fields.items()
    )
    html_body = (
        "<!DOCTYPE html><html><body style='font-family:system-ui,sans-serif;font-size:14px'>"
        f"<h2 style='margin:0 0 12px'>{esc(subject)}</h2>"
        f"<table style='border-collapse:collapse'>{rows}</table></body></html>"
    )
    return _send(
        to=to,
        subject=subject,
        text_body=_lines(**fields),
        html_body=html_body,
        context=f"ops-paid-after-cancel order_id={order_id}",
    )


def send_ops_legacy_checkout_completed(
    *,
    session_id: str,
    payment_intent_id: str | None,
    gift_order_ids: list[int],
    amount_total: int | None,
    currency: str | None,
    payment_status: str | None,
) -> bool:
    """Email ops that a Checkout from before the saved-card release was completed.

    The app can't fulfill it, so ops refunds it (or cancels the hold) in the Stripe
    Dashboard, cancels the orders in admin, and asks the seller to place them again.
    """
    to = list(settings.order_notification_to or [])
    if not to:
        logger.warning("ORDER_NOTIFICATION_TO is empty; skipping legacy checkout email.")
        return False
    subject = f"Action needed — an old Stripe Checkout was completed ({session_id})"
    amount = (
        f"{amount_total / 100:.2f} {(currency or '').upper()}".strip()
        if amount_total is not None
        else "unknown"
    )
    fields = {
        "Stripe_Checkout_Session": session_id,
        "Stripe_PaymentIntent": payment_intent_id or "unknown",
        "Gift_order_IDs": ", ".join(str(i) for i in gift_order_ids) or "none",
        "Amount": amount,
        "Payment_status": payment_status or "unknown",
        "Action": (
            "This Checkout was created before the saved-card release, so the app did not "
            "mark its orders paid. In the Stripe Dashboard, refund the payment, or cancel it "
            "if it is an uncaptured hold. Then cancel the orders in admin and ask the seller "
            "to place them again."
        ),
    }
    esc = html.escape
    rows = "".join(
        f"<tr><th align='left' style='padding:4px 12px 4px 0'>{esc(label)}</th>"
        f"<td style='padding:4px 0'>{esc(value)}</td></tr>"
        for label, value in fields.items()
    )
    html_body = (
        "<!DOCTYPE html><html><body style='font-family:system-ui,sans-serif;font-size:14px'>"
        f"<h2 style='margin:0 0 12px'>{esc(subject)}</h2>"
        f"<table style='border-collapse:collapse'>{rows}</table></body></html>"
    )
    return _send(
        to=to,
        subject=subject,
        text_body=_lines(**fields),
        html_body=html_body,
        context=f"ops-legacy-checkout session_id={session_id}",
    )


def send_new_orders_batch_notification(
    *,
    placed_by_email: str,
    orders: list[dict[str, Any]],
) -> bool:
    """One ops email listing every order in a CSV/batch checkout.

    Each item needs: order_id, requested_at, gift_id, recipient_name,
    shipping_address, note, status, prospect_name, prospect_email,
    prospect_deal_status, and optional payment_status.
    """
    to = list(settings.order_notification_to or [])
    if not to:
        logger.warning(
            "ORDER_NOTIFICATION_TO is empty; skipping batch new-order notification email."
        )
        return False
    if not orders:
        return False

    missing_count = sum(
        1 for item in orders if not _ops_order_has_address(item.get("shipping_address"))
    )
    count = len(orders)
    if missing_count:
        subject = (
            f"New cookie orders ({count}) — {missing_count} missing address"
            f"{'es' if missing_count != 1 else ''}"
        )
        heading = "New cookie orders — includes missing addresses"
    else:
        subject = f"New cookie orders ({count})"
        heading = "New cookie orders"

    esc = html.escape
    text_blocks: list[str] = [
        f"Placed_by_account: {placed_by_email}",
        f"Order_count: {count}",
        f"Missing_address_count: {missing_count}",
        "",
    ]
    html_sections: list[str] = []

    for index, item in enumerate(orders, start=1):
        order_id = item.get("order_id")
        requested_at = item.get("requested_at")
        when = (
            requested_at.isoformat(timespec="seconds")
            if isinstance(requested_at, datetime)
            else str(requested_at or "")
        )
        address_display = format_ops_shipping_address(item.get("shipping_address"))
        missing = not _ops_order_has_address(item.get("shipping_address"))
        payment_status = item.get("payment_status")
        text_blocks.extend(
            [
                f"--- Order {index} of {count} ---",
                f"Order_ID: {order_id}",
                f"Requested_at: {when}",
                f"Status: {item.get('status') or ''}",
            ]
        )
        if payment_status:
            text_blocks.append(f"Payment_status: {payment_status}")
        if missing:
            text_blocks.append("Address_status: MISSING — do not place bakery order yet")
        text_blocks.extend(
            [
                f"Gift_or_pack_id: {item.get('gift_id') or ''}",
                f"Prospect_name: {item.get('prospect_name') or ''}",
                f"Prospect_email: {item.get('prospect_email') or ''}",
                f"Prospect_deal_status: {item.get('prospect_deal_status') or ''}",
                f"Recipient_name: {item.get('recipient_name') or ''}",
                f"Shipping_address: {address_display}",
                f"Gift_note: {item.get('note') or ''}",
                "",
            ]
        )

        address_html = esc(address_display).replace("\n", "<br/>")
        note_html = esc(str(item.get("note") or "")).replace("\n", "<br/>")
        missing_banner = (
            "<p style='margin:0 0 8px;padding:8px 10px;background:#fff7ed;border:1px solid #fdba74;"
            "border-radius:8px;color:#9a3412;font-size:13px'>"
            "<strong>No shipping address yet.</strong> Do not place the bakery order yet."
            "</p>"
            if missing
            else ""
        )
        payment_row = (
            f"<tr><th align='left' style='padding:2px 12px 2px 0'>Payment status</th>"
            f"<td>{esc(str(payment_status))}</td></tr>"
            if payment_status
            else ""
        )
        html_sections.append(
            "<section style='margin:0 0 20px;padding:0 0 16px;border-bottom:1px solid #e7e5e4'>"
            f"<h3 style='margin:0 0 8px'>Order #{esc(str(order_id))} "
            f"({index} of {count})</h3>"
            f"{missing_banner}"
            "<table style='border-collapse:collapse'>"
            f"<tr><th align='left' style='padding:2px 12px 2px 0'>Requested at</th>"
            f"<td>{esc(when)}</td></tr>"
            f"<tr><th align='left' style='padding:2px 12px 2px 0'>Status</th>"
            f"<td>{esc(str(item.get('status') or ''))}</td></tr>"
            f"{payment_row}"
            f"<tr><th align='left' style='padding:2px 12px 2px 0'>Gift / pack ID</th>"
            f"<td>{esc(str(item.get('gift_id') or ''))}</td></tr>"
            f"<tr><th align='left' style='padding:2px 12px 2px 0'>Prospect</th>"
            f"<td>{esc(str(item.get('prospect_name') or ''))} "
            f"&lt;{esc(str(item.get('prospect_email') or ''))}&gt;</td></tr>"
            f"<tr><th align='left' style='padding:2px 12px 2px 0'>Recipient</th>"
            f"<td>{esc(str(item.get('recipient_name') or ''))}</td></tr>"
            f"<tr><th align='left' style='padding:2px 12px 2px 0;vertical-align:top'>"
            "Shipping address</th>"
            f"<td style='white-space:pre-wrap'>{address_html}</td></tr>"
            f"<tr><th align='left' style='padding:2px 12px 2px 0;vertical-align:top'>"
            "Gift note</th>"
            f"<td style='white-space:pre-wrap'>{note_html}</td></tr>"
            "</table></section>"
        )

    text_body = "\n".join(text_blocks)
    top_banner = (
        "<p style='margin:0 0 16px;padding:10px 12px;background:#fff7ed;border:1px solid #fdba74;"
        "border-radius:8px;color:#9a3412'>"
        f"<strong>{missing_count} of {count} order(s) have no shipping address.</strong> "
        "Those rows are marked below — do not place bakery orders for them yet."
        "</p>"
        if missing_count
        else ""
    )
    html_body = (
        "<!DOCTYPE html><html><body style='font-family:system-ui,sans-serif;font-size:14px'>"
        f"<h2 style='margin:0 0 8px'>{esc(heading)}</h2>"
        f"<p style='margin:0 0 16px'>Placed by <strong>{esc(placed_by_email)}</strong> "
        f"· {count} order(s)</p>"
        f"{top_banner}"
        f"{''.join(html_sections)}"
        "</body></html>"
    )
    order_ids = ",".join(str(item.get("order_id")) for item in orders)
    return _send(
        to=to,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        context=f"ops-new-order-batch order_ids={order_ids}",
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
) -> None:
    """Ask the gift recipient for a shipping address (first email or reminder)."""
    context = "recipient-address-followup" if reminder else "recipient-address-request"
    to = recipient_email.strip().lower()
    if not to:
        logger.warning("Recipient email empty; skipping %s email.", context)
        return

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
    _send(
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
) -> None:
    """Ask the gift recipient to view the gift and share a shipping address."""
    _send_recipient_gift_email(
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
    order_url: str,
) -> None:
    """Send the buyer a receipt after payment is completed."""
    to = orderer_email.strip().lower()
    if not to:
        logger.warning("Orderer email empty; skipping receipt.")
        return

    address = (shipping_address or "").strip()
    subject = f"Receipt — order #{order_id}"
    text_parts = [
        f"Thanks for your order #{order_id}.",
        "",
        f"Gift: {gift_label}",
        f"Recipient: {recipient_name}",
    ]
    if address:
        text_parts.extend(["", f"Shipping address:\n{address}"])
    text_parts.extend(
        [
            "",
            "Your payment has been completed and the order is queued for fulfillment.",
            f"View order: {order_url}",
            "",
        ]
    )
    text_body = "\n".join(text_parts)

    esc = html.escape
    address_html = (
        f"<p style='white-space:pre-wrap'><strong>Shipping address:</strong><br/>{esc(address)}</p>"
        if address
        else ""
    )
    html_body = (
        "<!DOCTYPE html><html><body style='font-family:system-ui,sans-serif;font-size:14px;line-height:1.5'>"
        f"<p>Thanks for your order <strong>#{order_id}</strong>.</p>"
        f"<p><strong>Gift:</strong> {esc(gift_label)}<br/>"
        f"<strong>Recipient:</strong> {esc(recipient_name)}</p>"
        f"{address_html}"
        "<p>Your payment has been completed and the order is queued for fulfillment.</p>"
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
        context=f"orderer-receipt order_id={order_id}",
    )


# Auto-order Checkout emails, by why the seller is needed: subject, message, button.
_AUTO_ORDER_CHECKOUT_COPY = {
    "pay": ("Complete payment", "Complete payment to send this gift.", "Complete payment"),
    "add_card": (
        "Add your card",
        "Add your card so we can send this gift.",
        "Add your card",
    ),
    "declined": (
        "Payment needed",
        "Your card on file couldn't be charged. Complete checkout to send this gift.",
        "Complete checkout",
    ),
}


def send_auto_order_checkout(
    *,
    to_email: str,
    prospect_name: str,
    gift_label: str,
    checkout_url: str,
    order_url: str,
    kind: str,
) -> None:
    """Tell the owner a CRM auto-order needs them in Stripe Checkout.

    ``kind`` is "pay" (no card on file), "add_card" (no card, and the recipient's
    address is still needed) or "declined" (the card on file couldn't be charged).
    """
    to = to_email.strip().lower()
    if not to:
        return
    subject_lead, message, button = _AUTO_ORDER_CHECKOUT_COPY[kind]
    subject = f"{subject_lead} — cookies for {prospect_name}"
    started = f"We automatically started a cookie order for {prospect_name} ({gift_label})."
    text_body = (
        f"{started}\n\n{message}\n\n"
        f"{button}: {checkout_url}\n"
        f"View order: {order_url}\n"
    )
    esc = html.escape
    html_body = (
        "<!DOCTYPE html><html><body style='font-family:system-ui,sans-serif;font-size:14px;line-height:1.5'>"
        f"<p>We automatically started a cookie order for <strong>{esc(prospect_name)}</strong> "
        f"({esc(gift_label)}).</p>"
        f"<p>{esc(message)}</p>"
        f"{_seller_view_order_html(checkout_url, button)}"
        f"<p><a href='{esc(order_url)}'>View order</a></p>"
        "</body></html>"
    )
    _send(
        to=to,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        context=f"auto-order-checkout kind={kind}",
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


def _seller_view_order_html(order_url: str, label: str = "View order") -> str:
    esc = html.escape
    return (
        f"<p><a href='{esc(order_url)}' style='display:inline-block;padding:10px 16px;"
        "background:#8B5E3C;color:#fff;text-decoration:none;border-radius:8px'>"
        f"{esc(label)}</a></p>"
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


def _names_summary(names: list[str]) -> str:
    """'Ann', 'Ann and Bob', 'Ann, Bob and Cat', or 'Ann, Bob, Cat and 4 more'."""
    if len(names) > 3:
        return f"{', '.join(names[:3])} and {len(names) - 3} more"
    if len(names) > 1:
        return f"{', '.join(names[:-1])} and {names[-1]}"
    return names[0]


def send_seller_payment_needed(
    *,
    order_ids: list[int],
    seller_email: str,
    recipient_names: list[str],
    reason: str,
    url: str,
) -> None:
    """Tell the AE their card on file couldn't pay for one or more gift orders."""
    to = seller_email.strip().lower()
    if not to:
        logger.warning("Seller email empty; skipping payment-needed notice.")
        return

    several = len(order_ids) > 1
    subject = (
        f"Payment needed — {len(order_ids)} orders"
        if several
        else f"Payment needed — order #{order_ids[0]}"
    )
    gifts = f"cookie gift{'s' if several else ''} to {_names_summary(recipient_names)}"
    send_them = "them" if several else "it"
    text_body = (
        f"We couldn't charge your card for your {gifts}.\n\n"
        f"{reason} Complete checkout to send {send_them}.\n\n"
        f"Complete checkout: {url}\n"
    )
    esc = html.escape
    html_body = (
        "<!DOCTYPE html><html><body style='font-family:system-ui,sans-serif;font-size:14px;line-height:1.5'>"
        f"<p>We couldn't charge your card for your {esc(gifts)}.</p>"
        f"<p>{esc(reason)} Complete checkout to send {send_them}.</p>"
        f"{_seller_view_order_html(url, 'Complete checkout')}"
        "</body></html>"
    )
    _send(
        to=to,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        context=f"seller-payment-needed order_ids={','.join(map(str, order_ids))}",
    )


def send_seller_add_card_again(*, seller_email: str, profile_url: str) -> None:
    """Ask the AE to save their card again after its card brand changed."""
    to = seller_email.strip().lower()
    if not to:
        logger.warning("Seller email empty; skipping add-card-again notice.")
        return

    subject = "Add your card again"
    message = (
        "Your bank changed your saved card's brand, for example from Visa to Mastercard. "
        "We need your OK before charging the new card, so we removed it. Until you add a "
        "card again, each new gift order asks you to pay in Stripe Checkout."
    )
    text_body = f"{message}\n\nAdd your card: {profile_url}\n"
    html_body = (
        "<!DOCTYPE html><html><body style='font-family:system-ui,sans-serif;font-size:14px;line-height:1.5'>"
        f"<p>{html.escape(message)}</p>"
        f"{_seller_view_order_html(profile_url, 'Add your card')}"
        "</body></html>"
    )
    _send(
        to=to,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        context="seller-add-card-again",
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
