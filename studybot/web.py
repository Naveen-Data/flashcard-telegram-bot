"""Web app served off the MCP server's existing Starlette/uvicorn instance.

Mounted as custom routes rather than a second service: nginx already terminates
TLS and proxies everything on this host to port 8811, so this costs no new
systemd unit, port, firewall rule, or dependency.
"""
import json
from urllib.parse import urlencode, urlsplit

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from studybot import db
from studybot.db import auth as auth_db
from studybot.mcp.auth import OAuthConfig
from studybot.review import apply_review, card_payload

INDEX = """<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="theme-color" content="#0b0d10">
<link rel="apple-touch-icon" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'><text y='.9em' font-size='90'>&#128218;</text></svg>">
<title>Study</title>
<style>
:root{--bg:#0b0d10;--fg:#e8eaed;--dim:#9aa0a6;--card:#16191d;--line:#282c31;--accent:#4a9eff}
@media(prefers-color-scheme:light){:root{--bg:#f7f8fa;--fg:#1a1c1e;--dim:#5f6368;--card:#fff;--line:#e0e3e7}}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
 padding:env(safe-area-inset-top) env(safe-area-inset-right) env(safe-area-inset-bottom) env(safe-area-inset-left)}
header{display:flex;justify-content:space-between;align-items:center;padding:14px 16px;border-bottom:1px solid var(--line)}
header b{font-size:17px}
#count{color:var(--dim);font-size:14px}
main{padding:16px;max-width:680px;margin:0 auto;padding-bottom:80px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:20px;margin-bottom:14px}
.q{font-size:20px;font-weight:600;white-space:pre-wrap}
.a{margin-top:16px;padding-top:16px;border-top:1px solid var(--line);white-space:pre-wrap}
.notes{margin-top:12px;color:var(--dim);font-size:14px;white-space:pre-wrap}
.tags{margin-top:12px;color:var(--dim);font-size:13px}
button{font:inherit;color:var(--fg);background:var(--card);border:1px solid var(--line);
 border-radius:12px;padding:14px;cursor:pointer;min-height:48px}
button:active{opacity:.6}
.wide{width:100%;font-weight:600;background:var(--accent);color:#fff;border:0}
.rate{display:grid;grid-template-columns:repeat(4,1fr);gap:8px}
.rate button{font-size:13px;padding:12px 4px}
nav{position:fixed;bottom:0;left:0;right:0;display:flex;background:var(--card);
 border-top:1px solid var(--line);padding-bottom:env(safe-area-inset-bottom)}
nav button{flex:1;border:0;border-radius:0;background:none;color:var(--dim);font-size:13px;padding:12px 0}
nav button.on{color:var(--accent);font-weight:600}
input{width:100%;font:inherit;color:var(--fg);background:var(--card);border:1px solid var(--line);
 border-radius:12px;padding:12px;margin-bottom:14px}
.row{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px;margin-bottom:8px;cursor:pointer}
.row .qq{font-weight:500}
.row .aa{margin-top:8px;color:var(--dim);font-size:14px;white-space:pre-wrap}
.empty{text-align:center;color:var(--dim);padding:48px 16px}
.kbd{color:var(--dim);font-size:12px;text-align:center;margin-top:14px}
@media(hover:none){.kbd{display:none}}
</style></head><body>
<header><b id="title">Review</b><span id="count"></span></header>
<main id="view"></main>
<nav>
  <button id="tab-review" class="on" onclick="go('review')">Review</button>
  <button id="tab-browse" onclick="go('browse')">Browse</button>
  <button id="tab-stats" onclick="go('stats')">Stats</button>
  <button id="tab-notes" onclick="go('notes')">Notes</button>
</nav>
<script>
const $=s=>document.querySelector(s), view=$('#view');
let tab='review', queue=[], idx=0, shown=false;
const esc=s=>(s||'').replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
const api=(p,o)=>fetch(p,o).then(r=>r.json());

function go(t){
  tab=t;
  for(const k of ['review','browse','stats','notes']) $('#tab-'+k).classList.toggle('on',k===t);
  $('#title').textContent={review:'Review',browse:'Browse',stats:'Stats',notes:'Notes'}[t];
  ({review:loadReview,browse:loadBrowse,stats:loadStats,notes:loadNotes}[t])();
}

async function loadReview(){
  view.innerHTML='<div class="empty">Loading…</div>';
  queue=await api('/api/due'); idx=0; shown=false; render();
}

function render(){
  const c=queue[idx];
  $('#count').textContent=queue.length?`${idx+1}/${queue.length}`:'';
  if(!c){
    view.innerHTML='<div class="empty">Nothing due. <br><br>🎉</div>';
    return;
  }
  view.innerHTML=`<div class="card">
    <div class="q">${esc(c.front)}</div>
    ${shown?`<div class="a">${esc(c.back)}</div>`:''}
    ${shown&&c.notes?`<div class="notes">📝 ${esc(c.notes)}</div>`:''}
    ${c.tags?`<div class="tags">🏷 ${esc(c.tags)}</div>`:''}
  </div>
  ${shown?`<div class="rate">
    <button onclick="rate(1)">🔴 Again</button>
    <button onclick="rate(3)">🟠 Hard</button>
    <button onclick="rate(4)">🟢 Good</button>
    <button onclick="rate(5)">🔵 Easy</button></div>
    <div class="kbd">1–4 to rate</div>`
   :`<button class="wide" onclick="reveal()">Reveal</button>
     <div class="kbd">space to reveal</div>`}`;
}

function reveal(){ shown=true; render(); }

async function rate(q){
  const c=queue[idx]; if(!c) return;
  shown=false;
  const r=await api('/api/answer',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({id:c.id,quality:q})});
  if(q===1) queue.push(c);           // Again — see it again this session
  idx++; render();
  if(r&&r.interval_days) $('#count').textContent=`${Math.min(idx+1,queue.length)}/${queue.length} · +${r.interval_days}d`;
}

async function loadBrowse(){
  $('#count').textContent='';
  view.innerHTML='<input id="q" placeholder="Search cards…" autocomplete="off"><div id="list"></div>';
  const q=$('#q');
  let t; q.oninput=()=>{clearTimeout(t);t=setTimeout(()=>search(q.value),200)};
  q.focus(); search('');
}

async function search(term){
  const cards=await api('/api/cards?q='+encodeURIComponent(term));
  $('#list').innerHTML=cards.length?cards.map(c=>
    `<div class="row" onclick="this.querySelector('.aa').hidden=!this.querySelector('.aa').hidden">
       <div class="qq">${esc(c.front)}</div>
       <div class="aa" hidden>${esc(c.back)}${c.tags?'<br>🏷 '+esc(c.tags):''}</div>
     </div>`).join(''):'<div class="empty">No cards.</div>';
}

async function loadStats(){
  $('#count').textContent='';
  const s=await api('/api/stats');
  const weak=Object.entries(s.retention.by_tag).slice(0,8);
  view.innerHTML=`<div class="card">
    <div class="q">${s.retention.retention}% retention</div>
    <div class="notes">${s.retention.reviews} reviews in the last 30 days</div></div>
   <div class="card"><div class="q">${s.deck.total} cards</div>
    <div class="notes">${s.deck.due} due · ${s.deck.suspended} suspended · 🔥 ${s.streak} day streak</div></div>
   ${weak.length?`<div class="card"><div class="q" style="font-size:16px">Weakest tags</div>${
     weak.map(([t,d])=>`<div class="notes">${esc(t)} — ${d.retention}% (${d.reviews})</div>`).join('')}</div>`:''}
   <div class="card"><div class="q" style="font-size:16px">Next 7 days</div>${
     s.forecast.map(f=>`<div class="notes">${esc(f.day)} — ${f.due}</div>`).join('')}</div>`;
}

async function loadNotes(){
  $('#count').textContent='';
  const notes=await api('/api/notes');
  view.innerHTML=notes.length?notes.map(n=>
    `<div class="card">
       <div class="q" style="font-size:16px">${esc(n.topic)}</div>
       <div class="notes">${esc(n.content)}</div>
       ${n.tags?`<div class="tags">🏷 ${esc(n.tags)}</div>`:''}
     </div>`).join(''):'<div class="empty">No session notes yet.</div>';
}

document.onkeydown=e=>{
  if(tab!=='review') return;
  if(e.key===' '&&!shown){e.preventDefault();reveal();}
  else if(shown&&['1','2','3','4'].includes(e.key)) rate([1,3,4,5][+e.key-1]);
};
go('review');
</script></body></html>"""


