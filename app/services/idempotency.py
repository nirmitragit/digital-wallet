"""Idempotency. A client-chosen key makes a retry safe: the first response is returned again, never a second charge.

Flow for each POST:
  1. Insert (scope, key) in the same transaction as the work. If the insert conflicts, the key was seen before.
  2. Same key and same fingerprint: return the saved response. Different fingerprint: 422.
  3. Still in flight (no saved response yet): 409.
  4. Otherwise run the handler. Business errors are saved as the response, so a replay returns the same error.
     Unexpected errors roll everything back, including the key, so the client can retry.
"""

import hashlib
import json
import uuid
from collections.abc import Callable

from fastapi.encoders import jsonable_encoder

from app.errors import ConflictError, DomainError, IdempotencyKeyReusedError, error_body
from app.repositories import idempotency as idem_repo


def fingerprint(method: str, path: str, body: dict) -> str:
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(f"{method} {path}\n{canonical}".encode("utf-8")).hexdigest()


def run_idempotent(pool, *, scope: str, key: str, method: str, path: str, body: dict,
                   handler: Callable) -> tuple[int, dict]:
    """handler(conn) returns (status_code, body). It runs inside one transaction with the key row."""
    request_hash = fingerprint(method, path, body)

    with pool.connection() as conn:
        with conn.transaction():
            claimed = idem_repo.claim_key(conn, scope, key, request_hash)
            if claimed is None:
                existing = idem_repo.get_key(conn, scope, key)
                if existing["request_hash"] != request_hash:
                    raise IdempotencyKeyReusedError(
                        "This Idempotency-Key was already used with a different request"
                    )
                if existing["response_code"] is None:
                    raise ConflictError("A request with this Idempotency-Key is still in progress",
                                        code="REQUEST_IN_PROGRESS")
                return existing["response_code"], json.loads(existing["response_body"])

            request_id = uuid.uuid4().hex
            try:
                # Savepoint: if the handler fails, its partial writes roll back but the key row stays.
                with conn.transaction():
                    status, response = handler(conn)
            except DomainError as exc:
                status, response = exc.status_code, error_body(exc.code, exc.message, request_id)

            # Store the exact JSON text and return what was stored, so the first response and every replay match byte for byte.
            body_text = json.dumps(jsonable_encoder(response), separators=(",", ":"))
            idem_repo.save_response(conn, claimed["id"], status, body_text)
            return status, json.loads(body_text)
