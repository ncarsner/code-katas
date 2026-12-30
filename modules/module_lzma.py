"""
lzma: LZMA/LZMA2 compression and the .xz container. Useful where the smallest output matters
more than speed: release tarballs (.tar.xz), firmware and installer images, long-term archives,
and data that is compressed once and downloaded many times.

Related katas: `module_gzip.py`, `module_bz2.py`, `module_zlib.py`, `module_compression.py`.

Container formats:
  FORMAT_XZ     .xz files: integrity check (CRC-64 by default), multiple streams, filter chains
  FORMAT_ALONE  legacy .lzma files: LZMA1 only, no check; read old data, don't write new
  FORMAT_RAW    no header at all: the reader must already know the exact filter chain
                (for embedding inside another format, such as 7z or a custom container)

Cost: memory grows steeply with the preset. Compressing at preset 9 | PRESET_EXTREME needs
hundreds of MiB, and the decompressor needs the dictionary size (64 MiB at preset 9) too,
so cap untrusted input with `LZMADecompressor(memlimit=...)`.
"""

import bz2
import gzip
import lzma
import os
import struct
import tempfile
import time
import tracemalloc
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional


def sample_text(lines: int = 15_000) -> bytes:
    """Deterministic, repetitive text (config/log-like)."""
    keys = ["timeout", "retries", "endpoint", "region", "cache_ttl", "feature_flag"]
    return "".join(f"[svc-{i % 40:02d}] {keys[i % 6]} = {(i * 7919) % 10_007}\n" for i in range(lines)).encode()


# --- One-shot, formats, and checks ---


def roundtrip(data: bytes, **kwargs: Any) -> bytes:
    """Compress with the given options and assert decompression restores `data`.

    FORMAT_RAW needs the same `filters` on both sides; the other formats are self-describing.
    """
    packed = lzma.compress(data, **kwargs)
    decode_kwargs = {k: v for k, v in kwargs.items() if k in ("format", "filters")}
    if decode_kwargs.get("format") != lzma.FORMAT_RAW:
        decode_kwargs.pop("filters", None)
    assert lzma.decompress(packed, **decode_kwargs) == data
    return packed


# --- Filter chains ---


def delta_chain(distance: int, preset: int = 6) -> List[Dict[str, Any]]:
    """Delta filter, then LZMA2.

    Delta stores each byte as the difference from the byte `distance` positions back. For
    fixed-width numeric data (sensor samples, timestamps, 16-bit audio, RGB pixels) that turns
    slowly changing values into long runs of near-identical bytes, which LZMA2 then crushes.
    Set `distance` to the record width (4 for uint32, 3 for RGB, 2 for 16-bit mono audio).
    """
    return [{"id": lzma.FILTER_DELTA, "dist": distance}, {"id": lzma.FILTER_LZMA2, "preset": preset}]


def custom_lzma2(dict_size: int, preset: int = 6) -> List[Dict[str, Any]]:
    """LZMA2 with an explicit dictionary size, to bound the decoder's memory need."""
    return [{"id": lzma.FILTER_LZMA2, "preset": preset, "dict_size": dict_size}]


# --- Streaming ---


def stream_compress(chunks: Iterable[bytes], preset: int = 6) -> Iterator[bytes]:
    """Incremental compression; output arrives in bursts, and `flush()` ends the stream."""
    compressor = lzma.LZMACompressor(preset=preset)
    for chunk in chunks:
        if out := compressor.compress(chunk):
            yield out
    yield compressor.flush()


def stream_decompress(chunks: Iterable[bytes], memlimit: Optional[int] = None, max_chunk: int = 1 << 16) -> Iterator[bytes]:
    """Incremental, bounded decompression of a single .xz stream.

    `max_length` caps each call's output; `needs_input` tells whether to feed more data or
    drain with b"". `memlimit` rejects streams whose dictionary would exceed the limit.
    """
    decompressor = lzma.LZMADecompressor(memlimit=memlimit)
    for chunk in chunks:
        yield decompressor.decompress(chunk, max_length=max_chunk)
        while not decompressor.needs_input and not decompressor.eof:
            yield decompressor.decompress(b"", max_length=max_chunk)


def chunked(data: bytes, size: int) -> Iterator[bytes]:
    for i in range(0, len(data), size):
        yield data[i : i + size]


# --- Cost ---


def measure(fn: Callable[[], bytes]) -> tuple[bytes, float, int]:
    """Run fn once; return its output, seconds, and peak traced memory in bytes.

    liblzma, libbz2 and zlib allocate through CPython's raw allocator, which tracemalloc sees.
    """
    tracemalloc.start()
    start = time.perf_counter()
    out = fn()
    elapsed = time.perf_counter() - start
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return out, elapsed, peak


