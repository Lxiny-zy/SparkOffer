"""ASGI request-size enforcement shared by every deployment mode."""

import json
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from backend.utils import request_context


class RequestBodyTooLarge(Exception):
    pass


class RequestBodyLimitMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        max_bytes: int,
        path_limits: dict[str, int] | None = None,
        path_limit_resolver: Callable[[str], int | None] | None = None,
        pre_parse_guard: Callable[[Scope], AbstractAsyncContextManager[tuple[int, str] | None]] | None = None,
    ) -> None:
        self.app = app
        self.max_bytes = max(1, int(max_bytes))
        # Route-specific limits keep the general JSON API small while allowing
        # the streaming multipart upload endpoints to enforce their documented
        # larger caps. Keys may be exact paths or prefixes ending in ``*``.
        self.path_limits = {
            str(path): max(1, int(limit))
            for path, limit in (path_limits or {}).items()
        }
        self.path_limit_resolver = path_limit_resolver
        self.pre_parse_guard = pre_parse_guard

    def _limit_for_scope(self, scope: Scope) -> int:
        path = scope.get("path", "")
        if self.path_limit_resolver is not None:
            resolved = self.path_limit_resolver(path)
            if resolved is not None:
                return max(1, int(resolved))
        exact = self.path_limits.get(path)
        if exact is not None:
            return exact
        matches = [
            (key[:-1], limit)
            for key, limit in self.path_limits.items()
            if key.endswith("*") and path.startswith(key[:-1])
        ]
        if matches:
            return max(matches, key=lambda item: len(item[0]))[1]
        return self.max_bytes

    async def _reject(
        self, send: Send, status: int = 413,
        detail: str = "Request body too large",
    ) -> None:
        payload: dict[str, str] = {"detail": detail}
        rid = request_context.get_request_id()
        if rid:
            payload["request_id"] = rid
        body = json.dumps(payload).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        })
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # Hold any admission slot until the parser AND endpoint have finished;
        # leaving this context also releases it on disconnect or parsing error.
        if self.pre_parse_guard is not None:
            async with self.pre_parse_guard(scope) as rejection:
                if rejection:
                    await self._reject(send, *rejection)
                    return
                await self._limited_request(scope, receive, send)
        else:
            await self._limited_request(scope, receive, send)

    async def _limited_request(self, scope: Scope, receive: Receive, send: Send) -> None:
        limit = self._limit_for_scope(scope)
        content_lengths: list[int] = []
        for raw_name, raw_value in scope.get("headers") or ():
            if raw_name.lower() != b"content-length":
                continue
            try:
                text = raw_value.decode("ascii").strip()
            except UnicodeDecodeError:
                await self._reject(send, 400, "Invalid Content-Length header")
                return
            if not text or not (text.isascii() and text.isdigit()):
                await self._reject(send, 400, "Invalid Content-Length header")
                return
            parsed_len = int(text)
            if parsed_len < 0:
                await self._reject(send, 400, "Invalid Content-Length header")
                return
            content_lengths.append(parsed_len)

        if len(set(content_lengths)) > 1:
            await self._reject(send, 400, "Conflicting Content-Length headers")
            return
        if content_lengths and content_lengths[0] > limit:
            await self._reject(send)
            return

        received = 0
        response_started = False
        too_large = False
        rejection_sent = False

        async def limited_receive() -> Message:
            nonlocal received, too_large
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    too_large = True
                    raise RequestBodyTooLarge
            return message

        async def tracked_send(message: Message) -> None:
            nonlocal response_started, rejection_sent
            if rejection_sent:
                return
            if too_large and not response_started:
                await self._reject(send)
                rejection_sent = True
                response_started = True
                return
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracked_send)
        except RequestBodyTooLarge:
            if not response_started and not rejection_sent:
                await self._reject(send)
