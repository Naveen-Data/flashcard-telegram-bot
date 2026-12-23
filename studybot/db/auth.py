"""Multi-user Argon2id authentication with hash-only bearer storage."""
import hashlib, hmac, json, re, secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from studybot.db.connection import get_connection

_hasher, _ttl = PasswordHasher(), timedelta(days=30)
def _now(): return datetime.now(timezone.utc)
def _raw(): return secrets.token_urlsafe(32)
def _prefix(value): return value[:12]
def _hash(value): return hashlib.sha256(value.encode()).digest()
def _username(value):
    value = value.strip().lower()
    if not value: raise ValueError("username is required")
    return value
def _session(conn, user_id):
    raw, now = _raw(), _now()
    conn.execute(text("INSERT INTO web_sessions (user_id,token_prefix,token_hash,created_at,expires_at) VALUES (:u,:p,:h,:c,:e)"), {"u":user_id,"p":_prefix(raw),"h":_hash(raw),"c":now,"e":now+_ttl})
    return raw

def hash_password(password: str) -> str: return _hasher.hash(password)

def change_password(user_id: int, old_password: str, new_password: str) -> bool:
    if len(new_password) < 8: raise ValueError("password must be at least 8 characters")
    with get_connection() as conn:
        row = conn.execute(text("SELECT password_hash FROM user_identities WHERE user_id=:u AND provider='password'"), {"u":user_id}).mappings().first()
        if not row: return False
        try: ok = _hasher.verify(row["password_hash"], old_password)
        except (InvalidHashError, VerifyMismatchError): ok = False
        if not ok: return False
        conn.execute(text("UPDATE user_identities SET password_hash=:h,updated_at=now() WHERE user_id=:u AND provider='password'"), {"h":_hasher.hash(new_password),"u":user_id})
        return True

def register_user(username: str, password: str, display_name: str | None = None) -> tuple[int, str]:
    username = _username(username)
    if len(password) < 8: raise ValueError("password must be at least 8 characters")
    try:
        with get_connection() as conn:
            uid = conn.execute(text("INSERT INTO users (display_name) VALUES (:n) RETURNING id"), {"n":display_name}).scalar_one()
            conn.execute(text("INSERT INTO user_identities (user_id,provider,provider_subject,password_hash) VALUES (:u,'password',:n,:h)"), {"u":uid,"n":username,"h":_hasher.hash(password)})
            return int(uid), _session(conn, uid)
    except IntegrityError as exc: raise ValueError("username is already registered") from exc

def login(username: str, password: str) -> str | None:
    try: username = _username(username)
    except ValueError: return None
    with get_connection() as conn:
        row = conn.execute(text("SELECT user_id,password_hash FROM user_identities WHERE provider='password' AND provider_subject=:n"), {"n":username}).mappings().first()
        if not row: return None
        try: ok = _hasher.verify(row["password_hash"], password)
        except (InvalidHashError, VerifyMismatchError): ok = False
        if not ok: return None
        if _hasher.check_needs_rehash(row["password_hash"]): conn.execute(text("UPDATE user_identities SET password_hash=:h,updated_at=now() WHERE user_id=:u AND provider='password'"), {"h":_hasher.hash(password),"u":row["user_id"]})
        return _session(conn, row["user_id"])

def _authenticate(raw: str, table: str) -> int | None:
    if not raw: return None
    with get_connection() as conn:
        rows = conn.execute(text(f"SELECT id,user_id,token_hash FROM {table} WHERE token_prefix=:p AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at>:n)"), {"p":_prefix(raw),"n":_now()}).mappings()
        for row in rows:
            if hmac.compare_digest(bytes(row["token_hash"]), _hash(raw)):
                conn.execute(text(f"UPDATE {table} SET last_used_at=:n WHERE id=:i"), {"n":_now(),"i":row["id"]})
                return int(row["user_id"])
    return None
def authenticate_session(raw_token: str) -> int | None: return _authenticate(raw_token, "web_sessions")
def logout(raw_token: str) -> None:
    if raw_token:
        with get_connection() as c: c.execute(text("UPDATE web_sessions SET revoked_at=:n WHERE token_prefix=:p AND token_hash=:h AND revoked_at IS NULL"), {"n":_now(),"p":_prefix(raw_token),"h":_hash(raw_token)})
