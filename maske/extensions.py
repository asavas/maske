"""Optional extension API for the gateway.

An extension module may expose
``create_extension(name: str, options: dict, config: Config)`` and return an
object implementing any of these optional hooks:

* ``authenticate(token: str) -> AppConfig | None``.
* ``before_request(ctx: RequestContext) -> Rejection | None``. The frozen
  ``RequestContext`` contains request metadata only, never request content.
* ``after_request(record: dict) -> None`` observes the sanitized record sent
  to storage.
* ``close() -> None`` releases extension resources.

Authentication and ``before_request`` fail closed when a hook raises;
``after_request`` failures are warned about without affecting the request,
and ``close`` failures are ignored.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from .config import AppConfig


class ExtensionError(ValueError):
    """An extension could not be loaded or its authentication hook failed."""


@dataclass(frozen=True)
class RequestContext:
    request_id: str
    app: AppConfig
    user: str | None
    endpoint: Literal["chat", "embeddings"]
    requested_model: str
    routed_model: str | None
    location: str
    stream: bool


@dataclass
class Rejection:
    status: int
    message: str
    code: str
    type: str = "rate_limit_error"
    headers: dict[str, str] = field(default_factory=dict)
