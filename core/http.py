"""Shared HTTP client defaults for bounded, reusable API connections."""

from __future__ import annotations

from typing import Iterable

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


SAFE_RETRY_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
RETRYABLE_STATUS_CODES = (429, 500, 502, 503, 504)


def create_pooled_session(
    *,
    pool_connections: int = 4,
    pool_maxsize: int = 8,
    retries: int = 2,
    backoff_factor: float = 0.25,
) -> requests.Session:
    """Create a connection-pooled HTTP session with bounded safe-method retries.

    Only idempotent read methods are retried for transient status/read failures.
    POST, PUT, PATCH, and DELETE are never status/read retried, avoiding duplicate
    writes when an API response is uncertain. Connection setup retries are safe
    because no request body has been sent yet.
    """
    connections = max(1, min(int(pool_connections), 16))
    maxsize = max(1, min(int(pool_maxsize), 32))
    retry_count = max(0, min(int(retries), 3))
    backoff = max(0.0, min(float(backoff_factor), 1.0))

    retry = Retry(
        total=retry_count,
        connect=retry_count,
        read=1 if retry_count else 0,
        status=retry_count,
        backoff_factor=backoff,
        status_forcelist=RETRYABLE_STATUS_CODES,
        allowed_methods=SAFE_RETRY_METHODS,
        respect_retry_after_header=False,
        raise_on_status=False,
    )
    adapter = HTTPAdapter(
        pool_connections=connections,
        pool_maxsize=maxsize,
        max_retries=retry,
    )
    session = requests.Session()
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session
