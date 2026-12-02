"""HTTP retries with backoff for 429/5xx (honours Retry-After)."""
import time

import requests

RETRY_STATUS = (429, 500, 502, 503, 504)
MAX_WAIT = 300.0


def retry_after(resp, default):
    """Seconds to wait before retrying `resp`: Retry-After if given, else default."""
    try:
        return min(MAX_WAIT, max(0.0, float(resp.headers.get("Retry-After"))))
    except (TypeError, ValueError):
        return default


def request_with_retry(session, method, url, waits=(5, 10, 20, 40, 80),
                       log=None, **kwargs):
    """session.request() retried on RETRY_STATUS and connection errors.

    Returns the last response (the caller checks its status); raises the last
    connection error if every attempt failed to connect.
    """
    session = session or requests
    for attempt in range(len(waits) + 1):
        last = attempt == len(waits)
        try:
            resp = session.request(method, url, **kwargs)
        except requests.ConnectionError:
            if last:
                raise
            wait = waits[attempt]
            if log:
                log(f"  connection error for {url}; retrying in {wait:.0f} s")
            time.sleep(wait)
            continue
        if resp.status_code not in RETRY_STATUS or last:
            return resp
        wait = retry_after(resp, waits[attempt])
        if log:
            log(f"  HTTP {resp.status_code} for {url}; retrying in {wait:.0f} s")
        resp.close()
        time.sleep(wait)
