"""MCP tool implementations for CloseAndKeep gift orders (draft → confirm)."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from secrets import token_urlsafe
from typing import Any

import stripe
from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import Session
from starlette.requests import Request
from pydantic import BaseModel, ValidationError

from .config import GIFT_CATALOG, KNOWN_GIFT_IDS, gift_cookie_count, is_known_gift, settings
from .gift_notes import GIFT_NOTE_MAX_LENGTH
from .mcp_oauth import DRAFT_TTL, McpAuthContext
from .models import GiftOrderModel, McpOrderDraftModel, ProspectModel, UserModel

logger = logging.getLogger(__name__)


def _tool(
    name: str,
    title: str,
    description: str,
    *,
    properties: dict[str, Any] | None = None,
    required: list[str] | None = None,
    read_only: bool = False,
    destructive: bool = False,
    idempotent: bool = False,
    open_world: bool = False,
) -> dict[str, Any]:
    """Build one tools/list entry. Every hint is explicit because the MCP defaults assume the worst."""
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties or {},
        "additionalProperties": False,
    }
    if required:
        schema["required"] = required
    return {
        "name": name,
        "title": title,
        "description": description,
        "inputSchema": schema,
        "annotations": {
            # Clients on protocol 2025-03-26 read the title from here.
            "title": title,
            "readOnlyHint": read_only,
            "destructiveHint": destructive,
            "idempotentHint": idempotent,
            "openWorldHint": open_world,
        },
    }


# Descriptions say what a tool does and when it applies. How the tools fit together
# belongs in SERVER_INSTRUCTIONS: Claude's directory rejects descriptions that tell
# the model how to behave.
TOOL_DEFINITIONS: list[dict[str, Any]] = [
    _tool(
        "list_gifts",
        "List cookie packs",
        "Lists the cookie packs that can be sent, with each pack's gift_id, cookie count "
        "and current price. Use it for questions about packs or prices.",
        read_only=True,
        idempotent=True,
    ),
    _tool(
        "list_prospects",
        "List prospects",
        "Lists the seller's saved prospects with their id, name, email and deal status. "
        "Use it to find the prospect_id for a gift.",
        properties={
            "q": {
                "type": "string",
                "description": "Text to find in the prospect's name or email. Omit to list all.",
            },
        },
        read_only=True,
        idempotent=True,
    ),
    _tool(
        "create_prospect",
        "Add prospect",
        "Saves a new prospect for the seller. If the seller already has a prospect with this "
        "email, returns that one unchanged with reused set to true.",
        properties={
            "name": {"type": "string", "description": "Prospect's full name"},
            "email": {"type": "string", "description": "Prospect's email address"},
            "deal_status": {
                "type": "string",
                "enum": ["open", "won", "lost"],
                "default": "open",
            },
        },
        required=["name", "email"],
        idempotent=True,
    ),
    _tool(
        "draft_gift_order",
        "Draft gift order",
        "Checks the details of a gift and returns a summary and a draft_id that lasts "
        f"{int(DRAFT_TTL.total_seconds() // 60)} minutes. Does not place an order, charge a "
        "card or email anyone. Needs either a full shipping address or "
        "request_recipient_address set to true.",
        properties={
            "prospect_id": {
                "type": "integer",
                "description": "Prospect id from list_prospects or create_prospect",
            },
            "gift_id": {"type": "string", "description": "cookies-4"},
            "recipient_name": {"type": "string", "description": "Name of the person getting the gift"},
            "note": {
                "type": "string",
                "description": f"Gift note, max {GIFT_NOTE_MAX_LENGTH} characters",
            },
            "request_recipient_address": {
                "type": "boolean",
                "description": "If true, the recipient is emailed for their shipping address "
                "once the seller finishes Stripe Checkout, which holds the card and charges it "
                "when the address arrives. With monthly billing, the email goes out as soon as "
                "the order is placed.",
            },
            "recipient_email": {
                "type": "string",
                "description": "Email for the address request. Defaults to the prospect's email.",
            },
            "shipping_company": {"type": "string"},
            "shipping_street": {"type": "string"},
            "shipping_street2": {"type": "string"},
            "shipping_city": {"type": "string"},
            "shipping_state": {"type": "string"},
            "shipping_postal_code": {"type": "string"},
        },
        required=["prospect_id", "gift_id", "recipient_name", "note"],
    ),
    _tool(
        "confirm_gift_order",
        "Place gift order",
        "Places the gift order for a draft_id from draft_gift_order. Each draft works once. "
        "Returns checkout_url, the Stripe page where the seller pays. If the seller uses "
        "monthly billing, checkout_url is null and the gift is queued right away.",
        properties={
            "draft_id": {"type": "string", "description": "draft_id from draft_gift_order"},
        },
        required=["draft_id"],
        # Nothing is deleted, but this places an order that these tools can't undo.
        destructive=True,
        open_world=True,
    ),
    _tool(
        "get_gift_order",
        "Get gift order",
        "Returns one of the seller's gift orders with its current order and payment status. "
        "Checks Stripe first, so a payment that just went through is included.",
        properties={
            "order_id": {
                "type": "integer",
                "description": "Order id from list_gift_orders or confirm_gift_order",
            },
        },
        required=["order_id"],
        # Not read-only: finding a new payment saves it and sends the usual emails.
        idempotent=True,
        open_world=True,
    ),
    _tool(
        "list_gift_orders",
        "List gift orders",
        "Lists the seller's gift orders, newest first, with their last saved status. "
        "Use it to find an order_id or see what has already been sent.",
        properties={
            "q": {
                "type": "string",
                "description": "Text to find in the recipient's name or email. Omit to list all.",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 50,
                "default": 20,
                "description": "Most orders to return",
            },
        },
        read_only=True,
        idempotent=True,
    ),
]

SERVER_INSTRUCTIONS = (
    "CloseAndKeep sends cookie gifts to a sales rep's prospects. To send one: "
    "1) find the person with list_prospects, or add them with create_prospect; "
    "2) call draft_gift_order; 3) show the seller the draft summary and get their explicit yes; "
    "4) call confirm_gift_order. That yes matters most with monthly billing, where confirming "
    "queues the gift with no payment page. Otherwise the seller pays on the returned "
    "checkout_url, so card numbers are never needed in chat. Orders can't be changed or "
    "canceled with these tools."
)


def _require_scope(auth: McpAuthContext, scope: str) -> None:
    if scope not in auth.scopes:
        raise HTTPException(status_code=403, detail=f"Missing scope {scope}")


def _normalize_email(email: str) -> str:
    return email.strip().lower()


def _check_website_rules(
    model: type[BaseModel], values: dict[str, Any], *, email_label: str
) -> Any:
    """Validate with the website's request model; raise a short 400 if it rejects."""
    try:
        return model(**values)
    except ValidationError as exc:
        problems = []
        for error in exc.errors():
            field = str(error["loc"][0]) if error["loc"] else ""
            if field in {"email", "recipient_email"}:
                value = str(error["input"])[:100]
                problems.append(f'{email_label}: "{value}" is not a valid email address.')
            elif error["type"] == "string_too_long":
                limit = error["ctx"]["max_length"]
                problems.append(f"{field}: must be at most {limit} characters.")
            else:
                problems.append(f"{field}: is not valid." if field else "Invalid details.")
        raise HTTPException(status_code=400, detail=" ".join(problems)) from None


