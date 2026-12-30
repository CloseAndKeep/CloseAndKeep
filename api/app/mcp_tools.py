"""MCP tools for CloseAndKeep gift orders.

create_gift_orders saves the seller's gifts as draft orders: nothing is placed and nobody is
emailed. With a saved card, place_gift_orders places them once the seller says yes. Without
one, the seller places them on the review page. Neither charges a card.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel, ValidationError
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session
from starlette.requests import Request

from .cards import Card, saved_card
from .charges import tell_team_orders_placed
from .config import GIFT_ID, gift_cookie_count, settings
from .gift_notes import GIFT_NOTE_MAX_LENGTH
from .mcp_oauth import McpAuthContext
from .models import GiftOrderModel, PromoCodeModel, ProspectModel, UserModel
from .money import format_money
from .orders import next_step_url, place_orders, review_url, send_address_requests
from .promo_codes import discounted, find_promo_code
from .stripe_payments import gift_price

logger = logging.getLogger(__name__)

MAX_GIFTS = 50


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
    return {
        "name": name,
        "title": title,
        "description": description,
        "inputSchema": _object(properties or {}, required),
        "annotations": {
            # Clients on protocol 2025-03-26 read the title from here.
            "title": title,
            "readOnlyHint": read_only,
            "destructiveHint": destructive,
            "idempotentHint": idempotent,
            "openWorldHint": open_world,
        },
    }


def _object(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = required
    return schema


ORDER_IDS = {"type": "array", "items": {"type": "integer"}, "minItems": 1, "maxItems": MAX_GIFTS}

GIFT = _object(
    {
        "recipient_name": {"type": "string", "description": "Full name of the person getting the gift"},
        "recipient_email": {
            "type": "string",
            "description": "The recipient's email. Adds them as a prospect if they're new.",
        },
        "note": {
            "type": "string",
            "description": f"Printed on the gift, up to {GIFT_NOTE_MAX_LENGTH} characters",
        },
        "shipping_company": {"type": "string", "description": "Company name, for office delivery"},
        "shipping_street": {"type": "string", "description": "Street address"},
        "shipping_street2": {"type": "string", "description": "Apartment, suite or floor"},
        "shipping_city": {"type": "string", "description": "City"},
        "shipping_state": {"type": "string", "description": "State"},
        "shipping_postal_code": {"type": "string", "description": "ZIP code"},
    },
    ["recipient_name", "recipient_email", "note"],
)
GIFT["description"] = (
    "The shipping fields are only for an address the seller already gave. Without them, the "
    "recipient is emailed for their address once the order is placed."
)
ADDRESS_FIELDS = (
    "shipping_street",
    "shipping_street2",
    "shipping_city",
    "shipping_state",
    "shipping_postal_code",
)

# Descriptions say what a tool does and when it applies. How the tools fit together
# belongs in SERVER_INSTRUCTIONS: Claude's directory rejects descriptions that tell
# the model how to behave.
TOOL_DEFINITIONS: list[dict[str, Any]] = [
    _tool(
        "create_gift_orders",
        "Create gift orders",
        "Sets up cookie gifts for the seller to review, one 4-pack per person. Saves them as "
        "orders that aren't placed yet: nothing is charged and nobody is emailed. Once an order "
        "is placed, each recipient without a shipping address is emailed for one. Returns the "
        "order_ids and a summary to show the seller with the total and the saved card. When the "
        "seller has no saved card, review_url is where they add one and place the order on the "
        "website. replaces cancels "
        "orders from an earlier call that the seller changed or dropped.",
        properties={
            "gifts": {
                "type": "array",
                "items": GIFT,
                "minItems": 1,
                "maxItems": MAX_GIFTS,
                "description": "One entry per person. Each gift is a 4-pack of cookies.",
            },
            "promo_code": {
                "type": "string",
                "description": "A promo code, only if the seller gives one.",
            },
            "replaces": {
                **ORDER_IDS,
                "description": "order_ids of earlier draft orders to cancel",
            },
        },
    ),
    _tool(
        "place_gift_orders",
        "Place gift orders",
        "Places orders from create_gift_orders using the seller's saved card. The card is charged "
        "for each gift when we send it, not now. Recipients without a shipping address are "
        "emailed for one. If the seller has no saved card, nothing is placed: the answer gives "
        "review_url, where the seller adds a card and places the order on the website. Placing "
        "the same orders twice places them once.",
        properties={
            "order_ids": {**ORDER_IDS, "description": "order_ids from create_gift_orders"},
            "total_cents": {
                "type": "integer",
                "description": "total_cents from create_gift_orders that the seller agreed to",
            },
            "promo_code": {
                "type": "string",
                "description": "The promo code given to create_gift_orders, if any",
            },
        },
        required=["order_ids", "total_cents"],
        # Nothing is deleted, but these tools can't undo it.
        destructive=True,
        idempotent=True,
        open_world=True,
    ),
    _tool(
        "list_gift_orders",
        "List gift orders",
        "Lists the seller's gift orders, newest first. status is one of: draft (not placed "
        "yet), no_address (waiting for the recipient's address), ready (placed, not sent yet), "
        "needs_card (the card didn't go through; the seller fixes it at review_url), queued, "
        "ordered, shipped, delivered or canceled. payment_status says whether the gift has been "
        "paid for.",
        properties={
            "q": {
                "type": "string",
                "description": "An order number, or text to find in the recipient's name or email. "
                "Omit to list all.",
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
    "CloseAndKeep sends cookie gifts to a sales rep's prospects. To send gifts: "
    "1) call create_gift_orders once with every gift the seller asked for; it places nothing and "
    "emails no one. If the seller doesn't give someone's email, ask for it. Don't ask for a "
    "shipping address: without one, we email the recipient for it once the order is placed. "
    "Use an address only as the seller or their records give it. If part of it is missing, "
    "leave the whole address out rather than filling in the gap. "
    "2) Show the seller the whole summary, including the total and the card. "
    "3) If card is set, get the seller's explicit yes to that summary, then call "
    "place_gift_orders with the order_ids, the total_cents and the same promo_code. A yes given "
    "before the seller saw the total doesn't count. If card is null, give the seller "
    "review_url instead: they add a card and place the order on that page, so there's no yes to "
    "ask for in chat. "
    "If the seller changes anything before placing, call create_gift_orders again with replaces "
    "set to the old order_ids. If they decide not to send, call it with only replaces. "
    "Cards are charged when a gift is sent, not when it's ordered. Card numbers are never needed "
    "in chat. Placed orders can't be changed or canceled with these tools."
)


def _require_scope(auth: McpAuthContext, scope: str) -> None:
    if scope not in auth.scopes:
        raise HTTPException(status_code=403, detail=f"Missing scope {scope}")


def _normalize_email(email: str) -> str:
    return email.strip().lower()


def _website_problems(model: type[BaseModel], values: dict[str, Any], *, prefix: str = "") -> list[str]:
    """What the website's request model rejects, in short sentences. Empty if it accepts."""
    try:
        model(**values)
    except ValidationError as exc:
        problems = []
        for error in exc.errors():
            field = prefix + (str(error["loc"][0]) if error["loc"] else "")
            if str(error["loc"][0] if error["loc"] else "").endswith("email"):
                value = str(error["input"])[:100]
                problems.append(f'{field}: "{value}" is not a valid email address.')
            elif error["type"] == "string_too_long":
                limit = error["ctx"]["max_length"]
                problems.append(f"{field}: must be at most {limit} characters.")
            else:
                problems.append(f"{field}: is not valid." if field else "Invalid details.")
        return problems
    return []


