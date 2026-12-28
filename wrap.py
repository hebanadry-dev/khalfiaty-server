"""Per-image unlock codes.

A code does not travel to any server. Each paid image has a small wrapped
record in the public catalogue: the address of the image, encrypted with a key
derived from the code itself. The app derives the key from what she types and
decrypts the address on the phone. No network round trip, no sleeping service,
nothing to keep awake.

The trade: the wrapped record is public, so a code can be attacked offline.
That is why codes are 12 characters from a 32 letter alphabet (60 bits) and
the key comes from PBKDF2 with 300k rounds.
"""

import base64
import hashlib
import os
import secrets

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
CODE_LEN = 12
ITERATIONS = 300000


def new_code(length=CODE_LEN):
    return "".join(secrets.choice(ALPHABET) for _ in range(length))


def pretty(code):
    """XXXX-XXXX-XXXX, the way she will send it."""
    code = normalise(code)
    return "-".join(code[i:i + 4] for i in range(0, len(code), 4))


def normalise(code):
    return "".join(c for c in (code or "").upper() if c in ALPHABET)


def _key(code, salt, iterations):
    return hashlib.pbkdf2_hmac("sha1", normalise(code).encode("utf-8"), salt, iterations, 32)


def wrap(code, path, image_id, iterations=ITERATIONS):
    """Encrypt the image address under the code. image_id is bound as AAD."""
    salt = os.urandom(16)
    iv = os.urandom(12)
    key = _key(code, salt, iterations)
    ct = AESGCM(key).encrypt(iv, path.encode("utf-8"), image_id.encode("utf-8"))
    b = lambda raw: base64.b64encode(raw).decode("ascii")
    return {"s": b(salt), "i": b(iv), "c": b(ct), "k": iterations}


def unwrap(code, record, image_id):
    """Reference implementation, used by the tests. Returns the path or None."""
    try:
        salt = base64.b64decode(record["s"])
        iv = base64.b64decode(record["i"])
        ct = base64.b64decode(record["c"])
        iterations = int(record.get("k", ITERATIONS))
        key = _key(code, salt, iterations)
        return AESGCM(key).decrypt(iv, ct, image_id.encode("utf-8")).decode("utf-8")
    except Exception:
        return None