def create_api_token(user_id: int, name: str, expires_at: datetime | None = None) -> tuple[dict, str]:
    if not name.strip(): raise ValueError("token name is required")
    raw = _raw()
    with get_connection() as c:
        row=c.execute(text("INSERT INTO api_tokens (user_id,name,token_prefix,token_hash,expires_at) VALUES (:u,:n,:p,:h,:e) RETURNING id,name,token_prefix,created_at,expires_at,last_used_at,revoked_at"), {"u":user_id,"n":name.strip(),"p":_prefix(raw),"h":_hash(raw),"e":expires_at}).mappings().one()
        return dict(row),raw
def list_api_tokens(user_id: int) -> list[dict]:
    with get_connection() as c: return [dict(x) for x in c.execute(text("SELECT id,name,token_prefix,created_at,expires_at,last_used_at,revoked_at FROM api_tokens WHERE user_id=:u AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at>:n) ORDER BY created_at DESC"), {"u":user_id,"n":_now()}).mappings()]
def revoke_api_token(user_id: int, token_id: int) -> bool:
    with get_connection() as c: return c.execute(text("UPDATE api_tokens SET revoked_at=:n WHERE id=:i AND user_id=:u AND revoked_at IS NULL"), {"n":_now(),"i":token_id,"u":user_id}).rowcount > 0
def authenticate_api_token(raw_token: str) -> int | None: return _authenticate(raw_token, "api_tokens")

# OAuth authorization records use the same users table and SQLAlchemy transaction
# boundary as browser sessions and personal API tokens.
OAUTH_ACCESS_TTL = timedelta(days=7)
OAUTH_REFRESH_TTL = timedelta(days=30)
OAUTH_ACCESS_TTLS = {days: timedelta(days=days) for days in (7, 30, 90)}
OAUTH_REQUEST_TTL = timedelta(minutes=10)
OAUTH_CODE_TTL = timedelta(minutes=5)


