import random


def _inv_rshift(y, s):
    x = y
    for _ in range(32 // s + 1):
        x = y ^ (x >> s)
    return x & 0xFFFFFFFF


def _inv_lshift(y, s, mask):
    x = y
    for _ in range(32 // s + 1):
        x = y ^ ((x << s) & mask)
    return x & 0xFFFFFFFF


def untemper(y):
    y = _inv_rshift(y, 18)
    y = _inv_lshift(y, 15, 0xEFC60000)
    y = _inv_lshift(y, 7, 0x9D2C5680)
    y = _inv_rshift(y, 11)
    return y


r = random.Random(0xC0FFEE)
observed = [r.getrandbits(32) for _ in range(624)]

clone = random.Random()
clone.setstate((3, tuple(untemper(v) for v in observed) + (624,), None))

# [clone.getrandbits(32) for _ in range(10)] == [r.getrandbits(32) for _ in range(10)]   # True

_p = [clone.getrandbits(32) for _ in range(10)]
_q = [r.getrandbits(32) for _ in range(10)]

print(_p == _q)
