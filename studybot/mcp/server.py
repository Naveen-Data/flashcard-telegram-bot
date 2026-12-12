import asyncio
import logging
import os
import time
from collections import defaultdict, deque
from typing import Optional

from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse

from studybot import db
from studybot.db import auth as auth_db
from studybot.mcp.auth import DatabaseTokenVerifier, OAuthConfig, oauth_tool_meta

logging.basicConfig(
    format="%(asctime)s — %(name)s — %(levelname)s — %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

db.init_db()

_OAUTH_CONFIG = OAuthConfig.from_environment()
if _OAUTH_CONFIG is None:
    mcp_server = MCPServer("study-bot")
else:
    mcp_server = MCPServer(
        "study-bot",
        auth=AuthSettings(
            issuer_url=_OAUTH_CONFIG.issuer_url,
            resource_server_url=_OAUTH_CONFIG.resource_url,
            required_scopes=[_OAUTH_CONFIG.required_scope],
            validate_token_resource=True,
        ),
        token_verifier=DatabaseTokenVerifier(_OAUTH_CONFIG),
    )
_OAUTH_TOOL_META = oauth_tool_meta(
    _OAUTH_CONFIG.required_scope if _OAUTH_CONFIG else "mcp:access"
)

_NO_CHAT = {"error": "No registered chat. Send /start to the bot first."}


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def add_card(
    question: str, answer: str, tags: str = "", notes: str = "", reverse: bool = False
) -> dict:
    """Add a single flashcard.

    Args:
        question: The prompt side. Keep under 300 chars — Telegram caps messages at 4096.
        answer: The recall side. Keep under 500 chars; split anything longer into two cards.
        tags: Optional comma-separated, e.g. 'python,algorithms'.
        notes: Optional extra context, shown only after the answer is revealed. Good for
            the "why" behind a fact without bloating the answer itself.
        reverse: If True, also create the mirror card (answer -> question), scheduled
            independently. Useful for term/definition pairs, wrong for one-way facts.
    """
    chat_id = db.get_registered_chat_id()
    if chat_id is None:
        return _NO_CHAT
    tags_val = tags.strip() or None
    notes_val = notes.strip() or None
    if reverse:
        forward_id, reverse_id = db.add_card_with_reverse(
            question, answer, chat_id, tags=tags_val, notes=notes_val
        )
        return {"ids": [forward_id, reverse_id], "count": 2, "reverse": True}
    card_id = db.add_card(question, answer, chat_id, tags=tags_val, notes=notes_val)
    return {"id": card_id, "question": question, "answer": answer, "tags": tags_val}


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def add_cards_bulk(cards: list[dict]) -> dict:
    """Add multiple flashcards in one call.

    Args:
        cards: List of dicts with "question", "answer", and optional "tags"/"notes" keys.
            Keep question under 300 chars and answer under 500 chars per card.
            Prefer atomic cards — one fact each. For an "X vs Y vs Z" comparison,
            emit one card per item rather than cramming all three into one answer.

    Returns:
        Dict with ids (list of ints) and count of cards added.
    """
    chat_id = db.get_registered_chat_id()
    if chat_id is None:
        return _NO_CHAT
    ids = db.add_cards_bulk(cards, chat_id)
    return {"ids": ids, "count": len(ids)}


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def edit_card(
    card_id: int, question: Optional[str] = None, answer: Optional[str] = None,
    tags: Optional[str] = None, notes: Optional[str] = None,
) -> dict:
    """Update an existing card in place. Only the fields you pass are changed.

    Scheduling state is untouched, so fixing a typo or tightening the wording of a
    card the user keeps failing does not reset its review history.
    """
    chat_id = db.get_registered_chat_id()
    if chat_id is None:
        return _NO_CHAT
    card = db.get_card(card_id)
    if card is None or card["chat_id"] != chat_id:
        return {"error": f"Card #{card_id} not found."}
    db.edit_card(card_id, question=question, answer=answer, tags=tags, notes=notes)
    return {"id": card_id, "updated": True, "card": db.get_card(card_id)}


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def delete_card(card_id: int) -> dict:
    """Permanently delete a card and its review history. Prefer suspend_card if the
    user might want it back — deletion cannot be undone."""
    chat_id = db.get_registered_chat_id()
    if chat_id is None:
        return _NO_CHAT
    card = db.get_card(card_id)
    if card is None or card["chat_id"] != chat_id:
        return {"error": f"Card #{card_id} not found."}
    db.delete_card(card_id)
    return {"id": card_id, "deleted": True}


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def suspend_card(card_id: int, suspended: bool = True) -> dict:
    """Take a card out of review rotation (or put it back with suspended=False).

    Reversible and history-preserving — the right move for a leech the user wants
    to park rather than lose.
    """
    chat_id = db.get_registered_chat_id()
    if chat_id is None:
        return _NO_CHAT
    card = db.get_card(card_id)
    if card is None or card["chat_id"] != chat_id:
        return {"error": f"Card #{card_id} not found."}
    db.set_suspended(card_id, suspended)
    return {"id": card_id, "suspended": suspended}


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def search_cards(keyword: str) -> list[dict]:
    """Find cards whose question or answer contains `keyword`.

    Use before adding cards to avoid creating a near-duplicate of something the
    user already has.
    """
    chat_id = db.get_registered_chat_id()
    if chat_id is None:
        return []
    return db.search_cards(chat_id, keyword)


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def list_due_cards() -> list[dict]:
    """Return all cards currently due for review, excluding suspended and buried ones."""
    chat_id = db.get_registered_chat_id()
    if chat_id is None:
        return []
    return db.list_due_cards(chat_id)


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def get_card_history(card_id: int) -> dict:
    """Full detail for one card plus its recent review log.

    Reveals FSRS memory state: stability (days until recall drops to the target
    retention) and difficulty (1-10). Low stability after many reviews means the
    card itself is probably badly written.
    """
    chat_id = db.get_registered_chat_id()
    if chat_id is None:
        return _NO_CHAT
    card = db.get_card(card_id)
    if card is None or card["chat_id"] != chat_id:
        return {"error": f"Card #{card_id} not found."}
    return {"card": card, "history": db.get_card_history(card_id, limit=20)}


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def get_stats() -> dict:
    """Deck totals: total cards, how many are due, suspended count, stage breakdown."""
    chat_id = db.get_registered_chat_id()
    if chat_id is None:
        return _NO_CHAT
    return db.get_stats(chat_id)


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def get_retention_stats(days: int = 30) -> dict:
    """True retention over the last `days`: how often the user recalled a card they
    had already learned (each card's first review is excluded).

    Includes a per-tag breakdown sorted weakest-first — the fastest way to see which
    topic actually needs re-teaching rather than more drilling.
    """
    chat_id = db.get_registered_chat_id()
    if chat_id is None:
        return _NO_CHAT
    return db.get_retention_stats(chat_id, days=days)


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def get_forecast(days: int = 7) -> dict:
    """Upcoming review load per day, so a study session can be planned around it.

    Returns an 'Overdue' bucket followed by one entry per upcoming day.
    """
    chat_id = db.get_registered_chat_id()
    if chat_id is None:
        return _NO_CHAT
    forecast = db.get_forecast(chat_id, days=days)
    return {
        "forecast": [{"day": label, "due": count} for label, count in forecast],
        "daily_cap": db.get_daily_cap(chat_id),
    }


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def get_weak_cards() -> list[dict]:
    """Cards the user is struggling with — leeches (4+ wrong in a row) or ones FSRS
    rates as intrinsically hard.

    Use this to drive a re-teaching session: pull the weak cards, explain the
    underlying concept again, then either rewrite the card with edit_card (if the
    card is the problem) or let the user re-attempt it in the bot.
    """
    chat_id = db.get_registered_chat_id()
    if chat_id is None:
        return []
    return db.list_weak_cards(chat_id)


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def add_session_note(topic: str, content: str, tags: str = "") -> dict:
    """Save a note from a study session (a summary, what was covered, traps to watch for).

    Separate from a card's own `notes` field — this is session-level, not tied to
    one card. Use at the end of a study-session to persist the "what we covered"
    summary so it shows up in the web app later.

    Args:
        topic: Short label for the session, e.g. 'RAG advanced retrieval'.
        content: The note body — summary, key ideas, traps. Markdown/plain text fine.
        tags: Optional comma-separated, e.g. 'rag,advanced'.
    """
    chat_id = db.get_registered_chat_id()
    if chat_id is None:
        return _NO_CHAT
    note_id = db.add_session_note(chat_id, topic, content, tags=tags.strip() or None)
    return {"id": note_id, "topic": topic}


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def list_session_notes(limit: int = 20) -> list[dict]:
    """Return the most recent study-session notes, newest first."""
    chat_id = db.get_registered_chat_id()
    if chat_id is None:
        return []
    return db.list_session_notes(chat_id, limit=limit)


from studybot.web import register as _register_web  # noqa: E402

_register_web(mcp_server, _OAUTH_CONFIG)

# The web frontend (studybot-web) is deployed separately on Vercel, so browser
# requests to /api/* and /app cross origins. Vite's dev-server ports are allowed
# unconditionally so local frontend dev needs no env var; the deployed Vercel
# origin(s) come from WEB_ALLOWED_ORIGINS (comma-separated) once that's known.
_DEV_ORIGINS = [
    "http://localhost:5173", "http://127.0.0.1:5173",
    "http://localhost:5183", "http://127.0.0.1:5183",
]


class _BlockUnconfiguredMCP:
    """Keep web routes usable, but never serve MCP tools without OAuth config."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope.get("type") == "http" and (path == "/mcp" or path.startswith("/mcp/")):
            response = JSONResponse(
                {"error": "MCP OAuth is not configured"},
                status_code=503,
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


class _RequireWebSession:
    """Protect the single-owner browser API while leaving OAuth protocol routes public."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope.get("type") == "http" and path.startswith("/api/"):
            public = path in {"/api/auth/login", "/api/auth/register", "/api/auth/logout"}
            if not public:
                from starlette.responses import JSONResponse

                headers = {key.decode().lower(): value.decode() for key, value in scope.get("headers", [])}
                authorization = headers.get("authorization", "")
                token = authorization[7:] if authorization.startswith("Bearer ") else ""
                user_id = await asyncio.to_thread(auth_db.authenticate_session, token)
                if user_id is None:
                    response = JSONResponse({"error": "authentication required"}, status_code=401)
                    await response(scope, receive, send)
                    return
                state = scope.setdefault("state", {})
                state["study_user_id"] = user_id
        await self.app(scope, receive, send)


class _OAuthAbuseGuard:
    """Bound unauthenticated OAuth, login, and owner-bootstrap traffic."""

    _LIMITS = {
        "/oauth/register": (20, 3600, 16 * 1024),
        "/oauth/authorize": (60, 60, 0),
        "/oauth/token": (120, 60, 8 * 1024),
        "/api/auth/register": (5, 3600, 8 * 1024),
        "/api/auth/login": (30, 60, 8 * 1024),
    }

    def __init__(self, app):
        self.app = app
        self._requests = defaultdict(deque)
        self._calls = 0

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        rule = self._LIMITS.get(path) if scope.get("type") == "http" else None
        if rule:
            limit, window, max_body = rule
            # This service is behind nginx; use conservative per-endpoint quotas
            # instead of trusting an unverified forwarded-IP header.
            key = (path, "global")
            now = time.monotonic()
            history = self._requests[key]
            while history and now - history[0] >= window:
                history.popleft()
            if len(history) >= limit:
                response = JSONResponse({"error": "rate limit exceeded"}, status_code=429,
                                        headers={"Retry-After": str(window)})
                await response(scope, receive, send)
                return
            history.append(now)
            self._calls += 1
            if self._calls % 256 == 0:
                for request_key, calls in list(self._requests.items()):
                    request_window = self._LIMITS[request_key[0]][1]
                    while calls and now - calls[0] >= request_window:
                        calls.popleft()
                    if not calls:
                        self._requests.pop(request_key, None)

            query = scope.get("query_string", b"")
            if path == "/oauth/authorize" and len(query) > 4096:
                response = JSONResponse({"error": "request too large"}, status_code=413)
                await response(scope, receive, send)
                return
            if max_body:
                headers = {key.decode().lower(): value.decode() for key, value in scope.get("headers", [])}
                try:
                    if int(headers.get("content-length", "0")) > max_body:
                        response = JSONResponse({"error": "request too large"}, status_code=413)
                        await response(scope, receive, send)
                        return
                except ValueError:
                    response = JSONResponse({"error": "invalid content length"}, status_code=400)
                    await response(scope, receive, send)
                    return
                buffered = []
                body_size = 0
                while True:
                    message = await receive()
                    buffered.append(message)
                    if message.get("type") == "http.request":
                        body_size += len(message.get("body", b""))
                        if body_size > max_body:
                            response = JSONResponse({"error": "request too large"}, status_code=413)
                            await response(scope, receive, send)
                            return
                    if message.get("type") != "http.request" or not message.get("more_body", False):
                        break

                async def replay_receive():
                    if buffered:
                        return buffered.pop(0)
                    return await receive()

                await self.app(scope, replay_receive, send)
                return
        await self.app(scope, receive, send)


def build_app(host: str = "127.0.0.1"):
    app = mcp_server.streamable_http_app(streamable_http_path="/mcp", host=host)
    app = _RequireWebSession(app)
    app = _OAuthAbuseGuard(app)
    if _OAUTH_CONFIG is None:
        app = _BlockUnconfiguredMCP(app)
    extra_origins = [o.strip() for o in os.environ.get("WEB_ALLOWED_ORIGINS", "").split(",") if o.strip()]
    return CORSMiddleware(
        app,
        allow_origins=_DEV_ORIGINS + extra_origins,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=[
            "Accept",
            "Authorization",
            "Content-Type",
            "Last-Event-ID",
            "Mcp-Protocol-Version",
            "Mcp-Session-Id",
        ],
        expose_headers=["Mcp-Session-Id", "WWW-Authenticate"],
    )


def run() -> None:
    import uvicorn

    if _OAUTH_CONFIG is None:
        raise RuntimeError(
            "MCP OAuth is required. Configure MCP_OAUTH_ISSUER_URL, "
            "MCP_OAUTH_RESOURCE_URL, and STUDYBOT_WEB_URL."
        )

    host = os.environ.get("MCP_HOST", "127.0.0.1")
    port = int(os.environ.get("MCP_PORT", "8811"))
    logger.info("Starting MCP server on http://%s:%d/mcp", host, port)
    uvicorn.run(build_app(host=host), host=host, port=port, log_level="info")


if __name__ == "__main__":
    run()
