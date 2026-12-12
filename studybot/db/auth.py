"""Single-owner browser sessions, manual MCP tokens, and OAuth grant storage."""

import hashlib
import hmac
import json
import os
import secrets
from datetime import datetime, timedelta, timezone

from studybot.db.connection import get_connection

SESSION_TTL = timedelta(days=30)
ACCESS_TTL = timedelta(hours=1)
REFRESH_TTL = timedelta(days=30)
AUTH_REQUEST_TTL = timedelta(minutes=10)
AUTH_CODE_TTL = timedelta(minutes=5)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _raw() -> str:
    return secrets.token_urlsafe(32)


def _hash(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


def _password_hash(password: str, salt: bytes | None = None) -> tuple[bytes, bytes]:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return salt, digest


def _new_session(conn, user_id: int) -> str:
    token = _raw()
    now = _now()
    conn.execute(
        "INSERT INTO web_sessions (user_id, token_hash, created_at, expires_at) VALUES (?, ?, ?, ?)",
        (user_id, _hash(token), _stamp(now), _stamp(now + SESSION_TTL)),
    )
    return token


def register_owner(username: str, password: str, bootstrap_key: str) -> str:
    if not all(isinstance(value, str) for value in (username, password, bootstrap_key)):
        raise ValueError("invalid registration details")
    username = username.strip().lower()
    expected = os.environ.get("STUDYBOT_WEB_BOOTSTRAP_KEY", "")
    if len(expected) < 32 or not hmac.compare_digest(bootstrap_key, expected):
        raise ValueError("registration is not available")
    if not username or len(username) > 80:
        raise ValueError("username must be between 1 and 80 characters")
    if len(password) < 12 or len(password) > 1024:
        raise ValueError("password must be between 12 and 1024 characters")
    if len(bootstrap_key) > 256:
        raise ValueError("invalid registration details")
    salt, digest = _password_hash(password)
    now = _stamp(_now())
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM web_users LIMIT 1").fetchone():
            raise ValueError("the owner account has already been created")
        cursor = conn.execute(
            "INSERT INTO web_users (username, password_salt, password_hash, created_at) VALUES (?, ?, ?, ?)",
            (username, salt, digest, now),
        )
        return _new_session(conn, int(cursor.lastrowid))


def login(username: str, password: str) -> str | None:
    if not isinstance(username, str) or not isinstance(password, str) or len(password) > 1024:
        return None
    username = username.strip().lower()
    with get_connection() as conn:
        row = conn.execute(
            "SELECT id, password_salt, password_hash FROM web_users WHERE username = ?",
            (username,),
        ).fetchone()
        if row is None:
            return None
        _, candidate = _password_hash(password, bytes(row["password_salt"]))
        if not hmac.compare_digest(candidate, bytes(row["password_hash"])):
            return None
        return _new_session(conn, int(row["id"]))


def authenticate_session(token: str) -> int | None:
    if not token:
        return None
    now = _stamp(_now())
    with get_connection() as conn:
        candidate = conn.execute(
            "SELECT id, user_id, token_hash FROM web_sessions WHERE token_hash = ? "
            "AND expires_at > ? AND revoked_at IS NULL",
            (_hash(token), now),
        ).fetchone()
        if candidate and hmac.compare_digest(bytes(candidate["token_hash"]), _hash(token)):
            conn.execute("UPDATE web_sessions SET last_used_at = ? WHERE id = ?", (now, candidate["id"]))
            return int(candidate["user_id"])
    return None

def logout(token: str) -> None:
    if token:
        with get_connection() as conn:
            conn.execute(
                "UPDATE web_sessions SET revoked_at = ? WHERE token_hash = ? AND revoked_at IS NULL",
                (_stamp(_now()), _hash(token)),
            )


def _create_secret(conn, table: str, values: tuple, column_names: str) -> tuple[int, str]:
    token = _raw()
    cursor = conn.execute(
        f"INSERT INTO {table} ({column_names}) VALUES ({','.join('?' for _ in values)})",
        (*values, _hash(token)),
    )
    return int(cursor.lastrowid), token


def create_api_token(user_id: int, name: str) -> dict:
    if not isinstance(name, str):
        raise ValueError("name must be a string")
    name = name.strip()
    if not name or len(name) > 100:
        raise ValueError("name must be between 1 and 100 characters")
    now = _stamp(_now())
    with get_connection() as conn:
        token_id, token = _create_secret(
            conn,
            "api_tokens",
            (user_id, name, now),
            "user_id, name, created_at, token_hash",
        )
    return {"id": token_id, "name": name, "created_at": now, "token": token}


def list_api_tokens(user_id: int) -> list[dict]:
    with get_connection() as conn:
        return [dict(row) for row in conn.execute(
            "SELECT id, name, created_at, last_used_at FROM api_tokens "
            "WHERE user_id = ? AND revoked_at IS NULL ORDER BY created_at DESC",
            (user_id,),
        ).fetchall()]


def revoke_api_token(user_id: int, token_id: int) -> bool:
    with get_connection() as conn:
        cursor = conn.execute(
            "UPDATE api_tokens SET revoked_at = ? WHERE user_id = ? AND id = ? AND revoked_at IS NULL",
            (_stamp(_now()), user_id, token_id),
        )
        return cursor.rowcount == 1


def authenticate_api_token(token: str) -> int | None:
    if not token:
        return None
    digest = _hash(token)
    with get_connection() as conn:
        row = conn.execute(
            "SELECT id, user_id, token_hash FROM api_tokens WHERE token_hash = ? AND revoked_at IS NULL",
            (digest,),
        ).fetchone()
        if row and hmac.compare_digest(bytes(row["token_hash"]), digest):
            conn.execute("UPDATE api_tokens SET last_used_at = ? WHERE id = ?", (_stamp(_now()), row["id"]))
            return int(row["user_id"])
    return None


def register_oauth_client(client_name: str, redirect_uris: list[str]) -> dict:
    if not isinstance(redirect_uris, list) or not redirect_uris or len(redirect_uris) > 20:
        raise ValueError("redirect_uris must contain between 1 and 20 entries")
    from urllib.parse import urlsplit

    for uri in redirect_uris:
        if not isinstance(uri, str) or len(uri) > 2048:
            raise ValueError("redirect URIs must be strings")
        parsed = urlsplit(uri)
        loopback = parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        if (parsed.scheme != "https" and not loopback) or not parsed.netloc or parsed.username or parsed.password or parsed.fragment:
            raise ValueError("redirect URIs must use HTTPS or loopback HTTP")
    client_id = _raw()
    now = _stamp(_now())
    name = (client_name.strip() if isinstance(client_name, str) else "MCP client")[:120]
    if not name:
        name = "MCP client"
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cutoff = _stamp(_now() - timedelta(days=30))
        stale = [row["client_id"] for row in conn.execute(
            "SELECT c.client_id FROM oauth_clients c WHERE COALESCE(c.last_used_at, c.created_at) <= ? "
            "AND (NOT EXISTS (SELECT 1 FROM oauth_grants g WHERE g.client_id = c.client_id) OR "
            "EXISTS (SELECT 1 FROM oauth_grants g WHERE g.client_id = c.client_id "
            "AND g.revoked_at IS NOT NULL AND g.revoked_at <= ?))",
            (cutoff, cutoff),
        ).fetchall()]
        for stale_id in stale:
            for table in ("oauth_authorization_requests", "oauth_authorization_codes", "oauth_access_tokens",
                          "oauth_refresh_tokens", "oauth_grants"):
                conn.execute(f"DELETE FROM {table} WHERE client_id = ?", (stale_id,))
            conn.execute("DELETE FROM oauth_clients WHERE client_id = ?", (stale_id,))
        conn.execute(
            "INSERT INTO oauth_clients (client_id, client_name, redirect_uris, created_at, last_used_at) VALUES (?, ?, ?, ?, NULL)",
            (client_id, name, json.dumps(redirect_uris), now),
        )
    return {"client_id": client_id, "client_name": name, "redirect_uris": redirect_uris,
            "token_endpoint_auth_method": "none", "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "client_id_issued_at": int(_now().timestamp())}


def get_oauth_client(client_id: str) -> dict | None:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM oauth_clients WHERE client_id = ?", (client_id,)).fetchone()
    if row is None:
        return None
    return {"client_id": row["client_id"], "client_name": row["client_name"],
            "redirect_uris": json.loads(row["redirect_uris"])}


def touch_oauth_client(client_id: str) -> None:
    with get_connection() as conn:
        conn.execute("UPDATE oauth_clients SET last_used_at = ? WHERE client_id = ?",
                     (_stamp(_now()), client_id))


def list_oauth_clients(user_id: int) -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT c.client_id, c.client_name, g.created_at FROM oauth_grants g "
            "JOIN oauth_clients c ON c.client_id = g.client_id WHERE g.user_id = ? AND g.revoked_at IS NULL "
            "ORDER BY g.created_at DESC", (user_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def revoke_oauth_client(user_id: int, client_id: str) -> bool:
    with get_connection() as conn:
        cursor = conn.execute(
            "UPDATE oauth_grants SET revoked_at = ? WHERE user_id = ? AND client_id = ? AND revoked_at IS NULL",
            (_stamp(_now()), user_id, client_id),
        )
        conn.execute(
            "UPDATE oauth_access_tokens SET revoked_at = ? WHERE user_id = ? AND client_id = ? AND revoked_at IS NULL",
            (_stamp(_now()), user_id, client_id),
        )
        conn.execute(
            "UPDATE oauth_refresh_tokens SET revoked_at = ? WHERE user_id = ? AND client_id = ? AND revoked_at IS NULL",
            (_stamp(_now()), user_id, client_id),
        )
        conn.execute(
            "UPDATE oauth_authorization_codes SET used_at = ? WHERE user_id = ? AND client_id = ? AND used_at IS NULL",
            (_stamp(_now()), user_id, client_id),
        )
        conn.execute(
            "UPDATE oauth_authorization_requests SET decided_at = ? WHERE client_id = ? AND decided_at IS NULL",
            (_stamp(_now()), client_id),
        )
        return cursor.rowcount > 0


def create_authorization_request(client_id: str, redirect_uri: str, state: str, challenge: str,
                                 resource: str, scopes: list[str]) -> str:
    import re

    if len(state) > 1024 or not re.fullmatch(r"[A-Za-z0-9_-]{43}", challenge) or len(scopes) > 4:
        raise ValueError("authorization request fields exceed allowed limits")
    request_id = _raw()
    now = _now()
    with get_connection() as conn:
        stamp = _stamp(now)
        conn.execute("DELETE FROM oauth_authorization_requests WHERE expires_at <= ?", (stamp,))
        conn.execute("DELETE FROM oauth_authorization_codes WHERE expires_at <= ?", (stamp,))
        conn.execute("DELETE FROM oauth_access_tokens WHERE expires_at <= ?", (stamp,))
        conn.execute("DELETE FROM oauth_refresh_tokens WHERE expires_at <= ?", (stamp,))
        conn.execute(
            "INSERT INTO oauth_authorization_requests "
            "(request_hash, client_id, redirect_uri, state, code_challenge, resource, scope, created_at, expires_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (_hash(request_id), client_id, redirect_uri, state, challenge, resource, " ".join(scopes),
             _stamp(now), _stamp(now + AUTH_REQUEST_TTL)),
        )
    return request_id


def get_authorization_request(request_id: str) -> dict | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT r.*, c.client_name FROM oauth_authorization_requests r "
            "JOIN oauth_clients c ON c.client_id = r.client_id "
            "WHERE r.request_hash = ? AND r.expires_at > ? AND r.decided_at IS NULL",
            (_hash(request_id), _stamp(_now())),
        ).fetchone()
    return dict(row) if row else None


def decide_authorization_request(user_id: int, request_id: str, approved: bool) -> str | None:
    now = _now()
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM oauth_authorization_requests WHERE request_hash = ? AND expires_at > ? AND decided_at IS NULL",
            (_hash(request_id), _stamp(now)),
        ).fetchone()
        if row is None:
            return None
        conn.execute("UPDATE oauth_authorization_requests SET decided_at = ? WHERE request_hash = ?",
                     (_stamp(now), _hash(request_id)))
        if approved:
            conn.execute(
                "UPDATE oauth_access_tokens SET revoked_at = ? WHERE user_id = ? AND client_id = ? AND revoked_at IS NULL",
                (_stamp(now), user_id, row["client_id"]),
            )
            conn.execute(
                "UPDATE oauth_refresh_tokens SET revoked_at = ? WHERE user_id = ? AND client_id = ? AND revoked_at IS NULL",
                (_stamp(now), user_id, row["client_id"]),
            )
            conn.execute(
                "INSERT INTO oauth_grants (user_id, client_id, scope, created_at, revoked_at) VALUES (?, ?, ?, ?, NULL) "
                "ON CONFLICT(user_id, client_id) DO UPDATE SET scope=excluded.scope, created_at=excluded.created_at, revoked_at=NULL",
                (user_id, row["client_id"], row["scope"], _stamp(now)),
            )
            code = _raw()
            conn.execute(
                "INSERT INTO oauth_authorization_codes "
                "(code_hash, user_id, client_id, redirect_uri, code_challenge, resource, scope, created_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (_hash(code), user_id, row["client_id"], row["redirect_uri"], row["code_challenge"],
                 row["resource"], row["scope"], _stamp(now), _stamp(now + AUTH_CODE_TTL)),
            )
            result = {"code": code}
        else:
            result = {"error": "access_denied"}
        result["redirect_uri"] = row["redirect_uri"]
        result["state"] = row["state"]
        return json.dumps(result)


