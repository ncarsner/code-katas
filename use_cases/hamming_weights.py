"""Hamming weights, parity bits, and Hamming codes: exercises with practical uses.

1. Hamming weight (popcount)      -> count set bits; flags, bitsets
2. Parity bit                     -> detect 1-bit errors (UART, memory, barcodes)
3. Hamming distance               -> how different two values are; near-duplicate hashes
4. Hamming(7,4)                   -> locate + CORRECT a 1-bit error via the syndrome
5. SECDED Hamming(8,4)            -> correct 1-bit, DETECT 2-bit (ECC RAM)
6. XOR parity block (RAID-5 style) -> rebuild a lost block from the survivors
"""

import random
from functools import reduce
from operator import xor

# --- 1. Hamming weight ----------------------------------------------------------


def weight_builtin(n: int) -> int:
    """Python 3.10+: fastest, C-level popcount."""
    return n.bit_count()


def weight_kernighan(n: int) -> int:
    """n & (n - 1) clears the lowest set bit: loops once per set bit, not per bit."""
    count = 0
    while n:
        n &= n - 1
        count += 1
    return count


def weight_string(n: int) -> int:
    """Readable but slowest: builds a string."""
    return bin(n).count("1")


# Use case: permission flags packed into one int.
READ, WRITE, EXEC, ADMIN = 1, 2, 4, 8
"""Permission flags as bits. Linux style.
-rwxr-x--- = 0b111010000    # chmod 750
-rwxr-xr-- = 0b111010100    # chmod 754
-rw-r----- = 0b110100000    # chmod 640
-rwx------ = 0b111000000    # chmod 700
-r--r----- = 0b100100000    # chmod 440
"""


def permission_count(flags: int) -> int:
    return flags.bit_count()


# --- 2. Parity bit --------------------------------------------------------------


def parity(n: int) -> int:
    """1 if odd number of set bits, else 0."""
    return n.bit_count() & 1


def add_even_parity(byte: int) -> int:
    """Append parity as bit 8 so the 9-bit word always has an even weight."""
    return (byte << 1) | parity(byte)


def check_even_parity(word: int) -> bool:
    """True if no error detected. Catches any ODD number of flipped bits; misses even."""
    return parity(word) == 0


# --- 3. Hamming distance --------------------------------------------------------


def hamming_distance(a: int, b: int) -> int:
    """XOR leaves 1s exactly where a and b differ; count them."""
    return (a ^ b).bit_count()


