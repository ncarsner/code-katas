"""
zlib: DEFLATE compression and the CRC-32/Adler-32 checksums, the layer underneath `gzip`,
`zipfile`, PNG, HTTP `deflate`, and WebSocket compression. Useful when you need control the
higher-level modules hide: chunked streams over a socket, choosing the wrapper format, preset
dictionaries, or a fast checksum for change detection and data integrity.

Related katas: `module_gzip.py`, `module_zipfile.py`, `module_compression.py`.

wbits picks both the window size and the wrapper:
  +9..+15    zlib wrapper: 2-byte header, Adler-32 trailer (RFC 1950); the default (15)
  -9..-15    raw DEFLATE, no header or checksum (RFC 1951); used inside zip and PNG chunks
  +25..+31   gzip wrapper: header and CRC-32 trailer (RFC 1952), i.e. 16 + window bits
  +40..+47   decompress only: detect zlib or gzip automatically (32 + window bits)

Flush modes (compressobj.flush):
  Z_NO_FLUSH    keep buffering for the best ratio (what compress() does between calls)
  Z_SYNC_FLUSH  emit everything so far, byte-aligned, ending in 00 00 ff ff; stream stays open
  Z_FULL_FLUSH  like SYNC, and also reset the history so a reader can start decoding here
  Z_FINISH      emit everything and end the stream (the default for flush())
"""

import os
import time
import zlib
from typing import Callable, Iterable, Iterator, Optional


def sample_json_lines(count: int = 5_000) -> bytes:
    """Deterministic newline-delimited JSON."""
    return "".join(
        f'{{"id": {i}, "status": "{("ok", "retry", "fail")[i % 3]}", "latency_ms": {(i * 37) % 500}}}\n' for i in range(count)
    ).encode()


# --- One-shot: level and wbits ---


def wrappers(data: bytes) -> dict[str, bytes]:
    """The same DEFLATE data in each wrapper format."""
    return {
        "zlib (wbits=15)": zlib.compress(data, wbits=15),
        "raw (wbits=-15)": zlib.compress(data, wbits=-15),
        "gzip (wbits=31)": zlib.compress(data, wbits=31),
    }


# --- Chunked streams ---


def compress_messages(messages: Iterable[bytes], level: int = 6, zdict: Optional[bytes] = None) -> Iterator[bytes]:
    """Compress each message so it can be sent and decoded immediately (a chat or telemetry feed).

    Z_SYNC_FLUSH after every message makes the output decodable up to that point while keeping
    the shared history, so later messages compress against earlier ones. This is how WebSocket
    permessage-deflate works with context takeover.
    """
    if zdict is None:
        compressor = zlib.compressobj(level)
    else:
        compressor = zlib.compressobj(level, zlib.DEFLATED, zlib.MAX_WBITS, zlib.DEF_MEM_LEVEL, zlib.Z_DEFAULT_STRATEGY, zdict)
    for message in messages:
        yield compressor.compress(message) + compressor.flush(zlib.Z_SYNC_FLUSH)


def decompress_messages(frames: Iterable[bytes], zdict: Optional[bytes] = None) -> Iterator[bytes]:
    """Decode frames from compress_messages one at a time, with one decompressor for the stream."""
    decompressor = zlib.decompressobj() if zdict is None else zlib.decompressobj(zdict=zdict)
    for frame in frames:
        yield decompressor.decompress(frame)


def bounded_decompress(blob: bytes, max_output: int) -> bytes:
    """Decompress at most `max_output` bytes, refusing anything larger (zip-bomb guard).

    With `max_length`, input that wasn't processed yet waits in `unconsumed_tail`.
    """
    decompressor = zlib.decompressobj()
    out = decompressor.decompress(blob, max_output)
    if decompressor.unconsumed_tail or not decompressor.eof:
        raise ValueError(f"output exceeds {max_output:,} bytes; refusing to continue")
    return out


# --- Checksums ---


def crc32_file(path: str, chunk: int = 1 << 20) -> int:
    """CRC-32 of a file of any size, updated incrementally chunk by chunk."""
    crc = 0
    with open(path, "rb") as f:
        while block := f.read(chunk):
            crc = zlib.crc32(block, crc)
    return crc


def checksum_speed(data: bytes, fn: Callable[[bytes], int], repeat: int = 5) -> float:
    """Throughput of a checksum function in MB/s (best of `repeat`)."""
    best = float("inf")
    for _ in range(repeat):
        start = time.perf_counter()
        fn(data)
        best = min(best, time.perf_counter() - start)
    return len(data) / best / 1e6