def _order_dicts(orders: list[GiftOrderModel], db: Session) -> list[dict[str, Any]]:
    """Each order as the tools show it. The email is the prospect's when the order has none."""
    prospect_emails = dict(
        db.execute(
            select(ProspectModel.id, ProspectModel.email).where(
                ProspectModel.id.in_({order.prospect_id for order in orders})
            )
        )
        .tuples()
        .all()
    )
    return [
        {
            "id": order.id,
            "prospect_id": order.prospect_id,
            "gift_id": order.gift_id,
            "recipient_name": order.recipient_name,
            "recipient_email": order.recipient_email or prospect_emails.get(order.prospect_id),
            "note": order.note,
            "status": order.status,
            "payment_status": order.payment_status,
            "price_cents": order.price_cents,
            "review_url": next_step_url(order),
        }
        for order in orders
    ]


# --- create_gift_orders ------------------------------------------------------


def _clean(value: Any) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def _check_gift(index: int, gift: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """The gift as the website would save it, and what's wrong with it."""
    prefix = f"gifts[{index}]."
    values: dict[str, Any] = {
        "recipient_name": _clean(gift.get("recipient_name")) or "",
        "recipient_email": _clean(gift.get("recipient_email")),
        "note": _clean(gift.get("note")) or "",
        **{
            field: _clean(gift.get(field))
            for field in (
                "shipping_company",
                "shipping_street",
                "shipping_street2",
                "shipping_city",
                "shipping_state",
                "shipping_postal_code",
            )
        },
    }
    problems = []
    if not values["recipient_name"]:
        problems.append(f"{prefix}recipient_name: is required.")
    if not values["note"]:
        problems.append(f"{prefix}note: is required.")
    elif len(values["note"]) > GIFT_NOTE_MAX_LENGTH:
        problems.append(f"{prefix}note: must be at most {GIFT_NOTE_MAX_LENGTH} characters.")
    values["request_recipient_address"] = not any(values[field] for field in ADDRESS_FIELDS)
    if not values["request_recipient_address"]:
        needed = ("shipping_street", "shipping_city", "shipping_state", "shipping_postal_code")
        if not all(values[field] for field in needed):
            problems.append(
                f"gifts[{index}]: an address needs shipping_street, shipping_city, shipping_state "
                "and shipping_postal_code. Leave them all out to email the recipient for it."
            )
    if not problems:
        from .main import GiftOrderCreateRequest

        problems = _website_problems(GiftOrderCreateRequest, {"prospect_id": 0, **values}, prefix=prefix)
        if not problems:
            # The website's email type keeps only the address from "Name <address>".
            checked = GiftOrderCreateRequest(prospect_id=0, **values)
            values["recipient_email"] = _normalize_email(str(checked.recipient_email))
    return values, problems


def _drafts_to_replace(ids: list[int], user: UserModel, db: Session) -> list[GiftOrderModel]:
    orders = db.scalars(
        select(GiftOrderModel).where(
            GiftOrderModel.id.in_(ids), GiftOrderModel.owner_user_id == user.id
        )
    ).all()
    found = {order.id: order for order in orders}
    missing = [str(i) for i in ids if i not in found]
    if missing:
        raise HTTPException(status_code=404, detail=f"Order not found: {', '.join(missing)}.")
    placed = [str(order.id) for order in orders if order.status not in {"draft", "canceled"}]
    if placed:
        raise HTTPException(
            status_code=400,
            detail=f"Already placed, so it can't be replaced: order {', '.join(placed)}.",
        )
    return list(orders)


def _gift_line(values: dict[str, Any]) -> str:
    who = f"{values['recipient_name']} ({values['recipient_email']})"
    if values["request_recipient_address"]:
        where = f"Ask {values['recipient_email']} for the shipping address by email."
    else:
        parts = [
            values.get("shipping_company"),
            values["shipping_street"],
            values.get("shipping_street2"),
            values["shipping_city"],
            f"{values['shipping_state']} {values['shipping_postal_code']}",
        ]
        where = f"Ship to {', '.join(part for part in parts if part)}."
    return f"{who}. {where} Note: {values['note']}"


def _summary(
    gifts: list[dict[str, Any]],
    each_cents: int,
    total_cents: int,
    card: Card | None,
    promo: PromoCodeModel | None,
    link: str | None,
) -> str:
    pack = f"a {gift_cookie_count(GIFT_ID)}-pack of cookies"
    if len(gifts) == 1:
        lines = [f"Send {pack} to {_gift_line(gifts[0])}"]
    else:
        lines = [f"Send {pack} to each of {len(gifts)} people:"]
        lines += [f"{n}. {_gift_line(values)}" for n, values in enumerate(gifts, start=1)]
    if promo:
        lines.append(f"Promo code: {promo.code} ({promo.discount_percentage}% off).")
    each = f" ({format_money(each_cents)} each)" if len(gifts) > 1 else ""
    lines.append(f"Total: {format_money(total_cents)}{each}.")
    if card:
        lines.append(f"Card: {card.label}. Each gift is charged when we send it, not now.")
        lines.append(
            "By placing this order, you agree to our Terms of Service: "
            f"{settings.web_base_url.rstrip('/')}/terms"
        )
        lines.append("Reply yes to place this order, or change the details.")
    else:
        lines.append("Card: none saved.")
        lines.append(
            f"To place this order, open {link}, add a card and press Place order. Each gift is "
            "charged when we send it, not now."
        )
        if promo:
            lines.append(f"Enter promo code {promo.code} on that page.")
    return "\n".join(lines)


class _ToolRequest(Request):
    """Minimal ASGI request so the order rate limit can read a client address."""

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


def create_gift_orders(auth: McpAuthContext, args: dict[str, Any], db: Session) -> dict[str, Any]:
    _require_scope(auth, "orders:write")
    from .main import (
        GiftOrderCreateRequest,
        _enforce_order_create_rate_limit,
        _find_or_create_prospect,
        _new_gift,
    )

    gifts_in = args.get("gifts") or []
    replace_ids = [int(i) for i in args.get("replaces") or []]
    if not gifts_in and not replace_ids:
        raise HTTPException(status_code=400, detail="Provide gifts, replaces or both.")

    # Check everything before saving anything.
    gifts: list[dict[str, Any]] = []
    problems: list[str] = []
    for index, gift in enumerate(gifts_in):
        values, gift_problems = _check_gift(index, gift)
        gifts.append(values)
        problems += gift_problems
    if problems:
        raise HTTPException(status_code=400, detail=" ".join(problems))
    replaced = _drafts_to_replace(replace_ids, auth.user, db)
    promo = find_promo_code(args.get("promo_code"), auth.user, db) if gifts else None
    each_cents = discounted(gift_price(GIFT_ID), promo) if gifts else 0
    if gifts:
        _enforce_order_create_rate_limit(_ToolRequest(), auth.user)

    for order in replaced:
        if order.status == "canceled":
            continue
        canceled = db.execute(
            update(GiftOrderModel)
            .where(GiftOrderModel.id == order.id, GiftOrderModel.status == "draft")
            .values(status="canceled", payment_status="canceled")
        )
        if canceled.rowcount == 0:
            db.rollback()
            raise HTTPException(
                status_code=409,
                detail=f"Order {order.id} was just placed, so it can't be replaced.",
            )
    orders = []
    for values in gifts:
        prospect, _ = _find_or_create_prospect(
            owner=auth.user, name=values["recipient_name"], email=values["recipient_email"], db=db
        )
        order = _new_gift(GiftOrderCreateRequest(prospect_id=prospect.id, **values), auth.user, db)
        db.add(order)
        orders.append(order)
    db.commit()

    replaced_ids = [order.id for order in replaced]
    if not orders:
        return {
            "order_ids": [],
            "replaced_order_ids": replaced_ids,
            "summary": f"Canceled order {', '.join(map(str, replaced_ids))}. Nothing was sent.",
            "total_cents": 0,
            "card": None,
            "review_url": None,
        }
    card = saved_card(auth.user)
    link = None if card else review_url(orders)
    total_cents = each_cents * len(orders)
    return {
        "order_ids": [order.id for order in orders],
        "replaced_order_ids": replaced_ids,
        "summary": _summary(gifts, each_cents, total_cents, card, promo, link),
        "total_cents": total_cents,
        "card": card.label if card else None,
        "review_url": link,
    }


# --- place_gift_orders -------------------------------------------------------


def _owned_orders(ids: list[int], user: UserModel, db: Session) -> list[GiftOrderModel]:
    orders = list(
        db.scalars(
            select(GiftOrderModel)
            .where(GiftOrderModel.id.in_(ids), GiftOrderModel.owner_user_id == user.id)
            .order_by(GiftOrderModel.id)
        )
    )
    missing = sorted(set(ids) - {order.id for order in orders})
    if missing:
        raise HTTPException(
            status_code=404, detail=f"Order not found: {', '.join(map(str, missing))}."
        )
    return orders


def place_gift_orders(auth: McpAuthContext, args: dict[str, Any], db: Session) -> dict[str, Any]:
    _require_scope(auth, "orders:write")
    orders = _owned_orders([int(i) for i in args["order_ids"]], auth.user, db)
    card = saved_card(auth.user)
    if card is None:
        link = review_url(orders)
        return {
            "placed": False,
            "orders": _order_dicts(orders, db),
            "review_url": link,
            "message": f"Not placed: no card is saved. The seller opens {link}, adds a card and "
            "presses Place order.",
        }
    promo = find_promo_code(args.get("promo_code"), auth.user, db)
    placed = place_orders(
        orders, card=card, expected_total_cents=int(args["total_cents"]), db=db, promo=promo
    )
    for order in orders:
        db.refresh(order)
    if not placed:
        message = "These orders were already placed. Nothing changed."
    else:
        send_address_requests(placed)
        tell_team_orders_placed(placed)
        first = next(order for order in orders if order.id == placed[0])
        each = format_money(first.price_cents or 0)
        message = (
            f"Placed. Nothing has been charged yet. {card.label} is charged {each} for each gift "
            "when we send it."
        )
    return {
        "placed": True,
        "orders": _order_dicts(orders, db),
        "review_url": None,
        "message": message,
    }


# --- Reading -----------------------------------------------------------------


def list_gift_orders(auth: McpAuthContext, args: dict[str, Any], db: Session) -> dict[str, Any]:
    _require_scope(auth, "orders:read")
    q = (args.get("q") or "").strip()
    limit = int(args.get("limit") or 20)
    limit = max(1, min(limit, 50))
    filters = [GiftOrderModel.owner_user_id == auth.user.id]
    if q:
        matches = [
            GiftOrderModel.recipient_name.icontains(q, autoescape=True),
            GiftOrderModel.recipient_email.icontains(q, autoescape=True),
            ProspectModel.email.icontains(q, autoescape=True),
        ]
        number = q.removeprefix("#")
        if number.isdecimal() and len(number) < 10:
            matches.append(GiftOrderModel.id == int(number))
        filters.append(or_(*matches))
    rows = db.scalars(
        select(GiftOrderModel)
        .join(ProspectModel, ProspectModel.id == GiftOrderModel.prospect_id)
        .where(*filters)
        .order_by(GiftOrderModel.id.desc())
        .limit(limit)
    ).all()
    return {"orders": _order_dicts(list(rows), db)}


TOOL_HANDLERS = {
    "create_gift_orders": create_gift_orders,
    "place_gift_orders": place_gift_orders,
    "list_gift_orders": list_gift_orders,
}


# --- Arguments ---------------------------------------------------------------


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
    "array": (lambda value: isinstance(value, list), "a list"),
    "object": (lambda value: isinstance(value, dict), "an object"),
}