def redeem_authorization_code(code: str, client_id: str, redirect_uri: str,
                              verifier: str, resource: str) -> dict | None:
    import base64
    import re

    if not re.fullmatch(r"[A-Za-z0-9._~-]{43,128}", verifier):
        return None
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    now = _now()
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM oauth_authorization_codes WHERE code_hash = ? AND client_id = ? "
            "AND redirect_uri = ? AND resource = ? AND expires_at > ? AND used_at IS NULL",
            (_hash(code), client_id, redirect_uri, resource, _stamp(now)),
        ).fetchone()
        if row is None or not hmac.compare_digest(row["code_challenge"], challenge):
            return None
        grant = conn.execute(
            "SELECT scope FROM oauth_grants WHERE user_id = ? AND client_id = ? AND revoked_at IS NULL",
            (row["user_id"], client_id),
        ).fetchone()
        if grant is None or not set(row["scope"].split()).issubset(set(grant["scope"].split())):
            return None
        conn.execute("UPDATE oauth_authorization_codes SET used_at = ? WHERE code_hash = ?",
                     (_stamp(now), _hash(code)))
        return {"user_id": int(row["user_id"]), "scope": row["scope"], "resource": row["resource"]}


def issue_tokens(user_id: int, client_id: str, resource: str, scope: str) -> dict:
    now = _now()
    access_token = _raw()
    refresh_token = _raw() if "offline_access" in scope.split() else None
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        grant = conn.execute(
            "SELECT scope FROM oauth_grants WHERE user_id = ? AND client_id = ? AND revoked_at IS NULL",
            (user_id, client_id),
        ).fetchone()
        if grant is None or not set(scope.split()).issubset(set(grant["scope"].split())):
            raise ValueError("authorization grant is no longer active")
        conn.execute(
            "INSERT INTO oauth_access_tokens "
            "(token_hash, user_id, client_id, resource, scope, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (_hash(access_token), user_id, client_id, resource, scope, _stamp(now), _stamp(now + ACCESS_TTL)),
        )
        if refresh_token:
            conn.execute(
                "INSERT INTO oauth_refresh_tokens "
                "(token_hash, user_id, client_id, resource, scope, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (_hash(refresh_token), user_id, client_id, resource, scope, _stamp(now), _stamp(now + REFRESH_TTL)),
            )
    result = {"access_token": access_token, "token_type": "Bearer",
              "expires_in": int(ACCESS_TTL.total_seconds()), "scope": scope}
    if refresh_token:
        result["refresh_token"] = refresh_token
    return result


