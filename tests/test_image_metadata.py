"""Small header fixtures and an independent encoder for metadata interoperability."""

import struct
from binascii import crc32
from io import BytesIO

import pytest

from ask_ai import ImageObject
from ask_ai.media import ImageHeaderParser


def png(w=37, h=19, name=b"IHDR"):
    header = name + struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n\0\0\0\r" + header + struct.pack(">I", crc32(header))


def gif(w=37, h=19):
    return b"GIF89a" + struct.pack("<HHBBB", w, h, 0, 0, 0)


def bmp(w=37, h=19, size=40):
    base = b"BM" + bytes(12) + struct.pack("<I", size)
    if size == 12:
        return base + struct.pack("<HHHH", w, h, 1, 24)
    return base + struct.pack("<iiHH", w, h, 1, 24) + bytes(24)


def sof(marker=0xC0, w=37, h=19):
    return b"\xff" + struct.pack(">BHBHHB", marker, 11, 8, h, w, 1) + b"\x01\x11\0"


def webp(kind, payload):
    body = b"WEBP" + kind + struct.pack("<I", len(payload)) + payload + bytes(len(payload) % 2)
    return b"RIFF" + struct.pack("<I", len(body)) + body


SOI = b"\xff\xd8"
APP = b"\xff\xe0\0\x06ABCD"
LOSSY = b"\x10\0\0\x9d\x01\x2a" + struct.pack("<HH", 37, 19)
LOSSLESS = b"\x2f" + struct.pack("<I", 36 | (18 << 14))
CANVAS = bytes(4) + b"\x24\0\0\x12\0\0"


@pytest.mark.parametrize(
    "header",
    [
        png(),
        gif(),
        bmp(),
        bmp(h=-19),
        bmp(size=12),
        SOI + sof(),
        SOI + APP + sof(0xC2),
        SOI + b"\xff" + APP + sof(0xC9),
        SOI + b"\xff\xe1\0\x0f" + sof(w=3) + sof(),
        webp(b"VP8 ", LOSSY),
        webp(b"VP8L", LOSSLESS),
        webp(b"VP8X", CANVAS),
    ],
)
def test_dimensions_without_decoding(header, monkeypatch):
    monkeypatch.setattr(ImageObject, "to_pil", lambda self: pytest.fail("unexpected decoder"))
    obj = ImageObject(header)
    assert obj.dimensions == (37, 19)
    assert obj.width == 37 and obj.height == 19


@pytest.mark.parametrize(
    "kind,data",
    [
        ("png", png(0)),
        ("png", png(h=2**31)),
        ("png", png(name=b"IDAT")),
        ("png", png()[:-1]),
        ("png", png()[:8] + bytes(4) + png()[12:]),
        ("png", png()[:-4] + bytes(4)),
        ("gif", gif(h=0)),
        ("gif", gif()[:10]),
        ("bmp", bmp(w=-1)),
        ("bmp", bmp(h=0)),
        ("bmp", bmp(size=100)),
        ("bmp", bmp()[:-1]),
        ("jpg", SOI + sof(w=0)),
        ("jpg", SOI + sof(h=0)),
        ("jpg", SOI + sof()[:-1]),
        ("jpg", SOI + b"\xff\xe0\0\0" + sof()),
        ("jpg", SOI + b"\xff\xe0\xff\xff" + sof()),
        ("jpg", SOI + b"\xff\xda\0\x02" + sof()),
        ("jpg", SOI + b"\xff\xd9\0\0" + sof()),
        ("jpg", SOI + b"\xff\xff\xff"),
        ("jpg", SOI + b"junk" + sof()),
        ("jpg", SOI + sof()[:9] + b"\x03" + sof()[10:]),
        ("webp", webp(b"VP8X", b"\xff" * 10)),
        ("webp", webp(b"VP8L", b"\x2f" + bytes([255]) * 4)),
        ("webp", webp(b"VP8 ", LOSSY[:-1])),
        ("webp", webp(b"VP8 ", b"\x01" + LOSSY[1:])),
        ("webp", webp(b"VP8L", LOSSLESS)[:-2]),
        ("webp", webp(b"VP8 ", bytes(10))),
    ],
)
def test_malformed_headers_never_invent_dimensions(kind, data):
    assert ImageHeaderParser.parse_dimensions(data, kind) == (None, None)
    assert ImageObject(data, format_hint=kind).dimensions == (None, None)


@pytest.mark.parametrize("kind", ["png", "gif", "jpg", "bmp", "webp"])
def test_format_hint_alone_cannot_supply_a_signature(kind):
    assert ImageObject(b"garbage" * 10, format_hint=kind).dimensions == (None, None)


@pytest.mark.parametrize("fmt", ["PNG", "GIF", "BMP", "JPEG", "WEBP"])
def test_match_independently_encoded_image(fmt, monkeypatch):
    image = pytest.importorskip("PIL.Image")
    if fmt == "WEBP" and not pytest.importorskip("PIL.features").check("webp"):
        pytest.skip("Pillow build lacks WebP")
    output = BytesIO()
    with image.new("RGB", (131, 67)) as sample:
        sample.save(output, format=fmt)
    monkeypatch.setattr(ImageObject, "to_pil", lambda self: pytest.fail("unexpected decoder"))
    assert ImageObject(output.getvalue()).dimensions == (131, 67)


def test_rejected_header_stays_unknown_with_optional_decoder_installed(monkeypatch):
    monkeypatch.setattr(ImageObject, "to_pil", lambda self: pytest.fail("unexpected decoder"))
    assert ImageObject(png(0)).dimensions == (None, None)


def test_decoder_still_handles_other_formats_and_closes_after_read(monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace

    closed = []

    @contextmanager
    def decoder(self):
        try:
            yield SimpleNamespace(size=(20, 10))
        finally:
            closed.append(self)

    monkeypatch.setattr(ImageObject, "to_pil", decoder)
    image = ImageObject(b"other format")
    assert image.width == 20 and image.height == 10
    assert closed == [image]


@pytest.mark.parametrize("data", [png(), gif(), bmp(), SOI + APP + sof(), webp(b"VP8L", LOSSLESS)])
def test_truncated_headers_never_expose_partial_metadata(data):
    kind = ImageObject(data).format
    for length in range(1, len(data)):
        assert ImageObject(data[:length], format_hint=kind).dimensions == (None, None)
