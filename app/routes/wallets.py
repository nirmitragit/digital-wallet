from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

from app.deps import current_user_id, get_pool, require_idempotency_key
from app.repositories import ledger as ledger_repo
from app.routes._common import run_post, transfer_view
from app.schemas import AmountIn
from app.services import money
from app.services.users import require_owned_wallet

router = APIRouter(prefix="/wallets", tags=["wallets"])


@router.get("/{wallet_id}/balance")
def get_balance(wallet_id: int, caller: int = Depends(current_user_id), pool=Depends(get_pool)):
    with pool.connection() as conn:
        wallet = require_owned_wallet(conn, wallet_id, caller)
    return {"wallet_id": wallet["id"], "balance_paise": wallet["balance_paise"], "currency": "INR"}


@router.get("/{wallet_id}/statement")
def get_statement(wallet_id: int, limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0),
                  caller: int = Depends(current_user_id), pool=Depends(get_pool)):
    """Entries newest first. Offset pagination (see README for the cost at large offsets)."""
    with pool.connection() as conn:
        require_owned_wallet(conn, wallet_id, caller)
        return ledger_repo.statement(conn, wallet_id, limit, offset)


@router.post("/{wallet_id}/top-ups", status_code=201)
def top_up(wallet_id: int, data: AmountIn, request: Request, caller: int = Depends(current_user_id),
           key: str = Depends(require_idempotency_key), pool=Depends(get_pool)) -> JSONResponse:
    def handler(conn):
        require_owned_wallet(conn, wallet_id, caller)
        transfer = money.top_up(conn, wallet_id=wallet_id, amount=data.amount_paise, user_id=caller)
        return 201, transfer_view(transfer)

    return run_post(request, pool, scope=f"user:{caller}", key=key, body={"wallet_id": wallet_id, **data.model_dump()},
                    handler=handler)


@router.post("/{wallet_id}/withdrawals", status_code=201)
def withdraw(wallet_id: int, data: AmountIn, request: Request, caller: int = Depends(current_user_id),
             key: str = Depends(require_idempotency_key), pool=Depends(get_pool)) -> JSONResponse:
    def handler(conn):
        require_owned_wallet(conn, wallet_id, caller)
        transfer = money.withdraw(conn, wallet_id=wallet_id, amount=data.amount_paise, user_id=caller)
        return 201, transfer_view(transfer)

    return run_post(request, pool, scope=f"user:{caller}", key=key, body={"wallet_id": wallet_id, **data.model_dump()},
                    handler=handler)
