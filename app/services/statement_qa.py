"""Plain-English questions about a user's own statement.

The LLM turns the question into a small JSON spec. Our code validates it, then runs its own
parameterised query, always limited to the caller's wallets. The LLM never writes SQL and never
sees any data. The number comes from the database, with the transfer ids it was computed from.
"""

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from app.errors import ServiceUnavailableError
from app.repositories import accounts as accounts_repo
from app.repositories import transfers as transfers_repo
from app.repositories import users as users_repo
from app.services.money import day_bounds

UNSUPPORTED = (
    "I can only answer four kinds of question about your statement: the total you sent to a person, "
    "the total you received from a person, your largest transfer, or the number of transfers, "
    "each for a date range."
)

QA_SYSTEM_PROMPT = """You translate questions about a user's wallet statement into JSON.
Reply with ONLY one JSON object and no other text. Use one of these shapes:
{"type": 1, "counterparty": "<person's name>", "from": "YYYY-MM-DD", "to": "YYYY-MM-DD"}   total sent to a person
{"type": 2, "counterparty": "<person's name>", "from": "YYYY-MM-DD", "to": "YYYY-MM-DD"}   total received from a person
{"type": 3, "from": "YYYY-MM-DD", "to": "YYYY-MM-DD"}                                      largest transfer
{"type": 4, "from": "YYYY-MM-DD", "to": "YYYY-MM-DD"}                                      number of transfers
If the question is none of these, reply {"type": 0}."""


@dataclass(frozen=True)
class QuestionSpec:
    qtype: int
    counterparty: str | None
    start: date
    end: date  # inclusive


def _extract_json(raw: str) -> object | None:
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        start, end = raw.find("{"), raw.rfind("}")
        if start == -1 or end <= start:
            return None
        try:
            return json.loads(raw[start:end + 1])
        except ValueError:
            return None


def parse_spec(raw: str) -> QuestionSpec | None:
    """Validates the model's output. Anything unexpected means 'unsupported', never a guess."""
    data = _extract_json(raw)
    if not isinstance(data, dict):
        return None
    qtype = data.get("type")
    if isinstance(qtype, bool) or qtype not in (1, 2, 3, 4):
        return None

    counterparty = None
    if qtype in (1, 2):
        counterparty = data.get("counterparty")
        if not isinstance(counterparty, str) or not 1 <= len(counterparty.strip()) <= 120:
            return None
        counterparty = counterparty.strip()

    try:
        start = date.fromisoformat(str(data["from"]))
        end = date.fromisoformat(str(data["to"]))
    except (KeyError, ValueError):
        return None
    if start > end or (end - start) > timedelta(days=366):
        return None
    return QuestionSpec(qtype, counterparty, start, end)


def _rupees(paise: int) -> str:
    return f"INR {paise // 100:,}.{paise % 100:02d}"


def answer_question(conn, *, user_id: int, question: str, llm) -> tuple[int, dict]:
    try:
        today = datetime.now(timezone.utc).date().isoformat()
        system = f"{QA_SYSTEM_PROMPT}\nToday's date (UTC) is {today}. Work out relative dates such as 'last month' from it."
        raw = llm.complete_json(system, question)
    except Exception as exc:  # any provider failure
        raise ServiceUnavailableError("The question could not be answered right now") from exc

    spec = parse_spec(raw)
    if spec is None:
        return 200, {"answered": False, "message": UNSUPPORTED}

    own_wallets = accounts_repo.wallet_ids_for_users(conn, [user_id])
    start, end = day_bounds(spec.start, spec.end + timedelta(days=1))
    period = f"between {spec.start.isoformat()} and {spec.end.isoformat()}"

    if spec.qtype in (1, 2):
        matches = (users_repo.find_counterparties_by_name(conn, own_wallets, spec.counterparty)
                   if own_wallets else [])
        if not matches:
            return 200, {"answered": True, "answer": f"You have no transfers with anyone named {spec.counterparty}, so the total is {_rupees(0)} {period}.",
                         "amount_paise": 0, "count": 0, "transfer_ids": []}
        if len(matches) > 1:
            return 200, {"answered": False,
                         "message": f"More than one user is named {spec.counterparty}. Please give a more specific name."}
        their_wallets = accounts_repo.wallet_ids_for_users(conn, [matches[0]["id"]])
        if spec.qtype == 1:
            rows = transfers_repo.peer_between(conn, own_wallets, their_wallets, start, end)
            verb = f"sent to {spec.counterparty}"
        else:
            rows = transfers_repo.peer_between(conn, their_wallets, own_wallets, start, end)
            verb = f"received from {spec.counterparty}"
        total = sum(row["amount_paise"] for row in rows)
        return 200, {
            "answered": True,
            "answer": f"You {verb} {period}: {_rupees(total)} across {len(rows)} transfer(s).",
            "amount_paise": total,
            "count": len(rows),
            "transfer_ids": [row["id"] for row in rows][:100],
        }

    rows = transfers_repo.touching_accounts(conn, own_wallets, start, end, limit=None if spec.qtype == 4 else 1)
    if spec.qtype == 3:
        if not rows:
            return 200, {"answered": True, "answer": f"You had no completed transfers {period}.",
                         "amount_paise": 0, "count": 0, "transfer_ids": []}
        top = rows[0]
        return 200, {
            "answered": True,
            "answer": f"Your largest transfer {period} was {_rupees(top['amount_paise'])} "
                      f"(transfer #{top['id']}, {top['type'].replace('_', ' ')}).",
            "amount_paise": top["amount_paise"], "count": 1, "transfer_ids": [top["id"]],
        }

    # spec.qtype == 4
    return 200, {
        "answered": True,
        "answer": f"You had {len(rows)} transaction(s) {period} (top-ups, sends and withdrawals).",
        "amount_paise": sum(row["amount_paise"] for row in rows),
        "count": len(rows),
        "transfer_ids": [row["id"] for row in rows][:100],
    }
