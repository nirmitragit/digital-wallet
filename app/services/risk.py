"""Fraud rules. Each rule is a query. The rules decide; the LLM only explains (app/services/flag_explainer.py)."""

from app.repositories import risk as risk_repo
from app.errors import RuleViolationError


def screen(conn, *, amount: int, sender_wallet_ids: list[int]) -> list[dict]:
    """Returns the rules that fired. The caller holds the transfer. The caller decides hold or flag."""
    fired: list[dict] = []
    for rule in risk_repo.active_rules(conn):
        if rule["code"] == "large_amount":
            if amount >= rule["threshold"]:
                fired.append(rule)
        elif rule["code"] == "velocity":
            # Counts the sender's outgoing transfers in the window, before this one is inserted.
            if risk_repo.count_outgoing(conn, sender_wallet_ids, rule["window_minutes"]) >= rule["threshold"]:
                fired.append(rule)
        else:
            raise RuleViolationError(f"Unknown risk rule {rule['code']!r}")
    return fired
