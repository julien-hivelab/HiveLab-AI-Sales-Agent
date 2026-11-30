import http.client
import ipaddress
import socket
import ssl
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

USER_AGENT = "HiveLabEnrichmentBot/1.0"
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
BLOCKED_METADATA_HOSTS = {
    "metadata",
    "metadata.google.internal",
    "metadata.azure.internal",
    "instance-data",
    "metadata.tencentyun.com",
}
BLOCKED_METADATA_IPS = {
    ipaddress.ip_address("100.100.100.200"),
    ipaddress.ip_address("168.63.129.16"),
}
READ_CHUNK_SIZE = 64 * 1024


class WebsiteFetchError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retry_after: str | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after
        self.retryable = (
            retryable
            or status_code == 429
            or (status_code is not None and status_code >= 500)
        )


class UnsafeWebsiteUrl(WebsiteFetchError):
    pass


class RobotsDisallowed(WebsiteFetchError):
    pass


@dataclass(frozen=True)
class HttpPageResponse:
    url: str
    status_code: int
    headers: dict[str, str]
    body: bytes
    redirects: int = 0


class SafeWebsiteHttpClient:
    def __init__(
        self,
        *,
        connect_timeout: float,
        read_timeout: float,
        max_response_bytes: int,
        max_decompressed_bytes: int,
        max_redirects: int,
        user_agent: str = USER_AGENT,
        resolver: Callable[[str, int], list[str]] | None = None,
        connection_factory: Callable[
            [str, int, str, float, float], http.client.HTTPSConnection
        ]
        | None = None,
    ) -> None:
        if connect_timeout <= 0 or read_timeout <= 0:
            raise ValueError("Connection and read timeouts must be positive.")
        if max_response_bytes < 1 or max_decompressed_bytes < 1:
            raise ValueError("Response size limits must be positive.")
        if max_redirects < 0:
            raise ValueError("max_redirects must not be negative.")
        if not user_agent.strip() or "\r" in user_agent or "\n" in user_agent:
            raise ValueError("A valid explicit User-Agent is required.")

        self.connect_timeout = connect_timeout
        self.read_timeout = read_timeout
        self.max_response_bytes = max_response_bytes
        self.max_decompressed_bytes = max_decompressed_bytes
        self.max_redirects = max_redirects
        self.user_agent = user_agent
        self._resolver = resolver or _resolve_addresses
        self._connection_factory = connection_factory or _pinned_connection
        self.requests_made = 0

    def get(
        self,
        url: str,
        *,
        authorize_url: Callable[[str], bool] | None = None,
        request_budget_callback: Callable[[], None] | None = None,
    ) -> HttpPageResponse:
        current_url = _normalize_https_url(url, upgrade_http=True)
        initial_parts = urlsplit(current_url)
        initial_host = initial_parts.hostname or ""
        initial_port = initial_parts.port if initial_parts.port is not None else 443

        for redirect_count in range(self.max_redirects + 1):
            current_url = _normalize_https_url(current_url, upgrade_http=False)
            parts = urlsplit(current_url)
            host = parts.hostname or ""
            port = parts.port if parts.port is not None else 443
            if not _same_site(initial_host, initial_port, host, port):
                raise UnsafeWebsiteUrl("Cross-site redirects are not allowed.")
            if authorize_url is not None and not authorize_url(current_url):
                raise RobotsDisallowed("robots.txt disallows this URL.")

            addresses = self._resolve_public_addresses(host, port)
            response = self._request(
                host=host,
                port=port,
                addresses=addresses,
                path=_request_target(parts),
                url=current_url,
                request_budget_callback=request_budget_callback,
            )
            if response.status_code not in REDIRECT_STATUSES:
                return HttpPageResponse(
                    url=current_url,
                    status_code=response.status_code,
                    headers=response.headers,
                    body=response.body,
                    redirects=redirect_count,
                )

            location = response.headers.get("location")
            if not location:
                raise WebsiteFetchError(
                    "Redirect response did not include a Location header.",
                    status_code=response.status_code,
                )
            if redirect_count >= self.max_redirects:
                raise WebsiteFetchError("Maximum redirect count exceeded.")
            current_url = urljoin(current_url, location)

        raise WebsiteFetchError("Maximum redirect count exceeded.")

    def _resolve_public_addresses(self, host: str, port: int) -> list[str]:
        normalized_host = host.casefold().rstrip(".")
        if normalized_host in BLOCKED_METADATA_HOSTS | {
            "localhost"
        } or normalized_host.endswith((".localhost", ".local", ".internal")):
            raise UnsafeWebsiteUrl("Local and metadata hostnames are blocked.")

        try:
            literal_address = ipaddress.ip_address(normalized_host)
        except ValueError:
            try:
                addresses = self._resolver(normalized_host, port)
            except (OSError, socket.gaierror) as exc:
                raise WebsiteFetchError(
                    f"DNS resolution failed for {normalized_host!r}.",
                    retryable=True,
                ) from exc
        else:
            addresses = [str(literal_address)]

        if not addresses:
            raise WebsiteFetchError(
                f"No DNS addresses for {normalized_host!r}.",
                retryable=True,
            )

        validated = []
        for value in dict.fromkeys(addresses):
            try:
                address = ipaddress.ip_address(value)
            except ValueError as exc:
                raise WebsiteFetchError("DNS returned an invalid IP address.") from exc
            mapped_address = (
                address.ipv4_mapped
                if isinstance(address, ipaddress.IPv6Address)
                else None
            )
            effective_address = mapped_address or address
            if (
                not effective_address.is_global
                or effective_address in BLOCKED_METADATA_IPS
            ):
                raise UnsafeWebsiteUrl(
                    f"Non-public IP address blocked for {normalized_host!r}."
                )
            validated.append(str(address))
        return validated

    def _request(
        self,
        *,
        host: str,
        port: int,
        addresses: list[str],
        path: str,
        url: str,
        request_budget_callback: Callable[[], None] | None,
    ) -> HttpPageResponse:
        last_error: OSError | ssl.SSLError | http.client.HTTPException | None = None
        for address in addresses:
            connection = None
            try:
                if request_budget_callback is not None:
                    request_budget_callback()
                self.requests_made += 1
                connection = self._connection_factory(
                    host,
                    port,
                    address,
                    self.connect_timeout,
                    self.read_timeout,
                )
                connection.request(
                    "GET",
                    path,
                    headers={
                        "User-Agent": self.user_agent,
                        "Accept": "text/html,application/xhtml+xml",
                        "Accept-Encoding": "gzip, deflate",
                        "Connection": "close",
                    },
                )
                response = connection.getresponse()
                headers = {
                    name.casefold(): value for name, value in response.getheaders()
                }
                if response.status != 200:
                    return HttpPageResponse(
                        url=url,
                        status_code=response.status,
                        headers=headers,
                        body=b"",
                    )
                body = self._read_body(response, headers)
                return HttpPageResponse(
                    url=url,
                    status_code=response.status,
                    headers=headers,
                    body=body,
                )
            except WebsiteFetchError:
                raise
            except (OSError, ssl.SSLError, http.client.HTTPException) as exc:
                last_error = exc
            finally:
                if connection is not None:
                    connection.close()

        raise WebsiteFetchError(
            "HTTP request failed: "
            f"{type(last_error).__name__ if last_error else 'unknown'}.",
            retryable=True,
        ) from last_error

    def _read_body(
        self, response: http.client.HTTPResponse, headers: dict[str, str]
    ) -> bytes:
        content_length = headers.get("content-length")
        if content_length:
            try:
                parsed_length = int(content_length)
                if parsed_length < 0:
                    raise ValueError("Content-Length must not be negative.")
                if parsed_length > self.max_response_bytes:
                    raise WebsiteFetchError("Compressed response size limit exceeded.")
            except ValueError as exc:
                raise WebsiteFetchError(
                    "Invalid Content-Length response header."
                ) from exc

        compressed = bytearray()
        while True:
            chunk = response.read(READ_CHUNK_SIZE)
            if not chunk:
                break
            compressed.extend(chunk)
            if len(compressed) > self.max_response_bytes:
                raise WebsiteFetchError("Compressed response size limit exceeded.")

        encoding = headers.get("content-encoding", "identity").strip().casefold()
        if encoding in {"", "identity"}:
            if len(compressed) > self.max_decompressed_bytes:
                raise WebsiteFetchError("Decompressed response size limit exceeded.")
            return bytes(compressed)
        if encoding not in {"gzip", "deflate"}:
            raise WebsiteFetchError(f"Unsupported content encoding: {encoding!r}.")

        window_bits = 16 + zlib.MAX_WBITS if encoding == "gzip" else zlib.MAX_WBITS
        decompressor = zlib.decompressobj(window_bits)
        decompressed = bytearray()
        try:
            for offset in range(0, len(compressed), READ_CHUNK_SIZE):
                remaining = self.max_decompressed_bytes - len(decompressed)
                part = decompressor.decompress(
                    compressed[offset : offset + READ_CHUNK_SIZE],
                    remaining + 1,
                )
                decompressed.extend(part)
                if (
                    len(decompressed) > self.max_decompressed_bytes
                    or decompressor.unconsumed_tail
                ):
                    raise WebsiteFetchError(
                        "Decompressed response size limit exceeded."
                    )
            remaining = self.max_decompressed_bytes - len(decompressed)
            decompressed.extend(decompressor.flush(remaining + 1))
        except zlib.error as exc:
            raise WebsiteFetchError("Invalid compressed HTTP response.") from exc
        if len(decompressed) > self.max_decompressed_bytes:
            raise WebsiteFetchError("Decompressed response size limit exceeded.")
        if not decompressor.eof:
            raise WebsiteFetchError("Truncated compressed HTTP response.")
        return bytes(decompressed)


