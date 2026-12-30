"""
The `compression` package (new in 3.14, PEP 784): Zstandard support plus one namespace for
every standard-library codec. Useful for logs, caches, data exports, network payloads, and
message queues; zstd typically compresses close to gzip's best ratio at several times its speed,
and a trained dictionary makes it effective on many small records (JSON events, API rows).

Requires Python 3.14+, and an interpreter built with libzstd (python.org, uv, and most
distribution builds are). Related katas: `module_bz2.py`, `module_zipfile.py`.

The namespace:
  compression.zstd   new: Zstandard (RFC 8878)
  compression.gzip   re-exports `gzip`   (same functions; `gzip` itself is not deprecated)
  compression.bz2    re-exports `bz2`
  compression.lzma   re-exports `lzma`
  compression.zlib   re-exports `zlib`
New code can import every codec from one place; the old top-level names remain supported.

zstd levels: 1..22 trade speed for ratio (default 3); negative levels (down to about -131072)
are faster still with less compression.
"""

import sys

if sys.version_info < (3, 14):
    _MSG = f"module_compression requires Python 3.14+ (running {sys.version.split()[0]})."
    if __name__ == "__main__":
        sys.exit(_MSG)
    raise ImportError(_MSG)

try:
    from compression import zstd
except ImportError:  # 3.14 interpreter compiled without libzstd
    _MSG = "module_compression requires compression.zstd; this Python was built without libzstd."
    if __name__ == "__main__":
        sys.exit(_MSG)
    raise

import json
import os
import random
import tempfile
import time
from compression import bz2, gzip, lzma, zlib
from typing import Callable, Dict, Iterable, Iterator, List, NamedTuple, Optional


def sample_log(lines: int = 20_000, seed: int = 7) -> bytes:
    """Build deterministic, realistic log text: repetitive structure, varying values."""
    rng = random.Random(seed)
    levels = ["INFO"] * 8 + ["WARN"] * 2 + ["ERROR"]
    paths = ["/api/orders", "/api/users", "/api/cart", "/health", "/api/search", "/static/app.js"]
    out = []
    for i in range(lines):
        out.append(
            f"2026-12-30T{i // 3600 % 24:02d}:{i // 60 % 60:02d}:{i % 60:02d}Z {rng.choice(levels):<5} "
            f"req={rng.getrandbits(48):012x} {rng.choice(['GET', 'POST'])} {rng.choice(paths)} "
            f"status={rng.choice([200, 200, 200, 201, 304, 404, 500])} ms={rng.randint(1, 900)}\n"
        )
    return "".join(out).encode()


def sample_records(count: int = 2_000, seed: int = 11) -> List[bytes]:
    """Small JSON events (~150 bytes each): the case where dictionaries pay off."""
    rng = random.Random(seed)
    events = ["page_view", "add_to_cart", "checkout", "login", "search"]
    return [
        json.dumps(
            {
                "event": rng.choice(events),
                "user_id": rng.randint(1, 50_000),
                "session": f"{rng.getrandbits(64):016x}",
                "country": rng.choice(["US", "CA", "GB", "DE", "JP"]),
                "device": rng.choice(["ios", "android", "web"]),
                "value": round(rng.random() * 100, 2),
            }
        ).encode()
        for _ in range(count)
    ]


# --- One-shot API ---


def zstd_roundtrip(data: bytes, level: Optional[int] = None) -> bytes:
    """Compress and decompress `data` with zstd, asserting a lossless round trip.

    Args:
        data: Payload to compress.
        level: zstd level; None uses COMPRESSION_LEVEL_DEFAULT (3).

    Returns:
        The compressed frame.
    """
    frame = zstd.compress(data, level=level)
    assert zstd.decompress(frame) == data
    return frame


# --- Streaming API ---


