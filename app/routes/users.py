from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.deps import current_user_id, get_pool, require_idempotency_key
from app.errors import NotFoundError
from app.repositories import accounts as accounts_repo
from app.repositories import users as users_repo
from app.routes._common import run_post
from app.schemas import UserIn, WalletIn
from app.services import users as users_service

router = APIRouter(tags=["users"])


@router.post("/users", status_code=201)
def create_user(data: UserIn, request: Request, key: str = Depends(require_idempotency_key),
                pool=Depends(get_pool)) -> JSONResponse:
    def handler(conn):
        user = users_service.create_user(conn, data)
        return 201, {"id": user["id"], "name": user["name"], "email": user["email"], "phone": user["phone"],
                     "kyc_status": user["kyc_status"], "created_at": user["created_at"]}

    return run_post(request, pool, scope="signup", key=key, body=data.model_dump(), handler=handler)


@router.get("/users/{user_id}")
def get_user(user_id: int, pool=Depends(get_pool)):
    with pool.connection() as conn:
        user = users_repo.get_user(conn, user_id)
    if user is None:
        raise NotFoundError("User not found")
    return user


@router.post("/users/{user_id}/wallets", status_code=201)
def create_wallet(user_id: int, data: WalletIn, request: Request, caller: int = Depends(current_user_id),
                  key: str = Depends(require_idempotency_key), pool=Depends(get_pool)) -> JSONResponse:
    if caller != user_id:
        raise NotFoundError("User not found")

    def handler(conn):
        wallet = users_service.create_wallet(conn, user_id, data.name)
        return 201, {"id": wallet["id"], "user_id": wallet["user_id"], "name": wallet["name"],
                     "balance_paise": wallet["balance_paise"], "created_at": wallet["created_at"]}

    return run_post(request, pool, scope=f"user:{caller}", key=key, body=data.model_dump(), handler=handler)


@router.get("/users/{user_id}/wallets")
def list_wallets(user_id: int, caller: int = Depends(current_user_id), pool=Depends(get_pool)):
    if caller != user_id:
        raise NotFoundError("User not found")
    with pool.connection() as conn:
        return accounts_repo.wallets_for_user(conn, user_id)