if __name__ == "__main__":
    text = sample_text()
    MiB = 1 << 20
    print(f"=== 1. Formats and integrity checks ({len(text):,} bytes of text) ===")
    xz = roundtrip(text)
    alone = roundtrip(text, format=lzma.FORMAT_ALONE)
    raw = roundtrip(text, format=lzma.FORMAT_RAW, filters=[{"id": lzma.FILTER_LZMA2, "preset": 6}])
    print(f"  FORMAT_XZ    {len(xz):>7,} bytes  starts {xz[:6]!r}")
    print(f"  FORMAT_ALONE {len(alone):>7,} bytes  starts {alone[:5].hex()}")
    print(f"  FORMAT_RAW   {len(raw):>7,} bytes  no header; the reader must be told the filters")
    try:
        lzma.decompress(raw)
    except lzma.LZMAError as e:
        print(f"    decompress(raw) without format/filters -> LZMAError: {e}")
    for name in ("CHECK_NONE", "CHECK_CRC32", "CHECK_CRC64", "CHECK_SHA256"):
        check = getattr(lzma, name)
        size = len(lzma.compress(text, check=check))
        print(f"  {name:<12} -> {size:,} bytes  (supported: {lzma.is_check_supported(check)})")
    corrupt = bytearray(xz)
    corrupt[len(corrupt) // 2] ^= 0x01
    try:
        lzma.decompress(bytes(corrupt))
    except lzma.LZMAError as e:
        print(f"  one flipped bit in an .xz stream -> LZMAError: {e}")
    print(f"  concatenated .xz streams decode as one: {lzma.decompress(lzma.compress(b'a ') + lzma.compress(b'b'))!r}")

    print("\n=== 2. Presets and filter chains ===")
    for preset in (0, 3, 6, 9, 9 | lzma.PRESET_EXTREME):
        packed, secs, _ = measure(lambda: lzma.compress(text, preset=preset))
        label = "9|EXTREME" if preset & lzma.PRESET_EXTREME else str(preset)
        print(f"  preset {label:<9} {len(packed):>7,} bytes  {secs * 1000:7.1f} ms")
    samples = struct.pack("<20000I", *(1_700_000_000 + i * 60 + (i * 7) % 5 for i in range(20_000)))
    plain = lzma.compress(samples)
    delta = roundtrip(samples, filters=delta_chain(4))
    print(f"  20,000 uint32 timestamps ({len(samples):,} bytes): LZMA2 {len(plain):,} bytes, delta(4)+LZMA2 {len(delta):,} bytes")
    print("  Branch/call/jump (BCJ) filters such as FILTER_X86 and FILTER_ARM do the same job for executable code:")
    print("  they turn relative jump addresses into absolute ones, so repeated calls look alike.")

    print("\n=== 3. Streaming with LZMACompressor/LZMADecompressor ===")
    streamed = b"".join(stream_compress(chunked(text, 8 * 1024)))
    pieces = list(stream_decompress(chunked(streamed, 4 * 1024)))
    print(f"  8 KiB chunks -> {len(streamed):,} bytes; decoded in {len(pieces)} pieces (max {max(map(len, pieces)):,}); "
          f"lossless: {b''.join(pieces) == text}")
    big_dict = lzma.compress(text, preset=9)  # declares a 64 MiB dictionary in its header
    try:
        list(stream_decompress([big_dict], memlimit=16 * MiB))
    except lzma.LZMAError as e:
        print(f"  preset-9 stream with memlimit=16 MiB -> LZMAError: {e}")
    small_dict = roundtrip(text, filters=custom_lzma2(dict_size=1 * MiB, preset=9))
    restored = b"".join(stream_decompress([small_dict], memlimit=16 * MiB))
    print(f"  preset 9 with dict_size=1 MiB: {len(small_dict):,} bytes; decodes under the same limit: {restored == text}")

    with tempfile.TemporaryDirectory() as tmp:
        print("\n=== 4. Files: lzma.open and LZMAFile ===")
        path = os.path.join(tmp, "settings.txt.xz")
        with lzma.open(path, "wt", encoding="utf-8", preset=6) as f:
            f.write(text.decode())
        with lzma.open(path, "rt", encoding="utf-8") as f:
            first = f.readline().rstrip()
        with lzma.LZMAFile(path, "a") as f:  # appends a second .xz stream
            f.write(b"[svc-99] appended = 1\n")
        with lzma.open(path, "rt", encoding="utf-8") as f:
            last = f.readlines()[-1].rstrip()
        print(f"  {os.path.getsize(path):,} bytes on disk; first line {first!r}; after append, last line {last!r}")

    print("\n=== 5. Memory and time vs gzip and bz2 ===")
    print(f"  {'codec':<16} {'bytes':>8} {'comp ms':>8} {'comp peak':>10} {'decomp ms':>10} {'decomp peak':>12}")
    codecs: Dict[str, tuple[Callable[[bytes], bytes], Callable[[bytes], bytes]]] = {
        "gzip 9": (lambda d: gzip.compress(d, 9), gzip.decompress),
        "bz2 9": (lambda d: bz2.compress(d, 9), bz2.decompress),
        "lzma 1": (lambda d: lzma.compress(d, preset=1), lzma.decompress),
        "lzma 6": (lambda d: lzma.compress(d, preset=6), lzma.decompress),
        "lzma 9|EXTREME": (lambda d: lzma.compress(d, preset=9 | lzma.PRESET_EXTREME), lzma.decompress),
    }
    for name, (comp, decomp) in codecs.items():
        packed, c_s, c_mem = measure(lambda: comp(text))
        restored, d_s, d_mem = measure(lambda: decomp(packed))
        assert restored == text
        print(f"  {name:<16} {len(packed):>8,} {c_s * 1000:>8.1f} {c_mem / MiB:>8.1f} MiB {d_s * 1000:>10.1f} {d_mem / MiB:>8.1f} MiB")
    print("  lzma's memory is set by the preset's dictionary, not the input size: even this small input")
    print("  pays the full cost. Pick dict_size near the input size when compressing many small files.")
