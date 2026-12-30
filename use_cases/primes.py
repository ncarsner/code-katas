"""modules > modules_pickle.py uses the pickle module to serialize and deserialize primes data.

Fermat's two-squares theorem: an odd prime p is a sum of two squares (p = a² + b²)
if and only if p ≡ 1 (mod 4). Primes ≡ 3 (mod 4) never are, because every square
is 0 or 1 (mod 4), so a sum of two squares is 0, 1 or 2 (mod 4), never 3.
The even prime 2 = 1² + 1² is the lone exception to the odd-prime rule.

Usage:
    python use_cases/primes.py            # plain list of primes below num
    python use_cases/primes.py --mod4     # split by residue mod 4, with a² + b²
"""

import argparse
from math import isqrt

num = 101


def primes_filters(num):
    primes = [
        x
        for x in range(2, num)
        if not any(x % y == 0 for y in range(2, int(x / 2) + 1))
    ]
    return primes


def two_squares(n: int) -> tuple[int, int] | None:
    """Return (a, b) with a <= b and a² + b² == n, or None if no such pair exists."""
    for a in range(isqrt(n // 2) + 1):
        b = isqrt(n - a * a)
        if a * a + b * b == n:
            return a, b
    return None


def mod4_split(primes: list[int]) -> tuple[dict[int, tuple[int, int]], list[int]]:
    """Split primes into sums of two squares (p = 2 or p ≡ 1 mod 4) and the rest (p ≡ 3 mod 4).

    Returns:
        A dict mapping each expressible prime to its (a, b) pair, and a list of the
        primes that cannot be written as a sum of two squares.
    """
    expressible: dict[int, tuple[int, int]] = {}
    inexpressible: list[int] = []
    for p in primes:
        pair = two_squares(p)
        # Brute-force search agrees with Fermat: found exactly when p == 2 or p % 4 == 1.
        assert (pair is not None) == (p == 2 or p % 4 == 1), p
        if pair:
            expressible[p] = pair
        else:
            inexpressible.append(p)
    return expressible, inexpressible


def show_mod4(primes: list[int]) -> None:
    """Print the two groups, with each expressible prime's a² + b² decomposition."""
    expressible, inexpressible = mod4_split(primes)

    print(f"p = 2 or p ≡ 1 (mod 4): sum of two squares ({len(expressible)})")
    for p, (a, b) in expressible.items():
        print(f"  {p:>5} = {a}² + {b}²")

    print(f"\np ≡ 3 (mod 4): not a sum of two squares ({len(inexpressible)})")
    print("  " + ", ".join(map(str, inexpressible)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "-n", "--num", type=int, default=num, help="upper bound (exclusive)"
    )
    parser.add_argument(
        "--mod4", action="store_true", help="separate primes by residue mod 4"
    )
    args = parser.parse_args()

    primes = primes_filters(args.num)
    if args.mod4:
        show_mod4(primes)
    else:
        print(primes)

"""Example output for num = 101
p = 2 or p ≡ 1 (mod 4): sum of two squares (12)
      2 = 1² + 1²
      5 = 1² + 2²
     13 = 2² + 3²
     17 = 1² + 4²
     29 = 2² + 5²
     37 = 1² + 6²
     41 = 4² + 5²
     53 = 2² + 7²
     61 = 5² + 6²
     73 = 3² + 8²
     89 = 5² + 8²
     97 = 4² + 9²

p ≡ 3 (mod 4): not a sum of two squares (13)
  3, 7, 11, 19, 23, 31, 43, 47, 59, 67, 71, 79, 83
"""