def _order_dict(order: GiftOrderModel) -> dict[str, Any]:
    return {
        "id": order.id,
        "prospect_id": order.prospect_id,
        "gift_id": order.gift_id,
        "recipient_name": order.recipient_name,
        "note": order.note,
        "status": order.status,
        "payment_status": order.payment_status,
        "recipient_email": order.recipient_email,
    }


def _validate_draft_payload(user: UserModel, args: dict[str, Any], db: Session) -> dict[str, Any]:
    gift_id = str(args.get("gift_id") or "").strip()
    if not is_known_gift(gift_id):
        choices = " or ".join(sorted(KNOWN_GIFT_IDS))
        raise HTTPException(status_code=400, detail=f"Unknown gift_id. Use {choices}.")

    prospect_id = int(args["prospect_id"])
    prospect = db.get(ProspectModel, prospect_id)
    if not prospect or prospect.owner_user_id != user.id:
        raise HTTPException(status_code=404, detail="Prospect not found.")

    recipient_name = str(args.get("recipient_name") or "").strip()
    note = str(args.get("note") or "").strip()
    if not recipient_name:
        raise HTTPException(status_code=400, detail="recipient_name is required")
    if not note:
        raise HTTPException(status_code=400, detail="note is required")
    if len(note) > GIFT_NOTE_MAX_LENGTH:
        raise HTTPException(
            status_code=400,
            detail=f"note must be at most {GIFT_NOTE_MAX_LENGTH} characters",
        )

    request_address = bool(args.get("request_recipient_address"))
    recipient_email = args.get("recipient_email")
    if recipient_email:
        recipient_email = _normalize_email(str(recipient_email))

    payload: dict[str, Any] = {
        "prospect_id": prospect_id,
        "gift_id": gift_id,
        "recipient_name": recipient_name,
        "note": note,
        "request_recipient_address": request_address,
        "recipient_email": recipient_email,
        "shipping_company": (str(args["shipping_company"]).strip() if args.get("shipping_company") else None),
        "shipping_street": (str(args["shipping_street"]).strip() if args.get("shipping_street") else None),
        "shipping_street2": (str(args["shipping_street2"]).strip() if args.get("shipping_street2") else None),
        "shipping_city": (str(args["shipping_city"]).strip() if args.get("shipping_city") else None),
        "shipping_state": (str(args["shipping_state"]).strip() if args.get("shipping_state") else None),
        "shipping_postal_code": (
            str(args["shipping_postal_code"]).strip() if args.get("shipping_postal_code") else None
        ),
    }

    email_label = "recipient_email"
    if request_address:
        if not recipient_email:
            recipient_email = prospect.email
            payload["recipient_email"] = recipient_email
            email_label = "recipient_email (the prospect's saved email)"
    else:
        street = payload["shipping_street"]
        city = payload["shipping_city"]
        state = payload["shipping_state"]
        postal = payload["shipping_postal_code"]
        if not all([street, city, state, postal]):
            raise HTTPException(
                status_code=400,
                detail=(
                    "Provide shipping_street, shipping_city, shipping_state, and "
                    "shipping_postal_code, or set request_recipient_address true."
                ),
            )

    # Same rules confirm_gift_order applies, so a bad draft is never issued.
    from .main import GiftOrderCreateRequest

    checked = _check_website_rules(GiftOrderCreateRequest, payload, email_label=email_label)
    if checked.recipient_email:
        payload["recipient_email"] = _normalize_email(checked.recipient_email)

    return payload


