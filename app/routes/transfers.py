from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.deps import current_user_id, get_pool, require_idempotency_key
from app.errors import NotFoundError
from app.repositories import accounts as accounts_repo
from app.repositories import transfers as transfers_repo
from app.routes._common import run_post, transfer_view
from app.schemas import PeerTransferIn
from app.services import money
from app.services.users import require_owned_wallet

router = APIRouter(prefix="/transfers", tags=["transfers"])


@router.post("", status_code=201)
def create_transfer(data: PeerTransferIn, request: Request, caller: int = Depends(current_user_id),
                    key: str = Depends(require_idempotency_key), pool=Depends(get_pool)) -> JSONResponse:
    def handler(conn):
        require_owned_wallet(conn, data.from_wallet_id, caller)
        transfer = money.peer_transfer(
            conn, from_wallet_id=data.from_wallet_id, to_wallet_id=data.to_wallet_id,
            amount=data.amount_paise, note=data.note, user_id=caller,
        )
        return 201, transfer_view(transfer)

    return run_post(request, pool, scope=f"user:{caller}", key=key, body=data.model_dump(), handler=handler)


def _require_participant(conn, transfer: dict, user_id: int) -> None:
    """Only the owner of the payer or payee wallet may see or reverse a transfer. Others get 404."""
    for account_id in (transfer["debit_account_id"], transfer["credit_account_id"]):
        if accounts_repo.get_wallet(conn, account_id) and accounts_repo.get_wallet(conn, account_id)["user_id"] == user_id:
            return
    raise NotFoundError("Transfer not found")


@router.get("/{transfer_id}")
def get_transfer(transfer_id: int, caller: int = Depends(current_user_id), pool=Depends(get_pool)):
    with pool.connection() as conn:
        transfer = transfers_repo.get_transfer(conn, transfer_id)
        if transfer is None:
            raise NotFoundError("Transfer not found")
        _require_participant(conn, transfer, caller)
    return transfer_view(transfer)


@router.post("/{transfer_id}/reversals", status_code=201)
def reverse_transfer(transfer_id: int, request: Request, caller: int = Depends(current_user_id),
                     key: str = Depends(require_idempotency_key), pool=Depends(get_pool)) -> JSONResponse:
    def handler(conn):
        original = transfers_repo.get_transfer(conn, transfer_id)
        if original is None:
            raise NotFoundError("Transfer not found")
        _require_participant(conn, original, caller)
        reversal = money.reverse(conn, transfer_id=transfer_id, actor=f"user:{caller}", user_id=caller)
        return 201, transfer_view(reversal)

    return run_post(request, pool, scope=f"user:{caller}", key=key, body={"transfer_id": transfer_id}, handler=handler)
