"""Check WAV metadata against independently written PCM and chunked RIFF files."""

import struct
import wave
from io import BytesIO

import pytest

from ask_ai import AudioObject
from ask_ai.media import AudioHeaderParser


def chunk(name, body):
    return name + struct.pack("<I", len(body)) + body + (b"\0" if len(body) % 2 else b"")


def riff(*chunks):
    body = b"WAVE" + b"".join(chunks)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def fmt(codec=1, channels=1, rate=8000, byte_rate=8000, align=1, bits=8, extension=b""):
    return chunk(b"fmt ", struct.pack("<HHIIHH", codec, channels, rate, byte_rate, align, bits) + extension)


@pytest.mark.parametrize(
    "channels,width,rate,frames",
    [
        (1, 1, 8000, 8000),
        (1, 1, 8000, 1),
        (2, 3, 44100, 7919),
        (2, 2, 16000, 0),
    ],
)
def test_pcm_duration_matches_stdlib(channels, width, rate, frames):
    output = BytesIO()
    with wave.open(output, "wb") as writer:
        writer.setparams((channels, width, rate, 0, "NONE", ""))
        writer.writeframes(bytes(frames * width * channels))
    with wave.open(BytesIO(output.getvalue()), "rb") as reader:
        expected = reader.getnframes() / reader.getframerate()
    assert AudioObject(output.getvalue()).duration_seconds == expected


def test_wav_skips_odd_chunks_and_metadata_before_and_after_samples():
    wav = riff(
        chunk(b"JUNK", b"abc"),
        fmt(),
        chunk(b"LIST", b"INFO"),
        chunk(b"data", bytes(8001)),
        chunk(b"JUNK", b"data" + bytes(37)),
    )
    assert AudioHeaderParser.parse_wav_info(wav + b"trailer") == {
        "sample_rate": 8000,
        "channels": 1,
        "duration": 8001 / 8000,
    }


@pytest.mark.parametrize("codec,bits", [(1, 24), (3, 32)])
@pytest.mark.parametrize("extended", [True, False])
def test_fixed_width_wav(codec, bits, extended):
    frame = 2 * (bits // 8)
    guid = struct.pack("<I", codec) + bytes.fromhex("00001000800000aa00389b71")
    extra = struct.pack("<HHI", 22, bits, 3) + guid if extended else b"\0\0"
    header = fmt(0xFFFE if extended else codec, 2, 8000, frame * 8000, frame, bits, extra)
    wav = riff(header, chunk(b"data", bytes(4000 * frame)))
    assert AudioObject(wav).duration_seconds == 0.5


DATA = chunk(b"data", bytes(8))


@pytest.mark.parametrize(
    "wav",
    [
        riff(fmt(), DATA)[:-1],
        riff(fmt(), DATA)[:4] + b"\xff" * 4 + riff(fmt(), DATA)[8:],
        riff(fmt(), b"data\xff\xff\xff\xff" + bytes(10)),
        riff(fmt(), b"data\x08\0\0\0") + bytes(8),
        riff(chunk(b"fmt ", bytes(14)), DATA),
        riff(fmt(), b"dat"),
        riff(fmt(), DATA, b"x"),
        riff(fmt(), chunk(b"LIST", b"INFO")),
        riff(DATA, fmt()),
        riff(fmt(), fmt(), DATA),
        riff(fmt(), DATA, DATA),
        riff(fmt(channels=0), DATA),
        riff(fmt(rate=0), DATA),
        riff(fmt(align=0), DATA),
        riff(fmt(bits=0), DATA),
        riff(fmt(byte_rate=1), DATA),
        riff(fmt(align=2, byte_rate=16000), DATA),
        riff(fmt(channels=2, align=2, byte_rate=16000), chunk(b"data", bytes(3))),
        riff(fmt(codec=3), DATA),
        riff(fmt(codec=0xFFFE), DATA),
        riff(fmt(codec=0xFFFE, extension=b"\x16" + bytes(23)), DATA),
        riff(fmt(extension=b"\x09\0"), DATA),
        riff(fmt(), DATA)[:4] + bytes(4) + riff(fmt(), DATA)[8:],
    ],
)
def test_malformed_or_ambiguous_riff_returns_unknown(wav):
    assert AudioHeaderParser.parse_wav_info(wav) == {"duration": None, "sample_rate": None, "channels": None}


def test_compressed_duration_requires_sample_count():
    header = fmt(codec=7, extension=b"\0\0")
    assert AudioObject(riff(header, DATA)).duration_seconds is None
    samples = chunk(b"fact", struct.pack("<I", 8))
    assert AudioObject(riff(header, samples, DATA)).duration_seconds == 8 / 8000


def test_compressed_empty_data_cannot_claim_playback_time():
    header = fmt(codec=7, extension=b"\0\0")
    samples = chunk(b"fact", struct.pack("<I", 8000))
    assert AudioObject(riff(header, samples, chunk(b"data", b""))).duration_seconds is None
