"""
gzip: the .gz file format (RFC 1952), DEFLATE plus a small header and a CRC-32 trailer.
Useful for compressed logs and exports, HTTP `Content-Encoding: gzip`, and any file that
other tools (`gunzip`, `zcat`, browsers, pandas, Spark) must read without extra libraries.

Related katas: `module_zlib.py` (the DEFLATE layer underneath), `module_bz2.py`,
`module_lzma.py`, `module_compression.py` (3.14's `compression` namespace and zstd).

Reproducible output: the header stores a modification time and, for files, the original
file name. Identical content can therefore produce different bytes, which breaks checksums,
caching, and reproducible builds.
  - `gzip.compress` uses mtime=0 by default since 3.14 (earlier versions used the current time).
  - `gzip.open` takes no mtime, and writes the current time plus the file name; use
    `GzipFile(..., mtime=0)` and an empty `filename` to keep both out of the header.
"""

import bz2
import gzip
import hashlib
import io
import lzma
import os
import shutil
import tempfile
import time
import zlib
from typing import Callable, Dict, Iterable, List, NamedTuple


def sample_csv(rows: int = 30_000) -> bytes:
    """Deterministic CSV text with realistic repetition."""
    regions = ["north", "south", "east", "west"]
    lines = ["order_id,region,sku,qty,unit_price\n"]
    for i in range(rows):
        lines.append(f"{100_000 + i},{regions[i % 4]},SKU-{(i * 37) % 500:04d},{i % 9 + 1},{(i * 13) % 1000 / 10:.2f}\n")
    return "".join(lines).encode()


# --- One-shot ---


def gzip_bytes(data: bytes, level: int = 9) -> bytes:
    """Compress in memory; mtime=0 (the 3.14 default, explicit here) makes output deterministic."""
    return gzip.compress(data, compresslevel=level, mtime=0)


# --- Files: text and binary ---


def write_text(path: str, lines: Iterable[str]) -> None:
    """Write text lines; "wt" encodes, and newline handling matches `open`."""
    with gzip.open(path, "wt", encoding="utf-8", newline="") as f:
        f.writelines(lines)


def count_lines(path: str) -> int:
    """Read a .gz file line by line, decompressing incrementally (constant memory)."""
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return sum(1 for _ in f)


# --- Streaming large files ---


def gzip_file(src: str, dst: str, level: int = 6, chunk: int = 1 << 20) -> None:
    """Compress a file of any size; copyfileobj moves `chunk` bytes at a time.

    Level 6 is the usual speed/size balance (what the `gzip` CLI uses); Python defaults to 9.
    """
    with open(src, "rb") as f_in, gzip.open(dst, "wb", compresslevel=level) as f_out:
        shutil.copyfileobj(f_in, f_out, chunk)


def gunzip_file(src: str, dst: str, chunk: int = 1 << 20) -> None:
    """Decompress a file of any size without loading it into memory."""
    with gzip.open(src, "rb") as f_in, open(dst, "wb") as f_out:
        shutil.copyfileobj(f_in, f_out, chunk)


# --- GzipFile over an existing file object ---


def gzip_into(fileobj: io.BufferedIOBase, data: bytes) -> None:
    """Wrap an already-open binary stream (socket file, BytesIO, upload body, tar member).

    The caller keeps ownership: closing the GzipFile writes the trailer but does not close
    `fileobj`. An empty filename and mtime=0 make the header deterministic.
    """
    with gzip.GzipFile(fileobj=fileobj, mode="wb", filename="", mtime=0) as gz:
        gz.write(data)


def header_fields(blob: bytes) -> Dict[str, object]:
    """Decode the fixed 10-byte gzip header and the optional FNAME field."""
    flags = blob[3]
    fields: Dict[str, object] = {
        "magic": blob[:2].hex(),
        "method": "deflate" if blob[2] == 8 else blob[2],
        "mtime": int.from_bytes(blob[4:8], "little"),
        "has_fname": bool(flags & 0x08),
    }
    if fields["has_fname"]:
        fields["fname"] = blob[10 : blob.index(b"\x00", 10)].decode("latin-1")
    return fields


# --- Comparison ---


class Result(NamedTuple):
    codec: str
    size: int
    compress_s: float
    decompress_s: float


def _best(fn: Callable[[], bytes], repeat: int = 3) -> tuple[bytes, float]:
    best, out = float("inf"), b""
    for _ in range(repeat):
        start = time.perf_counter()
        out = fn()
        best = min(best, time.perf_counter() - start)
    return out, best


