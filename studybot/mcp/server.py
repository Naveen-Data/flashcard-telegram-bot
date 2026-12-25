import base64
import binascii
import logging
import os
import time
from collections import defaultdict, deque
from typing import Optional

from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import Context, MCPServer
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import JSONResponse

from studybot import db, card_media
from studybot.card_images import ImageError, MAX_BYTES, normalize_image, render_flowchart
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
_OAUTH_TOOL_META = oauth_tool_meta(_OAUTH_CONFIG.required_scope if _OAUTH_CONFIG else "mcp:access")

_UNAUTHORIZED = {
    "error": "Invalid or missing bearer token. Connect with OAuth or create a personal MCP token in the web app."
}


def _authed_user(ctx: Context) -> Optional[int]:
    """The caller's user_id, resolved by _RequireAuth and stashed on the request
    before MCP protocol dispatch — never re-derived from anything the client sends
    inside the tool call itself.
    """
    request = ctx.request_context.request
    return getattr(getattr(request, "state", None), "study_user_id", None)


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def add_card(
    question: str, answer: str, tags: str = "", topic: str = "", notes: str = "", reverse: bool = False,
    diagram: str = "", image_placement: str = "answer", image_alt: str = "",
    ctx: Context = None,
) -> dict:
    """Add a single flashcard.

    Args:
        question: The prompt side. Keep under 300 chars — Telegram caps messages at 4096.
        answer: The recall side. Keep under 500 chars; split anything longer into two cards.
        tags: Optional comma-separated, e.g. 'python,algorithms'.
        topic: Optional single coarse bucket, e.g. 'programming', 'rag', 'system-design',
            'git', 'ai'. Call list_topics first to see what already exists rather than
            inventing a near-duplicate topic name.
        notes: Optional extra context, shown only after the answer is revealed. Good for
            the "why" behind a fact without bloating the answer itself.
        diagram: Optional Mermaid flowchart (TD, TB or LR; simple nodes and --> edges).
        image_placement: "question" or "answer" (default, revealed with the answer).
        image_alt: Accessible description of the diagram, up to 200 characters.
        reverse: If True, also create the mirror card (answer -> question), scheduled
            independently. Useful for term/definition pairs, wrong for one-way facts.
    """
    user_id = _authed_user(ctx)
    if user_id is None:
        return _UNAUTHORIZED
    tags_val = tags.strip() or None
    topic_val = topic.strip() or None
    notes_val = notes.strip() or None
    if diagram and reverse:
        return {"error": "Create the diagram card separately from its reverse"}
    if diagram:
        try:
            png = render_flowchart(diagram)
            if image_placement not in ("question", "answer") or len(image_alt) > 200:
                raise ImageError("Invalid image placement or alt text")
        except ImageError as exc:
            return {"error": str(exc)}
    if reverse:
        forward_id, reverse_id = db.add_card_with_reverse(
            question, answer, user_id, tags=tags_val, notes=notes_val, topic=topic_val
        )
        return {"ids": [forward_id, reverse_id], "count": 2, "reverse": True}
    card_id = db.add_card(question, answer, user_id, tags=tags_val, notes=notes_val, topic=topic_val)
    if diagram:
        try:
            card_media.attach(user_id, card_id, png, image_placement, image_alt, diagram)
        except Exception:
            logger.exception("Could not attach diagram to new card")
            db.delete_card(user_id, card_id)
            return {"error": "Could not store diagram; card was not created"}
    return {"id": card_id, "question": question, "answer": answer, "tags": tags_val, "topic": topic_val}


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def attach_card_image(card_id: int, image_base64: str, placement: str = "answer",
                      alt: str = "", ctx: Context = None) -> dict:
    """Append a PNG, JPEG or WebP image to an owned card.

    Supply base64-encoded file bytes without a data URL prefix. Maximum 5 MiB
    decoded. Placement is question or answer. Alt describes the image.
    """
    uid = _authed_user(ctx)
    if uid is None:
        return _UNAUTHORIZED
    try:
        if len(image_base64) > ((MAX_BYTES + 2) // 3) * 4:
            raise ImageError("Image exceeds 5 MiB")
        data = normalize_image(base64.b64decode(image_base64, validate=True))
        image_id = card_media.attach(uid, card_id, data, placement, alt)
    except (ImageError, binascii.Error, ValueError) as exc:
        return {"error": str(exc)}
    except LookupError:
        return {"error": "Card not found"}
    except Exception:
        logger.exception("Could not attach card image")
        return {"error": "Image storage unavailable"}
    return {"id": card_id, "image_id": image_id, "image_attached": True, "placement": placement}


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def remove_card_image(card_id: int, image_id: Optional[int] = None, ctx: Context = None) -> dict:
    """Remove one image from an owned card. Defaults to the first image if no ID is given."""
    uid = _authed_user(ctx)
    if uid is None:
        return _UNAUTHORIZED
    try:
        card_media.remove(uid, card_id, image_id)
    except LookupError:
        return {"error": "Card not found"}
    return {"id": card_id, "image_removed": True}


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def add_cards_bulk(cards: list[dict], ctx: Context = None) -> dict:
    """Add multiple flashcards in one call.

    Args:
        cards: List of dicts with "question", "answer", and optional "tags"/"topic"/"notes"
            keys. Keep question under 300 chars and answer under 500 chars per card.
            Prefer atomic cards — one fact each. For an "X vs Y vs Z" comparison,
            emit one card per item rather than cramming all three into one answer.

    Returns:
        Dict with ids (list of ints) and count of cards added.
    """
    user_id = _authed_user(ctx)
    if user_id is None:
        return _UNAUTHORIZED
    ids = db.add_cards_bulk(cards, user_id)
    return {"ids": ids, "count": len(ids)}


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def edit_card(
    card_id: int, question: Optional[str] = None, answer: Optional[str] = None,
    tags: Optional[str] = None, topic: Optional[str] = None, notes: Optional[str] = None,
    ctx: Context = None,
) -> dict:
    """Update an existing card in place. Only the fields you pass are changed.

    Scheduling state is untouched, so fixing a typo or tightening the wording of a
    card the user keeps failing does not reset its review history.
    """
    user_id = _authed_user(ctx)
    if user_id is None:
        return _UNAUTHORIZED
    if not db.edit_card(user_id, card_id, question=question, answer=answer, tags=tags, notes=notes, topic=topic):
        return {"error": f"Card #{card_id} not found."}
    return {"id": card_id, "updated": True, "card": db.get_card(user_id, card_id)}


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def delete_card(card_id: int, ctx: Context = None) -> dict:
    """Permanently delete a card and its review history. Prefer suspend_card if the
    user might want it back — deletion cannot be undone."""
    user_id = _authed_user(ctx)
    if user_id is None:
        return _UNAUTHORIZED
    if not db.delete_card(user_id, card_id):
        return {"error": f"Card #{card_id} not found."}
    return {"id": card_id, "deleted": True}


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def suspend_card(card_id: int, suspended: bool = True, ctx: Context = None) -> dict:
    """Take a card out of review rotation (or put it back with suspended=False).

    Reversible and history-preserving — the right move for a leech the user wants
    to park rather than lose.
    """
    user_id = _authed_user(ctx)
    if user_id is None:
        return _UNAUTHORIZED
    if not db.set_suspended(user_id, card_id, suspended):
        return {"error": f"Card #{card_id} not found."}
    return {"id": card_id, "suspended": suspended}


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def search_cards(keyword: str, topic: str = "", ctx: Context = None) -> list[dict]:
    """Find cards whose question or answer contains `keyword`, optionally within one topic.

    Use before adding cards to avoid creating a near-duplicate of something the
    user already has.
    """
    user_id = _authed_user(ctx)
    if user_id is None:
        return []
    return db.search_cards(user_id, keyword, topic=topic.strip() or None)


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def list_due_cards(topic: str = "", ctx: Context = None) -> list[dict]:
    """Return cards currently due for review, excluding suspended and buried ones.
    Pass topic to review just one bucket instead of everything."""
    user_id = _authed_user(ctx)
    if user_id is None:
        return []
    return db.list_due_cards(user_id, topic=topic.strip() or None)


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def list_topics(ctx: Context = None) -> list[dict]:
    """List this user's topics with total and due card counts. Check this before
    inventing a new topic name on add_card — reuse an existing one if it fits."""
    user_id = _authed_user(ctx)
    if user_id is None:
        return []
    return [{"topic": t, "total": total, "due": due} for t, total, due in db.list_topics(user_id)]


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def get_card_history(card_id: int, ctx: Context = None) -> dict:
    """Full detail for one card plus its recent review log.

    Reveals FSRS memory state: stability (days until recall drops to the target
    retention) and difficulty (1-10). Low stability after many reviews means the
    card itself is probably badly written.
    """
    user_id = _authed_user(ctx)
    if user_id is None:
        return _UNAUTHORIZED
    card = db.get_card(user_id, card_id)
    if card is None:
        return {"error": f"Card #{card_id} not found."}
    images = card_media.list_for_cards(user_id, [card_id])[card_id]
    card["images"] = [{"id": i["id"], "placement": i["placement"], "alt": i["alt"],
                       "diagram": i["diagram"]} for i in images]
    return {"card": card, "history": db.get_card_history(user_id, card_id, limit=20)}


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def get_stats(ctx: Context = None) -> dict:
    """Deck totals: total cards, how many are due, suspended count, stage breakdown."""
    user_id = _authed_user(ctx)
    if user_id is None:
        return _UNAUTHORIZED
    return db.get_stats(user_id)


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def get_retention_stats(days: int = 30, ctx: Context = None) -> dict:
    """True retention over the last `days`: how often the user recalled a card they
    had already learned (each card's first review is excluded).

    Includes a per-tag breakdown sorted weakest-first — the fastest way to see which
    topic actually needs re-teaching rather than more drilling.
    """
    user_id = _authed_user(ctx)
    if user_id is None:
        return _UNAUTHORIZED
    return db.get_retention_stats(user_id, days=days)


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def get_forecast(days: int = 7, ctx: Context = None) -> dict:
    """Upcoming review load per day, so a study session can be planned around it.

    Returns an 'Overdue' bucket followed by one entry per upcoming day.
    """
    user_id = _authed_user(ctx)
    if user_id is None:
        return _UNAUTHORIZED
    forecast = db.get_forecast(user_id, days=days)
    return {
        "forecast": [{"day": label, "due": count} for label, count in forecast],
        "daily_cap": db.get_daily_cap(user_id),
    }


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def get_weak_cards(ctx: Context = None) -> list[dict]:
    """Cards the user is struggling with — leeches (4+ wrong in a row) or ones FSRS
    rates as intrinsically hard.

    Use this to drive a re-teaching session: pull the weak cards, explain the
    underlying concept again, then either rewrite the card with edit_card (if the
    card is the problem) or let the user re-attempt it in the bot.
    """
    user_id = _authed_user(ctx)
    if user_id is None:
        return []
    return db.list_weak_cards(user_id)


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def add_session_note(topic: str, content: str, tags: str = "", ctx: Context = None) -> dict:
    """Save a note from a study session (a summary, what was covered, traps to watch for).

    Separate from a card's own `notes` field — this is session-level, not tied to
    one card. Use at the end of a study-session to persist the "what we covered"
    summary so it shows up in the web app later.

    Args:
        topic: Short label for the session, e.g. 'RAG advanced retrieval'.
        content: The note body — summary, key ideas, traps. Markdown/plain text fine.
        tags: Optional comma-separated, e.g. 'rag,advanced'.
    """
    user_id = _authed_user(ctx)
    if user_id is None:
        return _UNAUTHORIZED
    note_id = db.add_session_note(user_id, topic, content, tags=tags.strip() or None)
    return {"id": note_id, "topic": topic}


@mcp_server.tool(meta=_OAUTH_TOOL_META)
def list_session_notes(limit: int = 20, ctx: Context = None) -> list[dict]:
    """Return the most recent study-session notes, newest first."""
    user_id = _authed_user(ctx)
    if user_id is None:
        return []
    return db.list_session_notes(user_id, limit=limit)


from studybot.web import register as _register_web  # noqa: E402

_register_web(mcp_server, _OAUTH_CONFIG)

# The web frontend (studybot-web) is deployed separately on Vercel, and /mcp is
# called directly by browser-based MCP clients (e.g. claude.ai), so both cross
# origins. Vite's dev-server ports are allowed unconditionally so local frontend
# dev needs no env var; every other allowed origin — the deployed Vercel origin,
# https://claude.ai, anything else — comes from WEB_ALLOWED_ORIGINS
# (comma-separated), set as a GitHub Actions repository *variable* (not a
# secret — these aren't sensitive) and injected into .env at deploy time.
_DEV_ORIGINS = [
    "http://localhost:5173", "http://127.0.0.1:5173",
    "http://localhost:5183", "http://127.0.0.1:5183",
]

# register/login/logout stay reachable without a credential — someone has to be
# able to log in before anything else is possible. Everything else under
# /api/auth/ (e.g. change-password) requires an authenticated session like any
# other /api/ route. CORS preflight OPTIONS is never gated either way.
_PUBLIC_PREFIXES = ("/api/auth/register", "/api/auth/login", "/api/auth/logout")


class _RequireAuth:
    """Resolves the caller to a user_id before anything else runs, and stashes it on
    the ASGI scope's `state` so route handlers and MCP tools read it from there
    rather than re-parsing (and re-trusting) anything the client sends per call.

    /mcp: personal API tokens created in the web app (studybot.db.authenticate_api_token).
    /api/*: browser session tokens from login (studybot.db.authenticate_session).
    There is no more static shared secret for either surface — every caller is a
    specific, identified, revocable principal.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if (
            scope["type"] != "http"
            or scope["method"] == "OPTIONS"
            or path.startswith(_PUBLIC_PREFIXES)
            or not (path.startswith("/api/") or path.startswith("/mcp"))
        ):
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers", []))
        auth = headers.get(b"authorization", b"").decode()
        token = auth[7:] if auth.startswith("Bearer ") else ""

        user_id = None
        if token:
            if path.startswith("/mcp"):
                user_id = db.authenticate_api_token(token)
                if user_id is None and _OAUTH_CONFIG is not None:
                    oauth_token = auth_db.authenticate_oauth_token(token)
                    if oauth_token and oauth_token["resource"] == _OAUTH_CONFIG.resource_url and _OAUTH_CONFIG.required_scope in oauth_token["scope"].split():
                        user_id = int(oauth_token["user_id"])
            else:
                user_id = db.authenticate_session(token)

        if user_id is None:
            await JSONResponse({"error": "Unauthorized"}, status_code=401)(scope, receive, send)
            return
        scope.setdefault("state", {})
        scope["state"]["study_user_id"] = user_id
        await self.app(scope, receive, send)


# (path_prefix, method_or_None, max_requests, window_seconds) — first match wins,
# an unmatched path (e.g. /app) is never limited. Login/register get the tight
# limits since they're the actual brute-force/spam targets; /mcp and general
# /api/* just need a ceiling against a runaway client or script.
_RATE_LIMIT_RULES: list[tuple[str, Optional[str], int, float]] = [
    ("/api/auth/login", "POST", 5, 300),
    ("/oauth/register", "POST", 10, 3600),
    ("/oauth/token", "POST", 30, 60),
    ("/oauth/authorize", "GET", 30, 60),
    ("/api/auth/register", "POST", 3, 900),
    ("/mcp", None, 120, 60),
    ("/api/", None, 60, 60),
]


class _RateLimit:
    """Fixed-window rate limit per client IP, in memory.

    Fine for a single uvicorn process (this deployment); would need a shared
    store (e.g. Redis) if this ever ran behind multiple workers. Reads the
    real client from X-Forwarded-For when present — nginx must set that header
    for limits to be per-visitor rather than one shared bucket for everyone
    behind the proxy (`proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`).
    """

    def __init__(self, app, rules=_RATE_LIMIT_RULES):
        self.app = app
        self.rules = rules
        self.hits: dict[tuple[str, int], deque] = defaultdict(deque)

    @staticmethod
    def _client_ip(scope) -> str:
        headers = dict(scope.get("headers", []))
        forwarded = headers.get(b"x-forwarded-for")
        if forwarded:
            return forwarded.decode().split(",")[0].strip()
        client = scope.get("client")
        return client[0] if client else "unknown"

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] == "OPTIONS":
            await self.app(scope, receive, send)
            return

        path, method = scope["path"], scope["method"]
        for i, (prefix, rule_method, limit, window) in enumerate(self.rules):
            if not path.startswith(prefix) or (rule_method and rule_method != method):
                continue
            key = (self._client_ip(scope), i)
            hits = self.hits[key]
            now = time.monotonic()
            while hits and now - hits[0] > window:
                hits.popleft()
            if len(hits) >= limit:
                retry_after = max(1, round(window - (now - hits[0])))
                await JSONResponse(
                    {"error": "Too many requests"},
                    status_code=429,
                    headers={"Retry-After": str(retry_after)},
                )(scope, receive, send)
                return
            hits.append(now)
            break

        await self.app(scope, receive, send)


class _CompressReads:
    """Compress large web reads without touching OAuth, MCP streams or image bytes."""

    paths = {"/app", "/api/cards", "/api/due", "/api/topics", "/api/stats", "/api/notes"}

    def __init__(self, app):
        self.app = app
        self.compressed = GZipMiddleware(app, minimum_size=1024, compresslevel=5)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] == "GET" and scope["path"] in self.paths:
            await self.compressed(scope, receive, send)
        else:
            await self.app(scope, receive, send)


def build_app(host: str = "127.0.0.1"):
    app = mcp_server.streamable_http_app(streamable_http_path="/mcp", host=host)
    app = _RequireAuth(app)
    app = _RateLimit(app)
    app = _CompressReads(app)
    extra_origins = [o.strip() for o in os.environ.get("WEB_ALLOWED_ORIGINS", "").split(",") if o.strip()]
    return CORSMiddleware(
        app,
        allow_origins=_DEV_ORIGINS + extra_origins,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "Authorization"],
    )


def run() -> None:
    import uvicorn

    host = os.environ.get("MCP_HOST", "127.0.0.1")
    port = int(os.environ.get("MCP_PORT", "8811"))
    logger.info("Starting MCP server on http://%s:%d/mcp", host, port)
    uvicorn.run(build_app(host=host), host=host, port=port, log_level="info")


if __name__ == "__main__":
    run()
