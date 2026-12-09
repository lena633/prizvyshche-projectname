from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from email.utils import parsedate_to_datetime

import httpx

from jobradar.errors import SourceError

RETRYABLE_STATUS: frozenset[int] = frozenset({408, 429, 500, 502, 503, 504})


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Політика повторних спроб для HTTP-запитів."""

    attempts: int = 3
    base_delay: float = 0.5
    max_delay: float = 10.0

    def __post_init__(self) -> None:
        if self.attempts < 1:
            raise ValueError("attempts must be >= 1")
        if self.base_delay < 0:
            raise ValueError("base_delay must be >= 0")
        if self.max_delay < self.base_delay:
            raise ValueError("max_delay must be >= base_delay")

    def delay(self, attempt: int) -> float:
        """Експоненційна затримка перед наступною спробою (attempt >= 1)."""
        wait = self.base_delay * (2 ** (attempt - 1))
        return min(wait, self.max_delay)


def retry_after(response: httpx.Response, max_delay: float = 60.0) -> float | None:
    """Зчитує затримку із заголовка Retry-After (секунди або HTTP-дата)."""
    header = response.headers.get("Retry-After")
    if not header:
        return None

    value = header.strip()
    try:
        seconds = float(value)
    except ValueError:
        try:
            target = parsedate_to_datetime(value)
            seconds = target.timestamp() - time.time()
        except (TypeError, ValueError):
            return None

    if seconds <= 0:
        return None
    return min(seconds, max_delay)


def get_with_retries(
    client: httpx.Client,
    url: str,
    policy: RetryPolicy,
    params: Mapping[str, str | int] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> httpx.Response:
    """Виконує GET-запит із повторами на мережевих збоях та статусах 408/429/5xx."""
    last_error: Exception | None = None
    for attempt in range(1, policy.attempts + 1):
        try:
            response = client.get(url, params=params)
        except httpx.TransportError as exc:
            last_error = exc
            if attempt == policy.attempts:
                break
            sleep(policy.delay(attempt))
            continue

        if response.status_code not in RETRYABLE_STATUS:
            if response.is_error:
                raise SourceError(f"{url} -> HTTP {response.status_code}")
            return response

        if attempt == policy.attempts:
            break
        sleep(retry_after(response) or policy.delay(attempt))

    raise SourceError(f"{url}: вичерпано {policy.attempts} спроб") from last_error
