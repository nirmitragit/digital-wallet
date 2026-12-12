"""Admin endpoints. There is no real authentication yet. X-Actor only names who acted, for the audit log."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.deps import admin_actor, get_database_url, get_pool, require_idempotency_key
from app.errors import NotFoundError
from app.repositories import risk as risk_repo
from app.repositories import transfers as transfers_repo
from app.routes._common import run_post, transfer_view
from app.schemas import ReasonIn
from app.services import money
from app.services.reconciliation import run_reconciliation

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/transfers/held")
def list_held(actor: str = Depends(admin_actor), pool=Depends(get_pool)):
    with pool.connection() as conn:
        return [transfer_view(t) for t in transfers_repo.held(conn)]


@router.get("/transfers/{transfer_id}/audit")
def transfer_audit(transfer_id: int, actor: str = Depends(admin_actor), pool=Depends(get_pool)):
    with pool.connection() as conn:
        if transfers_repo.get_transfer(conn, transfer_id) is None:
            raise NotFoundError("Transfer not found")
        return transfers_repo.audit_for(conn, transfer_id)


@router.get("/transfers/{transfer_id}/flags")
def transfer_flags(transfer_id: int, actor: str = Depends(admin_actor), pool=Depends(get_pool)):
    with pool.connection() as conn:
        return risk_repo.flags_for_transfer(conn, transfer_id)


@router.post("/transfers/{transfer_id}/release")
def release(transfer_id: int, request: Request, data: ReasonIn | None = None, actor: str = Depends(admin_actor),
            key: str = Depends(require_idempotency_key), pool=Depends(get_pool)) -> JSONResponse:
    def handler(conn):
        return 200, transfer_view(money.release(conn, transfer_id=transfer_id, actor=actor))

    return run_post(request, pool, scope=f"admin:{actor}", key=key,
                    body={"transfer_id": transfer_id, "action": "release"}, handler=handler)


@router.post("/transfers/{transfer_id}/reject")
def reject(transfer_id: int, request: Request, data: ReasonIn | None = None, actor: str = Depends(admin_actor),
           key: str = Depends(require_idempotency_key), pool=Depends(get_pool)) -> JSONResponse:
    def handler(conn):
        return 200, transfer_view(money.reject(conn, transfer_id=transfer_id, actor=actor))

    return run_post(request, pool, scope=f"admin:{actor}", key=key,
                    body={"transfer_id": transfer_id, "action": "reject"}, handler=handler)


@router.post("/reconciliation/run")
def manual_reconciliation(request: Request, actor: str = Depends(admin_actor),
                          key: str = Depends(require_idempotency_key), pool=Depends(get_pool),
                          database_url: str = Depends(get_database_url)) -> JSONResponse:
    def handler(conn):
        # The job opens its own REPEATABLE READ transaction, so it runs outside this request's transaction.
        return 200, run_reconciliation(database_url, actor=actor)

    return run_post(request, pool, scope=f"admin:{actor}", key=key, body={"job": "reconciliation"}, handler=handler)


@router.get("/reconciliation/runs")
def list_runs(actor: str = Depends(admin_actor), pool=Depends(get_pool)):
    with pool.connection() as conn:
        runs = conn.execute(
            "SELECT id, started_at, finished_at, status, checks_run, problem_count "
            "FROM reconciliation_runs ORDER BY id DESC LIMIT 20"
        ).fetchall()
        for run in runs:
            run["problems"] = conn.execute(
                "SELECT check_name, subject_id, expected, actual, detail FROM reconciliation_problems "
                "WHERE run_id = %s ORDER BY id",
                (run["id"],),
            ).fetchall()
    return runs
