"""LLM access behind one small interface. Tests use MockLLM and never touch the network."""

from collections.abc import Callable
from typing import Protocol

import httpx

from app.config import settings


class LLMClient(Protocol):
    def complete_json(self, system: str, user: str) -> str:
        """Returns the model's raw text. The caller validates it and never trusts it blindly."""
        ...


class MockLLM:
    """Returns fixed replies. Records every call so tests can check what the model was shown."""

    def __init__(self, reply: str | Callable[[str, str], str] = '{"type": 0}'):
        self.reply = reply
        self.calls: list[tuple[str, str]] = []

    def complete_json(self, system: str, user: str) -> str:
        self.calls.append((system, user))
        return self.reply(system, user) if callable(self.reply) else self.reply


class AnthropicLLM:
    URL = "https://api.anthropic.com/v1/messages"

    def __init__(self, api_key: str, model: str):
        self.api_key = api_key
        self.model = model

    def complete_json(self, system: str, user: str) -> str:
        response = httpx.post(
            self.URL,
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": self.model,
                "max_tokens": 400,
                "system": system,
                "messages": [{"role": "user", "content": user}],
            },
            timeout=20,
        )
        response.raise_for_status()
        return "".join(block.get("text", "") for block in response.json()["content"] if block.get("type") == "text")


def get_llm() -> LLMClient:
    if settings.llm_provider == "anthropic":
        if not settings.anthropic_api_key:
            raise RuntimeError("LLM_PROVIDER=anthropic needs ANTHROPIC_API_KEY")
        return AnthropicLLM(settings.anthropic_api_key, settings.llm_model)
    return MockLLM()
