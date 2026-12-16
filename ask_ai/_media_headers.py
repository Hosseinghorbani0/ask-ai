"""Read dimensions and duration from bytes without a decoder or pixel/sample arrays."""

import struct
from binascii import crc32
from typing import Any, Optional

_Size = tuple[Optional[int], Optional[int]]
_UNKNOWN: _Size = (None, None)


def _size(width: int, height: int) -> _Size:
    if 0 < width < 2**31 and 0 < height < 2**31:
        return width, height
    return _UNKNOWN


def _bitmap_size(data: bytes) -> _Size:
    if len(data) < 26 or not data.startswith(b"BM"):
        return _UNKNOWN
    dib_size = struct.unpack_from("<I", data, 14)[0]
    if dib_size == 12:  # BITMAPCOREHEADER
        width, height, planes = struct.unpack_from("<HHH", data, 18)
    elif 40 <= dib_size <= len(data) - 14:
        width, height, planes = struct.unpack_from("<iiH", data, 18)
        height = abs(height)  # Negative heights indicate top-down storage.
    else:
        return _UNKNOWN
    return _size(width, height) if planes == 1 else _UNKNOWN


def _jpeg_size(data: bytes) -> _Size:
    if not data.startswith(b"\xff\xd8"):
        return _UNKNOWN
    pos = 2
    while pos < len(data) and data[pos] == 0xFF:
        while pos < len(data) and data[pos] == 0xFF:  # marker prefix and optional fill bytes
            pos += 1
        if pos + 3 > len(data):
            return _UNKNOWN
        marker = data[pos]
        if marker == 0x00 or 0xD0 <= marker <= 0xDA:  # restart, SOI, EOI or start of scan
            return _UNKNOWN
        pos += 1
        if marker == 0x01:  # standalone TEM marker
            continue
        length = struct.unpack_from(">H", data, pos)[0]
        if length < 2 or pos + length > len(data):
            return _UNKNOWN
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            if length < 11:
                return _UNKNOWN
            height, width, components = struct.unpack_from(">HHB", data, pos + 3)
            if length != 8 + 3 * components:
                return _UNKNOWN
            return _size(width, height)
        pos += length
    return _UNKNOWN


def _webp_size(data: bytes) -> _Size:
    if len(data) < 20 or not data.startswith(b"RIFF") or data[8:12] != b"WEBP":
        return _UNKNOWN
    end = 8 + struct.unpack_from("<I", data, 4)[0]
    kind, size = struct.unpack_from("<4sI", data, 12)
    if end > len(data) or 20 + size + (size % 2) > end:
        return _UNKNOWN
    if kind == b"VP8X" and size >= 10:
        width = 1 + int.from_bytes(data[24:27], "little")
        height = 1 + int.from_bytes(data[27:30], "little")
        if width * height < 2**32:
            return width, height
    if kind == b"VP8L" and size >= 5 and data[20] == 0x2F:
        packed = struct.unpack_from("<I", data, 21)[0]
        if packed >> 29 == 0:  # lossless bitstream version
            return 1 + (packed & 0x3FFF), 1 + ((packed >> 14) & 0x3FFF)
    if kind == b"VP8 " and size >= 10 and not data[20] & 1 and data[23:26] == b"\x9d\x01\x2a":
        width, height = struct.unpack_from("<HH", data, 26)
        return _size(width & 0x3FFF, height & 0x3FFF)
    return _UNKNOWN


class ImageHeaderParser:
    """Read a supported header or leave dimensions unknown."""

    formats = frozenset(("png", "gif", "bmp", "jpg", "jpeg", "webp"))

    @staticmethod
    def parse_dimensions(data: bytes, image_format: str) -> _Size:
        if image_format == "png" and len(data) >= 33 and data.startswith(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR"):
            if crc32(data[12:29]) == struct.unpack_from(">I", data, 29)[0]:
                return _size(*struct.unpack_from(">II", data, 16))
        if image_format == "gif" and len(data) >= 13 and data.startswith((b"GIF87a", b"GIF89a")):
            return _size(*struct.unpack_from("<HH", data, 6))
        if image_format == "bmp":
            return _bitmap_size(data)
        if image_format in ("jpg", "jpeg"):
            return _jpeg_size(data)
        if image_format == "webp":
            return _webp_size(data)
        return _UNKNOWN


class AudioHeaderParser:
    """Read WAVE metadata without decoding or copying audio samples."""

    @staticmethod
    def _wave_format(data: bytes, start: int, size: int) -> Optional[tuple[int, int, int, int]]:
        if size < 16 or size == 17:
            return None
        codec, channels, rate, byte_rate, align, bits = struct.unpack_from("<HHIIHH", data, start)
        if not (codec and channels and rate and align):
            return None
        extra = struct.unpack_from("<H", data, start + 16)[0] if size >= 18 else 0
        if extra and extra > size - 18:
            return None
        if codec == 0xFFFE:  # WAVE_FORMAT_EXTENSIBLE, check the subtype GUID.
            if extra < 22 or data[start + 28 : start + 40] != bytes.fromhex("00001000800000aa00389b71"):
                return None
            codec = struct.unpack_from("<I", data, start + 24)[0]
            valid_bits = struct.unpack_from("<H", data, start + 18)[0]
            if codec not in (1, 3) or not 0 < valid_bits <= bits:
                return None
        if codec in (1, 3):  # PCM or IEEE float
            if not bits or (codec == 3 and bits not in (32, 64)):
                return None
            if align != channels * ((bits + 7) // 8) or byte_rate != rate * align:
                return None
        return codec, channels, rate, align

    @staticmethod
    def parse_wav_info(data: bytes) -> dict[str, Any]:
        """Use complete audio frames within the declared RIFF container."""
        unknown = {"duration": None, "sample_rate": None, "channels": None}
        if not data.startswith(b"RIFF") or data[8:12] != b"WAVE":
            return unknown
        end = 8 + struct.unpack_from("<I", data, 4)[0]
        if end > len(data):
            return unknown

        fmt = data_size = sample_count = None
        pos = 12
        while pos < end:
            if end - pos < 8:
                return unknown
            name, size = struct.unpack_from("<4sI", data, pos)
            pos += 8
            if size > end - pos:
                return unknown
            if name == b"fmt ":
                if fmt is not None:
                    return unknown
                fmt = AudioHeaderParser._wave_format(data, pos, size)
                if fmt is None:
                    return unknown
            elif name == b"data":
                if fmt is None or data_size is not None:
                    return unknown
                data_size = size
            elif name == b"fact":
                if size < 4 or sample_count is not None:
                    return unknown
                sample_count = struct.unpack_from("<I", data, pos)[0]
            pos += size
            # Chunks are word-aligned. Python's wave writer omits the final data pad.
            if size % 2 and not (pos == end and name == b"data"):
                pos += 1

        if pos != end or fmt is None or data_size is None:
            return unknown
        codec, channels, rate, align = fmt
        if codec in (1, 3):
            sample_count, partial = divmod(data_size, align)
            if partial:
                return unknown
        elif sample_count is not None and bool(sample_count) != bool(data_size):
            return unknown
        duration = sample_count / rate if sample_count is not None else None
        return {"duration": duration, "sample_rate": rate, "channels": channels}