if __name__ == "__main__":
    import tempfile

    data = sample_json_lines()
    print(f"zlib {zlib.ZLIB_RUNTIME_VERSION} (compiled against {zlib.ZLIB_VERSION})\n")

    print(f"=== 1. Levels ({len(data):,} bytes of JSON lines) ===")
    for level in (0, 1, 6, 9):
        start = time.perf_counter()
        packed = zlib.compress(data, level)
        print(f"  level {level}: {len(packed):>7,} bytes  {(time.perf_counter() - start) * 1000:6.2f} ms")
    print("  level 0 stores without compressing (slightly larger than the input); -1 means the default, 6")

    print("\n=== 2. Wrappers via wbits ===")
    for name, blob in wrappers(data).items():
        print(f"  {name:<16} {len(blob):>7,} bytes  first bytes {blob[:2].hex()}")
    raw = zlib.compress(data, wbits=-15)
    try:
        zlib.decompress(raw)
    except zlib.error as e:
        print(f"  raw data with the default wbits -> zlib.error: {e}")
    auto = [zlib.decompress(blob, wbits=47) == data for name, blob in wrappers(data).items() if "raw" not in name]
    print(f"  wbits=47 auto-detects zlib and gzip: {auto}")

    print("\n=== 3. Chunked streams and flush modes ===")
    messages = [line + b"\n" for line in data.splitlines()[:200]]
    frames = list(compress_messages(messages))
    decoded = list(decompress_messages(frames))
    print(f"  200 messages, {sum(map(len, messages)):,} bytes -> {sum(map(len, frames)):,} bytes as individually decodable frames")
    print(f"  every frame ends with SYNC_FLUSH marker 0000ffff: {all(f.endswith(bytes.fromhex('0000ffff')) for f in frames)}")
    print(f"  decoded one by one, lossless: {decoded == messages}")
    alone = sum(len(zlib.compress(m)) for m in messages)
    print(f"  the same messages compressed separately: {alone:,} bytes (no shared history)")
    zdict = b'{"id": , "status": "ok", "retry", "fail", "latency_ms": }\n'
    with_dict = list(compress_messages(messages[:1], zdict=zdict))
    without = list(compress_messages(messages[:1]))
    print(f"  first message: {len(without[0])} bytes, {len(with_dict[0])} bytes with a preset dictionary "
          f"(zdict={len(zdict)} bytes, shared out of band)")
    print(f"    decoded with the dictionary: {list(decompress_messages(with_dict, zdict=zdict)) == messages[:1]}")

    print("\n=== 4. Bounded decompression ===")
    bomb = zlib.compress(b"\x00" * 50_000_000, 9)
    print(f"  {len(bomb):,} compressed bytes expand to 50,000,000")
    try:
        bounded_decompress(bomb, max_output=1_000_000)
    except ValueError as e:
        print(f"  bounded_decompress(max_output=1,000,000) -> ValueError: {e}")
    print(f"  normal input passes: {bounded_decompress(zlib.compress(data), 1_000_000) == data}")

    print("\n=== 5. Checksums: crc32 and adler32 ===")
    half = len(data) // 2
    print(f"  crc32(data)                      = {zlib.crc32(data):#010x}")
    print(f"  crc32(second, crc32(first half)) = {zlib.crc32(data[half:], zlib.crc32(data[:half])):#010x}  (incremental)")
    print(f"  adler32(data)                    = {zlib.adler32(data):#010x}; "
          f"incremental: {zlib.adler32(data[half:], zlib.adler32(data[:half])):#010x}")
    print(f"  zlib trailer stores adler32: {zlib.compress(data)[-4:].hex()}; gzip trailer stores crc32 (little-endian): "
          f"{zlib.compress(data, wbits=31)[-8:-4][::-1].hex()}")
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "blob.bin")
        with open(path, "wb") as f:
            f.write(data * 10)
        print(f"  crc32_file in 1 MiB chunks matches one-shot: {crc32_file(path) == zlib.crc32(data * 10)}")
    big = os.urandom(8_000_000)
    print(f"  throughput on 8 MB: crc32 {checksum_speed(big, zlib.crc32):,.0f} MB/s, adler32 {checksum_speed(big, zlib.adler32):,.0f} MB/s")
    print("  Both detect accidental corruption only; anyone can forge a matching checksum. Use hashlib/hmac against tampering.")
