"""Optional login + per-client access control for Project Overlord.

Disabled by default (local demo behaviour is unchanged). Enable it with environment variables:

    OVERLORD_AUTH_USERS="alice:s3cret:acme|globex,ops:pbkdf2...:*"

Each entry is ``username:password:clients`` separated by commas. ``clients`` is a ``|``-separated
list of client ids the user may open, or ``*`` for every client (including creating new ones).
A password may be stored as ``sha256:<hex digest>`` instead of plain text. For a single admin you
can use OVERLORD_AUTH_USER / OVERLORD_AUTH_PASSWORD instead.

Credentials are compared in constant time. This is a simple shared-secret login for small
deployments, not a replacement for SSO; put the app behind HTTPS.
"""
from __future__ import annotations

import hashlib
import hmac
import os
from dataclasses import dataclass

ALL_CLIENTS = "*"


@dataclass(frozen=True)
class AuthUser:
    username: str
    secret: str  # plain text or "sha256:<hex>"
    clients: frozenset[str]

    @property
    def is_admin(self) -> bool:
        return ALL_CLIENTS in self.clients


def _normalize_client(raw: str) -> str:
    return raw.strip().lower()


def load_users(environ: dict[str, str] | None = None) -> dict[str, AuthUser]:
    env = os.environ if environ is None else environ
    users: dict[str, AuthUser] = {}
    for entry in (env.get("OVERLORD_AUTH_USERS", "") or "").split(","):
        entry = entry.strip()
        if not entry:
            continue
        parts = entry.split(":")
        if len(parts) < 2 or not parts[0].strip() or not parts[1]:
            raise ValueError("OVERLORD_AUTH_USERS entries must look like user:password[:client1|client2|*]")
        username = parts[0].strip()
        # a "sha256:<hex>" password contains a colon, so rejoin accordingly
        if parts[1] == "sha256" and len(parts) >= 3:
            secret = "sha256:" + parts[2]
            rest = parts[3:]
        else:
            secret = parts[1]
            rest = parts[2:]
        clients_raw = rest[0] if rest else ""
        clients = frozenset(_normalize_client(c) for c in clients_raw.split("|") if c.strip())
        users[username] = AuthUser(username, secret, clients or frozenset({ALL_CLIENTS}))
    single_user = (env.get("OVERLORD_AUTH_USER", "") or "").strip()
    single_pw = env.get("OVERLORD_AUTH_PASSWORD", "") or ""
    if single_user and single_pw and single_user not in users:
        users[single_user] = AuthUser(single_user, single_pw, frozenset({ALL_CLIENTS}))
    return users


def auth_enabled(environ: dict[str, str] | None = None) -> bool:
    return bool(load_users(environ))


def hash_password(password: str) -> str:
    return "sha256:" + hashlib.sha256(password.encode("utf-8")).hexdigest()


def _matches(secret: str, supplied: str) -> bool:
    if secret.startswith("sha256:"):
        supplied = hash_password(supplied)
    return hmac.compare_digest(secret.encode("utf-8"), supplied.encode("utf-8"))


def authenticate(username: str, password: str, environ: dict[str, str] | None = None) -> bool:
    """Gradio ``auth`` callable. Always does one comparison so timing does not reveal valid names."""
    users = load_users(environ)
    user = users.get((username or "").strip())
    candidate = user.secret if user else "sha256:" + "0" * 64
    ok = _matches(candidate, password or "")
    return bool(user) and ok


def allowed_clients(username: str | None, known_clients: list[str], environ: dict[str, str] | None = None) -> list[str]:
    user = load_users(environ).get((username or "").strip())
    if user is None:
        return []
    if user.is_admin:
        return list(known_clients)
    return [c for c in known_clients if _normalize_client(c) in user.clients]


def can_access(username: str | None, client_id: str, environ: dict[str, str] | None = None) -> bool:
    """True when auth is off, or the signed-in user may open ``client_id``."""
    users = load_users(environ)
    if not users:
        return True
    user = users.get((username or "").strip())
    if user is None:
        return False
    return user.is_admin or _normalize_client(client_id) in user.clients


def can_create_clients(username: str | None, environ: dict[str, str] | None = None) -> bool:
    users = load_users(environ)
    if not users:
        return True
    user = users.get((username or "").strip())
    return bool(user and user.is_admin)