def simhash(text: str, bits: int = 64) -> int:
    """Similar texts -> hashes with small Hamming distance (near-duplicate detection).

    Each word votes +1/-1 per bit position; the sign of the tally sets the bit.
    Stable hash (not built-in hash(), which is salted per process).
    """
    import hashlib

    tally = [0] * bits
    for word in text.lower().split():
        h = int.from_bytes(
            hashlib.blake2b(word.encode(), digest_size=bits // 8).digest(), "big"
        )
        for i in range(bits):
            tally[i] += 1 if (h >> i) & 1 else -1
    return sum(1 << i for i, t in enumerate(tally) if t > 0)


# --- 4. Hamming(7,4) ------------------------------------------------------------
#
# Positions 1..7; parity bits sit at powers of two (1, 2, 4), data at 3, 5, 6, 7.
# Parity bit p covers every position whose index has bit p set.
# On receive, recomputing the parity checks gives the SYNDROME; it equals the
# position of the flipped bit (0 = no error). That's the whole trick.


def hamming74_encode(nibble: int) -> int:
    """4 data bits -> 7-bit codeword (bit i-1 of the int holds position i)."""
    d = [(nibble >> i) & 1 for i in range(4)]  # d0..d3
    code = [0] * 8  # index 1..7 used
    code[3], code[5], code[6], code[7] = d
    for p in (1, 2, 4):
        code[p] = reduce(xor, (code[i] for i in range(1, 8) if i & p and i != p))
    return sum(code[i] << (i - 1) for i in range(1, 8))


def hamming74_syndrome(word: int) -> int:
    """XOR of the positions of all set bits: 0 if valid, else the error position."""
    return reduce(xor, (i for i in range(1, 8) if (word >> (i - 1)) & 1), 0)


def hamming74_decode(word: int) -> tuple[int, int]:
    """Return (nibble, corrected_position). Position 0 = no error found."""
    pos = hamming74_syndrome(word)
    if pos:
        word ^= 1 << (pos - 1)
    bits = [(word >> (i - 1)) & 1 for i in (3, 5, 6, 7)]
    return sum(b << i for i, b in enumerate(bits)), pos


# --- 5. SECDED: Hamming(7,4) + overall parity bit -------------------------------
#
# Hamming(7,4) alone MISCORRECTS a 2-bit error (syndrome points at a third bit).
# An 8th bit = parity of all 7 tells the cases apart:
#   syndrome 0, overall ok    -> no error
#   syndrome x, overall bad   -> 1-bit error at x: correct it
#   syndrome x, overall ok    -> 2-bit error: detect, can't correct
#   syndrome 0, overall bad   -> the overall parity bit itself flipped


def secded_encode(nibble: int) -> int:
    code = hamming74_encode(nibble)
    return code | (parity(code) << 7)


def secded_decode(word: int) -> tuple[int | None, str]:
    """Return (nibble or None, status)."""
    code, overall_ok = word & 0x7F, parity(word) == 0
    syn = hamming74_syndrome(code)
    if syn == 0 and overall_ok:
        return hamming74_decode(code)[0], "ok"
    if syn and not overall_ok:
        return hamming74_decode(code)[0], f"corrected bit {syn}"
    if syn and overall_ok:
        return None, "double error detected"
    return hamming74_decode(code)[0], "parity bit flipped"


def encode_bytes(data: bytes) -> list[int]:
    """Each byte -> two SECDED codewords (high nibble, low nibble): 2x overhead."""
    return [secded_encode(n) for b in data for n in (b >> 4, b & 0xF)]


def decode_bytes(words: list[int]) -> tuple[bytes, list[str]]:
    nibbles, issues = [], []
    for i, w in enumerate(words):
        n, status = secded_decode(w)
        if status != "ok":
            issues.append(f"word {i}: {status}")
        nibbles.append(n if n is not None else 0)
    return bytes((hi << 4) | lo for hi, lo in zip(nibbles[::2], nibbles[1::2])), issues


def noisy_channel(words: list[int], flips: int, rng: random.Random) -> list[int]:
    """Flip `flips` random bits, each in a different word."""
    out = words[:]
    for idx in rng.sample(range(len(out)), flips):
        out[idx] ^= 1 << rng.randrange(8)
    return out


# --- 6. XOR parity block (RAID-5 style) -----------------------------------------
#
# parity = A ^ B ^ C. Lose any one block: XOR the survivors with parity to rebuild it.


def parity_block(blocks: list[bytes]) -> bytes:
    return bytes(reduce(xor, col) for col in zip(*blocks))


def rebuild(survivors: list[bytes], parity: bytes) -> bytes:
    return parity_block([*survivors, parity])


# --- Exercises (self-checking) ---------------------------------------------------


def exercise_1_weights():
    print("\n1. Hamming weight")
    for n in (0, 1, 0b1011, 255, 2**64 - 1):
        assert weight_builtin(n) == weight_kernighan(n) == weight_string(n)
        print(f"  {n:>20} -> {n.bit_count()} set bits")
    user = READ | WRITE | ADMIN
    print(f"  READ|WRITE|ADMIN = {user:04b} -> {permission_count(user)} permissions")


def exercise_2_parity():
    print("\n2. Parity bit")
    byte = 0b1011_0010
    word = add_even_parity(byte)
    print(f"  byte {byte:08b} + parity -> {word:09b}  valid={check_even_parity(word)}")
    one_flip = word ^ 0b100
    two_flips = word ^ 0b110
    print(f"  1 bit flipped  -> valid={check_even_parity(one_flip)}  (detected)")
    print(
        f"  2 bits flipped -> valid={check_even_parity(two_flips)}  (missed: parity's limit)"
    )
    assert (
        check_even_parity(word)
        and not check_even_parity(one_flip)
        and check_even_parity(two_flips)
    )


def exercise_3_distance():
    print("\n3. Hamming distance")
    print(f"  d(0b1011101, 0b1001001) = {hamming_distance(0b1011101, 0b1001001)}")
    a = simhash("the quick brown fox jumps over the lazy dog")
    b = simhash("the quick brown fox jumped over the lazy dog")
    c = simhash("quarterly revenue grew across all regions this year")
    print(f"  simhash near-duplicate distance: {hamming_distance(a, b)} / 64")
    print(f"  simhash unrelated distance:      {hamming_distance(a, c)} / 64")
    assert hamming_distance(a, b) < hamming_distance(a, c)


def exercise_4_hamming74():
    print("\n4. Hamming(7,4): correct any single-bit error")
    for nibble in range(16):
        code = hamming74_encode(nibble)
        assert hamming74_decode(code) == (nibble, 0)
        for pos in range(1, 8):  # every possible single flip
            assert hamming74_decode(code ^ (1 << (pos - 1))) == (nibble, pos)
    code = hamming74_encode(0b1011)
    bad = code ^ (1 << 4)  # flip position 5
    print(f"  data 1011 -> code {code:07b}; received {bad:07b}")
    print(
        f"  syndrome -> position {hamming74_syndrome(bad)}; decoded {hamming74_decode(bad)[0]:04b}"
    )
    min_dist = min(
        hamming_distance(hamming74_encode(x), hamming74_encode(y))
        for x in range(16)
        for y in range(x + 1, 16)
    )
    print(
        f"  min distance between codewords = {min_dist} (>=3 is what allows 1-bit correction)"
    )


def exercise_5_secded():
    print("\n5. SECDED over a noisy channel")
    msg = b"Parity saves the day."
    rng = random.Random(7)
    words = encode_bytes(msg)
    for label, received in [
        ("1 flip in 5 words", noisy_channel(words, 5, rng)),
        (
            "2 flips in one word",
            [w ^ (0b11 << 2) if i == 3 else w for i, w in enumerate(words)],
        ),
    ]:
        out, issues = decode_bytes(received)
        print(f"  {label}: {out!r}")
        for issue in issues:
            print(f"    {issue}")
    out, _ = decode_bytes(noisy_channel(words, 5, random.Random(7)))
    assert out == msg


def exercise_6_raid():
    print("\n6. XOR parity block: rebuild a lost disk")
    disks = [b"alpha---", b"bravo---", b"charlie-"]
    p = parity_block(disks)
    lost = disks.pop(1)
    restored = rebuild(disks, p)
    print(f"  lost {lost!r}, rebuilt {restored!r}")
    assert restored == lost


if __name__ == "__main__":
    exercise_1_weights()
    exercise_2_parity()
    exercise_3_distance()
    exercise_4_hamming74()
    exercise_5_secded()
    exercise_6_raid()
    print("\nAll exercises passed.")
