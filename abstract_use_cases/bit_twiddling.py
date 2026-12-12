"""Bit -> Slice -> Index -> Tiny String use cases"""

import operator
import random

from prettytable import PrettyTable
from rich.color import Color, ColorSystem
from rich.console import Console
from rich.style import Style
from rich.text import Text


def bitmask_n_bits(n):
    return (1 << n) - 1  # fast way to get a bitmask of n bits


def bitmask_n_bits_slow(n):
    mask = 0
    for i in range(n):
        mask |= 1 << i
    return mask


def bitmask_slice_step(n):
    # step = n-bit mask: n=1 -> step 1 -> 'ab'; n>=2 -> step>=3 -> 'a'; n=0 -> ValueError (step 0)
    return "ab"[:: (1 << n) - 1]


def eight_way_choice_from_n_bits(n):
    nums = "01234567"
    return nums[n & 7]  # fast way to get a choice from 8 options based on n bits


def two_char_state_from_n_bits(n):
    # 2 flags -> 1 of 4 chars: bit0 = odd, bit1 = n < 1
    # even>0 -> 'a', odd>0 -> 'b', 0 -> 'c', negative odd -> 'd'
    return "abcd"[(n & 1) + (n < 1) * 2]


def two_bit_class_from_stepped_slice(n):
    return "0123"[
        (n & 3) :: 4
    ]  # fast way to get a two-bit class from a stepped slice based on n bits


OPS = {"&": operator.and_, "|": operator.or_, "^": operator.xor}
COLD, HOT = (40, 90, 255), (255, 40, 40)  # blue -> red


def cold_hot(value, lo, hi):
    """Lerp RGB cold->hot; value clamped to [lo, hi]."""
    t = 0.0 if hi <= lo else (value - lo) / (hi - lo)
    t = min(max(t, 0.0), 1.0)  # out-of-range (e.g. negative) -> end color, not invalid RGB
    return tuple(round(c + (h - c) * t) for c, h in zip(COLD, HOT))


def format_cell(value, hi):
    """0 -> '-', 1 -> '+', else colored number (ANSI via Rich); negatives get cold color."""
    if value == 0:
        return "-"
    if value == 1:
        return "+"
    r, g, b = cold_hot(value, 2, hi)
    style = Style(color=Color.from_rgb(r, g, b), bold=True)
    return style.render(str(value), color_system=ColorSystem.TRUECOLOR)


def bit_arrays(nums=range(1, 10), console=None):
    """Print &, |, ^ operator tables; returns {symbol: 2D list of raw results}."""
    nums = list(nums)
    console = console or Console()
    results = {}

    for symbol, func in OPS.items():
        grid = [[func(a, b) for b in nums] for a in nums]
        results[symbol] = grid
        hi = max((v for row in grid for v in row), default=0)

        table = PrettyTable([symbol, *map(str, nums)])
        table.align = "r"
        for a, row in zip(nums, grid):
            table.add_row([a, *(format_cell(v, hi) for v in row)])

        legend = f"  (2=cold -> {hi}=hot)" if hi > 2 else ""
        console.print(f"\n[bold]Operator: {symbol}[/]{legend}", highlight=False)
        console.print(Text.from_ansi(table.get_string()))

    return results


if __name__ == "__main__":
    # Example usage of bitmask_n_bits
    n = random.randint(1, 10)  # Randomly choose a number of bits between 1 and 10
    mask = bitmask_n_bits(n)
    print(f"Bitmask for {n} bits: {bin(mask)}")  # Output: n ones, e.g. n=5 -> 0b11111

    # Generate a random integer and apply the bitmask
    random_int = random.randint(0, 100)
    masked_value = random_int & mask
    print(f"Random integer: {random_int}, Masked value: {masked_value}")

    # Example usage of bitmask_n_bits_slow
    slow_mask = bitmask_n_bits_slow(n)
    print(f"Slow bitmask for {n} bits: {bin(slow_mask)}")  # Output: same as above

    # Example usage of bitmask_slice_step
    slice_result = bitmask_slice_step(n)
    print(
        f"Slice result for {n} bits: {slice_result}"
    )  # Output: 'ab' if n == 1, else 'a'

    # Example usage of eight_way_choice_from_n_bits
    choice = eight_way_choice_from_n_bits(n)
    print(
        f"Eight-way choice from {n} bits: {choice}"
    )  # Output: a digit from '0' to '7' based on n bits

    # Example usage of two_char_state_from_n_bits
    state = two_char_state_from_n_bits(n)
    print(
        f"Four-way state from {n} bits: {state}"
    )  # Output: 'a' (even) or 'b' (odd) for n in 1..10; 'c'/'d' need n < 1

    # Example usage of two_bit_class_from_stepped_slice
    bit_class = two_bit_class_from_stepped_slice(n)
    print(
        f"Two-bit class from stepped slice for {n} bits: {bit_class}"
    )  # Output: '0'-'3', same as str(n & 3)

    bit_arrays()