class RobotsPolicy:
    def __init__(
        self,
        client: SafeWebsiteHttpClient,
        *,
        request_budget_callback: Callable[[], None] | None = None,
    ) -> None:
        self.client = client
        self.request_budget_callback = request_budget_callback
        self._policies: dict[tuple[str, int], RobotFileParser | None] = {}
        self.requests_made = 0
        self.responses: list[dict[str, object]] = []

    def allows(self, url: str) -> bool:
        normalized_url = _normalize_https_url(url, upgrade_http=True)
        parts = urlsplit(normalized_url)
        host = parts.hostname or ""
        port = parts.port if parts.port is not None else 443
        key = (host.casefold(), port)
        if key not in self._policies:
            self._policies[key] = self._load_policy(normalized_url, host)
        parser = self._policies[key]
        return parser is not None and parser.can_fetch(
            self.client.user_agent,
            normalized_url,
        )

    def _load_policy(self, page_url: str, host: str) -> RobotFileParser | None:
        parts = urlsplit(page_url)
        robots_url = urlunsplit((parts.scheme, parts.netloc, "/robots.txt", "", ""))
        self.requests_made += 1
        try:
            if self.request_budget_callback is None:
                response = self.client.get(robots_url)
            else:
                response = self.client.get(
                    robots_url,
                    request_budget_callback=self.request_budget_callback,
                )
        except WebsiteFetchError as exc:
            self.responses.append(
                {
                    "url": robots_url,
                    "http_status": exc.status_code or "fetch_error",
                    "redirects": 0,
                }
            )
            if exc.retryable:
                raise
            return None
        self.responses.append(
            {
                "url": robots_url,
                "http_status": response.status_code,
                "redirects": response.redirects,
            }
        )
        if response.status_code == 404:
            return _allow_all_robots(robots_url)
        if response.status_code == 429 or response.status_code >= 500:
            raise WebsiteFetchError(
                f"robots.txt returned HTTP {response.status_code}.",
                status_code=response.status_code,
                retry_after=response.headers.get("retry-after"),
            )
        if response.status_code != 200:
            return None

        parser = RobotFileParser()
        parser.set_url(robots_url)
        try:
            parser.parse(response.body.decode("utf-8", errors="replace").splitlines())
        except (UnicodeError, ValueError):
            return None
        return parser


