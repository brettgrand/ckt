"""Download files, keeping a copy to avoid doing so again while they are unchanged."""

import hashlib
import json
import os
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime
from http import HTTPStatus
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError

from git_ckt import output
from git_ckt.errors import CktError

from ckt.progress import StatusLine

TIMEOUT = 30


@dataclass(frozen=True)
class _Copy:
    etag: str
    """Identifies the version of the file to the server."""
    content: str
    time: str
    """When it was downloaded."""


def fetch(url: str) -> str:
    """Return a text file, which is only downloaded if it changed since the last time.

    Falls back to the last copy if the server cannot be reached.
    """
    name = url.rsplit("/", 1)[-1]
    path = _cache_path(url)
    copy = _load(path)
    request = urllib.request.Request(url)
    if copy:
        request.add_header("If-None-Match", copy.etag)
    try:
        with StatusLine(None, enabled=True) as status:
            status.update(f"Checking {name}")
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                status.update(f"Downloading {name}")
                content = response.read().decode()
                etag = response.headers.get("ETag")
    except (OSError, HTTPException, UnicodeDecodeError) as e:
        if copy and isinstance(e, HTTPError) and e.code == HTTPStatus.NOT_MODIFIED:
            output.verbose(f"{name} did not change since {copy.time}.")
            return copy.content
        if copy:
            output.warning(f"cannot read {url}: {e}, using the copy from {copy.time}")
            return copy.content
        raise CktError(f"cannot read {url}: {e}") from e
    if etag:
        now = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
        _save(path, _Copy(etag, content, now))
    return content


def _cache_path(url: str) -> Path:
    root = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(root) / "ckt" / f"{hashlib.sha256(url.encode()).hexdigest()[:12]}.json"


def _load(path: Path) -> _Copy | None:
    try:
        return _Copy(**json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return None


def _save(path: Path, copy: _Copy) -> None:
    # Two commands can run at once.
    temporary = path.with_suffix(f".{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(json.dumps(asdict(copy)), encoding="utf-8")
        temporary.replace(path)
    except OSError as e:
        # It is only needed to be faster next time.
        output.verbose(f"Cannot write to {path}: {e}")
