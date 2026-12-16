import ipaddress
import socket
from dataclasses import dataclass
from threading import Event
from typing import Optional
from urllib.parse import urlparse

from ._dispatch import check_deadline, remaining
from .exceptions import MediaSecurityError, ProviderTimeoutError
from .media import HeaderInspector


@dataclass(frozen=True)
class MediaPolicy:
    max_bytes: int = 25 * 1024 * 1024
    allowed_mime_types: Optional[set[str]] = None
    allowed_hosts: Optional[set[str]] = None
    timeout: float = 30.0
    allow_private: bool = False

    def _validated_addresses(self, url: str) -> tuple[str, list[str]]:
        try:
            parsed = urlparse(url)
            hostname = parsed.hostname
            port = parsed.port or 443
        except ValueError as error:
            raise MediaSecurityError("Media URL is malformed.") from error
        if parsed.scheme != "https" or not hostname:
            raise MediaSecurityError("Media URLs must use HTTPS and include a hostname.")
        if parsed.username is not None or parsed.password is not None:
            raise MediaSecurityError("Media URLs must not contain embedded credentials.")
        hostname = _normalize_hostname(hostname)
        if self.allowed_hosts is not None:
            allowed_hosts = {_normalize_hostname(host) for host in self.allowed_hosts}
            if hostname not in allowed_hosts:
                raise MediaSecurityError(f"Media host is not allowlisted: {hostname}")
        try:
            addresses = [ipaddress.ip_address(hostname)]
        except ValueError:
            try:
                address_info = socket.getaddrinfo(
                    hostname, port, type=socket.SOCK_STREAM
                )
            except OSError as error:
                raise MediaSecurityError(
                    f"Unable to resolve media host: {hostname}"
                ) from error
            addresses = []
            for result in address_info:
                host = result[4][0]
                if not isinstance(host, str):
                    raise MediaSecurityError("Media host returned an invalid address.")
                addresses.append(ipaddress.ip_address(host.split("%", 1)[0]))
        if not addresses:
            raise MediaSecurityError(f"Media host resolved to no addresses: {hostname}")
        if not self.allow_private:
            for address in addresses:
                if (
                    address.is_private
                    or address.is_loopback
                    or address.is_link_local
                    or address.is_reserved
                    or address.is_multicast
                    or address.is_unspecified
                    or not address.is_global
                ):
                    raise MediaSecurityError(
                        f"Media host resolves to a non-public IP address: {address}"
                    )
        return hostname, [str(address) for address in addresses]

    def validate_url(self, url: str) -> None:
        self._validated_addresses(url)

    def validate_mime(self, mime_type: str) -> None:
        if self.allowed_mime_types and mime_type not in self.allowed_mime_types:
            raise MediaSecurityError(f"Media MIME type is not allowed: {mime_type}")


def download_media(url: str, policy: Optional[MediaPolicy] = None) -> bytes:
    """Stream media bytes with URL, MIME, size, and timeout validation."""
    return _download_media(url, policy or MediaPolicy(), deadline=None)


def _download_media(
    url: str, policy: MediaPolicy, *, deadline: Optional[float], cancelled: Optional[Event] = None
) -> bytes:
    def check_active() -> None:
        if cancelled is not None and cancelled.is_set():
            raise MediaSecurityError("Media download cancelled.")
        check_deadline(deadline)

    # The worker may have been queued after the provider returned a URL.
    check_active()
    hostname, addresses = policy._validated_addresses(url)
    check_active()
    try:
        import httpx
    except ImportError as error:
        raise MediaSecurityError("httpx is required for secure media downloads.") from error

    try:
        transport = _create_pinned_transport(httpx, hostname, addresses)
        timeout = policy.timeout if deadline is None else min(policy.timeout, remaining(deadline))
        with httpx.Client(
            timeout=timeout,
            follow_redirects=False,
            transport=transport,
        ) as client:
            check_active()
            with client.stream("GET", url) as response:
                check_active()
                if 300 <= response.status_code < 400:
                    raise MediaSecurityError(
                        "Media redirects are disabled; use a final HTTPS URL on an allowlisted host."
                    )
                response.raise_for_status()
                content_type = response.headers.get("content-type", "").split(";", 1)[0].strip()
                policy.validate_mime(content_type)
                length = response.headers.get("content-length")
                content_length = None
                if length is not None:
                    try:
                        content_length = int(length)
                    except (TypeError, ValueError) as error:
                        raise MediaSecurityError(
                            "Media response has an invalid Content-Length."
                        ) from error
                    if content_length < 0:
                        raise MediaSecurityError(
                            "Media response has an invalid Content-Length."
                        )
                    if content_length > policy.max_bytes:
                        raise MediaSecurityError(
                            "Media payload exceeds the configured size limit."
                        )
                chunks = []
                total = 0
                for chunk in response.iter_bytes():
                    check_active()
                    total += len(chunk)
                    if total > policy.max_bytes:
                        raise MediaSecurityError("Media payload exceeds the configured size limit.")
                    chunks.append(chunk)
                check_active()
                content_encoding = response.headers.get(
                    "content-encoding", "identity"
                ).lower()
                if (
                    content_length is not None
                    and content_encoding in {"", "identity"}
                    and content_length != total
                ):
                    raise MediaSecurityError(
                        "Media Content-Length does not match the streamed payload size."
                    )
                data = b"".join(chunks)
                _, _, detected_mime = HeaderInspector.detect_type(data)
                if policy.allowed_mime_types and detected_mime not in policy.allowed_mime_types:
                    raise MediaSecurityError(
                        f"Detected media MIME type is not allowed: {detected_mime}"
                    )
                if content_type and detected_mime != content_type:
                    raise MediaSecurityError(
                        f"Media MIME header {content_type!r} conflicts with detected type {detected_mime!r}."
                    )
                return data
    except (MediaSecurityError, ProviderTimeoutError):
        raise
    except Exception as error:
        # HTTP exception messages and chained tracebacks can contain signed URLs.
        status = getattr(getattr(error, "response", None), "status_code", None)
        detail = f"HTTP {status}" if isinstance(status, int) else type(error).__name__
        raise MediaSecurityError(f"Secure media download failed ({detail}).") from None


def _normalize_hostname(hostname: str) -> str:
    try:
        return hostname.encode("idna").decode("ascii").lower().rstrip(".")
    except UnicodeError as error:
        raise MediaSecurityError("Media URL contains an invalid hostname.") from error


def _create_pinned_transport(httpx, hostname: str, addresses: list[str]):
    import httpcore

    normalized_hostname = hostname.encode("idna").decode("ascii").lower().rstrip(".")

    class PinnedNetworkBackend(httpcore.SyncBackend):
        def connect_tcp(
            self,
            host,
            port,
            timeout=None,
            local_address=None,
            socket_options=None,
        ):
            if host.lower().rstrip(".") != normalized_hostname:
                raise httpcore.ConnectError(
                    "Media transport attempted to connect to an unvalidated host."
                )

            last_error = None
            for address in addresses:
                try:
                    return super().connect_tcp(
                        address,
                        port,
                        timeout=timeout,
                        local_address=local_address,
                        socket_options=socket_options,
                    )
                except (httpcore.ConnectError, httpcore.ConnectTimeout) as error:
                    last_error = error
            if last_error is None:
                raise httpcore.ConnectError("No validated media addresses available.")
            raise last_error

    transport = httpx.HTTPTransport()
    transport._pool._network_backend = PinnedNetworkBackend()
    return transport