def stream_compress(chunks: Iterable[bytes], level: int = 3) -> Iterator[bytes]:
    """Compress an iterable of chunks incrementally into a single zstd frame.

    `compress()` may return b"" while it buffers; `flush(FLUSH_FRAME)` (the default) writes
    everything left plus the frame epilogue. FLUSH_BLOCK would instead emit what's buffered
    while keeping the frame open (useful for sending over a live socket).
    """
    compressor = zstd.ZstdCompressor(level=level)
    for chunk in chunks:
        if out := compressor.compress(chunk):
            yield out
    yield compressor.flush()


def stream_decompress(chunks: Iterable[bytes], max_chunk: int = 64 * 1024) -> Iterator[bytes]:
    """Decompress a stream of compressed chunks with bounded output per call.

    `max_length` caps how much decompressed data one call returns, so a tiny malicious
    input (a "zip bomb") cannot force a huge allocation; `needs_input` says whether to feed
    more data or call again with b"" to drain buffered output. A ZstdDecompressor handles
    one frame; `eof` becomes True at its end and `unused_data` holds anything after it.
    """
    decompressor = zstd.ZstdDecompressor()
    for chunk in chunks:
        yield decompressor.decompress(chunk, max_length=max_chunk)
        while not decompressor.needs_input and not decompressor.eof:
            yield decompressor.decompress(b"", max_length=max_chunk)


def chunked(data: bytes, size: int) -> Iterator[bytes]:
    """Yield `data` in `size`-byte slices (simulates reading a file or socket)."""
    for i in range(0, len(data), size):
        yield data[i : i + size]


# --- Dictionaries ---


def dictionary_gain(records: List[bytes], dict_size: int = 8 * 1024, level: int = 3) -> Dict[str, float]:
    """Compare compressing each small record alone, with and without a trained dictionary.

    Records are compressed independently (as a cache or message queue would store them),
    so without a dictionary each frame relearns the same field names from scratch.
    Train on a sample, then compress the rest: never measure on the training data.

    Returns:
        Raw, plain-zstd, and dictionary-zstd total sizes plus the dictionary's own size.
    """
    split = len(records) // 2
    train, test = records[:split], records[split:]
    zdict = zstd.train_dict(train, dict_size)

    plain = [zstd.compress(r, level=level) for r in test]
    with_dict = [zstd.compress(r, level=level, zstd_dict=zdict) for r in test]
    assert all(zstd.decompress(c, zstd_dict=zdict) == r for c, r in zip(with_dict, test))

    # The frame header records which dictionary is required to decode it.
    assert zstd.get_frame_info(with_dict[0]).dictionary_id == zdict.dict_id
    return {
        "records": len(test),
        "raw": sum(map(len, test)),
        "plain": sum(map(len, plain)),
        "dict": sum(map(len, with_dict)),
        "dict_size": len(zdict.dict_content),
        "dict_id": zdict.dict_id,
    }


# --- Files ---


def write_and_read_text(path: str, lines: List[str]) -> List[str]:
    """Write text through `zstd.open` (like `gzip.open`) and read it back line by line."""
    with zstd.open(path, "wt", encoding="utf-8", level=10) as f:
        f.writelines(lines)
    with zstd.open(path, "rt", encoding="utf-8") as f:
        return f.readlines()


def append_frames(path: str, parts: List[bytes]) -> bytes:
    """Append several frames to one file; ZstdFile reads concatenated frames as one stream."""
    for part in parts:
        with zstd.ZstdFile(path, "ab") as f:
            f.write(part)
    with zstd.ZstdFile(path, "rb") as f:
        return f.read()


# --- Codec comparison ---


class Result(NamedTuple):
    codec: str
    size: int
    compress_s: float
    decompress_s: float


def _time(fn: Callable[[], bytes], repeat: int = 3) -> tuple[bytes, float]:
    """Return fn's output and its best wall time over `repeat` runs."""
    best = float("inf")
    out = b""
    for _ in range(repeat):
        start = time.perf_counter()
        out = fn()
        best = min(best, time.perf_counter() - start)
    return out, best