def refresh_tokens(refresh_token: str, client_id: str, resource: str,
                   requested_scope: str | None = None) -> dict | None:
    now = _now()
    access_token, next_refresh = _raw(), _raw()
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT r.*, g.scope AS grant_scope FROM oauth_refresh_tokens r JOIN oauth_grants g "
            "ON g.user_id = r.user_id AND g.client_id = r.client_id "
            "WHERE r.token_hash = ? AND r.client_id = ? AND r.resource = ? "
            "AND r.expires_at > ? AND r.revoked_at IS NULL AND g.revoked_at IS NULL",
            (_hash(refresh_token), client_id, resource, _stamp(now)),
        ).fetchone()
        if row is None:
            return None
        scope = requested_scope or row["scope"]
        if (not set(scope.split()).issubset(set(row["scope"].split()))
                or not set(scope.split()).issubset(set(row["grant_scope"].split()))):
            return None
        cursor = conn.execute(
            "UPDATE oauth_refresh_tokens SET revoked_at = ? WHERE token_hash = ? AND revoked_at IS NULL",
            (_stamp(now), _hash(refresh_token)),
        )
        if cursor.rowcount != 1:
            return None
        user_id = int(row["user_id"])
        conn.execute(
            "INSERT INTO oauth_access_tokens "
            "(token_hash, user_id, client_id, resource, scope, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (_hash(access_token), user_id, client_id, resource, scope, _stamp(now), _stamp(now + ACCESS_TTL)),
        )
        if "offline_access" in scope.split():
            conn.execute(
                "INSERT INTO oauth_refresh_tokens "
                "(token_hash, user_id, client_id, resource, scope, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (_hash(next_refresh), user_id, client_id, resource, scope, _stamp(now), _stamp(now + REFRESH_TTL)),
            )
    result = {"access_token": access_token, "token_type": "Bearer",
              "expires_in": int(ACCESS_TTL.total_seconds()), "scope": scope}
    if "offline_access" in scope.split():
        result["refresh_token"] = next_refresh
    return result


def authenticate_oauth_token(token: str) -> dict | None:
    if not token:
        return None
    now = _stamp(_now())
    digest = _hash(token)
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM oauth_access_tokens WHERE token_hash = ? AND expires_at > ? AND revoked_at IS NULL",
            (digest, now),
        ).fetchone()
        if row and hmac.compare_digest(bytes(row["token_hash"]), digest):
            conn.execute("UPDATE oauth_access_tokens SET last_used_at = ? WHERE token_hash = ?", (now, digest))
            return dict(row)
    return None
