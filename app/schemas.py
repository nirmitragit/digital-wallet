"""Request bodies. Format checks only. Business rules live in the services."""

import re

from pydantic import BaseModel, Field, field_validator

MAX_PAISE_PER_REQUEST = 1_000_000_000  # Rs 1 crore. A sanity cap, not a business rule.
PHONE_RE = re.compile(r"^\+?[0-9]{7,15}$")


class UserIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=255)
    phone: str = Field(min_length=7, max_length=20)

    @field_validator("email")
    @classmethod
    def _email_shape(cls, value: str) -> str:
        value = value.strip().lower()
        local, sep, domain = value.partition("@")
        if not sep or not local or "." not in domain:
            raise ValueError("must be a valid email address")
        return value

    @field_validator("phone")
    @classmethod
    def _phone_shape(cls, value: str) -> str:
        value = value.replace(" ", "").replace("-", "")
        if not PHONE_RE.match(value):
            raise ValueError("must be a phone number with 7 to 15 digits")
        return value


class WalletIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)


class AmountIn(BaseModel):
    amount_paise: int = Field(gt=0, le=MAX_PAISE_PER_REQUEST)


class PeerTransferIn(BaseModel):
    from_wallet_id: int
    to_wallet_id: int
    amount_paise: int = Field(gt=0, le=MAX_PAISE_PER_REQUEST)
    note: str | None = Field(default=None, max_length=280)


class ReasonIn(BaseModel):
    reason: str | None = Field(default=None, max_length=280)


class QuestionIn(BaseModel):
    question: str = Field(min_length=3, max_length=500)
