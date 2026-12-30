from math import comb, expm1, log1p

pool_size = 69
num_selected = 5
bonus = 26

c = comb(pool_size, num_selected) * bonus
elements = [1_000 * i for i in range(1, 6)]


def lottery_probability():
    results = []

    for n in elements:
        # Probability of at least one collision
        collision = -expm1(sum(log1p(-i / c) for i in range(n))) if n <= c else 1.0

        # Expected unique and duplicate combinations
        unique = -c * expm1(n * log1p(-1 / c))
        duplicates = n - unique

        # Probability of winning, with and without collisions
        unadjusted = min(n / c, 1.0)
        adjusted = unique / c

        # Relative reduction in winning probability
        reduction = 1 - adjusted / unadjusted

        results.append(
            (n, collision, unique, duplicates, unadjusted, adjusted, reduction)
        )

    return results


print(f"Possible combinations: {c:,}\n")

for n, col, u, d, raw, adj, red in lottery_probability():
    print(
        f"{n:,} tickets\n"
        f"  Jackpot odds:          {c / n:,.0f}-to-1\n"
        f"  Collision probability: {col:.4%}\n"
        f"  Expected unique:       {u:,.4f}\n"
        f"  Expected duplicates:   {d:,.4f}\n"
        f"  Unadjusted win odds:   {raw:.6%}\n"
        f"  Adjusted win odds:     {adj:.6%}\n"
        f"  Relative reduction:    {red:.6%}\n"
    )