def _allow_all_robots(url: str) -> RobotFileParser:
    parser = RobotFileParser()
    parser.set_url(url)
    parser.parse([])
    return parser


def _normalize_https_url(url: str, *, upgrade_http: bool) -> str:
    if any(ord(character) < 32 or ord(character) == 127 for character in url):
        raise UnsafeWebsiteUrl("Control characters are not allowed in URLs.")
    try:
        parts = urlsplit(url.strip())
        original_scheme = parts.scheme.casefold()
        scheme = original_scheme
        if scheme == "http" and upgrade_http:
            scheme = "https"
        if scheme != "https":
            raise UnsafeWebsiteUrl("Only HTTPS URLs are allowed; HTTP is not followed.")
        if parts.username is not None or parts.password is not None:
            raise UnsafeWebsiteUrl("URLs containing credentials are not allowed.")
        host = parts.hostname
        if not host:
            raise UnsafeWebsiteUrl("URL must include a hostname.")
        host = host.encode("idna").decode("ascii").casefold().rstrip(".")
        port = parts.port
        if port is None or (original_scheme == "http" and port == 80):
            port = 443
        if not 1 <= port <= 65535:
            raise UnsafeWebsiteUrl("URL port is outside the valid range.")
    except (UnicodeError, ValueError) as exc:
        if isinstance(exc, UnsafeWebsiteUrl):
            raise
        raise UnsafeWebsiteUrl("Invalid website URL.") from exc

    host_for_netloc = f"[{host}]" if ":" in host else host
    netloc = host_for_netloc if port == 443 else f"{host_for_netloc}:{port}"
    normalized = urlunsplit((scheme, netloc, parts.path or "/", "", ""))
    if len(normalized) > 1000:
        raise UnsafeWebsiteUrl("URL exceeds the supported length.")
    return normalized