def _draft_summary(payload: dict[str, Any], prospect: ProspectModel, monthly: bool) -> str:
    pack = f"{gift_cookie_count(payload['gift_id'])}-pack"
    lines = [
        f"Send {pack} cookies to {payload['recipient_name']} ({prospect.email}).",
        f"Note: {payload['note']}",
    ]
    if payload.get("request_recipient_address"):
        lines.append(
            f"Ask {payload.get('recipient_email') or prospect.email} for the shipping address by email."
        )
    else:
        lines.append(
            "Ship to "
            f"{payload.get('shipping_street')}, {payload.get('shipping_city')}, "
            f"{payload.get('shipping_state')} {payload.get('shipping_postal_code')}."
        )
    if monthly:
        action = (
            "email the recipient right away"
            if payload.get("request_recipient_address")
            else "queue the gift"
        )
        lines.append(
            f"WARNING: Monthly billing is on — confirming will {action} without a "
            "Stripe Checkout click. Prefer per-order payment while using AI."
        )
    elif payload.get("request_recipient_address"):
        lines.append(
            "After confirm you will get a Stripe Checkout link. Checkout holds your card and "
            "then the address email goes out. Your card is charged when they give an address."
        )
    else:
        lines.append("After confirm you will get a Stripe Checkout link to pay.")
    lines.append("Reply yes to confirm, or change the details.")
    return "\n".join(lines)


def draft_gift_order(auth: McpAuthContext, args: dict[str, Any], db: Session) -> dict[str, Any]:
    _require_scope(auth, "orders:write")
    payload = _validate_draft_payload(auth.user, args, db)
    prospect = db.get(ProspectModel, payload["prospect_id"])
    assert prospect is not None

    from .stripe_payments import user_has_saved_payment_method, user_uses_monthly_billing

    monthly = user_uses_monthly_billing(auth.user) and user_has_saved_payment_method(auth.user)
    summary = _draft_summary(payload, prospect, monthly)
    draft_id = f"drf_{token_urlsafe(18)}"
    record = McpOrderDraftModel(
        draft_id=draft_id,
        user_id=auth.user.id,
        payload=payload,
        summary=summary,
        expires_at=datetime.now(UTC) + DRAFT_TTL,
    )
    db.add(record)
    db.commit()
    return {
        "draft_id": draft_id,
        "summary": summary,
        "expires_in_seconds": int(DRAFT_TTL.total_seconds()),
        "monthly_billing": monthly,
    }


class _ToolRequest(Request):
    """Minimal ASGI request so create_gift_order can rate-limit and read origin."""

    def __init__(self) -> None:
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "https",
            "path": "/mcp",
            "raw_path": b"/mcp",
            "query_string": b"",
            "headers": [],
            "client": ("127.0.0.1", 0),
            "server": ("mcp", 443),
        }
        super().__init__(scope)


