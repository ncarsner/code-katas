import hashlib
import hmac
import os
import secrets
from datetime import date, datetime

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

# print(datetime.today().date().strftime("%Y%m%d"))


# def xor_cipher(data, key):
#    return bytes([b ^ key for b in data])


def xor_cipher(text, key):
    """Repeating-key XOR. Weak: known plaintext reveals the key."""
    res = []
    for i, char in enumerate(text):
        key_char = key[i % len(key)]
        xor_val = ord(char) ^ ord(key_char)
        res.append(chr(xor_val))
        # res.append(ord(char) ^ key)
    return "".join(res)


# --- HMAC version: date rotates the key, SECRET protects it ---------------------
#
# daily_key = HMAC(SECRET, date) -> new key each day; useless without SECRET.
# Per-message random nonce -> same-day messages never share a keystream.
# Keystream = HMAC(enc_key, nonce || counter) blocks (stdlib-only stream cipher).
# Tag = HMAC(mac_key, date || nonce || ciphertext) -> tampering detected.
# Kata/demo only; real use: AES-GCM or Fernet from the `cryptography` package.

NONCE_LEN = 16
TAG_LEN = 32


def daily_key(secret: bytes, day: date) -> bytes:
    """Derive the day's key from the long-term secret."""
    return hmac.new(secret, day.isoformat().encode(), hashlib.sha256).digest()


def _subkeys(key: bytes) -> tuple[bytes, bytes]:
    """Separate keys for encryption and authentication."""
    enc = hmac.new(key, b"enc", hashlib.sha256).digest()
    mac = hmac.new(key, b"mac", hashlib.sha256).digest()
    return enc, mac


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    blocks = []
    for counter in range(-(-length // 32)):  # ceil(length / 32) SHA-256 blocks
        blocks.append(
            hmac.new(
                enc_key, nonce + counter.to_bytes(8, "big"), hashlib.sha256
            ).digest()
        )
    return b"".join(blocks)[:length]


def hmac_encrypt(message: str, secret: bytes, day: date) -> bytes:
    """Return nonce || ciphertext || tag."""
    enc_key, mac_key = _subkeys(daily_key(secret, day))
    nonce = secrets.token_bytes(NONCE_LEN)
    data = message.encode()
    ct = bytes(a ^ b for a, b in zip(data, _keystream(enc_key, nonce, len(data))))
    tag = hmac.new(
        mac_key, day.isoformat().encode() + nonce + ct, hashlib.sha256
    ).digest()
    return nonce + ct + tag


def hmac_decrypt(blob: bytes, secret: bytes, day: date) -> str:
    """Verify tag, then decrypt; raises ValueError on wrong secret/day or tampering."""
    if len(blob) < NONCE_LEN + TAG_LEN:
        raise ValueError("ciphertext too short")
    enc_key, mac_key = _subkeys(daily_key(secret, day))
    nonce, ct, tag = blob[:NONCE_LEN], blob[NONCE_LEN:-TAG_LEN], blob[-TAG_LEN:]
    expected = hmac.new(
        mac_key, day.isoformat().encode() + nonce + ct, hashlib.sha256
    ).digest()
    if not hmac.compare_digest(tag, expected):
        raise ValueError("authentication failed: wrong secret/day or tampered message")
    return bytes(
        a ^ b for a, b in zip(ct, _keystream(enc_key, nonce, len(ct)))
    ).decode()


# --- X25519 key agreement: shared secret without ever sending it ---------------
#
# Each party: private key (never leaves device) + public key (shareable anywhere).
# my_private + their_public -> same 32-byte value on both sides (Diffie-Hellman).
# Eavesdropper holding both public keys cannot compute it.
# Raw DH output -> HKDF -> usable secret; feeds hmac_encrypt/daily_key above.
# Gap: public keys must be authentic -> compare fingerprints out-of-band (MITM).


def generate_keypair() -> tuple[X25519PrivateKey, bytes]:
    """New private key + its raw 32-byte public key (safe to publish)."""
    private = X25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    return private, public


def fingerprint(public: bytes) -> str:
    """Short human-comparable ID for a public key (read aloud / compare in person)."""
    digest = hashlib.sha256(public).hexdigest()[:20]
    return " ".join(digest[i : i + 4] for i in range(0, 20, 4))


def derive_shared_secret(my_private: X25519PrivateKey, their_public: bytes) -> bytes:
    """DH + HKDF -> 32-byte secret; both sides compute the same value."""
    raw = my_private.exchange(X25519PublicKey.from_public_bytes(their_public))
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=b"code-katas xor_cipher x25519 demo",
    ).derive(raw)


def x25519_demo(message: str) -> None:
    print("\n--- X25519 key agreement ---")
    alex_priv, alex_pub = generate_keypair()
    blake_priv, blake_pub = generate_keypair()

    # only public keys cross the wire
    print("Alex public: ", alex_pub.hex(), f"[{fingerprint(alex_pub)}]")
    print("Blake public:", blake_pub.hex(), f"[{fingerprint(blake_pub)}]")

    alex_secret = derive_shared_secret(alex_priv, blake_pub)
    blake_secret = derive_shared_secret(blake_priv, alex_pub)
    print("Same secret on both sides:", alex_secret == blake_secret)

    # use it as the long-term secret for the HMAC scheme
    today = date.today()
    blob = hmac_encrypt(message, alex_secret, today)
    print("Alex -> Blake (hex):", blob.hex()[:64] + "...")
    print("Blake decrypts:", hmac_decrypt(blob, blake_secret, today))

    # Eve sees both public keys + ciphertext; her best move is her own key pair
    eve_priv, eve_pub = generate_keypair()
    eve_secret = derive_shared_secret(eve_priv, alex_pub)
    try:
        hmac_decrypt(blob, eve_secret, today)
    except ValueError as e:
        print("Eve (public keys only):", e)

    # MITM: Eve swaps in her public key; fingerprint check catches it
    print(
        "MITM swap caught by fingerprint check:",
        fingerprint(eve_pub) != fingerprint(blake_pub),
    )


if __name__ == "__main__":
    message = "this is a secret message"
    message = "Four score and 7 years ago, our Forefathers set forth."

    # --- weak: date-only key ---
    key = str(int(datetime.today().date().strftime("%Y%m%d")) % 256)

    encrypted = xor_cipher(message, key)

    print("Encrypted (repr):", repr(encrypted))
    print("Encrypted (hex):", encrypted.encode().hex())

    decrypted = xor_cipher(encrypted, key)
    print("Decrypted:", decrypted)

    # --- HMAC: secret + date ---
    # Secret from env (hex); else a throwaway random one for the demo.
    secret_hex = os.environ.get("XOR_CIPHER_SECRET")
    secret = bytes.fromhex(secret_hex) if secret_hex else secrets.token_bytes(32)
    today = date.today()

    blob = hmac_encrypt(message, secret, today)
    print("\nHMAC encrypted (hex):", blob.hex())
    print("HMAC decrypted:", hmac_decrypt(blob, secret, today))

    # same message, same day -> different ciphertext (random nonce)
    print("Same-day re-encrypt differs:", hmac_encrypt(message, secret, today) != blob)

    # knowing the date isn't enough
    try:
        hmac_decrypt(blob, secrets.token_bytes(32), today)
    except ValueError as e:
        print("Wrong secret:", e)

    # tampering detected
    tampered = bytearray(blob)
    tampered[NONCE_LEN] ^= 1
    try:
        hmac_decrypt(bytes(tampered), secret, today)
    except ValueError as e:
        print("Tampered:", e)

    x25519_demo(message)
