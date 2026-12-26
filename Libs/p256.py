"""NIST P-256 key pairs and ECDSA-SHA256 signatures in pure Python (hashlib and secrets only).

The ticket-guard and device-guard keys need only key generation, the public point and DER signatures. A
pure-Python implementation keeps the packaged app free of PyCryptodome's elliptic-curve modules, which it loads
dynamically (importlib) together with native libraries that the Nuitka bundle does not pick up.
"""
import hashlib
import secrets

P = 0xffffffff00000001000000000000000000000000ffffffffffffffffffffffff
A = P - 3
B = 0x5ac635d8aa3a93e7b3ebbd55769886bc651d06b0cc53b0f63bce3c3e27d2604b
N = 0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551
G = (0x6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296,
     0x4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5)


def _double(point):
    """Jacobian doubling (a = -3)."""
    x, y, z = point
    if not y:
        return (0, 1, 0)
    yy = y * y % P
    s = 4 * x * yy % P
    zz = z * z % P
    m = 3 * (x - zz) * (x + zz) % P
    x3 = (m * m - 2 * s) % P
    return (x3, (m * (s - x3) - 8 * yy * yy) % P, 2 * y * z % P)


def _add(p1, p2):
    """Jacobian addition."""
    if not p1[2]:
        return p2
    if not p2[2]:
        return p1
    x1, y1, z1 = p1
    x2, y2, z2 = p2
    z1z1, z2z2 = z1 * z1 % P, z2 * z2 % P
    u1, u2 = x1 * z2z2 % P, x2 * z1z1 % P
    s1, s2 = y1 * z2 * z2z2 % P, y2 * z1 * z1z1 % P
    if u1 == u2:
        return _double(p1) if s1 == s2 else (0, 1, 0)
    h, r = (u2 - u1) % P, (s2 - s1) % P
    hh = h * h % P
    hhh = h * hh % P
    v = u1 * hh % P
    x3 = (r * r - hhh - 2 * v) % P
    return (x3, (r * (v - x3) - s1 * hhh) % P, h * z1 * z2 % P)


def _multiply(k, point=G):
    result, addend = (0, 1, 0), (point[0], point[1], 1)
    while k:
        if k & 1:
            result = _add(result, addend)
        addend = _double(addend)
        k >>= 1
    x, y, z = result
    if not z:
        raise ValueError('point at infinity')
    zi = pow(z, -1, P)
    return (x * zi * zi % P, y * zi * zi * zi % P)


def new_secret():
    """A private scalar in [1, n-1]."""
    return secrets.randbelow(N - 1) + 1


def public_point(secret):
    """The 65-byte uncompressed SEC1 point (04 || X || Y) of a private scalar."""
    if not 0 < int(secret) < N:
        raise ValueError('invalid P-256 private key')
    x, y = _multiply(int(secret))
    return b'\x04' + x.to_bytes(32, 'big') + y.to_bytes(32, 'big')


def _der_integer(value):
    raw = value.to_bytes((value.bit_length() + 7) // 8 or 1, 'big')
    if raw[0] & 0x80:
        raw = b'\x00' + raw
    return b'\x02' + bytes([len(raw)]) + raw


def sign(secret, message):
    """ECDSA over SHA-256 of message, DER-encoded (SEQUENCE {r, s}), with a fresh random nonce."""
    d = int(secret)
    if not 0 < d < N:
        raise ValueError('invalid P-256 private key')
    e = int.from_bytes(hashlib.sha256(message).digest(), 'big')
    while True:
        k = new_secret()
        r = _multiply(k)[0] % N
        if not r:
            continue
        s = pow(k, -1, N) * (e + r * d) % N
        if s:
            break
    body = _der_integer(r) + _der_integer(s)
    return b'\x30' + bytes([len(body)]) + body