def _placed_message(*, address_requested: bool, has_checkout: bool) -> str:
    if has_checkout and address_requested:
        return (
            "The recipient has not been emailed yet. They are emailed for a shipping address "
            "once the seller finishes Stripe Checkout. Checkout places a hold on the card, not "
            "a charge. The card is charged when the recipient gives an address. If they "
            "decline, the hold is released."
        )
    if has_checkout:
        return (
            "The gift is not paid for yet. Paying on the Stripe Checkout link charges the card "
            "right away, and the gift is then queued."
        )
    if address_requested:
        return (
            "Monthly billing is on, so there is no Checkout link. The recipient has been "
            "emailed for a shipping address, and the gift is queued when they give one."
        )
    return "Monthly billing is on; the gift was queued without a Checkout link."


def confirm_gift_order(auth: McpAuthContext, args: dict[str, Any], db: Session) -> dict[str, Any]:
    _require_scope(auth, "orders:write")
    draft_id = str(args.get("draft_id") or "").strip()
    if not draft_id:
        raise HTTPException(status_code=400, detail="draft_id is required")

    record = db.scalar(
        select(McpOrderDraftModel).where(McpOrderDraftModel.draft_id == draft_id)
    )
    if record is None or record.user_id != auth.user.id:
        raise HTTPException(status_code=404, detail="Draft not found.")
    if record.consumed_at is not None:
        raise HTTPException(status_code=400, detail="Draft already used.")
    expires = record.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=UTC)
    if expires <= datetime.now(UTC):
        raise HTTPException(status_code=400, detail="Draft expired. Create a new draft.")

    # Mark consumed before create to reduce double-submit races.
    record.consumed_at = datetime.now(UTC)
    db.add(record)
    db.commit()

    from .main import GiftOrderCreateRequest, create_gift_order

    payload = GiftOrderCreateRequest(**record.payload)
    result = create_gift_order(
        payload=payload,
        request=_ToolRequest(),
        current_user=auth.user,
        db=db,
    )
    body = result.model_dump()
    return {
        "order": {k: body[k] for k in ("id", "prospect_id", "gift_id", "recipient_name", "status", "payment_status", "note")},
        "checkout_url": body.get("checkout_url"),
        "message": _placed_message(
            address_requested=payload.request_recipient_address,
            has_checkout=bool(body.get("checkout_url")),
        ),
    }


def list_gifts(_auth: McpAuthContext, _args: dict[str, Any], _db: Session) -> dict[str, Any]:
    from .stripe_payments import list_gift_prices

    try:
        gifts = list_gift_prices()
    except Exception:
        gifts = [
            {"id": str(item["id"]), "cookie_count": item.get("cookie_count")}
            for item in GIFT_CATALOG
        ]
    return {"gifts": gifts, "base_url": settings.api_base_url}


def list_prospects(auth: McpAuthContext, args: dict[str, Any], db: Session) -> dict[str, Any]:
    _require_scope(auth, "orders:read")
    q = (args.get("q") or "").strip()
    filters = [ProspectModel.owner_user_id == auth.user.id]
    if q:
        filters.append(
            or_(
                ProspectModel.name.icontains(q, autoescape=True),
                ProspectModel.email.icontains(q, autoescape=True),
            )
        )
    rows = db.scalars(
        select(ProspectModel)
        .where(*filters)
        .order_by(ProspectModel.id.desc())
        .limit(100)
    ).all()
    prospects = []
    for row in rows:
        prospects.append(
            {
                "id": row.id,
                "name": row.name,
                "email": row.email,
                "deal_status": row.deal_status,
            }
        )
    return {"prospects": prospects}


def create_prospect(auth: McpAuthContext, args: dict[str, Any], db: Session) -> dict[str, Any]:
    _require_scope(auth, "orders:write")
    name = str(args.get("name") or "").strip()
    email = _normalize_email(str(args.get("email") or ""))
    if not name or not email:
        raise HTTPException(status_code=400, detail="name and email are required")
    deal_status = str(args.get("deal_status") or "open")
    if deal_status not in {"open", "won", "lost"}:
        raise HTTPException(status_code=400, detail="deal_status must be open, won, or lost")

    from .main import ProspectCreateRequest

    checked = _check_website_rules(
        ProspectCreateRequest,
        {"name": name, "email": email, "deal_status": deal_status},
        email_label="email",
    )
    email = _normalize_email(checked.email)

    existing = db.scalar(
        select(ProspectModel).where(
            ProspectModel.owner_user_id == auth.user.id,
            ProspectModel.email == email,
        )
    )
    if existing:
        return {
            "id": existing.id,
            "name": existing.name,
            "email": existing.email,
            "deal_status": existing.deal_status,
            "reused": True,
        }

    prospect = ProspectModel(
        owner_user_id=auth.user.id,
        name=name,
        email=email,
        deal_status=deal_status,
    )
    db.add(prospect)
    db.commit()
    db.refresh(prospect)
    return {
        "id": prospect.id,
        "name": prospect.name,
        "email": prospect.email,
        "deal_status": prospect.deal_status,
        "reused": False,
    }


