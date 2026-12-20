"""Shared helpers: timezones, secret redaction, hidden subprocess execution, and HTTP fetches."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone
import os
import re
import subprocess
import urllib.error
import urllib.request
from typing import Iterable, Sequence

KST = timezone(timedelta(hours=9))
DEFAULT_USER_AGENT = "economy-hub/0.1 (+https://github.com/didofidomk-del/economy-hub)"


def now_utc() -> datetime:
    return datetime.now(UTC)


def now_utc_iso() -> str:
    return now_utc().isoformat()


def today_kst() -> date:
    return datetime.now(KST).date()


def shift_months(day: date, months: int) -> date:
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return date(year, month + 1, 1)


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """Mask known secrets and API key path segments before logging."""
    out = str(text)
    for secret in secrets:
        if secret and len(secret) >= 4:
            out = out.replace(secret, "***")
    # Mask ECOS API key segment if an ECOS URL leaks into an exception message.
    out = re.sub(
        r"(https://ecos\.bok\.or\.kr/api/(?:StatisticSearch|KeyStatisticList)/)([^/]+)(/)",
        r"\1***\3",
        out,
    )
    return out


def validate_ecos_key(key: str | None) -> str:
    if (
        not key
        or key.lower() == "sample"
        or not key.isprintable()
        or key.strip() != key
        or "/" in key
        or key in (".", "..")
    ):
        raise ValueError("Valid ECOS_API_KEY is required")
    return key


def run_hidden(
    cmd: Sequence[str],
    *,
    input_bytes: bytes | None = None,
    timeout: int = 60,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run an external command without spawning a console window on Windows."""
    kwargs: dict[str, object] = {
        "capture_output": True,
        "timeout": timeout,
    }
    if input_bytes is not None:
        kwargs["input"] = input_bytes
    if env is not None:
        kwargs["env"] = env
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    return subprocess.run(list(cmd), **kwargs)  # type: ignore[arg-type]


def http_get_bytes(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: int = 30,
    max_bytes: int = 30_000_000,
    secrets: Iterable[str] = (),
) -> bytes:
    """Fetch HTTPS content with bounded size and clean error messages."""
    req_headers = {"User-Agent": DEFAULT_USER_AGENT}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise ValueError(f"Response exceeded max size ({max_bytes} bytes)")
            return data
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code} fetching {redact(url, secrets)}") from None
    except urllib.error.URLError as exc:
        reason = redact(str(exc.reason), secrets)
        raise RuntimeError(f"Network error fetching {redact(url, secrets)}: {reason}") from None
    except TimeoutError:
        raise RuntimeError(f"Timeout fetching {redact(url, secrets)}") from None


def http_get_text(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: int = 30,
    encoding: str = "utf-8-sig",
    max_bytes: int = 30_000_000,
    secrets: Iterable[str] = (),
) -> str:
    return http_get_bytes(
        url,
        headers=headers,
        timeout=timeout,
        max_bytes=max_bytes,
        secrets=secrets,
    ).decode(encoding)


def http_post_json(
    url: str,
    payload: bytes,
    *,
    timeout: int = 45,
    max_bytes: int = 5_000_000,
    secrets: Iterable[str] = (),
) -> bytes:
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "User-Agent": DEFAULT_USER_AGENT,
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise ValueError(f"Response exceeded max size ({max_bytes} bytes)")
            return data
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code} posting {redact(url, secrets)}") from None
    except urllib.error.URLError as exc:
        reason = redact(str(exc.reason), secrets)
        raise RuntimeError(f"Network error posting {redact(url, secrets)}: {reason}") from None
    except TimeoutError:
        raise RuntimeError(f"Timeout posting {redact(url, secrets)}") from None