def register(server, oauth_config: OAuthConfig | None = None) -> None:
    """Attach the web app to an MCPServer's Starlette app."""

    def token_response(payload: dict, status_code: int = 200) -> Response:
        return JSONResponse(payload, status_code=status_code,
                            headers={"Cache-Control": "no-store", "Pragma": "no-cache"})

    def chat_id():
        return db.get_registered_chat_id()

    @server.custom_route("/.well-known/oauth-authorization-server", methods=["GET"])
    async def oauth_metadata(request: Request) -> Response:
        if oauth_config is None:
            return JSONResponse({"error": "OAuth is not configured"}, status_code=503)
        issuer = oauth_config.issuer_url
        return JSONResponse({
            "issuer": issuer,
            "authorization_endpoint": issuer + "/oauth/authorize",
            "token_endpoint": issuer + "/oauth/token",
            "registration_endpoint": issuer + "/oauth/register",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
            "scopes_supported": [oauth_config.required_scope, "offline_access"],
            "client_id_metadata_document_supported": False,
        })

    @server.custom_route("/oauth/register", methods=["POST"])
    async def oauth_register(request: Request) -> Response:
        if oauth_config is None:
            return JSONResponse({"error": "server_error"}, status_code=503)
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("client metadata must be a JSON object")
            if body.get("token_endpoint_auth_method", "none") != "none":
                return JSONResponse({"error": "invalid_client_metadata"}, status_code=400)
            client = auth_db.register_oauth_client(body.get("client_name", "MCP client"), body.get("redirect_uris", []))
        except (ValueError, TypeError, AttributeError, json.JSONDecodeError) as exc:
            return JSONResponse({"error": "invalid_client_metadata", "error_description": str(exc)}, status_code=400)
        return JSONResponse(client, status_code=201)

    @server.custom_route("/oauth/authorize", methods=["GET"])
    async def oauth_authorize(request: Request) -> Response:
        if oauth_config is None:
            return JSONResponse({"error": "server_error"}, status_code=503)
        params = request.query_params
        client = auth_db.get_oauth_client(params.get("client_id", ""))
        redirect_uri = params.get("redirect_uri", "")
        if client is None or redirect_uri not in client["redirect_uris"]:
            return JSONResponse({"error": "invalid_request", "error_description": "Unknown client or redirect URI"}, status_code=400)
        if params.get("response_type") != "code":
            return JSONResponse({"error": "unsupported_response_type"}, status_code=400)
        if params.get("code_challenge_method") != "S256" or not params.get("code_challenge"):
            return JSONResponse({"error": "invalid_request", "error_description": "PKCE S256 is required"}, status_code=400)
        if not params.get("state"):
            return JSONResponse({"error": "invalid_request", "error_description": "state is required"}, status_code=400)
        if params.get("resource") != oauth_config.resource_url:
            return JSONResponse({"error": "invalid_target", "error_description": "Resource does not match this MCP server"}, status_code=400)
        scopes = params.get("scope", "").split()
        if oauth_config.required_scope not in scopes or set(scopes) - {oauth_config.required_scope, "offline_access"}:
            return JSONResponse({"error": "invalid_scope"}, status_code=400)
        auth_db.touch_oauth_client(client["client_id"])
        request_id = auth_db.create_authorization_request(
            client["client_id"], redirect_uri, params.get("state", ""),
            params["code_challenge"], oauth_config.resource_url, scopes,
        )
        return RedirectResponse(oauth_config.consent_url + "/oauth/consent?" + urlencode({"request_id": request_id}), status_code=302)

    @server.custom_route("/oauth/token", methods=["POST"])
    async def oauth_token(request: Request) -> Response:
        if oauth_config is None:
            return token_response({"error": "server_error"}, status_code=503)
        form = await request.form()
        grant_type = form.get("grant_type", "")
        client_id = str(form.get("client_id", ""))
        resource = str(form.get("resource", ""))
        if auth_db.get_oauth_client(client_id) is None:
            return token_response({"error": "invalid_client"}, status_code=400)
        if resource != oauth_config.resource_url:
            return token_response({"error": "invalid_target"}, status_code=400)
        if grant_type == "authorization_code":
            result = auth_db.redeem_authorization_code(
                str(form.get("code", "")), client_id, str(form.get("redirect_uri", "")),
                str(form.get("code_verifier", "")), resource,
            )
            if result is None:
                return token_response({"error": "invalid_grant"}, status_code=400)
            try:
                tokens = auth_db.issue_tokens(result["user_id"], client_id, resource, result["scope"])
            except ValueError:
                return token_response({"error": "invalid_grant"}, status_code=400)
            return token_response(tokens)
        if grant_type == "refresh_token":
            tokens = auth_db.refresh_tokens(
                str(form.get("refresh_token", "")), client_id, resource,
                str(form.get("scope", "")) or None,
            )
            if tokens is None:
                return token_response({"error": "invalid_grant"}, status_code=400)
            return token_response(tokens)
        return token_response({"error": "unsupported_grant_type"}, status_code=400)

    @server.custom_route("/api/auth/register", methods=["POST"])
    async def auth_register(request: Request) -> Response:
        body = await request.json()
        if not isinstance(body, dict):
            return JSONResponse({"error": "invalid registration details"}, status_code=400)
        try:
            token = auth_db.register_owner(body.get("username", ""), body.get("password", ""), body.get("bootstrap_key", ""))
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=403)
        return token_response({"token": token}, status_code=201)

    @server.custom_route("/api/auth/login", methods=["POST"])
    async def auth_login(request: Request) -> Response:
        body = await request.json()
        if not isinstance(body, dict):
            return JSONResponse({"error": "invalid credentials"}, status_code=400)
        token = auth_db.login(body.get("username", ""), body.get("password", ""))
        if token is None:
            return JSONResponse({"error": "invalid username or password"}, status_code=401)
        return token_response({"token": token})

    @server.custom_route("/api/auth/logout", methods=["POST"])
    async def auth_logout(request: Request) -> Response:
        auth_header = request.headers.get("authorization", "")
        auth_db.logout(auth_header[7:] if auth_header.startswith("Bearer ") else "")
        return JSONResponse({"ok": True})

    @server.custom_route("/api/tokens", methods=["GET"])
    async def list_tokens(request: Request) -> Response:
        return JSONResponse(auth_db.list_api_tokens(request.state.study_user_id))

    @server.custom_route("/api/tokens", methods=["POST"])
    async def create_token(request: Request) -> Response:
        body = await request.json()
        if not isinstance(body, dict):
            return JSONResponse({"error": "name is required"}, status_code=400)
        try:
            return token_response(auth_db.create_api_token(request.state.study_user_id, body.get("name", "")), status_code=201)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @server.custom_route("/api/tokens/{token_id}", methods=["DELETE"])
    async def delete_token(request: Request) -> Response:
        try:
            token_id = int(request.path_params["token_id"])
        except (KeyError, ValueError):
            return JSONResponse({"error": "invalid token id"}, status_code=400)
        if not auth_db.revoke_api_token(request.state.study_user_id, token_id):
            return JSONResponse({"error": "token not found"}, status_code=404)
        return JSONResponse({"ok": True})

    @server.custom_route("/api/oauth/requests/{request_id}", methods=["GET"])
    async def oauth_request_details(request: Request) -> Response:
        row = auth_db.get_authorization_request(request.path_params["request_id"])
        if row is None:
            return JSONResponse({"error": "authorization request expired or unavailable"}, status_code=404)
        return JSONResponse({"client_name": row["client_name"], "scope": row["scope"].split(),
                             "resource": row["resource"],
                             "redirect_host": urlsplit(row["redirect_uri"]).hostname or "unknown"})

    @server.custom_route("/api/oauth/requests/{request_id}/decision", methods=["POST"])
    async def oauth_request_decision(request: Request) -> Response:
        body = await request.json()
        if not isinstance(body, dict):
            return JSONResponse({"error": "invalid decision"}, status_code=400)
        result = auth_db.decide_authorization_request(
            request.state.study_user_id, request.path_params["request_id"], body.get("approved") is True,
        )
        if result is None:
            return JSONResponse({"error": "authorization request expired or already handled"}, status_code=409)
        details = json.loads(result)
        query = {"state": details["state"]}
        query.update({key: value for key, value in details.items() if key in ("code", "error")})
        redirect_uri = details["redirect_uri"]
        separator = "&" if "?" in redirect_uri else "?"
        return token_response({"redirect_url": redirect_uri + separator + urlencode(query)})

    @server.custom_route("/api/oauth/clients", methods=["GET"])
    async def oauth_clients(request: Request) -> Response:
        return JSONResponse(auth_db.list_oauth_clients(request.state.study_user_id))

    @server.custom_route("/api/oauth/clients/{client_id}", methods=["DELETE"])
    async def revoke_oauth_client(request: Request) -> Response:
        if not auth_db.revoke_oauth_client(request.state.study_user_id, request.path_params["client_id"]):
            return JSONResponse({"error": "client grant not found"}, status_code=404)
        return JSONResponse({"ok": True})

    @server.custom_route("/app", methods=["GET"])
    async def index(request: Request) -> Response:
        return HTMLResponse(INDEX)

    @server.custom_route("/api/due", methods=["GET"])
    async def due(request: Request) -> Response:
        cid = chat_id()
        if cid is None:
            return JSONResponse([])
        return JSONResponse([card_payload(c) for c in db.list_due_cards(cid)])

    @server.custom_route("/api/cards", methods=["GET"])
    async def cards(request: Request) -> Response:
        cid = chat_id()
        if cid is None:
            return JSONResponse([])
        term = request.query_params.get("q", "").strip()
        rows = db.search_cards(cid, term) if term else db.list_all_cards(cid)
        return JSONResponse([card_payload(c) for c in rows[:200]])

    @server.custom_route("/api/answer", methods=["POST"])
    async def answer(request: Request) -> Response:
        cid = chat_id()
        if cid is None:
            return JSONResponse({"error": "no registered chat"}, status_code=400)
        body = await request.json()
        try:
            card_id, quality = int(body["id"]), int(body["quality"])
        except (KeyError, TypeError, ValueError):
            return JSONResponse({"error": "id and quality required"}, status_code=400)
        if quality not in (1, 3, 4, 5):
            return JSONResponse({"error": "quality must be 1, 3, 4 or 5"}, status_code=400)
        card = apply_review(cid, card_id, quality)
        if card is None:
            return JSONResponse({"error": "card not found"}, status_code=404)
        return JSONResponse({"id": card["id"], "interval_days": card["interval_days"],
                             "due_at": card["due_at"]})

    @server.custom_route("/api/stats", methods=["GET"])
    async def stats(request: Request) -> Response:
        cid = chat_id()
        if cid is None:
            return JSONResponse({"error": "no registered chat"}, status_code=400)
        return JSONResponse({
            "deck": db.get_stats(cid),
            "retention": db.get_retention_stats(cid, days=30),
            "streak": db.get_streak_info(cid)["current"],
            "forecast": [{"day": d, "due": n} for d, n in db.get_forecast(cid, days=7)],
        })

    @server.custom_route("/api/notes", methods=["GET"])
    async def notes(request: Request) -> Response:
        cid = chat_id()
        if cid is None:
            return JSONResponse([])
        return JSONResponse(db.list_session_notes(cid))

    @server.custom_route("/api/notes", methods=["POST"])
    async def add_note(request: Request) -> Response:
        cid = chat_id()
        if cid is None:
            return JSONResponse({"error": "no registered chat"}, status_code=400)
        body = await request.json()
        topic = (body.get("topic") or "").strip()
        content = (body.get("content") or "").strip()
        if not topic or not content:
            return JSONResponse({"error": "topic and content required"}, status_code=400)
        tags = (body.get("tags") or "").strip() or None
        note_id = db.add_session_note(cid, topic, content, tags=tags)
        return JSONResponse({"id": note_id, "topic": topic})
