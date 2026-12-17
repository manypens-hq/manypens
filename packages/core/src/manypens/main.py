"""The application configured from the environment and manypens.toml (manypens.core.config), for
`uvicorn manypens.main:app --no-proxy-headers`. `manypens serve` (manypens.cli) builds its application with
create_app itself.

The application takes X-Forwarded-For and X-Forwarded-Proto only from trusted_proxies (manypens.core.proxy). Without
--no-proxy-headers uvicorn applies these headers itself before the application sees the request, from this machine
or from the addresses in FORWARDED_ALLOW_IPS."""

import sys

from .app import create_app
from .core.config import ConfigError

__all__ = ["app", "create_app"]

try:
    app = create_app()
except ConfigError as exc:
    print(f"ManyPens cannot start. {exc}", file=sys.stderr)
    raise SystemExit(2) from None
