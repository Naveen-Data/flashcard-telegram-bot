"""Add OAuth clients, grants, authorization codes, and bearer tokens."""
from alembic import op

revision = "0003_mcp_oauth"
down_revision = "0002_card_topic"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE TABLE oauth_clients (
        client_id TEXT PRIMARY KEY, client_name TEXT NOT NULL, redirect_uris JSONB NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(), last_used_at TIMESTAMPTZ
    );
    CREATE TABLE oauth_authorization_requests (
        request_hash BYTEA PRIMARY KEY,
        client_id TEXT NOT NULL REFERENCES oauth_clients(client_id) ON DELETE CASCADE,
        redirect_uri TEXT NOT NULL, state TEXT NOT NULL, code_challenge TEXT NOT NULL,
        resource TEXT NOT NULL, scope TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL,
        expires_at TIMESTAMPTZ NOT NULL, decided_at TIMESTAMPTZ
    );
    CREATE INDEX oauth_requests_expiry_idx ON oauth_authorization_requests(expires_at);
    CREATE TABLE oauth_authorization_codes (
        code_hash BYTEA PRIMARY KEY,
        user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        client_id TEXT NOT NULL REFERENCES oauth_clients(client_id) ON DELETE CASCADE,
        redirect_uri TEXT NOT NULL, code_challenge TEXT NOT NULL, resource TEXT NOT NULL,
        scope TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL, expires_at TIMESTAMPTZ NOT NULL,
        used_at TIMESTAMPTZ
    );
    CREATE INDEX oauth_codes_expiry_idx ON oauth_authorization_codes(expires_at);
    CREATE TABLE oauth_grants (
        user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        client_id TEXT NOT NULL REFERENCES oauth_clients(client_id) ON DELETE CASCADE,
        scope TEXT NOT NULL, access_lifetime_days INTEGER NOT NULL DEFAULT 7,
        created_at TIMESTAMPTZ NOT NULL, revoked_at TIMESTAMPTZ,
        PRIMARY KEY(user_id, client_id)
    );
    CREATE TABLE oauth_access_tokens (
        token_hash BYTEA PRIMARY KEY,
        user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        client_id TEXT NOT NULL REFERENCES oauth_clients(client_id) ON DELETE CASCADE,
        resource TEXT NOT NULL, scope TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL,
        expires_at TIMESTAMPTZ NOT NULL, last_used_at TIMESTAMPTZ, revoked_at TIMESTAMPTZ
    );
    CREATE INDEX oauth_access_expiry_idx ON oauth_access_tokens(expires_at);
    CREATE TABLE oauth_refresh_tokens (
        token_hash BYTEA PRIMARY KEY,
        user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        client_id TEXT NOT NULL REFERENCES oauth_clients(client_id) ON DELETE CASCADE,
        resource TEXT NOT NULL, scope TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL,
        expires_at TIMESTAMPTZ NOT NULL, revoked_at TIMESTAMPTZ
    );
    CREATE INDEX oauth_refresh_expiry_idx ON oauth_refresh_tokens(expires_at);
    """)


def downgrade():
    op.execute("""
    DROP TABLE IF EXISTS oauth_refresh_tokens;
    DROP TABLE IF EXISTS oauth_access_tokens;
    DROP TABLE IF EXISTS oauth_grants;
    DROP TABLE IF EXISTS oauth_authorization_codes;
    DROP TABLE IF EXISTS oauth_authorization_requests;
    DROP TABLE IF EXISTS oauth_clients;
    """)
