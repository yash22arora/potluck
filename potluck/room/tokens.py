"""Identity without accounts.

A member token is `payload.signature`, both base64url: the payload names the
person and the device, the signature is HMAC-SHA256 under a key derived from
SECRET_KEY. It is not encrypted — there is nothing secret in it — only
tamper-proof. The server still checks the person against the database on every
request, so a reset claim or an expired guest stops working immediately even
though the token itself never expires.

Two other short-lived things are signed the same way:

  stream tickets  EventSource cannot send headers, so the live stream is opened
                  with a 2-minute ticket in the URL rather than the long-lived
                  token, which would otherwise end up in access logs.

Device ids are random strings the browser generates once. Only their SHA-256 is
stored, so a database leak gives nobody a way to impersonate a device.
"""

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass

from potluck.config import get_settings
from potluck.crypto import SecretKeyMissing

TICKET_TTL_SECONDS = 120
_PIN_ITERATIONS = 200_000


class InvalidToken(ValueError):
    pass


@dataclass(frozen=True)
class MemberClaims:
    person_id: int
    group_id: int
    device_key_hash: str


def _key(purpose: str) -> bytes:
    secret = get_settings().secret_key
    if not secret:
        raise SecretKeyMissing("SECRET_KEY is not set. Run `make env` to generate one.")
    # Domain separation: a stream ticket can never be replayed as a member
    # token, and neither shares a key with the Fernet cipher in crypto.py.
    return hashlib.sha256(f"potluck:{purpose}:{secret}".encode()).digest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(purpose: str, payload: dict) -> str:
    body = _b64(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
    sig = _b64(hmac.new(_key(purpose), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def _verify(purpose: str, token: str) -> dict:
    try:
        body, sig = token.split(".")
    except ValueError as exc:
        raise InvalidToken("malformed") from exc
    expected = _b64(hmac.new(_key(purpose), body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        raise InvalidToken("bad signature")
    try:
        return json.loads(_unb64(body))
    except (ValueError, UnicodeDecodeError) as exc:
        raise InvalidToken("bad payload") from exc


# --- devices and PINs ------------------------------------------------------


def hash_device(device_id: str) -> str:
    return hashlib.sha256(device_id.encode()).hexdigest()


def hash_pin(pin: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, _PIN_ITERATIONS)
    return f"pbkdf2_sha256${_PIN_ITERATIONS}${_b64(salt)}${_b64(digest)}"


def check_pin(pin: str, stored: str) -> bool:
    try:
        _, iterations, salt, digest = stored.split("$")
        actual = hashlib.pbkdf2_hmac("sha256", pin.encode(), _unb64(salt), int(iterations))
    except ValueError:
        return False
    return hmac.compare_digest(_b64(actual), digest)


# --- member tokens ---------------------------------------------------------


def issue_member_token(person_id: int, group_id: int, device_key_hash: str) -> str:
    return _sign("member", {"p": person_id, "g": group_id, "d": device_key_hash, "v": 1})


def read_member_token(token: str) -> MemberClaims:
    payload = _verify("member", token)
    try:
        return MemberClaims(
            person_id=int(payload["p"]),
            group_id=int(payload["g"]),
            device_key_hash=str(payload["d"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise InvalidToken("bad claims") from exc


# --- stream tickets --------------------------------------------------------


def issue_stream_ticket(person_id: int, now: float | None = None) -> str:
    expires = int((now or time.time()) + TICKET_TTL_SECONDS)
    return _sign("stream", {"p": person_id, "exp": expires})


def read_stream_ticket(ticket: str, now: float | None = None) -> int:
    payload = _verify("stream", ticket)
    if int(payload.get("exp", 0)) < (now or time.time()):
        raise InvalidToken("ticket expired")
    return int(payload["p"])


def new_code(nbytes: int = 12) -> str:
    """Invite and guest codes: unguessable, URL-safe, short enough to share."""
    return secrets.token_urlsafe(nbytes)
