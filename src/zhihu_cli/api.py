from __future__ import annotations

import json
import time
from collections.abc import Iterator
from typing import Any

import httpx
from typing_extensions import Self

from .errors import CliError

BASE_URL = "https://developer.zhihu.com"
USER_AGENT = "zhihu-cli/0.2.0-python"
MAX_BODY = 64 * 1024 * 1024


class Client:
    def __init__(
        self,
        secret: str,
        timeout: float = 30.0,
        *,
        transport: httpx.BaseTransport | None = None,
        base_url: str = BASE_URL,
        verbose: bool = False,
    ) -> None:
        self.secret = secret
        self.timeout = timeout
        self.base_url = base_url.rstrip("/")
        self.verbose = verbose
        self.http = httpx.Client(
            timeout=timeout,
            transport=transport,
            follow_redirects=False,
            headers={"User-Agent": USER_AGENT},
        )

    def close(self) -> None:
        self.http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.secret}",
            "X-Request-Timestamp": str(int(time.time())),
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def get(self, path: str, params: dict[str, Any]) -> bytes:
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                response = self.http.get(
                    f"{self.base_url}{path}", params=params, headers=self._headers()
                )
                if response.status_code in {502, 503, 504} and attempt < 2:
                    time.sleep(0.25 * (2**attempt))
                    continue
                return self._inspect(response, content_api=True)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = exc
                if attempt < 2:
                    time.sleep(0.25 * (2**attempt))
        if isinstance(last_error, httpx.TimeoutException):
            raise CliError("TIMEOUT", "请求超时", 5) from last_error
        raise CliError("NETWORK_ERROR", f"网络请求失败: {last_error}", 5) from last_error

    def answer(self, query: str, model: str, stream: bool) -> httpx.Response:
        try:
            request = self.http.build_request(
                "POST",
                f"{self.base_url}/v1/chat/completions",
                headers={**self._headers(), "Accept": "text/event-stream" if stream else "application/json"},
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": query}],
                    "stream": stream,
                },
            )
            response = self.http.send(request, stream=stream)
        except httpx.TimeoutException as exc:
            raise CliError("TIMEOUT", "请求超时", 5) from exc
        except httpx.TransportError as exc:
            raise CliError("NETWORK_ERROR", f"网络请求失败: {exc}", 5) from exc
        if stream:
            if response.status_code >= 400:
                response.read()
                self._inspect(response, content_api=False)
            return response
        self._inspect(response, content_api=False)
        return response

    def _inspect(self, response: httpx.Response, *, content_api: bool) -> bytes:
        body = response.content
        if len(body) > MAX_BODY:
            raise CliError("UPSTREAM_ERROR", "服务端响应过大", 6)
        if response.status_code in {401, 403}:
            raise CliError("AUTH_INVALID", "Access Secret 无效", 3)
        if response.status_code == 429:
            raise CliError("RATE_LIMITED", "请求频率受限", 4)
        if response.status_code >= 400:
            request_id = response.headers.get("X-Request-ID", "")
            suffix = f" (request-id: {request_id})" if request_id else ""
            raise CliError("UPSTREAM_ERROR", f"服务端返回 HTTP {response.status_code}{suffix}", 6)
        try:
            data = response.json()
        except ValueError as exc:
            raise CliError("UPSTREAM_ERROR", "服务端返回了无效 JSON", 6) from exc
        if content_api and isinstance(data, dict):
            code = data.get("Code")
            if code not in (None, 0):
                message = str(data.get("Message") or "服务端业务错误")
                if code == 20001:
                    raise CliError("AUTH_INVALID", message, 3)
                if code == 30001:
                    raise CliError("RATE_LIMITED", message, 4)
                if code == 30002:
                    raise CliError("QUOTA_EXHAUSTED", message, 4)
                raise CliError("UPSTREAM_ERROR", message, 6)
        if not content_api and isinstance(data, dict) and "error" in data:
            error = data["error"]
            message = error.get("message", "直答服务返回错误") if isinstance(error, dict) else str(error)
            raise CliError("UPSTREAM_ERROR", message, 6)
        return body


def iter_sse(response: httpx.Response) -> Iterator[tuple[str, str]]:
    """Yield (raw event, answer text) while detecting in-stream API errors."""
    try:
        for line in response.iter_lines():
            raw = f"{line}\n"
            if not line.startswith("data:"):
                yield raw, ""
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                yield raw, ""
                continue
            try:
                event = json.loads(data)
            except json.JSONDecodeError as exc:
                raise CliError("UPSTREAM_ERROR", "无效的 SSE JSON", 6) from exc
            if isinstance(event, dict) and event.get("error"):
                error = event["error"]
                message = error.get("message", "直答流式响应错误") if isinstance(error, dict) else str(error)
                raise CliError("UPSTREAM_ERROR", message, 6)
            text = ""
            try:
                text = event["choices"][0]["delta"].get("content", "") or ""
            except (KeyError, IndexError, TypeError):
                pass
            yield raw, text
    finally:
        response.close()