def _same_site(first_host: str, first_port: int, host: str, port: int) -> bool:
    def aliases(value: str) -> str:
        return value[4:] if value.startswith("www.") else value

    return (
        aliases(first_host.casefold()) == aliases(host.casefold())
        and first_port == port
    )


def _request_target(parts) -> str:
    target = parts.path or "/"
    if parts.query:
        target = f"{target}?{parts.query}"
    return target


def _resolve_addresses(host: str, port: int) -> list[str]:
    records = socket.getaddrinfo(
        host,
        port,
        family=socket.AF_UNSPEC,
        type=socket.SOCK_STREAM,
        proto=socket.IPPROTO_TCP,
    )
    return list(dict.fromkeys(record[4][0] for record in records))


def _pinned_connection(
    host: str,
    port: int,
    address: str,
    connect_timeout: float,
    read_timeout: float,
) -> http.client.HTTPSConnection:
    return _PinnedHTTPSConnection(
        host,
        port,
        address,
        connect_timeout=connect_timeout,
        read_timeout=read_timeout,
    )


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(
        self,
        host: str,
        port: int,
        address: str,
        *,
        connect_timeout: float,
        read_timeout: float,
    ) -> None:
        self._pinned_address = ipaddress.ip_address(address)
        self._connect_timeout = connect_timeout
        self._read_timeout = read_timeout
        context = ssl.create_default_context()
        super().__init__(host, port=port, timeout=connect_timeout, context=context)

    def connect(self) -> None:
        sock = socket.create_connection(
            (str(self._pinned_address), self.port),
            timeout=self._connect_timeout,
            source_address=self.source_address,
        )
        peer = ipaddress.ip_address(sock.getpeername()[0])
        if peer != self._pinned_address:
            sock.close()
            raise UnsafeWebsiteUrl("Connected peer did not match the validated IP.")
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
            self.sock.settimeout(self._read_timeout)
        except (OSError, ssl.SSLError):
            sock.close()
            raise
