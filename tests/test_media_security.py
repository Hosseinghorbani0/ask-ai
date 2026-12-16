import socket

import pytest

from ask_ai import MediaPolicy, download_media
from ask_ai.exceptions import MediaSecurityError
from ask_ai.media import ImageObject, MediaError


@pytest.fixture(autouse=True)
def mock_public_dns(monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))
        ],
    )


def test_media_policy_rejects_insecure_and_unallowlisted_urls():
    policy = MediaPolicy(allowed_hosts={"example.com"})
    with pytest.raises(MediaSecurityError):
        policy.validate_url("http://example.com/image.png")
    with pytest.raises(MediaSecurityError):
        policy.validate_url("https://other.example/image.png")


@pytest.mark.parametrize(
    "url",
    [
        "https://user:password@93.184.216.34/resource",
        "https://127.0.0.1@media.example/resource",
    ],
)
def test_media_policy_rejects_userinfo_urls(url):
    with pytest.raises(MediaSecurityError, match="credentials"):
        MediaPolicy().validate_url(url)


@pytest.mark.parametrize(
    ("url", "resolved_address"),
    [
        ("https://[::ffff:127.0.0.1]/resource", None),
        ("https://2130706433/resource", "127.0.0.1"),
        ("https://0177.0.0.1/resource", "127.0.0.1"),
        ("https://0x7f000001/resource", "127.0.0.1"),
    ],
)
def test_media_policy_rejects_non_public_numeric_ip_spellings(
    monkeypatch, url, resolved_address
):
    if resolved_address is not None:
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda host, port, type: [
                (
                    socket.AF_INET,
                    socket.SOCK_STREAM,
                    6,
                    "",
                    (resolved_address, port),
                )
            ],
        )

    with pytest.raises(MediaSecurityError, match="non-public IP"):
        MediaPolicy().validate_url(url)


@pytest.mark.parametrize(
    ("url", "allowed_hosts"),
    [
        ("https://bücher.example/resource", {"xn--bcher-kva.example"}),
        ("https://xn--bcher-kva.example/resource", {"bücher.example"}),
        ("https://EXAMPLE.COM./resource", {"example.com"}),
    ],
)
def test_media_policy_normalizes_idna_allowlist_hosts(url, allowed_hosts):
    MediaPolicy(allowed_hosts=allowed_hosts).validate_url(url)


def test_media_download_enforces_size_and_mime(monkeypatch):
    class Response:
        headers = {"content-type": "image/png", "content-length": "2"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self):
            return None

        def iter_bytes(self):
            yield b"123456"

    class Client:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, method, url):
            return Response()

    monkeypatch.setattr("httpx.Client", Client)
    with pytest.raises(MediaSecurityError):
        download_media("https://example.com/image.png", MediaPolicy(max_bytes=5))


def test_media_download_rejects_mime_spoofing(monkeypatch):
    class Response:
        status_code = 200
        headers = {"content-type": "image/png", "content-length": "12"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self):
            return None

        def iter_bytes(self):
            yield b"not-an-image"

    class Client:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, method, url):
            return Response()

    monkeypatch.setattr("httpx.Client", Client)
    with pytest.raises(MediaSecurityError, match="conflicts"):
        download_media(
            "https://example.com/image.png",
            MediaPolicy(
                allowed_mime_types={"image/png", "application/octet-stream"},
                max_bytes=100,
            ),
        )


@pytest.mark.parametrize(
    ("content_length", "body", "error"),
    [
        ("100", b"\x89PNG\r\n\x1a\n", "exceeds the configured size limit"),
        ("1", b"\x89PNG\r\n\x1a\n", "does not match"),
        ("-1", b"", "invalid Content-Length"),
        ("unknown", b"", "invalid Content-Length"),
    ],
)
def test_media_download_rejects_mismatched_or_invalid_content_lengths(
    monkeypatch, content_length, body, error
):
    class Response:
        status_code = 200
        headers = {
            "content-type": "image/png",
            "content-length": content_length,
        }

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self):
            return None

        def iter_bytes(self):
            yield body

    class Client:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, method, url):
            return Response()

    monkeypatch.setattr("httpx.Client", Client)
    with pytest.raises(MediaSecurityError, match=error):
        download_media(
            "https://example.com/image.png",
            MediaPolicy(max_bytes=20),
        )


def test_media_from_base64_checks_encoded_length_before_decoding():
    with pytest.raises(MediaError, match="size limit"):
        ImageObject.from_base64("AAAAAA==", max_encoded_length=4)


def test_image_exposes_media_type_used_by_cli_and_examples():
    image = ImageObject(b"\x89PNG\r\n\x1a\n")

    assert image.type == "image"


def test_media_download_rejects_redirects(monkeypatch):
    class Response:
        status_code = 302
        headers = {"location": "https://other.example/image.png"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class Client:
        def __init__(self, **kwargs):
            assert kwargs["follow_redirects"] is False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, method, url):
            return Response()

    monkeypatch.setattr("httpx.Client", Client)
    with pytest.raises(MediaSecurityError, match="redirects are disabled"):
        download_media("https://example.com/image.png")


