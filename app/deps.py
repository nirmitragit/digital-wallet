"""Request dependencies: pool, LLM, caller identity and idempotency key."""

import uuid

from fastapi import Header, Request

from app.errors import DomainError


class AuthRequiredError(DomainError):
    status_code = 401
    code = "AUTH_REQUIRED"


class BadRequestError(DomainError):
    status_code = 400
    code = "BAD_REQUEST"


def get_pool(request: Request):
    return request.app.state.pool


def get_llm(request: Request):
    return request.app.state.llm


def get_database_url(request: Request) -> str:
    return request.app.state.database_url


def current_user_id(x_user_id: str | None = Header(default=None)) -> int:
    """Identity comes from the X-User-Id header. There is no real authentication in this version (see README)."""
    if not x_user_id or not x_user_id.isdigit():
        raise AuthRequiredError("X-User-Id header with a numeric user id is required")
    return int(x_user_id)


def admin_actor(x_actor: str | None = Header(default=None)) -> str:
    if not x_actor or not x_actor.strip():
        raise AuthRequiredError("X-Actor header is required on admin endpoints")
    return f"admin:{x_actor.strip()[:80]}"


def require_idempotency_key(idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> str:
    if not idempotency_key:
        raise BadRequestError("Idempotency-Key header is required on every POST", code="IDEMPOTENCY_KEY_REQUIRED")
    try:
        return str(uuid.UUID(idempotency_key))
    except ValueError as exc:
        raise BadRequestError("Idempotency-Key must be a UUID", code="IDEMPOTENCY_KEY_INVALID") from exc
