"""HTTP taşıyıcıları. İstemci (`client.py`) yalnızca `Transport` arayüzünü bilir.

- `HttpxTransport`: üretim; bağlantı havuzu, HTTP/1.1 ve TLS httpx'ten gelir.
- `StdlibTransport`: bağımlılıksız yedek; asyncio soketleriyle HTTP/1.1 (http/https,
  Content-Length, chunked, yönlendirme). httpx kurulu değilse ve testlerde kullanılır.
- `FakeTransport`: birim testleri; her isteği bir Python fonksiyonu yanıtlar.

Hepsi gövde boyutunu sınırlar ve ağ hatalarını `TransportError`a çevirir.

`MOCK_SCRAPER=true` ortam değişkeni (CI ve testler) gerçek taşıyıcıların yalnızca yerel sahte sunuculara
(127.0.0.1, localhost, ::1, *.test, *.localhost) bağlanmasına izin verir; yönlendirme adımları da denetlenir.
"""
import asyncio
import inspect
import os
import ssl
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Protocol
from urllib.parse import urljoin, urlsplit

from .errors import LiveNetworkDisabled, ResponseTooLarge, TransportError

_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def mock_only() -> bool:
    """MOCK_SCRAPER açık mı? Her çağrıda okunur; testler ortamı değiştirebilir."""
    return os.environ.get("MOCK_SCRAPER", "").strip().lower() in ("1", "true", "yes", "on")


def guard_live(url: str) -> None:
    """MOCK_SCRAPER açıkken yerel olmayan adresi reddeder (gerçek sitelere istek atılmaz)."""
    if not mock_only():
        return
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    if host in _LOCAL_HOSTS or host.endswith((".test", ".localhost")):
        return
    raise LiveNetworkDisabled(f"MOCK_SCRAPER=true: gerçek siteye istek engellendi: {url}")


@dataclass
class Response:
    status: int
    text: str = ""
    headers: dict[str, str] = field(default_factory=dict)  # Anahtarlar küçük harf
    url: str = ""

    def header(self, name: str) -> str | None:
        return self.headers.get(name.lower())


class Transport(Protocol):
    async def get(self, url: str, headers: dict[str, str], timeout: float, max_bytes: int,
                  max_redirects: int) -> Response: ...

    async def aclose(self) -> None: ...


