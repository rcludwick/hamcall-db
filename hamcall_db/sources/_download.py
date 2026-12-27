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


class _BadFile(Exception):
    """The server answered, but not with the whole zip."""


def download_zip(
    url: str,
    dest: Path,
    *,
    source: str,
    log_name: str,
    headers: Mapping[str, str] | None = None,
    opener=urllib.request.urlopen,
    sleep=time.sleep,
) -> Path:
    """Download the zip at ``url`` to ``dest`` and return ``dest``.

    A good zip already there is reused without a request. ``source`` names the data in the
    final error, and ``log_name`` starts each line about a failed try. ``opener`` and ``sleep``
    let the tests run without the network.
    """
    if zipfile.is_zipfile(dest):
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(f"{dest.name}.part")
    request = urllib.request.Request(url, headers=dict(headers or {}))

    for wait in (*_RETRY_WAITS, None):
        try:
            _fetch(request, part, opener)
            break
        except urllib.error.HTTPError as exc:
            if exc.code < 500 and exc.code != 429:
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
        if wait is None:
            part.unlink(missing_ok=True)
            tries = len(_RETRY_WAITS) + 1
            raise RuntimeError(f"{source} download failed after {tries} tries: {error}") from error
        print(f"{log_name}: download failed ({error}); retrying in {wait} s", file=sys.stderr)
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