def get_gift_order(auth: McpAuthContext, args: dict[str, Any], db: Session) -> dict[str, Any]:
    _require_scope(auth, "orders:read")
    order_id = int(args["order_id"])
    order = db.get(GiftOrderModel, order_id)
    if not order or order.owner_user_id != auth.user.id:
        raise HTTPException(status_code=404, detail="Order not found.")

    from .stripe_payments import sync_order_payment_from_stripe

    try:
        order = sync_order_payment_from_stripe(order, db)
    except (HTTPException, stripe.error.StripeError):
        # Stripe down or not configured: still answer, from the saved status.
        logger.exception("Stripe payment sync failed for order_id=%s", order.id)
    return _order_dict(order)


def list_gift_orders(auth: McpAuthContext, args: dict[str, Any], db: Session) -> dict[str, Any]:
    _require_scope(auth, "orders:read")
    q = (args.get("q") or "").strip()
    limit = int(args.get("limit") or 20)
    limit = max(1, min(limit, 50))
    filters = [GiftOrderModel.owner_user_id == auth.user.id]
    if q:
        filters.append(
            or_(
                GiftOrderModel.recipient_name.icontains(q, autoescape=True),
                GiftOrderModel.recipient_email.icontains(q, autoescape=True),
            )
        )
    rows = db.scalars(
        select(GiftOrderModel)
        .where(*filters)
        .order_by(GiftOrderModel.id.desc())
        .limit(limit)
    ).all()
    return {"orders": [_order_dict(row) for row in rows]}


TOOL_HANDLERS = {
    "list_gifts": list_gifts,
    "list_prospects": list_prospects,
    "create_prospect": create_prospect,
    "draft_gift_order": draft_gift_order,
    "confirm_gift_order": confirm_gift_order,
    "get_gift_order": get_gift_order,
    "list_gift_orders": list_gift_orders,
}


def _is_whole_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, float):
        return value.is_integer()
    try:
        int(value)
    except (TypeError, ValueError):
        return False
    return True


# JSON Schema type -> (check, wording used in the error message).
_ARGUMENT_TYPES = {
    "string": (lambda value: isinstance(value, str), "a string"),
    "integer": (_is_whole_number, "a whole number"),
    "boolean": (lambda value: isinstance(value, bool), "true or false"),
}


def _check_arguments(name: str, arguments: Any) -> None:
    """Raise a 400 naming every argument that does not match the tool's inputSchema."""
    if not isinstance(arguments, dict):
        raise HTTPException(status_code=400, detail="arguments must be an object.")

    schema = next(tool["inputSchema"] for tool in TOOL_DEFINITIONS if tool["name"] == name)
    properties = schema["properties"]
    # An explicit null means "not provided".
    provided = {key: value for key, value in arguments.items() if value is not None}

    problems = []
    missing = [key for key in schema.get("required", []) if key not in provided]
    if missing:
        problems.append(f"Missing required field{'s' if len(missing) > 1 else ''}: {', '.join(missing)}.")
    unknown = [key for key in provided if key not in properties]
    if unknown:
        problems.append(f"Unknown field{'s' if len(unknown) > 1 else ''}: {', '.join(unknown)}.")
    for key, prop in properties.items():
        if key not in provided:
            continue
        is_valid, expected = _ARGUMENT_TYPES[prop["type"]]
        if "enum" in prop:
            if provided[key] not in prop["enum"]:
                problems.append(f"{key} must be one of: {', '.join(prop['enum'])}.")
        elif not is_valid(provided[key]):
            problems.append(f"{key} must be {expected}.")
    if problems:
        raise HTTPException(status_code=400, detail=" ".join(problems))


def call_tool(
    name: str,
    arguments: dict[str, Any] | None,
    auth: McpAuthContext,
    db: Session,
) -> dict[str, Any]:
    handler = TOOL_HANDLERS.get(name)
    if handler is None:
        raise HTTPException(status_code=400, detail=f"Unknown tool: {name}")
    if arguments is None:
        arguments = {}
    _check_arguments(name, arguments)
    return handler(auth, arguments, db)


def tool_result_content(result: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"type": "text", "text": json.dumps(result, default=str)}]
