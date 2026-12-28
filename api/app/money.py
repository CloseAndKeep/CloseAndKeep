"""How we write amounts of money."""

from __future__ import annotations


def format_money(cents: int) -> str:
    return f"${cents / 100:,.2f}"
