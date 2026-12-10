"""Small real DSD files for tests: a DSF and a DSDIFF (.dff) of DSD idle pattern (silence), which mutagen and ffmpeg
both read. 1 s of DSD64 stereo is about 690 KiB."""
import struct
from pathlib import Path

IDLE = 0x69  # the DSD silence pattern
BLOCK = 4096  # DSF block size per channel


def write_dsf(path: Path, seconds: float, rate: int = 2822400, channels: int = 2) -> Path:
    samples = int(rate * seconds)  # 1-bit samples per channel
    per_channel = -(-samples // 8)
    blocks = -(-per_channel // BLOCK)
    data = bytes([IDLE]) * (blocks * BLOCK * channels)
    fmt = struct.pack("<4sQIIIIIIQII", b"fmt ", 52, 1, 0, 2 if channels == 2 else 1, channels, rate, 1, samples,
                      BLOCK, 0)
    data_chunk = struct.pack("<4sQ", b"data", 12 + len(data)) + data
    total = 28 + len(fmt) + len(data_chunk)
    head = struct.pack("<4sQQQ", b"DSD ", 28, total, 0)  # no metadata yet: mutagen adds the ID3 tag on save
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(head + fmt + data_chunk)
    return path


def write_dff(path: Path, seconds: float, rate: int = 2822400, channels: int = 2) -> Path:
    frames = int(rate * seconds) // 8
    data = bytes([IDLE]) * (frames * channels)

    def chunk(cid: bytes, body: bytes) -> bytes:
        pad = b"\0" if len(body) % 2 else b""
        return struct.pack(">4sQ", cid, len(body)) + body + pad

    ids = [b"SLFT", b"SRGT"][:channels] if channels <= 2 else [b"C%03d" % i for i in range(channels)]
    prop = b"SND " + chunk(b"FS  ", struct.pack(">I", rate)) + chunk(b"CHNL", struct.pack(">H", channels) + b"".join(ids)) \
        + chunk(b"CMPR", b"DSD " + bytes([14]) + b"not compressed" + b"\0")
    body = b"DSD " + chunk(b"FVER", struct.pack(">I", 0x01050000)) + chunk(b"PROP", prop) + chunk(b"DSD ", data)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(struct.pack(">4sQ", b"FRM8", len(body)) + body)
    return path
