import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).parent.parent.parent / "data" / "cards.db"


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with get_connection() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS cards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                question TEXT NOT NULL,
                answer TEXT NOT NULL,
                stage INTEGER NOT NULL DEFAULT 0,
                due_at DATETIME NOT NULL,
                created_at DATETIME NOT NULL,
                chat_id INTEGER NOT NULL,
                tags TEXT DEFAULT NULL,
                ease_factor REAL NOT NULL DEFAULT 2.5,
                interval_days INTEGER NOT NULL DEFAULT 1,
                repetitions INTEGER NOT NULL DEFAULT 0
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS chat_settings (
                chat_id INTEGER NOT NULL,
                key TEXT NOT NULL,
                value TEXT NOT NULL,
                PRIMARY KEY (chat_id, key)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS review_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                card_id INTEGER NOT NULL,
                chat_id INTEGER NOT NULL,
                quality INTEGER NOT NULL,
                reviewed_at DATETIME NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS session_notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                topic TEXT NOT NULL,
                content TEXT NOT NULL,
                tags TEXT DEFAULT NULL,
                created_at DATETIME NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS undo_snapshots (
                chat_id INTEGER PRIMARY KEY,
                card_id INTEGER NOT NULL,
                ease_factor REAL NOT NULL,
                interval_days INTEGER NOT NULL,
                repetitions INTEGER NOT NULL,
                due_at DATETIME NOT NULL,
                stage INTEGER NOT NULL,
                consecutive_again INTEGER NOT NULL,
                review_log_id INTEGER,
                created_at DATETIME NOT NULL
            )
        """)
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS web_users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_salt BLOB NOT NULL,
                password_hash BLOB NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS web_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES web_users(id) ON DELETE CASCADE,
                token_hash BLOB NOT NULL UNIQUE,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                last_used_at TEXT,
                revoked_at TEXT
            );
            CREATE TABLE IF NOT EXISTS api_tokens (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES web_users(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                token_hash BLOB NOT NULL UNIQUE,
                last_used_at TEXT,
                revoked_at TEXT
            );
            CREATE TABLE IF NOT EXISTS oauth_clients (
                client_id TEXT PRIMARY KEY,
                client_name TEXT NOT NULL,
                redirect_uris TEXT NOT NULL,
                created_at TEXT NOT NULL,
                last_used_at TEXT
            );
            CREATE TABLE IF NOT EXISTS oauth_authorization_requests (
                request_hash BLOB PRIMARY KEY,
                client_id TEXT NOT NULL REFERENCES oauth_clients(client_id) ON DELETE CASCADE,
                redirect_uri TEXT NOT NULL,
                state TEXT NOT NULL,
                code_challenge TEXT NOT NULL,
                resource TEXT NOT NULL,
                scope TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                decided_at TEXT
            );
            CREATE TABLE IF NOT EXISTS oauth_authorization_codes (
                code_hash BLOB PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES web_users(id) ON DELETE CASCADE,
                client_id TEXT NOT NULL REFERENCES oauth_clients(client_id) ON DELETE CASCADE,
                redirect_uri TEXT NOT NULL,
                code_challenge TEXT NOT NULL,
                resource TEXT NOT NULL,
                scope TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                used_at TEXT
            );
            CREATE TABLE IF NOT EXISTS oauth_grants (
                user_id INTEGER NOT NULL REFERENCES web_users(id) ON DELETE CASCADE,
                client_id TEXT NOT NULL REFERENCES oauth_clients(client_id) ON DELETE CASCADE,
                scope TEXT NOT NULL,
                created_at TEXT NOT NULL,
                revoked_at TEXT,
                PRIMARY KEY (user_id, client_id)
            );
            CREATE TABLE IF NOT EXISTS oauth_access_tokens (
                token_hash BLOB PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES web_users(id) ON DELETE CASCADE,
                client_id TEXT NOT NULL REFERENCES oauth_clients(client_id) ON DELETE CASCADE,
                resource TEXT NOT NULL,
                scope TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                last_used_at TEXT,
                revoked_at TEXT
            );
            CREATE TABLE IF NOT EXISTS oauth_refresh_tokens (
                token_hash BLOB PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES web_users(id) ON DELETE CASCADE,
                client_id TEXT NOT NULL REFERENCES oauth_clients(client_id) ON DELETE CASCADE,
                resource TEXT NOT NULL,
                scope TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                revoked_at TEXT
            );
            CREATE INDEX IF NOT EXISTS oauth_access_expiry_idx ON oauth_access_tokens(expires_at);
            CREATE INDEX IF NOT EXISTS oauth_refresh_expiry_idx ON oauth_refresh_tokens(expires_at);
        """)
        try:
            conn.execute("ALTER TABLE oauth_clients ADD COLUMN last_used_at TEXT")
        except sqlite3.OperationalError:
            pass
        for col, typedef in [
            ("stability", "REAL DEFAULT NULL"),
            ("difficulty", "REAL DEFAULT NULL"),
            ("last_review", "DATETIME DEFAULT NULL"),
        ]:
            try:
                conn.execute(f"ALTER TABLE undo_snapshots ADD COLUMN {col} {typedef}")
            except sqlite3.OperationalError:
                pass
        for col, typedef in [
            ("tags", "TEXT DEFAULT NULL"),
            ("ease_factor", "REAL NOT NULL DEFAULT 2.5"),
            ("interval_days", "INTEGER NOT NULL DEFAULT 1"),
            ("repetitions", "INTEGER NOT NULL DEFAULT 0"),
            ("card_type", "TEXT NOT NULL DEFAULT 'basic'"),
            ("image_file_id", "TEXT DEFAULT NULL"),
            ("consecutive_again", "INTEGER NOT NULL DEFAULT 0"),
            # FSRS state — NULL until a card's first review, then always set
            ("stability", "REAL DEFAULT NULL"),
            ("difficulty", "REAL DEFAULT NULL"),
            ("last_review", "DATETIME DEFAULT NULL"),
            ("notes", "TEXT DEFAULT NULL"),
            ("suspended", "INTEGER NOT NULL DEFAULT 0"),
            ("buried_until", "DATETIME DEFAULT NULL"),
            ("reverse_of", "INTEGER DEFAULT NULL"),
        ]:
            try:
                conn.execute(f"ALTER TABLE cards ADD COLUMN {col} {typedef}")
            except sqlite3.OperationalError:
                pass
        _backfill_fsrs_state(conn)
        conn.commit()


def _backfill_fsrs_state(conn: sqlite3.Connection) -> None:
    """Seed FSRS stability/difficulty for cards that predate the FSRS migration.

    Only touches already-reviewed cards with no FSRS state yet; new cards are left
    NULL so they initialise properly from their first real review.
    """
    from studybot.fsrs import seed_from_sm2

    rows = conn.execute(
        "SELECT id, ease_factor, interval_days, repetitions FROM cards"
        " WHERE stability IS NULL AND repetitions > 0"
    ).fetchall()
    for row in rows:
        stability, difficulty = seed_from_sm2(
            row["ease_factor"], row["interval_days"], row["repetitions"]
        )
        if stability is None:
            continue
        conn.execute(
            "UPDATE cards SET stability=?, difficulty=? WHERE id=?",
            (stability, difficulty, row["id"]),
        )