def compare_codecs(data: bytes) -> List[Result]:
    """Measure ratio and speed of every codec in the `compression` namespace on `data`."""
    codecs: Dict[str, tuple[Callable[[bytes], bytes], Callable[[bytes], bytes]]] = {
        "zstd -1": (lambda d: zstd.compress(d, level=-1), zstd.decompress),
        "zstd 3": (lambda d: zstd.compress(d, level=3), zstd.decompress),
        "zstd 19": (lambda d: zstd.compress(d, level=19), zstd.decompress),
        "zlib 6": (lambda d: zlib.compress(d, 6), zlib.decompress),
        "gzip 9": (lambda d: gzip.compress(d, 9, mtime=0), gzip.decompress),
        "bz2 9": (lambda d: bz2.compress(d, 9), bz2.decompress),
        "lzma 6": (lambda d: lzma.compress(d, preset=6), lzma.decompress),
    }
    results = []
    for name, (comp, decomp) in codecs.items():
        packed, c_s = _time(lambda: comp(data))
        restored, d_s = _time(lambda: decomp(packed))
        assert restored == data, name
        results.append(Result(name, len(packed), c_s, d_s))
    return results


def _mb_s(nbytes: int, seconds: float) -> str:
    return f"{nbytes / seconds / 1e6:8.0f}" if seconds else "     inf"


