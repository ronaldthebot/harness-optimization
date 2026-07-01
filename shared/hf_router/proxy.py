"""Local OpenAI-compatible proxy that logs HF router token usage.

The proxy is intentionally transport-only: it forwards requests unchanged except
for ensuring streamed chat-completion requests ask the HF router to include usage
chunks. It does not alter prompts, tools, messages, or model outputs.
"""

from __future__ import annotations

import json
import logging
import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import httpx

from hf_router.config import HF_ROUTER_BASE_URL, billing_headers, resolve_hf_token

logger = logging.getLogger(__name__)


class UsageProxyServer(ThreadingHTTPServer):
    """HTTP server carrying proxy configuration and a thread-safe usage log."""

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        log_path: Path,
        api_key: str | None,
        bill_to: str | None,
        target_base_url: str = HF_ROUTER_BASE_URL,
    ) -> None:
        super().__init__(server_address, UsageProxyHandler)
        self.log_path = log_path
        self.api_key = resolve_hf_token(api_key)
        self.bill_to = bill_to
        self.target_base_url = target_base_url.rstrip("/") + "/"
        self.log_lock = threading.Lock()

    def log_usage(self, record: dict[str, Any]) -> None:
        """Append one JSON usage/error record."""
        record["logged_at"] = datetime.now(timezone.utc).isoformat()
        line = json.dumps(record, ensure_ascii=False)
        with self.log_lock:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(line + "\n")


