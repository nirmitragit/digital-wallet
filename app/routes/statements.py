from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.deps import current_user_id, get_llm, get_pool, require_idempotency_key
from app.errors import NotFoundError
from app.routes._common import run_post
from app.schemas import QuestionIn
from app.services import statement_qa

router = APIRouter(prefix="/users", tags=["statements"])


@router.post("/{user_id}/statement/ask")
def ask_statement(user_id: int, data: QuestionIn, request: Request, caller: int = Depends(current_user_id),
                  key: str = Depends(require_idempotency_key), pool=Depends(get_pool),
                  llm=Depends(get_llm)) -> JSONResponse:
    if caller != user_id:
        raise NotFoundError("User not found")

    def handler(conn):
        return statement_qa.answer_question(conn, user_id=user_id, question=data.question, llm=llm)

    return run_post(request, pool, scope=f"user:{caller}", key=key, body=data.model_dump(), handler=handler)