def _plural(word: str, items: list[str]) -> str:
    return f"{word}{'s' if len(items) > 1 else ''}: {', '.join(items)}."


def _check_object(path: str, value: dict[str, Any], schema: dict[str, Any], problems: list[str]) -> None:
    """Add a problem for every field of ``value`` that doesn't match ``schema``."""
    properties = schema["properties"]
    # An explicit null means "not provided".
    provided = {key: item for key, item in value.items() if item is not None}
    missing = [path + key for key in schema.get("required", []) if key not in provided]
    if missing:
        problems.append(_plural("Missing required field", missing))
    unknown = [path + key for key in provided if key not in properties]
    if unknown:
        problems.append(_plural("Unknown field", unknown))
    for key, prop in properties.items():
        if key in provided:
            _check_value(path + key, provided[key], prop, problems)


def _check_value(path: str, value: Any, schema: dict[str, Any], problems: list[str]) -> None:
    is_valid, expected = _ARGUMENT_TYPES[schema["type"]]
    if "enum" in schema:
        if value not in schema["enum"]:
            problems.append(f"{path} must be one of: {', '.join(schema['enum'])}.")
        return
    if not is_valid(value):
        problems.append(f"{path} must be {expected}.")
        return
    if schema["type"] == "integer" and abs(int(value)) >= 2**31:
        problems.append(f"{path} is too large.")
        return
    if schema["type"] == "object":
        _check_object(f"{path}.", value, schema, problems)
    elif schema["type"] == "array":
        if len(value) < schema.get("minItems", 0):
            problems.append(f"{path} must have at least {schema['minItems']} item.")
            return
        if len(value) > schema.get("maxItems", len(value)):
            problems.append(f"{path} can have at most {schema['maxItems']} items.")
            return
        for index, item in enumerate(value):
            _check_value(f"{path}[{index}]", item, schema["items"], problems)


def _check_arguments(name: str, arguments: Any) -> None:
    """Raise a 400 naming every argument that does not match the tool's inputSchema."""
    if not isinstance(arguments, dict):
        raise HTTPException(status_code=400, detail="arguments must be an object.")
    schema = next(tool["inputSchema"] for tool in TOOL_DEFINITIONS if tool["name"] == name)
    problems: list[str] = []
    _check_object("", arguments, schema, problems)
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
    return handler(auth, {key: value for key, value in arguments.items() if value is not None}, db)


def tool_result_content(result: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"type": "text", "text": json.dumps(result, default=str)}]