class UsageProxyHandler(BaseHTTPRequestHandler):
    """Forward OpenAI-compatible requests to the HF router and log usage."""

    server: UsageProxyServer

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        logger.debug("HF usage proxy: " + format, *args)

    def do_GET(self) -> None:
        self._forward()

    def do_POST(self) -> None:
        self._forward()

    def _forward(self) -> None:
        method = self.command
        request_body = self._read_body()
        request_json = _decode_json(request_body)
        model = request_json["model"] if isinstance(request_json, dict) and "model" in request_json else None
        stream = bool(request_json["stream"]) if isinstance(request_json, dict) and "stream" in request_json else False

        if isinstance(request_json, dict) and self.path.endswith("/chat/completions") and stream:
            stream_options = request_json["stream_options"] if "stream_options" in request_json else {}
            if not isinstance(stream_options, dict):
                stream_options = {}
            stream_options["include_usage"] = True
            request_json["stream_options"] = stream_options
            request_body = json.dumps(request_json).encode("utf-8")

        target_url = urljoin(self.server.target_base_url, self.path.lstrip("/").removeprefix("v1/"))
        headers = self._forward_headers()
        try:
            if stream:
                self._forward_stream(method, target_url, headers, request_body, model)
            else:
                self._forward_buffered(method, target_url, headers, request_body, model)
        except (BrokenPipeError, ConnectionResetError, socket.timeout) as exc:
            self.server.log_usage(
                {
                    "path": self.path,
                    "method": method,
                    "model": model,
                    "stream": stream,
                    "client_disconnected": True,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
        except Exception as exc:  # noqa: BLE001 -- proxy errors must be visible to callers
            self.server.log_usage(
                {
                    "path": self.path,
                    "method": method,
                    "model": model,
                    "stream": stream,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
            self.send_response(502)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"error": f"HF usage proxy error: {exc}"}).encode("utf-8"))

    def _read_body(self) -> bytes:
        length = int(self.headers.get("content-length") or 0)
        return self.rfile.read(length) if length else b""

    def _forward_headers(self) -> dict[str, str]:
        headers: dict[str, str] = {
            "authorization": self.headers.get("authorization") or f"Bearer {self.server.api_key}",
            "content-type": self.headers.get("content-type") or "application/json",
        }
        billed = billing_headers(self.server.bill_to)
        if billed:
            headers.update({k.lower(): v for k, v in billed.items()})
        elif self.headers.get("x-hf-bill-to"):
            headers["x-hf-bill-to"] = self.headers["x-hf-bill-to"]
        return headers

    def _forward_buffered(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes,
        model: str | None,
    ) -> None:
        with httpx.Client(timeout=None) as client:
            response = client.request(method, url, headers=headers, content=body)
        raw = response.content
        usage = _extract_usage_from_json_bytes(raw)
        self.server.log_usage(_usage_record(self.path, method, model, False, response.status_code, usage))
        self.send_response(response.status_code)
        self._copy_response_headers(response)
        self.end_headers()
        self.wfile.write(raw)

    def _forward_stream(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes,
        model: str | None,
    ) -> None:
        usage: dict[str, Any] | None = None
        status_code = 0
        with httpx.Client(timeout=None) as client:
            with client.stream(method, url, headers=headers, content=body) as response:
                status_code = response.status_code
                self.send_response(response.status_code)
                self._copy_response_headers(response)
                self.end_headers()
                for line in response.iter_lines():
                    payload = (line + "\n").encode("utf-8")
                    self.wfile.write(payload)
                    self.wfile.flush()
                    parsed = _usage_from_sse_line(line)
                    if parsed is not None:
                        usage = parsed
        self.server.log_usage(_usage_record(self.path, method, model, True, status_code, usage))

    def _copy_response_headers(self, response: httpx.Response) -> None:
        excluded = {"content-length", "content-encoding", "transfer-encoding", "connection"}
        for key, value in response.headers.items():
            if key.lower() not in excluded:
                self.send_header(key, value)


@contextmanager
def start_usage_proxy(
    *,
    log_path: Path,
    api_key: str | None = None,
    bill_to: str | None = None,
    target_base_url: str = HF_ROUTER_BASE_URL,
) -> Iterator[str]:
    """Start a local usage proxy and yield its OpenAI-compatible ``/v1`` URL."""
    server = UsageProxyServer(
        ("127.0.0.1", 0),
        log_path=log_path,
        api_key=api_key,
        bill_to=bill_to,
        target_base_url=target_base_url,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        yield f"http://{host}:{port}/v1"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def summarize_usage(log_path: Path) -> dict[str, int]:
    """Sum token usage records written by the proxy."""
    input_tokens = 0
    output_tokens = 0
    total_tokens = 0
    records = 0
    if not log_path.exists():
        return {
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "usage_records": 0,
        }
    for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        usage = record["usage"] if "usage" in record and isinstance(record["usage"], dict) else {}
        prompt = int(usage["prompt_tokens"]) if "prompt_tokens" in usage and usage["prompt_tokens"] is not None else 0
        completion = (
            int(usage["completion_tokens"])
            if "completion_tokens" in usage and usage["completion_tokens"] is not None
            else 0
        )
        total = int(usage["total_tokens"]) if "total_tokens" in usage and usage["total_tokens"] is not None else 0
        input_tokens += prompt
        output_tokens += completion
        total_tokens += total or prompt + completion
        if usage:
            records += 1
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        "usage_records": records,
    }


def _decode_json(body: bytes) -> Any:
    try:
        return json.loads(body.decode("utf-8")) if body else None
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


def _extract_usage_from_json_bytes(raw: bytes) -> dict[str, Any] | None:
    data = _decode_json(raw)
    if isinstance(data, dict) and isinstance(data.get("usage"), dict):
        return data["usage"]
    return None


def _usage_from_sse_line(line: str) -> dict[str, Any] | None:
    if not line.startswith("data:"):
        return None
    data = line.removeprefix("data:").strip()
    if not data or data == "[DONE]":
        return None
    try:
        chunk = json.loads(data)
    except json.JSONDecodeError:
        return None
    usage = chunk["usage"] if isinstance(chunk, dict) and isinstance(chunk.get("usage"), dict) else None
    return usage


def _usage_record(
    path: str,
    method: str,
    model: str | None,
    stream: bool,
    status_code: int,
    usage: dict[str, Any] | None,
) -> dict[str, Any]:
    return {
        "path": path,
        "method": method,
        "model": model,
        "stream": stream,
        "status_code": status_code,
        "usage": usage or {},
    }
