"""Minimal client for the HTTP interface of a local Ollama server."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

from filetag.worker.errors import WorkerError

URL_ENV = "FILETAG_OLLAMA_URL"
DEFAULT_URL = "http://127.0.0.1:11434"
TIMEOUT_S = 900.0


class OllamaClient:
    """Talks JSON to Ollama; no other program or library is needed.

    Attributes:
        url: Server address without trailing slash.
        timeout: Timeout of one request in seconds.
    """

    def __init__(self, url: str | None = None, timeout: float = TIMEOUT_S,
                 environ: Mapping[str, str] | None = None):
        """Choose the server.

        Args:
            url: Server address; default ``$FILETAG_OLLAMA_URL`` or the local port.
            timeout: Timeout of one request in seconds.
            environ: Environment; default ``os.environ``.

        Raises:
            WorkerError: The address is not an HTTP address.
        """
        env = os.environ if environ is None else environ
        self.url = (url or env.get(URL_ENV) or DEFAULT_URL).rstrip("/")
        if urlsplit(self.url).scheme not in ("http", "https"):
            raise WorkerError(f"not an HTTP address: {self.url}")
        self.timeout = timeout

    def _request(self, path: str, payload: dict[str, Any] | None, method: str | None) -> urllib.request.Request:
        """Build one request.

        Args:
            path: API path.
            payload: JSON body; None sends no body.
            method: HTTP method; None chooses GET without and POST with a body.

        Returns:
            The request.
        """
        data = None if payload is None else json.dumps(payload).encode()
        return urllib.request.Request(self.url + path, data=data, method=method,
                                      headers={"Content-Type": "application/json"})

    def call(self, path: str, payload: dict[str, Any] | None = None,
             method: str | None = None) -> dict[str, Any]:
        """Send one request.

        Args:
            path: API path.
            payload: JSON body; None sends a GET request.
            method: HTTP method when not GET/POST (``DELETE``).

        Returns:
            The decoded answer; an empty answer gives an empty dict.

        Raises:
            WorkerError: The server is unreachable or reports an error.
        """
        request = self._request(path, payload, method)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as reply:  # nosec B310
                body = reply.read()
                answer: dict[str, Any] = json.loads(body) if body.strip() else {}
                return answer
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:300]
            exc.close()
            raise WorkerError(f"Ollama answered {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            raise WorkerError(f"Ollama not usable at {self.url}: {exc}") from exc

    def stream(self, path: str, payload: dict[str, Any],
               receive: Callable[[dict[str, Any]], None]) -> None:
        """Send one request whose answer is a stream of JSON lines.

        Args:
            path: API path.
            payload: JSON body.
            receive: Called with every decoded line.

        Raises:
            WorkerError: The server is unreachable, reports an error or sends
                a line with ``error``.
        """
        request = self._request(path, payload, None)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as reply:  # nosec B310
                for raw in reply:
                    if not raw.strip():
                        continue
                    line: dict[str, Any] = json.loads(raw)
                    if "error" in line:
                        raise WorkerError(f"Ollama: {line['error']}")
                    receive(line)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:300]
            exc.close()
            raise WorkerError(f"Ollama answered {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            raise WorkerError(f"Ollama not usable at {self.url}: {exc}") from exc

    def capabilities(self, model: str) -> list[str]:
        """Read what a model can do.

        Args:
            model: Model name.

        Returns:
            Capability names such as ``vision`` and ``thinking``.
        """
        return list(self.call("/api/show", {"model": model}).get("capabilities", []))

    def models(self) -> list[dict[str, Any]]:
        """List the installed models.

        Returns:
            Name, size in bytes, short id and capabilities of every model.
        """
        return [{"name": item.get("name", ""), "size": item.get("size", 0),
                 "id": str(item.get("digest", ""))[:12],
                 "capabilities": self.capabilities(item.get("name", ""))}
                for item in self.call("/api/tags").get("models", [])]

    def show(self, model: str) -> dict[str, Any]:
        """Describe one model.

        Args:
            model: Model name.

        Returns:
            Name, capabilities, details (family, parameter size,
            quantisation) and the context length when Ollama reports it.
        """
        answer = self.call("/api/show", {"model": model})
        info = answer.get("model_info", {}) or {}
        context = next((value for key, value in info.items() if key.endswith(".context_length")), None)
        return {"name": model, "capabilities": list(answer.get("capabilities", [])),
                "details": dict(answer.get("details", {}) or {}), "context_length": context}

    def pull(self, model: str, receive: Callable[[dict[str, Any]], None]) -> None:
        """Download a model; progress lines go to ``receive``.

        Args:
            model: Model name.
            receive: Called with every status line (``status``, ``total``,
                ``completed``).
        """
        self.stream("/api/pull", {"model": model}, receive)

    def delete(self, model: str) -> None:
        """Remove a model from the server.

        Args:
            model: Model name.
        """
        self.call("/api/delete", {"model": model}, method="DELETE")

    def running(self) -> list[dict[str, Any]]:
        """List the loaded models and their share in GPU memory.

        Returns:
            Name, size in bytes, bytes in GPU memory and the GPU share in
            percent of every loaded model.
        """
        loaded = []
        for item in self.call("/api/ps").get("models", []):
            size, vram = int(item.get("size", 0)), int(item.get("size_vram", 0))
            loaded.append({"name": item.get("name", ""), "size": size, "size_vram": vram,
                           "gpu_percent": round(100 * vram / size) if size else 0})
        return loaded

    def generate(self, model: str, prompt: str, options: dict[str, int | float],
                 image: str | None = None, think: bool | None = None,
                 schema: dict[str, Any] | None = None) -> dict[str, Any]:
        """Generate text without streaming.

        Args:
            model: Model name.
            prompt: Instruction.
            options: Model options such as ``num_predict``.
            image: Base64 encoded image, if any.
            think: Thinking switch; None leaves it out.
            schema: JSON schema the answer must follow, if any.

        Returns:
            The decoded answer of the server.
        """
        payload: dict[str, Any] = {"model": model, "prompt": prompt, "stream": False,
                                   "keep_alive": "5m", "options": options}
        if image is not None:
            payload["images"] = [image]
        if think is not None:
            payload["think"] = think
        if schema is not None:
            payload["format"] = schema
        return self.call("/api/generate", payload)
