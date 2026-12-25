"""The 6-digit codes of an authenticator app (TOTP, RFC 6238), the second sign-in step of administrators (R19)."""
import base64
import hmac
import secrets
import struct
import time
from urllib.parse import quote

import segno

STEP_SECONDS = 30


def new_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode()


def code_at(secret, step):
    digest = hmac.digest(base64.b32decode(secret), struct.pack(">Q", step), "sha1")
    start = digest[-1] & 15
    return f"{(int.from_bytes(digest[start:start + 4], 'big') & 0x7FFFFFFF) % 1_000_000:06d}"


def matching_step(secret, code):
    """The 30-second step this code belongs to, or None. A phone clock may be one step fast or slow."""
    code = "".join(str(code or "").split())
    now = int(time.time()) // STEP_SECONDS
    return next((step for step in (now, now - 1, now + 1)
                 if hmac.compare_digest(code_at(secret, step).encode(), code.encode())), None)


def qr_code(username, secret):
    """The picture that an authenticator app scans, as SVG."""
    link = f"otpauth://totp/LogiTrack:{quote(username)}?secret={secret}&issuer=LogiTrack"
    return segno.make(link).svg_inline(scale=5, border=4, light="#fff")
