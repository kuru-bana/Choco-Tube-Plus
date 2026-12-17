"""Jinja template setup and static-asset versioning."""

from __future__ import annotations

import hashlib
import time

from fastapi.templating import Jinja2Templates

from choco.settings import STATIC_DIR, TEMPLATES_DIR

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def _static_version() -> str:
    digest = hashlib.md5()
    try:
        assets = sorted(STATIC_DIR.rglob("*.js")) + sorted(STATIC_DIR.rglob("*.css"))
        for path in assets:
            digest.update(str(path.relative_to(STATIC_DIR)).encode())
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(64 * 1024), b""):
                    digest.update(chunk)
        return digest.hexdigest()[:8]
    except OSError:
        return str(int(time.time()))


STATIC_VERSION = _static_version()
templates.env.globals["static_ver"] = STATIC_VERSION
