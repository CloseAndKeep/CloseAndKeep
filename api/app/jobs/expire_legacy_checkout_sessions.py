"""One-off: expire open Checkout Sessions created before the saved-card release.

Those sessions list only gift_order_ids, so the app can't fulfill them (a
completed one only emails ops). Run once right after the API deploy:

  python -m app.jobs.expire_legacy_checkout_sessions          # dry run: list them
  python -m app.jobs.expire_legacy_checkout_sessions --apply  # expire them
"""

from __future__ import annotations

import argparse
import logging

import stripe

from ..stripe_payments import ensure_stripe_configured, is_legacy_checkout

logger = logging.getLogger(__name__)


def expire_legacy_checkout_sessions(*, apply: bool) -> dict[str, list[str]]:
    """Find open pre-release Checkout Sessions, and expire them when ``apply``."""
    ensure_stripe_configured()
    # Stripe: API reference > List all Checkout Sessions (status=open), auto-paging
    sessions = stripe.checkout.Session.list(status="open", limit=100).auto_paging_iter()
    legacy = [str(session["id"]) for session in sessions if is_legacy_checkout(session)]
    expired: list[str] = []
    if apply:
        for session_id in legacy:
            try:
                # Stripe: API reference > Expire a Checkout Session
                stripe.checkout.Session.expire(session_id)
            except stripe.error.InvalidRequestError:
                # Completed or expired since it was listed; a completed one emails ops.
                logger.warning("Couldn't expire Checkout session_id=%s", session_id)
                continue
            expired.append(session_id)
    return {"legacy": legacy, "expired": expired}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--apply", action="store_true", help="Expire the sessions. Without it, only list them."
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    result = expire_legacy_checkout_sessions(apply=args.apply)
    for session_id in result["legacy"]:
        if not args.apply:
            print(f"Would expire {session_id}")
        elif session_id in result["expired"]:
            print(f"Expired {session_id}")
        else:
            print(f"Not expired {session_id}")
    print(
        f"{len(result['legacy'])} open legacy session(s); {len(result['expired'])} expired."
        + ("" if args.apply else " Dry run: pass --apply to expire them.")
    )


if __name__ == "__main__":
    main()
