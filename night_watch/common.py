"""Shared event constants, timestamps, and small value helpers."""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any

UTC6 = timezone(timedelta(hours=6))


MONEY_TYPES = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY", "SALARY_CREDIT", "REMITTANCE_IN"}


OUT_TYPES = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}


IN_TYPES = {"SALARY_CREDIT", "REMITTANCE_IN"}


TYPE_ALIASES = {}


ERROR = {
    "MALFORMED_JSON": 400, "MISSING_FIELD": 400, "INVALID_FIELD": 400,
    "UNKNOWN_TYPE": 400, "UNKNOWN_SESSION": 400, "UNKNOWN_ACCOUNT": 400,
    "PAYLOAD_MISMATCH": 409, "STALE_SEQ": 409,
    "COMPILATION_FAILED": 422,
}


def ts(value: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError("timestamp")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00",value):
        raise ValueError("timestamp format")
    d = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if d.tzinfo is None:
        raise ValueError("timezone")
    return d.astimezone(UTC6)


def keytext(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def getpath(obj: Any, path: str) -> Any:
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return MISSING
        cur = cur[part]
    return MISSING if cur is None else cur


class _Missing:
    pass


MISSING = _Missing()


def event_customer(e): return e.get("customer") if isinstance(e.get("customer"),dict) else {}


def event_account(e): return e.get("account_id") or e.get("account",{}).get("account_id")


def event_customer_id(e): return event_customer(e).get("id")
