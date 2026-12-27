"""Download a large zip from a server that sometimes fails, and check that all of it came.

The PAD-US and Census downloads (``padus.py`` and ``census.py``) share this.
"""

from __future__ import annotations

import http.client
import ssl
import sys
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Mapping
from pathlib import Path

__all__ = ["download_zip"]

DOWNLOAD_TIMEOUT = 600  # the files are large; allow a generous read timeout
_PIECE = 1024 * 1024
# Seconds to wait before each new try. A server sometimes fails for a few minutes (the
# PAD-US one has answered HTTP 524). Every try starts from the beginning, because the PAD-US
# server ignores Range.
_RETRY_WAITS = (30, 60, 120, 240)
_LONG_RETRY_WAIT = 900  # between the later tries, when the caller gives a retry time


class _BadFile(Exception):
    """The server answered, but not with the whole zip."""


def download_zip(
    url: str,
    dest: Path,
    *,
    source: str,
    log_name: str,
    headers: Mapping[str, str] | None = None,
    retry_for: float = 0,
    opener=urllib.request.urlopen,
    sleep=time.sleep,
    clock=time.monotonic,
) -> Path:
    """Download the zip at ``url`` to ``dest`` and return ``dest``.

    A good zip already there is reused without a request. ``source`` names the data in the
    final error, and ``log_name`` starts each line about a failed try. ``opener``, ``sleep`` and
    ``clock`` let the tests run without the network.

    Five tries are made over about 8 minutes, and a 404 ends them at once. With ``retry_for``,
    new tries start for that many seconds instead, and a 404 is tried again too: during an
    outage the PAD-US server has answered 404 for a file that came back within the hour.
    """
    if zipfile.is_zipfile(dest):
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(f"{dest.name}.part")
    request = urllib.request.Request(url, headers=dict(headers or {}))

    started = clock()
    tries = 0
    while True:
        tries += 1
        try:
            _fetch(request, part, opener)
            break
        except urllib.error.HTTPError as exc:
            passing = exc.code >= 500 or exc.code == 429 or (exc.code == 404 and retry_for > 0)
            if not passing:
                raise
            error: Exception = exc
        except (
            urllib.error.URLError,
            TimeoutError,
            ConnectionError,
            ssl.SSLError,
            http.client.HTTPException,
            _BadFile,
        ) as exc:
            error = exc
        wait = _RETRY_WAITS[tries - 1] if tries <= len(_RETRY_WAITS) else None
        if retry_for > 0:
            # The last wait is cut short, so that the last try starts as the time runs out.
            left = started + retry_for - clock()
            wait = min(wait or _LONG_RETRY_WAIT, left) if left > 0 else None
        if wait is None:
            part.unlink(missing_ok=True)
            raise RuntimeError(f"{source} download failed after {tries} tries: {error}") from error
        print(f"{log_name}: download failed ({error}); retrying in {wait:.0f} s", file=sys.stderr)
        sleep(wait)

    part.replace(dest)
    return dest


def _fetch(request: urllib.request.Request, part: Path, opener) -> None:
    """One try: stream the response to ``part`` and check that it is the whole zip."""
    with opener(request, timeout=DOWNLOAD_TIMEOUT) as response, part.open("wb") as out:
        expected = response.headers.get("Content-Length")
        while piece := response.read(_PIECE):
            out.write(piece)
    size = part.stat().st_size
    if expected is not None and size != int(expected):
        raise _BadFile(f"short file: {size} of {expected} bytes")
    if not zipfile.is_zipfile(part):
        raise _BadFile(f"the {size} bytes received are not a zip")