if __name__ == "__main__":
    import compression
    import gzip as top_level_gzip

    print(f"Python {sys.version.split()[0]}, libzstd {zstd.zstd_version}\n")

    print("=== 1. The namespace ===")
    print(f"  compression.gzip.compress is gzip.compress: {gzip.compress is top_level_gzip.compress}")
    print(f"  modules in compression/: {sorted(n for n in dir(compression) if not n.startswith('_'))}")

    log = sample_log()
    print(f"\n=== 2. One-shot compress/decompress ({len(log):,} bytes of log text) ===")
    lo, hi = zstd.CompressionParameter.compression_level.bounds()
    print(f"  level bounds: {lo:,} .. {hi}; default {zstd.COMPRESSION_LEVEL_DEFAULT}")
    for level in (-5, 1, 3, 10, 19):
        frame, secs = _time(lambda: zstd_roundtrip(log, level), repeat=1)
        print(f"  level {level:>3}: {len(frame):>9,} bytes  ratio {len(log) / len(frame):5.1f}x  {secs * 1000:6.1f} ms")
    info = zstd.get_frame_info(zstd.compress(log))
    print(f"  get_frame_info: decompressed_size={info.decompressed_size:,} (stored in the header by one-shot compress)")

    print("\n=== 3. Streaming (ZstdCompressor / ZstdDecompressor) ===")
    packed = b"".join(stream_compress(chunked(log, 16 * 1024)))
    pieces = list(stream_decompress(chunked(packed, 4 * 1024), max_chunk=64 * 1024))
    size = zstd.get_frame_info(packed).decompressed_size
    print(f"  16 KiB input chunks -> {len(packed):,} bytes; decompressed_size in header: {size}")
    print("  (None: a streaming compressor can't know the total unless told via set_pledged_input_size)")
    print(f"  decompressed in {len(pieces)} pieces, none over {max(map(len, pieces)):,} bytes; lossless: {b''.join(pieces) == log}")

    print("\n=== 4. Options: checksum and multithreading ===")
    P = zstd.CompressionParameter
    framed = zstd.compress(log, options={P.compression_level: 6, P.checksum_flag: 1})
    corrupt = bytearray(framed)
    corrupt[len(corrupt) // 2] ^= 0xFF
    try:
        zstd.decompress(bytes(corrupt))
        print("  corruption not detected")
    except zstd.ZstdError as e:
        print(f"  checksum_flag=1: flipped byte detected -> ZstdError: {e}")
    lo_w, hi_w = P.nb_workers.bounds()
    if hi_w > 0:
        # Work is split into jobs of job_size bytes (default: several times the window, i.e. tens
        # of MB at level 10), so inputs smaller than one job gain nothing from extra workers.
        big = sample_log(lines=120_000)
        opts = {P.compression_level: 10, P.job_size: 1 << 20}
        _, single = _time(lambda: zstd.compress(big, options={**opts, P.nb_workers: 0}), repeat=1)
        _, multi = _time(lambda: zstd.compress(big, options={**opts, P.nb_workers: 4}), repeat=1)
        print(f"  {len(big):,} bytes, level 10, 1 MiB jobs:")
        print(f"    {single * 1000:.0f} ms single-threaded, {multi * 1000:.0f} ms with nb_workers=4")
    else:
        print("  nb_workers: this libzstd was built without multithreading")

    print("\n=== 5. Dictionaries for many small records ===")
    records = sample_records()
    print(f"  example record ({len(records[0])} bytes): {records[0].decode()}")
    g = dictionary_gain(records)
    print(f"  {g['records']:,} records, compressed one at a time:")
    print(f"    raw            {g['raw']:>9,} bytes")
    print(f"    zstd, no dict  {g['plain']:>9,} bytes  ({g['raw'] / g['plain']:.2f}x)")
    print(f"    zstd + dict    {g['dict']:>9,} bytes  ({g['raw'] / g['dict']:.2f}x)")
    print(f"    plus a {g['dict_size']:,}-byte dictionary, stored or shipped once")
    zdict = zstd.train_dict(records[:1000], 8 * 1024)
    try:
        zstd.decompress(zstd.compress(records[-1], zstd_dict=zdict))
    except zstd.ZstdError as e:
        print(f"  frame header names dict_id {g['dict_id']}; decoding without it -> ZstdError: {e}")
    print("  Version dictionaries like schemas: data compressed with one needs exactly that one to decode.")

    print("\n=== 6. Files: zstd.open and ZstdFile ===")
    with tempfile.TemporaryDirectory() as tmp:
        text_path = os.path.join(tmp, "events.log.zst")
        lines = log.decode().splitlines(keepends=True)[:1000]
        back = write_and_read_text(text_path, lines)
        print(f"  text mode: wrote {len(lines)} lines -> {os.path.getsize(text_path):,} bytes on disk; read back equal: {back == lines}")
        multi_path = os.path.join(tmp, "appended.zst")
        whole = append_frames(multi_path, [b"first frame\n", b"second frame\n", b"third frame\n"])
        print(f"  three appends (three frames) read as one stream: {whole!r}")

    print(f"\n=== 7. Codec comparison on {len(log):,} bytes (best of 3) ===")
    print(f"  {'codec':<8} {'bytes':>10} {'ratio':>6} {'comp MB/s':>10} {'decomp MB/s':>12}")
    for r in compare_codecs(log):
        comp, decomp = _mb_s(len(log), r.compress_s), _mb_s(len(log), r.decompress_s)
        print(f"  {r.codec:<8} {r.size:>10,} {len(log) / r.size:>5.1f}x {comp:>10} {decomp:>12}")
    print("  Numbers vary by machine and data. Compare zstd 3 with gzip 9 (speed at similar size), and")
    print("  bz2/lzma with zstd 19 (smallest output, and what each costs to compress and decompress).")

"""
Choosing a codec:
  - zstd: default choice for new formats you control (logs, caches, queues, backups).
  - gzip/zlib: interoperability (HTTP Content-Encoding, .gz tools, zip files, PNG).
  - lzma (.xz): small archives where decompression speed doesn't matter (distribution tarballs).
  - bz2: mostly existing .bz2 formats; it can win on ratio for some text, but decompresses ~20x slower.
  - Measure on your own data before switching: ratios swing widely by content.
"""
