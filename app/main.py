from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.config import settings
from app.db import make_pool
from app.errors import install_error_handlers
from app.llm import LLMClient, get_llm
from app.routes import admin, statements, transfers, users, wallets


def create_app(database_url: str | None = None, llm: LLMClient | None = None) -> FastAPI:
    url = database_url or settings.database_url
    pool = make_pool(url, size=settings.pool_size)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        pool.open(wait=True)
        try:
            yield
        finally:
            pool.close()

    app = FastAPI(title="Digital Wallet", version="0.1.0", lifespan=lifespan)
    app.state.pool = pool
    app.state.database_url = url
    app.state.llm = llm if llm is not None else get_llm()

    install_error_handlers(app)
    for module in (users, wallets, transfers, statements, admin):
        app.include_router(module.router)

    @app.get("/health", tags=["system"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
