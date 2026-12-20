"""Password hashing algorithm, with simple, peppered, and salted examples"""

import hashlib
import hmac
import secrets

# ruff: noqa: S105
# fmt: off
users = {
    "Alex":     "Password123!",
    "Blake":    "Secret456!",
    "Chris":    "MyPass789!",
    "Dylan":    "Pass000!",
    "Elliott":  "376ba!bbcyu*_",
    "Grey":     "!Cons0nant!",
    "Harper":   "Qwerty0(*&)",
    "Ivy":      "Password123!",
    "Jordan":   "Hello789!",
    "Kai":      "Dragon123!",
}

# Shared secret for the organization
pepper = secrets.token_bytes(32)

print(f"{'User':<10} {'Simple':<32} {'Pepper':<32} Salt + Pepper")
print("-" * 109)

for user, pwd in users.items():
    data = pwd.encode()

    # Simple hashing
    simple = hashlib.sha256(data).digest()

    # Hashing w/ pepper
    peppered = hmac.digest(pepper, data, "sha256")

    # Hashing w/ unique salt and shared pepper
    salt = secrets.token_bytes(16)
    salted = hashlib.pbkdf2_hmac("sha256", peppered, salt, 600_000)

    # Truncated output for display only
    print(
        f"{user:<10} {simple[:16].hex():<16} {peppered[:16].hex():<16} {salted[:16].hex()}"
    )