def compare(data: bytes) -> List[Result]:
    """Size and speed of gzip levels against bz2 and lzma on the same input."""
    codecs: Dict[str, tuple[Callable[[bytes], bytes], Callable[[bytes], bytes]]] = {
        "gzip 1": (lambda d: gzip.compress(d, 1), gzip.decompress),
        "gzip 6": (lambda d: gzip.compress(d, 6), gzip.decompress),
        "gzip 9": (lambda d: gzip.compress(d, 9), gzip.decompress),
        "bz2 9": (lambda d: bz2.compress(d, 9), bz2.decompress),
        "lzma 6": (lambda d: lzma.compress(d, preset=6), lzma.decompress),
    }
    results = []
    for name, (comp, decomp) in codecs.items():
        packed, c_s = _best(lambda: comp(data))
        restored, d_s = _best(lambda: decomp(packed))
        assert restored == data, name
        results.append(Result(name, len(packed), c_s, d_s))
    return results


if __name__ == "__main__":
    data = sample_csv()
    print(f"=== 1. One-shot compress/decompress ({len(data):,} bytes of CSV) ===")
    packed = gzip_bytes(data)
    print(f"  {len(packed):,} bytes ({len(data) / len(packed):.1f}x); round trip: {gzip.decompress(packed) == data}")
    print(f"  deterministic: {gzip_bytes(data) == gzip_bytes(data)}; header {header_fields(packed)}")
    trailer_crc = int.from_bytes(packed[-8:-4], "little")
    print(f"  trailer CRC-32 {trailer_crc:#010x} == zlib.crc32(data): {trailer_crc == zlib.crc32(data)}")
    print(f"  members concatenate: decompress(gz(a) + gz(b)) = {gzip.decompress(gzip_bytes(b'a ') + gzip_bytes(b'b'))!r}")

    with tempfile.TemporaryDirectory() as tmp:
        print("\n=== 2. gzip.open in text and binary modes ===")
        text_path = os.path.join(tmp, "orders.csv.gz")
        write_text(text_path, data.decode().splitlines(keepends=True))
        print(f"  wrote {os.path.getsize(text_path):,} bytes; read back {count_lines(text_path):,} lines in text mode")
        with gzip.open(text_path, "rb") as f:
            print(f"  binary mode, first 40 bytes: {f.read(40)!r}")
        try:
            with gzip.open(io.BytesIO(b"not gzip data")) as f:
                f.read()
        except gzip.BadGzipFile as e:
            print(f"  non-gzip input -> BadGzipFile: {e}")

        print("\n=== 3. Reproducible output: mtime and file name ===")
        a, b = os.path.join(tmp, "a.gz"), os.path.join(tmp, "b.gz")
        for path in (a, b):
            with gzip.GzipFile(path, "wb", mtime=0) as f:
                f.write(data)
        blob_a, blob_b = open(a, "rb").read(), open(b, "rb").read()
        print(f"  same data, mtime=0, different file names: identical={blob_a == blob_b}")
        print(f"    because the header stores the name: {header_fields(blob_a)}")
        buffers = [io.BytesIO(), io.BytesIO()]
        for buf in buffers:
            gzip_into(buf, data)
        print(f"  GzipFile(fileobj=..., filename='', mtime=0) twice: identical={buffers[0].getvalue() == buffers[1].getvalue()}")
        digest = hashlib.sha256(buffers[0].getvalue()).hexdigest()[:16]
        print(f"    sha256 {digest}... (stable across runs, and across machines with the same zlib)")
        print(f"  BytesIO still open after GzipFile closed: {not buffers[0].closed}")

        print("\n=== 4. Streaming a large file ===")
        big = os.path.join(tmp, "big.csv")
        with open(big, "wb") as f:
            for _ in range(20):
                f.write(data)
        start = time.perf_counter()
        gzip_file(big, big + ".gz")
        gunzip_file(big + ".gz", big + ".out")
        elapsed = time.perf_counter() - start
        same = open(big, "rb").read() == open(big + ".out", "rb").read()
        print(f"  {os.path.getsize(big):,} -> {os.path.getsize(big + '.gz'):,} -> {os.path.getsize(big + '.out'):,} bytes "
              f"in 1 MiB chunks, {elapsed:.2f} s; identical: {same}")

    print(f"\n=== 5. gzip vs bz2 vs lzma on {len(data):,} bytes (best of 3) ===")
    print(f"  {'codec':<7} {'bytes':>9} {'ratio':>6} {'comp ms':>8} {'decomp ms':>10}")
    for r in compare(data):
        print(f"  {r.codec:<7} {r.size:>9,} {len(data) / r.size:>5.1f}x {r.compress_s * 1000:>8.1f} {r.decompress_s * 1000:>10.1f}")
    print("  gzip wins on decompression speed and compatibility; bz2/lzma trade time for size.")
    print("  Level 9 rarely buys much over 6 in size; compare their sizes and times above.")