@pytest.mark.parametrize(
    "address",
    [
        "10.0.0.1",
        "127.0.0.1",
        "169.254.1.1",
        "240.0.0.1",
        "fc00::1",
        "::1",
        "fe80::1",
        "2001:db8::1",
    ],
)
def test_media_policy_rejects_non_public_dns_results(monkeypatch, address):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type: [
            (
                socket.AF_INET6 if ":" in address else socket.AF_INET,
                socket.SOCK_STREAM,
                6,
                "",
                (address, port),
            )
        ],
    )

    with pytest.raises(MediaSecurityError, match="non-public IP"):
        MediaPolicy().validate_url("https://media.example/resource")


def test_media_policy_allows_private_dns_results_when_explicitly_enabled(monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))
        ],
    )

    MediaPolicy(allow_private=True).validate_url("https://localhost/resource")


def test_media_policy_rejects_host_with_any_non_public_dns_answer(monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", port)),
        ],
    )

    with pytest.raises(MediaSecurityError, match="non-public IP"):
        MediaPolicy().validate_url("https://mixed.example/resource")


@pytest.mark.parametrize(
    "changed_address",
    ["127.0.0.1", "10.0.0.1", "::1"],
)
def test_media_download_connects_only_to_the_validated_dns_address(
    monkeypatch, changed_address
):
    import httpcore

    dns_calls = []
    connection_hosts = []
    requested_urls = []

    def resolve(host, port, type):
        dns_calls.append(host)
        address = (
            "93.184.216.34"
            if len(dns_calls) == 1
            else changed_address
        )
        return [
            (
                socket.AF_INET6 if ":" in address else socket.AF_INET,
                socket.SOCK_STREAM,
                6,
                "",
                (address, port),
            )
        ]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    def connect_tcp(self, host, port, **kwargs):
        connection_hosts.append(host)
        return object()

    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", connect_tcp)

    class Response:
        status_code = 200
        headers = {"content-type": "image/png"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self):
            return None

        def iter_bytes(self):
            yield b"\x89PNG\r\n\x1a\n"

    class Client:
        def __init__(self, **kwargs):
            self.backend = kwargs["transport"]._pool._network_backend

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, method, url):
            requested_urls.append(url)
            self.backend.connect_tcp(
                host="media.example",
                port=443,
                timeout=1,
                local_address=None,
                socket_options=None,
            )
            return Response()

    monkeypatch.setattr("httpx.Client", Client)

    assert download_media("https://media.example/image.png") == b"\x89PNG\r\n\x1a\n"
    assert requested_urls == ["https://media.example/image.png"]
    assert connection_hosts == ["93.184.216.34"]
    assert dns_calls == ["media.example"]


def test_http_error_does_not_print_signed_url(monkeypatch):
    import traceback

    import httpx

    def denied(request):
        return httpx.Response(403)

    monkeypatch.setattr(
        "ask_ai.media_security._create_pinned_transport",
        lambda *_: httpx.MockTransport(denied),
    )
    url = "https://media.example/file.png?signature=private-test-value"
    with pytest.raises(MediaSecurityError) as caught:
        download_media(url)
    assert "403" in str(caught.value)
    assert "private-test-value" not in "".join(traceback.format_exception(caught.value))


@pytest.mark.parametrize("expiry", ["queue", "dns", "headers", "body"])
def test_expired_asset_stops_at_next_boundary_and_closes(expiry, monkeypatch):
    from types import SimpleNamespace

    import httpx

    from ask_ai import ProviderTimeoutError
    from ask_ai.media_security import _download_media

    actions = []
    now = 100.0

    def enter(stage):
        nonlocal now
        actions.append(stage)
        if stage == expiry:
            now = 110.0

    class Body(httpx.SyncByteStream):
        def __iter__(self):
            enter("body")
            yield b"first"
            pytest.fail("read past the deadline")

        def close(self):
            actions.append("close")

    def get(request):
        enter("headers")
        return httpx.Response(200, stream=Body())

    def resolve(*args, **kwargs):
        enter("dns")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    monkeypatch.setattr("ask_ai._dispatch.time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr("ask_ai.media_security._create_pinned_transport", lambda *_: httpx.MockTransport(get))
    enter("queue")
    with pytest.raises(ProviderTimeoutError):
        _download_media("https://media.example/test.png", MediaPolicy(), deadline=110)
    stages = ["queue", "dns", "headers", "body"]
    expected = stages[: stages.index(expiry) + 1]
    if expiry in ("headers", "body"):
        expected.append("close")
    assert actions == expected


def test_cancel_in_flight_download_stops_before_next_read(monkeypatch):
    import asyncio
    import threading

    import httpx

    from ask_ai import AdvancedConfig
    from ask_ai.providers.openai_provider import _download_bytes_async

    reads = []
    release = threading.Event()
    closed = threading.Event()

    async def run():
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()

        class Body(httpx.SyncByteStream):
            def __iter__(self):
                reads.append(1)
                loop.call_soon_threadsafe(entered.set)
                if not release.wait(5):
                    raise AssertionError("reader was not released")
                yield b"\x89PNG\r\n\x1a\n"
                reads.append(2)
                yield b"second"

            def close(self):
                closed.set()

        def get(request):
            return httpx.Response(200, stream=Body(), headers={"Content-Type": "image/png"})

        monkeypatch.setattr("ask_ai.media_security._create_pinned_transport", lambda *_: httpx.MockTransport(get))
        task = asyncio.create_task(_download_bytes_async("https://media.example/file.png", AdvancedConfig()))
        try:
            await asyncio.wait_for(entered.wait(), 3)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            release.set()

    asyncio.run(run())
    assert closed.is_set()
    assert reads == [1]
