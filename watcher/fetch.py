"""HTTP fetching with a browser User-Agent, a short timeout and one retry.

The agent only ever fetches hosts on the egress allowlist (checked by
``guard`` before this module is called). Every attempt — success, failure
or block — is recorded as a trace event by the caller.
"""

from __future__ import annotations

import requests

BROWSER_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
TIMEOUT_S = 15
MAX_ATTEMPTS = 2  # initial try + one retry


class FetchResult:
    def __init__(self, url: str, status: int | None, text: str, error: str | None,
                 attempts: int):
        self.url = url
        self.status = status
        self.text = text
        self.error = error
        self.attempts = attempts

    @property
    def ok(self) -> bool:
        return self.status is not None and 200 <= self.status < 300


def fetch_url(url: str, timeout: int = TIMEOUT_S) -> FetchResult:
    """GET a URL with a browser UA. One retry on network failure only."""
    last_error: str | None = None
    attempts = 0
    for attempt in range(1, MAX_ATTEMPTS + 1):
        attempts = attempt
        try:
            resp = requests.get(
                url,
                headers={"User-Agent": BROWSER_UA},
                timeout=timeout,
                allow_redirects=True,
            )
            return FetchResult(url, resp.status_code, resp.text, None, attempts)
        except requests.RequestException as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            if attempt == MAX_ATTEMPTS:
                break
    return FetchResult(url, None, "", last_error, attempts)
