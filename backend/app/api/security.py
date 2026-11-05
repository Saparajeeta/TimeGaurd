"""Mock role authentication headers, input size guard, and sliding-window rate limiter."""

from __future__ import annotations

import time
from collections import defaultdict, deque
from dataclasses import dataclass

from fastapi import Header, HTTPException, Request, status
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from app.schemas.domain import Role


@dataclass(frozen=True)
class ActorContext:
    actor_id: str
    role: Role


def get_actor_context(
    x_actor_role: str = Header(default="manager", alias="X-Actor-Role"),
    x_actor_id: str = Header(default="MGR-01", alias="X-Actor-Id"),
) -> ActorContext:
    """Mock role-based authentication via request headers (documented as mock auth in README)."""
    cleaned_role = x_actor_role.strip().lower()
    try:
        role_enum = Role(cleaned_role)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid X-Actor-Role '{x_actor_role}'. Must be employee, manager, or payroll_admin.",
        ) from exc

    cleaned_id = x_actor_id.strip()
    if not cleaned_id or len(cleaned_id) > 64:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="X-Actor-Id header must be 1..64 characters.",
        )
    return ActorContext(actor_id=cleaned_id, role=role_enum)


class SafetyGuardMiddleware(BaseHTTPMiddleware):
    """Enforces request payload size caps and per-client sliding-window rate limiting."""

    def __init__(
        self,
        app,
        *,
        max_request_bytes: int = 32768,
        rate_limit_per_minute: int = 180,
    ) -> None:
        super().__init__(app)
        self.max_request_bytes = max_request_bytes
        self.rate_limit_per_minute = rate_limit_per_minute
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    async def dispatch(self, request: Request, call_next):
        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                if int(content_length) > self.max_request_bytes:
                    return JSONResponse(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        content={
                            "detail": f"Payload exceeds {self.max_request_bytes}-byte limit."
                        },
                    )
            except ValueError:
                pass

        if self.rate_limit_per_minute > 0:
            client_key = request.headers.get("X-Actor-Id") or (
                request.client.host if request.client else "anonymous"
            )
            now = time.monotonic()
            window = self._buckets[client_key]
            while window and (now - window[0]) > 60.0:
                window.popleft()
            if len(window) >= self.rate_limit_per_minute:
                return JSONResponse(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    headers={"Retry-After": "60"},
                    content={
                        "detail": f"Rate limit exceeded ({self.rate_limit_per_minute} req/min)."
                    },
                )
            window.append(now)

        return await call_next(request)