def _decode(body: bytes, content_type: str | None) -> str:
    charset = "utf-8"
    for part in (content_type or "").split(";"):
        part = part.strip().lower()
        if part.startswith("charset="):
            charset = part[8:].strip("\"' ") or "utf-8"
    try:
        return body.decode(charset, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


class HttpxTransport:
    """Üretim taşıyıcısı. httpx yalnızca bu sınıf kurulunca içe aktarılır."""

    def __init__(self, **client_kwargs) -> None:
        import httpx  # noqa: PLC0415 - isteğe bağlı bağımlılık

        self._httpx = httpx
        limits = httpx.Limits(max_connections=64, max_keepalive_connections=32)
        hooks = client_kwargs.pop("event_hooks", {}) or {}
        hooks = {**hooks, "request": [*hooks.get("request", []), self._guard_request]}
        self._client = httpx.AsyncClient(follow_redirects=True, limits=limits, event_hooks=hooks, **client_kwargs)

    @staticmethod
    async def _guard_request(request) -> None:  # Yönlendirme adımları dahil her istek
        guard_live(str(request.url))

    async def get(self, url, headers, timeout, max_bytes, max_redirects) -> Response:
        guard_live(url)
        httpx = self._httpx
        try:
            async with self._client.stream("GET", url, headers=headers, timeout=timeout) as response:
                chunks, size = [], 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > max_bytes:
                        raise ResponseTooLarge(f"{size} bayt: {url}")
                    chunks.append(chunk)
                return Response(response.status_code, _decode(b"".join(chunks), response.headers.get("content-type")),
                                {k.lower(): v for k, v in response.headers.items()}, str(response.url))
        except httpx.HTTPError as exc:
            raise TransportError(f"{type(exc).__name__}: {url}") from exc

    async def aclose(self) -> None:
        await self._client.aclose()


class StdlibTransport:
    """Standart kütüphaneyle HTTP/1.1 GET. Her istek yeni bağlantı açar (`Connection: close`)."""

    def __init__(self, ssl_context: ssl.SSLContext | None = None) -> None:
        self._ssl = ssl_context or ssl.create_default_context()

    async def get(self, url, headers, timeout, max_bytes, max_redirects) -> Response:
        for _ in range(max_redirects + 1):
            response = await self._get_once(url, headers, max_bytes)
            location = response.header("location")
            if response.status in (301, 302, 303, 307, 308) and location:
                url = urljoin(url, location)
                continue
            return response
        raise TransportError(f"Çok fazla yönlendirme: {url}")

    async def _get_once(self, url: str, headers: dict[str, str], max_bytes: int) -> Response:
        guard_live(url)
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise TransportError(f"Desteklenmeyen adres: {url}")
        port = parts.port or (443 if parts.scheme == "https" else 80)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        writer = None
        try:
            reader, writer = await asyncio.open_connection(
                parts.hostname, port, ssl=self._ssl if parts.scheme == "https" else None,
                limit=2 ** 16)
            lines = [f"GET {path} HTTP/1.1", f"Host: {parts.netloc}", "Connection: close",
                     "Accept-Encoding: identity"]
            lines += [f"{key}: {value}" for key, value in headers.items()]
            writer.write(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1", errors="replace"))
            await writer.drain()
            status_line = await reader.readline()
            pieces = status_line.decode("latin-1").split(" ", 2)
            if len(pieces) < 2 or not pieces[0].startswith("HTTP/") or not pieces[1].isdigit():
                raise TransportError(f"Bozuk HTTP yanıtı: {url}")
            status = int(pieces[1])
            response_headers: dict[str, str] = {}
            while True:
                line = await reader.readline()
                if line in (b"\r\n", b"\n", b""):
                    break
                name, _, value = line.decode("latin-1").partition(":")
                response_headers[name.strip().lower()] = value.strip()
            body = await self._read_body(reader, response_headers, max_bytes, url)
            return Response(status, _decode(body, response_headers.get("content-type")), response_headers, url)
        except (OSError, asyncio.IncompleteReadError, ValueError, ssl.SSLError) as exc:
            raise TransportError(f"{type(exc).__name__}: {url}") from exc
        finally:
            if writer is not None:
                writer.close()
                try:
                    await writer.wait_closed()
                except (OSError, ssl.SSLError):
                    pass

    @staticmethod
    async def _read_body(reader: asyncio.StreamReader, headers: dict[str, str], max_bytes: int, url: str) -> bytes:
        if "chunked" in headers.get("transfer-encoding", "").lower():
            chunks, size = [], 0
            while True:
                size_line = await reader.readline()
                if not size_line:
                    raise TransportError(f"Chunked gövde yarıda kesildi: {url}")
                length = int(size_line.split(b";")[0].strip() or b"0", 16)
                if length == 0:
                    await reader.readline()
                    return b"".join(chunks)
                size += length
                if size > max_bytes:
                    raise ResponseTooLarge(f"{size} bayt: {url}")
                chunks.append(await reader.readexactly(length))
                await reader.readline()
        if "content-length" in headers:
            length = int(headers["content-length"])
            if length > max_bytes:
                raise ResponseTooLarge(f"{length} bayt: {url}")
            return await reader.readexactly(length)
        body = await reader.read(max_bytes + 1)
        if len(body) > max_bytes:
            raise ResponseTooLarge(f"{len(body)}+ bayt: {url}")
        return body

    async def aclose(self) -> None:
        return None


Handler = Callable[[str, dict], "Response | Awaitable[Response]"]


class FakeTransport:
    """Birim testleri için: `handler(url, headers)` bir `Response` döndürür ya da istisna fırlatır."""

    def __init__(self, handler: Handler) -> None:
        self.handler = handler
        self.calls: list[str] = []

    async def get(self, url, headers, timeout, max_bytes, max_redirects) -> Response:
        self.calls.append(url)
        try:
            result = self.handler(url, headers)
            if inspect.isawaitable(result):
                result = await asyncio.wait_for(result, timeout)
        except asyncio.TimeoutError as exc:
            raise TransportError(f"Zaman aşımı: {url}") from exc
        if len(result.text.encode("utf-8")) > max_bytes:
            raise ResponseTooLarge(url)
        result.url = result.url or url
        return result

    async def aclose(self) -> None:
        return None


def default_transport() -> Transport:
    """httpx kuruluysa onu, değilse standart kütüphane taşıyıcısını döndürür."""
    try:
        return HttpxTransport()
    except ImportError:
        return StdlibTransport()
