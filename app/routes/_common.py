"""Shared helpers for route handlers."""

from fastapi import Request
from fastapi.responses import JSONResponse

from app.services.idempotency import run_idempotent


def run_post(request: Request, pool, *, scope: str, key: str, body: dict, handler) -> JSONResponse:
    """Runs a POST through the idempotency layer and returns its (possibly replayed) response."""
    status, payload = run_idempotent(
        pool, scope=scope, key=key, method="POST", path=request.url.path, body=body, handler=handler,
    )
    return JSONResponse(status_code=status, content=payload)


def transfer_view(t: dict) -> dict:
    return {
        "id": t["id"],
        "type": t["type"],
        "status": t["status"],
        "amount_paise": t["amount_paise"],
        "debit_account_id": t["debit_account_id"],
        "credit_account_id": t["credit_account_id"],
        "reversal_of_id": t["reversal_of_id"],
        "note": t["note"],
        "created_at": t["created_at"],
    }
