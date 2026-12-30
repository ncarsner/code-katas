print(0 & 1)  # 0 | False
print(0 & 1 == False)  # True
print(1 & 1)  # 1 | True
print(2 & 1)  # 0 | False
print(3 & 1)  # 1 | True

print(0b11111111)  # 255


def is_power_of_two_short(n: int) -> bool:
    return n & (n - 1) == 0


def is_power_of_two_correct(n: int) -> bool:
    return n > 0 and n & (n - 1) == 0


if __name__ == "__main__":
    nums = [8, 6, 0, -(2**31)]

    for n in nums:
        print(n, is_power_of_two_short(n), is_power_of_two_correct(n))