def register_oauth_client(client_name: str, redirect_uris: list[str]) -> dict:
    if not isinstance(redirect_uris, list) or not redirect_uris or len(redirect_uris) > 20:
        raise ValueError("redirect_uris must contain between 1 and 20 entries")
    for uri in redirect_uris:
        if not isinstance(uri, str) or len(uri) > 2048:
            raise ValueError("redirect URIs must be strings")
        parsed = urlsplit(uri)
        loopback = parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        if (parsed.scheme != "https" and not loopback) or not parsed.netloc or parsed.username or parsed.password or parsed.fragment:
            raise ValueError("redirect URIs must use HTTPS or loopback HTTP")
    client_id = _raw()
    name = (client_name.strip() if isinstance(client_name, str) else "MCP client")[:120] or "MCP client"
    now = _now()
    with get_connection() as conn:
        conn.execute(text("""
            DELETE FROM oauth_clients c
            WHERE COALESCE(c.last_used_at, c.created_at) <= :cutoff
              AND NOT EXISTS (SELECT 1 FROM oauth_grants g WHERE g.client_id=c.client_id AND g.revoked_at IS NULL)
              AND NOT EXISTS (SELECT 1 FROM oauth_access_tokens t WHERE t.client_id=c.client_id AND t.expires_at>:now AND t.revoked_at IS NULL)
        """), {"cutoff": now - timedelta(days=30), "now": now})
        conn.execute(text("""
            INSERT INTO oauth_clients (client_id, client_name, redirect_uris, created_at)
            VALUES (:id, :name, CAST(:uris AS jsonb), :now)
        """), {"id": client_id, "name": name, "uris": json.dumps(redirect_uris), "now": now})
    return {"client_id": client_id, "client_name": name, "redirect_uris": redirect_uris,
            "token_endpoint_auth_method": "none", "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "client_id_issued_at": int(now.timestamp())}


def get_oauth_client(client_id: str) -> dict | None:
    with get_connection() as conn:
        row = conn.execute(text("SELECT client_id,client_name,redirect_uris FROM oauth_clients WHERE client_id=:id"), {"id": client_id}).mappings().first()
    if not row:
        return None
    uris = row["redirect_uris"]
    return {"client_id": row["client_id"], "client_name": row["client_name"],
            "redirect_uris": uris if isinstance(uris, list) else json.loads(uris)}


def touch_oauth_client(client_id: str) -> None:
    with get_connection() as conn:
        conn.execute(text("UPDATE oauth_clients SET last_used_at=:now WHERE client_id=:id"), {"now": _now(), "id": client_id})


def list_oauth_clients(user_id: int) -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute(text("""
            SELECT c.client_id,c.client_name,g.created_at,g.revoked_at,
                   MAX(t.expires_at) AS expires_at,
                   COALESCE(BOOL_OR(t.expires_at > :now AND t.revoked_at IS NULL), FALSE) AS has_active_access
            FROM oauth_grants g JOIN oauth_clients c ON c.client_id=g.client_id
            LEFT JOIN oauth_access_tokens t ON t.user_id=g.user_id AND t.client_id=g.client_id
            WHERE g.user_id=:user_id
            GROUP BY c.client_id,c.client_name,g.created_at,g.revoked_at
            ORDER BY g.created_at DESC
        """), {"user_id": user_id, "now": _now()}).mappings()
        return [dict(row) for row in rows]


def revoke_oauth_client(user_id: int, client_id: str) -> bool:
    now = _now()
    with get_connection() as conn:
        changed = conn.execute(text("UPDATE oauth_grants SET revoked_at=:now WHERE user_id=:u AND client_id=:c AND revoked_at IS NULL"), {"now": now, "u": user_id, "c": client_id}).rowcount
        conn.execute(text("UPDATE oauth_access_tokens SET revoked_at=:now WHERE user_id=:u AND client_id=:c AND revoked_at IS NULL"), {"now": now, "u": user_id, "c": client_id})
        conn.execute(text("UPDATE oauth_refresh_tokens SET revoked_at=:now WHERE user_id=:u AND client_id=:c AND revoked_at IS NULL"), {"now": now, "u": user_id, "c": client_id})
        conn.execute(text("UPDATE oauth_authorization_codes SET used_at=:now WHERE user_id=:u AND client_id=:c AND used_at IS NULL"), {"now": now, "u": user_id, "c": client_id})
        return changed > 0


def create_authorization_request(client_id: str, redirect_uri: str, state: str, challenge: str,
                                resource: str, scopes: list[str]) -> str:
    if len(state) > 1024 or not re.fullmatch(r"[A-Za-z0-9_-]{43}", challenge) or len(scopes) > 4:
        raise ValueError("authorization request fields exceed allowed limits")
    request_id, now = _raw(), _now()
    with get_connection() as conn:
        conn.execute(text("DELETE FROM oauth_authorization_requests WHERE expires_at<=:now"), {"now": now})
        conn.execute(text("DELETE FROM oauth_authorization_codes WHERE expires_at<=:now"), {"now": now})
        conn.execute(text("DELETE FROM oauth_access_tokens WHERE expires_at<=:now"), {"now": now})
        conn.execute(text("DELETE FROM oauth_refresh_tokens WHERE expires_at<=:now"), {"now": now})
        conn.execute(text("""
            INSERT INTO oauth_authorization_requests
              (request_hash,client_id,redirect_uri,state,code_challenge,resource,scope,created_at,expires_at)
            VALUES (:hash,:client,:redirect,:state,:challenge,:resource,:scope,:now,:expires)
        """), {"hash": _hash(request_id), "client": client_id, "redirect": redirect_uri, "state": state,
              "challenge": challenge, "resource": resource, "scope": " ".join(scopes), "now": now,
              "expires": now + OAUTH_REQUEST_TTL})
    return request_id


def get_authorization_request(request_id: str) -> dict | None:
    with get_connection() as conn:
        row = conn.execute(text("""
            SELECT r.*,c.client_name FROM oauth_authorization_requests r JOIN oauth_clients c ON c.client_id=r.client_id
            WHERE r.request_hash=:hash AND r.expires_at>:now AND r.decided_at IS NULL
        """), {"hash": _hash(request_id), "now": _now()}).mappings().first()
    return dict(row) if row else None


def decide_authorization_request(user_id: int, request_id: str, approved: bool,
                                 access_lifetime_days: int = 7) -> dict | None:
    if access_lifetime_days not in OAUTH_ACCESS_TTLS:
        raise ValueError("unsupported access token lifetime")
    now, digest = _now(), _hash(request_id)
    with get_connection() as conn:
        row = conn.execute(text("""
            SELECT * FROM oauth_authorization_requests
            WHERE request_hash=:hash AND expires_at>:now AND decided_at IS NULL FOR UPDATE
        """), {"hash": digest, "now": now}).mappings().first()
        if row is None:
            return None
        conn.execute(text("UPDATE oauth_authorization_requests SET decided_at=:now WHERE request_hash=:hash"), {"now": now, "hash": digest})
        result = {"redirect_uri": row["redirect_uri"], "state": row["state"]}
        if not approved:
            result["error"] = "access_denied"
            return result
        conn.execute(text("UPDATE oauth_access_tokens SET revoked_at=:now WHERE user_id=:u AND client_id=:c AND revoked_at IS NULL"), {"now": now, "u": user_id, "c": row["client_id"]})
        conn.execute(text("UPDATE oauth_refresh_tokens SET revoked_at=:now WHERE user_id=:u AND client_id=:c AND revoked_at IS NULL"), {"now": now, "u": user_id, "c": row["client_id"]})
        conn.execute(text("""
            INSERT INTO oauth_grants(user_id,client_id,scope,access_lifetime_days,created_at,revoked_at)
            VALUES(:u,:c,:scope,:lifetime,:now,NULL)
            ON CONFLICT(user_id,client_id) DO UPDATE SET scope=EXCLUDED.scope,
              access_lifetime_days=EXCLUDED.access_lifetime_days,created_at=EXCLUDED.created_at,revoked_at=NULL
        """), {"u": user_id, "c": row["client_id"], "scope": row["scope"],
              "lifetime": access_lifetime_days, "now": now})
        code = _raw()
        conn.execute(text("""
            INSERT INTO oauth_authorization_codes
              (code_hash,user_id,client_id,redirect_uri,code_challenge,resource,scope,created_at,expires_at)
            VALUES(:hash,:u,:c,:redirect,:challenge,:resource,:scope,:now,:expires)
        """), {"hash": _hash(code), "u": user_id, "c": row["client_id"], "redirect": row["redirect_uri"],
              "challenge": row["code_challenge"], "resource": row["resource"], "scope": row["scope"],
              "now": now, "expires": now + OAUTH_CODE_TTL})
        result["code"] = code
        return result


def redeem_authorization_code(code: str, client_id: str, redirect_uri: str, verifier: str, resource: str) -> dict | None:
    import base64
    if not re.fullmatch(r"[A-Za-z0-9._~-]{43,128}", verifier):
        return None
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    now, digest = _now(), _hash(code)
    with get_connection() as conn:
        row = conn.execute(text("""
            SELECT * FROM oauth_authorization_codes
            WHERE code_hash=:hash AND client_id=:client AND redirect_uri=:redirect AND resource=:resource
              AND expires_at>:now AND used_at IS NULL FOR UPDATE
        """), {"hash": digest, "client": client_id, "redirect": redirect_uri, "resource": resource, "now": now}).mappings().first()
        if row is None or not hmac.compare_digest(row["code_challenge"], challenge):
            return None
        grant = conn.execute(text("SELECT scope FROM oauth_grants WHERE user_id=:u AND client_id=:c AND revoked_at IS NULL"), {"u": row["user_id"], "c": client_id}).mappings().first()
        if grant is None or not set(row["scope"].split()).issubset(set(grant["scope"].split())):
            return None
        updated = conn.execute(text("UPDATE oauth_authorization_codes SET used_at=:now WHERE code_hash=:hash AND used_at IS NULL"), {"now": now, "hash": digest}).rowcount
        if updated != 1:
            return None
        return {"user_id": int(row["user_id"]), "scope": row["scope"], "resource": row["resource"]}


def issue_tokens(user_id: int, client_id: str, resource: str, scope: str,
                 access_lifetime_days: int | None = None) -> dict:
    if access_lifetime_days is None:
        access_lifetime_days = 7
    access_ttl = OAUTH_ACCESS_TTLS.get(access_lifetime_days)
    if access_ttl is None:
        raise ValueError("unsupported access token lifetime")
    now, access = _now(), _raw()
    refresh = _raw() if "offline_access" in scope.split() else None
    with get_connection() as conn:
        grant = conn.execute(text("SELECT scope,access_lifetime_days FROM oauth_grants WHERE user_id=:u AND client_id=:c AND revoked_at IS NULL"), {"u": user_id, "c": client_id}).mappings().first()
        if grant is None or not set(scope.split()).issubset(set(grant["scope"].split())):
            raise ValueError("authorization grant is no longer active")
        access_ttl = OAUTH_ACCESS_TTLS.get(grant["access_lifetime_days"], OAUTH_ACCESS_TTL)
        conn.execute(text("""
            INSERT INTO oauth_access_tokens(token_hash,user_id,client_id,resource,scope,created_at,expires_at)
            VALUES(:hash,:u,:c,:resource,:scope,:now,:expires)
        """), {"hash": _hash(access), "u": user_id, "c": client_id, "resource": resource, "scope": scope,
              "now": now, "expires": now + access_ttl})
        if refresh:
            conn.execute(text("""
                INSERT INTO oauth_refresh_tokens(token_hash,user_id,client_id,resource,scope,created_at,expires_at)
                VALUES(:hash,:u,:c,:resource,:scope,:now,:expires)
            """), {"hash": _hash(refresh), "u": user_id, "c": client_id, "resource": resource, "scope": scope,
                  "now": now, "expires": now + OAUTH_REFRESH_TTL})
    result = {"access_token": access, "token_type": "Bearer", "expires_in": int(access_ttl.total_seconds()), "scope": scope}
    if refresh:
        result["refresh_token"] = refresh
    return result


def refresh_tokens(refresh_token: str, client_id: str, resource: str, requested_scope: str | None = None,
                   access_lifetime_days: int | None = None) -> dict | None:
    if access_lifetime_days is not None and access_lifetime_days not in OAUTH_ACCESS_TTLS:
        return None
    now, digest = _now(), _hash(refresh_token)
    access, next_refresh = _raw(), _raw()
    with get_connection() as conn:
        row = conn.execute(text("""
            SELECT r.*,g.scope AS grant_scope,g.access_lifetime_days FROM oauth_refresh_tokens r JOIN oauth_grants g
              ON g.user_id=r.user_id AND g.client_id=r.client_id
            WHERE r.token_hash=:hash AND r.client_id=:client AND r.resource=:resource AND r.expires_at>:now
              AND r.revoked_at IS NULL AND g.revoked_at IS NULL FOR UPDATE OF r
        """), {"hash": digest, "client": client_id, "resource": resource, "now": now}).mappings().first()
        if row is None:
            return None
        access_ttl = OAUTH_ACCESS_TTLS.get(access_lifetime_days or row["access_lifetime_days"], OAUTH_ACCESS_TTL)
        scope = requested_scope or row["scope"]
        if not set(scope.split()).issubset(set(row["scope"].split())) or not set(scope.split()).issubset(set(row["grant_scope"].split())):
            return None
        if conn.execute(text("UPDATE oauth_refresh_tokens SET revoked_at=:now WHERE token_hash=:hash AND revoked_at IS NULL"), {"now": now, "hash": digest}).rowcount != 1:
            return None
        conn.execute(text("INSERT INTO oauth_access_tokens(token_hash,user_id,client_id,resource,scope,created_at,expires_at) VALUES(:hash,:u,:c,:resource,:scope,:now,:expires)"), {"hash": _hash(access), "u": row["user_id"], "c": client_id, "resource": resource, "scope": scope, "now": now, "expires": now + access_ttl})
        if "offline_access" in scope.split():
            conn.execute(text("INSERT INTO oauth_refresh_tokens(token_hash,user_id,client_id,resource,scope,created_at,expires_at) VALUES(:hash,:u,:c,:resource,:scope,:now,:expires)"), {"hash": _hash(next_refresh), "u": row["user_id"], "c": client_id, "resource": resource, "scope": scope, "now": now, "expires": now + OAUTH_REFRESH_TTL})
    result = {"access_token": access, "token_type": "Bearer", "expires_in": int(access_ttl.total_seconds()), "scope": scope}
    if "offline_access" in scope.split():
        result["refresh_token"] = next_refresh
    return result


def authenticate_oauth_token(token: str) -> dict | None:
    if not token:
        return None
    digest, now = _hash(token), _now()
    with get_connection() as conn:
        row = conn.execute(text("""
            SELECT * FROM oauth_access_tokens WHERE token_hash=:hash AND expires_at>:now AND revoked_at IS NULL
        """), {"hash": digest, "now": now}).mappings().first()
        if row and hmac.compare_digest(bytes(row["token_hash"]), digest):
            conn.execute(text("UPDATE oauth_access_tokens SET last_used_at=:now WHERE token_hash=:hash"), {"now": now, "hash": digest})
            return dict(row)
    return None
