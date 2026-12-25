"""Web app served off the MCP server's existing Starlette/uvicorn instance.

Mounted as custom routes rather than a second service: nginx already terminates
TLS and proxies everything on this host to port 8811, so this costs no new
systemd unit, port, firewall rule, or dependency.
"""
import json
import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlencode, urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from studybot import db, card_media
from studybot.card_images import ImageError, MAX_BYTES, image_media_type, normalize_image
from studybot.db import auth as auth_db
from studybot.review import apply_review, card_payload

logger = logging.getLogger(__name__)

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
.tabs{display:flex;gap:8px;margin-bottom:14px}
.tabs button{flex:1}
.tabs button.on{background:var(--accent);color:#fff}
@media(hover:none){.kbd{display:none}}
</style></head><body>
<div id="root"></div>
<script>
const $=s=>document.querySelector(s);
const esc=s=>(s||'').replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));

function getToken(){ return localStorage.getItem('session')||'' }
function setToken(t){ t?localStorage.setItem('session',t):localStorage.removeItem('session') }
async function api(p,o={}){
  const headers={...(o.headers||{}), Authorization:'Bearer '+getToken()};
  const res=await fetch(p,{...o,headers});
  if(res.status===401){ setToken(null); renderAuth(); throw new Error('unauthorized'); }
  return res.json();
}

function renderAuth(){
  let mode='login';
  const root=$('#root');
  function draw(){
    root.innerHTML=`<main style="padding-top:80px">
      <div class="card" style="max-width:320px;margin:0 auto">
        <div class="q" style="margin-bottom:16px">${mode==='register'?'Create account':'Log in'}</div>
        <div class="tabs">
          <button class="${mode==='login'?'on':''}" id="t-login">Log in</button>
          <button class="${mode==='register'?'on':''}" id="t-register">Register</button>
        </div>
        <input id="u" placeholder="Username" autocomplete="username">
        <input id="p" placeholder="Password" type="password" autocomplete="current-password">
        <div id="err" class="notes" style="color:#e05555"></div>
        <button class="wide" id="go">${mode==='register'?'Create account':'Log in'}</button>
      </div>
    </main>`;
    $('#t-login').onclick=()=>{mode='login';draw()};
    $('#t-register').onclick=()=>{mode='register';draw()};
    $('#go').onclick=async()=>{
      const username=$('#u').value.trim(), password=$('#p').value;
      const path=mode==='register'?'/api/auth/register':'/api/auth/login';
      const res=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({username,password})});
      const data=await res.json();
      if(!res.ok){ $('#err').textContent=data.error||'Failed'; return; }
      setToken(data.token); renderApp();
    };
  }
  draw();
}

function renderApp(){
  const root=$('#root');
  root.innerHTML=`<header><b id="title">Review</b><span style="display:flex;align-items:center;gap:10px">
    <span id="count"></span><button id="logout" style="padding:4px 10px;min-height:auto;font-size:12px">Log out</button></span></header>
  <main id="view"></main>
  <nav>
    <button id="tab-review" class="on">Review</button>
    <button id="tab-browse">Browse</button>
    <button id="tab-stats">Stats</button>
    <button id="tab-notes">Notes</button>
    <button id="tab-tokens">Tokens</button>
  </nav>`;
  const view=$('#view');
  let tab='review', queue=[], idx=0, shown=false;

  $('#logout').onclick=async()=>{
    await api('/api/auth/logout',{method:'POST'}).catch(()=>{});
    setToken(null); renderAuth();
  };

  function go(t){
    tab=t;
    for(const k of ['review','browse','stats','notes','tokens']) $('#tab-'+k).classList.toggle('on',k===t);
    $('#title').textContent={review:'Review',browse:'Browse',stats:'Stats',notes:'Notes',tokens:'Tokens'}[t];
    ({review:loadReview,browse:loadBrowse,stats:loadStats,notes:loadNotes,tokens:loadTokens}[t])();
  }
  for(const k of ['review','browse','stats','notes','tokens']) $('#tab-'+k).onclick=()=>go(k);

  async function loadReview(){
    view.innerHTML='<div class="empty">Loading…</div>';
    queue=await api('/api/due'); idx=0; shown=false; renderCard();
  }

  function renderCard(){
    const c=queue[idx];
    $('#count').textContent=queue.length?`${idx+1}/${queue.length}`:'';
    if(!c){ view.innerHTML='<div class="empty">Nothing due. <br><br>🎉</div>'; return; }
    view.innerHTML=`<div class="card">
      <div class="q">${esc(c.front)}</div>
      ${shown?`<div class="a">${esc(c.back)}</div>`:''}
      ${shown&&c.notes?`<div class="notes">📝 ${esc(c.notes)}</div>`:''}
      ${c.tags?`<div class="tags">🏷 ${esc(c.tags)}</div>`:''}
    </div>
    ${shown?`<div class="rate">
      <button onclick="window.__rate(1)">🔴 Again</button>
      <button onclick="window.__rate(3)">🟠 Hard</button>
      <button onclick="window.__rate(4)">🟢 Good</button>
      <button onclick="window.__rate(5)">🔵 Easy</button></div>
      <div class="kbd">1–4 to rate</div>`
     :`<button class="wide" onclick="window.__reveal()">Reveal</button>
       <div class="kbd">space to reveal</div>`}`;
  }
  window.__reveal=()=>{ shown=true; renderCard(); };
  window.__rate=async(q)=>{
    const c=queue[idx]; if(!c) return;
    shown=false;
    const r=await api('/api/answer',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({id:c.id,quality:q})});
    if(q===1) queue.push(c);
    idx++; renderCard();
    if(r&&r.interval_days) $('#count').textContent=`${Math.min(idx+1,queue.length)}/${queue.length} · +${r.interval_days}d`;
  };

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

  async function loadTokens(){
    $('#count').textContent='';
    const tokens=await api('/api/tokens');
    view.innerHTML=`<button class="wide" id="new-token" style="margin-bottom:14px">+ New MCP token</button>
      <div id="created"></div>` +
      (tokens.length?tokens.map(t=>
        `<div class="row"><div class="qq">${esc(t.name)}</div>
         <div class="aa" style="display:block">Created ${t.created_at.slice(0,10)}${t.expires_at?' · expires '+t.expires_at.slice(0,10):''}${t.last_used_at?' · last used '+t.last_used_at.slice(0,10):' · never used'}</div>
         <button data-id="${t.id}" class="revoke" style="margin-top:8px;font-size:12px;padding:6px 10px;min-height:auto">Revoke</button>
        </div>`).join(''):'<div class="empty">No MCP tokens yet. Create one to connect Claude or another AI client.</div>');
    $('#new-token').onclick=async()=>{
      const name=prompt('Token name (e.g. "Claude Desktop"):'); if(!name) return;
      const r=await api('/api/tokens',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name})});
      $('#created').innerHTML=`<div class="card"><div class="q" style="font-size:15px">Copy this now — shown once</div>
        <div class="notes" style="word-break:break-all;font-family:monospace">${esc(r.token)}</div></div>`;
      loadTokens();
    };
    document.querySelectorAll('.revoke').forEach(b=>b.onclick=async()=>{
      await api('/api/tokens/'+b.dataset.id,{method:'DELETE'}); loadTokens();
    });
  }

  document.onkeydown=e=>{
    if(tab!=='review') return;
    if(e.key===' '&&!shown){e.preventDefault();window.__reveal();}
    else if(shown&&['1','2','3','4'].includes(e.key)) window.__rate([1,3,4,5][+e.key-1]);
  };
  go('review');
}

getToken()?renderApp():renderAuth();
</script></body></html>"""


def _iso(dt):
    return dt.isoformat() if dt else None


def register(server, oauth_config=None) -> None:
    """Attach the web app to an MCPServer's Starlette app."""

    def user_id(request: Request):
        """Set by _RequireAuth in mcp/server.py before this handler ever runs."""
        return getattr(getattr(request, "state", None), "study_user_id", None)

    def payloads(uid, cards):
        images = card_media.list_for_cards(uid, [c["id"] for c in cards])
        return [card_payload(c, images[c["id"]]) for c in cards]

    def payload(uid, card_id):
        card = db.get_card(uid, card_id)
        return payloads(uid, [card])[0] if card else None

    def oauth_response(payload: dict, status_code: int = 200) -> Response:
        return JSONResponse(payload, status_code=status_code,
                            headers={"Cache-Control": "no-store", "Pragma": "no-cache"})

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
            return oauth_response({"error": "server_error"}, 503)
        try:
            body = await request.json()
            if not isinstance(body, dict) or body.get("token_endpoint_auth_method", "none") != "none":
                raise ValueError("unsupported client metadata")
            client = auth_db.register_oauth_client(body.get("client_name", "MCP client"), body.get("redirect_uris", []))
        except (ValueError, TypeError, AttributeError, json.JSONDecodeError) as exc:
            return oauth_response({"error": "invalid_client_metadata", "error_description": str(exc)}, 400)
        return oauth_response(client, 201)

    @server.custom_route("/oauth/authorize", methods=["GET"])
    async def oauth_authorize(request: Request) -> Response:
        if oauth_config is None:
            return oauth_response({"error": "server_error"}, 503)
        params = request.query_params
        client = auth_db.get_oauth_client(params.get("client_id", ""))
        redirect_uri = params.get("redirect_uri", "")
        if client is None or redirect_uri not in client["redirect_uris"]:
            return oauth_response({"error": "invalid_request", "error_description": "Unknown client or redirect URI"}, 400)
        if params.get("response_type") != "code":
            return oauth_response({"error": "unsupported_response_type"}, 400)
        if params.get("code_challenge_method") != "S256" or not params.get("code_challenge") or not params.get("state"):
            return oauth_response({"error": "invalid_request", "error_description": "PKCE S256 and state are required"}, 400)
        if params.get("resource") != oauth_config.resource_url:
            return oauth_response({"error": "invalid_target"}, 400)
        scopes = params.get("scope", "").split()
        if oauth_config.required_scope not in scopes or set(scopes) - {oauth_config.required_scope, "offline_access"}:
            return oauth_response({"error": "invalid_scope"}, 400)
        auth_db.touch_oauth_client(client["client_id"])
        request_id = auth_db.create_authorization_request(
            client["client_id"], redirect_uri, params.get("state", ""), params["code_challenge"],
            oauth_config.resource_url, scopes,
        )
        return RedirectResponse(oauth_config.consent_url + "/oauth/consent?" + urlencode({"request_id": request_id}), status_code=302)

    @server.custom_route("/oauth/token", methods=["POST"])
    async def oauth_token(request: Request) -> Response:
        if oauth_config is None:
            return oauth_response({"error": "server_error"}, 503)
        form = {key: values[0] for key, values in parse_qs((await request.body()).decode(), keep_blank_values=True).items()}
        grant_type, client_id = form.get("grant_type", ""), form.get("client_id", "")
        resource = form.get("resource", "")
        try:
            access_lifetime_days = int(form["access_lifetime_days"]) if form.get("access_lifetime_days") else None
        except (TypeError, ValueError):
            return oauth_response({"error": "invalid_request", "error_description": "Invalid access lifetime"}, 400)
        if access_lifetime_days is not None and access_lifetime_days not in (7, 30, 90):
            return oauth_response({"error": "invalid_request", "error_description": "Unsupported access lifetime"}, 400)
        if auth_db.get_oauth_client(client_id) is None:
            return oauth_response({"error": "invalid_client"}, 400)
        if resource != oauth_config.resource_url:
            return oauth_response({"error": "invalid_target"}, 400)
        if grant_type == "authorization_code":
            redeemed = auth_db.redeem_authorization_code(
                form.get("code", ""), client_id, form.get("redirect_uri", ""), form.get("code_verifier", ""), resource,
            )
            if redeemed is None:
                return oauth_response({"error": "invalid_grant"}, 400)
            try:
                return oauth_response(auth_db.issue_tokens(redeemed["user_id"], client_id, resource, redeemed["scope"], access_lifetime_days))
            except ValueError:
                return oauth_response({"error": "invalid_grant"}, 400)
        if grant_type == "refresh_token":
            tokens = auth_db.refresh_tokens(form.get("refresh_token", ""), client_id, resource, form.get("scope") or None, access_lifetime_days)
            return oauth_response(tokens if tokens else {"error": "invalid_grant"}, 200 if tokens else 400)
        return oauth_response({"error": "unsupported_grant_type"}, 400)

    @server.custom_route("/api/oauth/requests/{request_id}", methods=["GET"])
    async def oauth_request_details(request: Request) -> Response:
        row = auth_db.get_authorization_request(request.path_params["request_id"])
        if row is None:
            return JSONResponse({"error": "authorization request expired or unavailable"}, status_code=404)
        return JSONResponse({"client_name": row["client_name"], "scope": row["scope"].split(),
                             "resource": row["resource"], "access_lifetimes": [7, 30, 90],
                             "redirect_host": urlsplit(row["redirect_uri"]).hostname or "unknown"})

    @server.custom_route("/api/oauth/requests/{request_id}/decision", methods=["POST"])
    async def oauth_request_decision(request: Request) -> Response:
        body = await request.json()
        if not isinstance(body, dict):
            return JSONResponse({"error": "invalid decision"}, status_code=400)
        try:
            access_lifetime_days = int(body.get("access_lifetime_days", 7))
            if access_lifetime_days not in (7, 30, 90):
                raise ValueError
        except (TypeError, ValueError):
            return JSONResponse({"error": "unsupported access lifetime"}, status_code=400)
        details = auth_db.decide_authorization_request(
            user_id(request), request.path_params["request_id"], body.get("approved") is True,
            access_lifetime_days=access_lifetime_days,
        )
        if details is None:
            return JSONResponse({"error": "authorization request expired or already handled"}, status_code=409)
        query = {"state": details["state"]}
        query.update({key: details[key] for key in ("code", "error") if key in details})
        redirect_uri = details["redirect_uri"]
        separator = "&" if "?" in redirect_uri else "?"
        return oauth_response({"redirect_url": redirect_uri + separator + urlencode(query)})

    @server.custom_route("/api/oauth/clients", methods=["GET"])
    async def oauth_clients(request: Request) -> Response:
        rows = auth_db.list_oauth_clients(user_id(request))
        for row in rows:
            row["created_at"] = _iso(row["created_at"])
            row["expires_at"] = _iso(row["expires_at"])
            row["revoked_at"] = _iso(row["revoked_at"])
            row["has_active_access"] = bool(row["has_active_access"])
        return JSONResponse(rows)

    @server.custom_route("/api/oauth/clients/{client_id}", methods=["DELETE"])
    async def revoke_oauth_client(request: Request) -> Response:
        if not auth_db.revoke_oauth_client(user_id(request), request.path_params["client_id"]):
            return JSONResponse({"error": "client grant not found"}, status_code=404)
        return JSONResponse({"ok": True})

    @server.custom_route("/app", methods=["GET"])
    async def index(request: Request) -> Response:
        return HTMLResponse(INDEX)

    @server.custom_route("/api/due", methods=["GET"])
    async def due(request: Request) -> Response:
        topic = request.query_params.get("topic", "").strip() or None
        return JSONResponse(payloads(user_id(request), db.list_due_cards(user_id(request), topic=topic)))

    @server.custom_route("/api/cards", methods=["GET"])
    async def cards(request: Request) -> Response:
        uid = user_id(request)
        term = request.query_params.get("q", "").strip()
        topic = request.query_params.get("topic", "").strip() or None
        if "limit" not in request.query_params and "offset" not in request.query_params:
            rows = db.search_cards(uid, term, topic=topic) if term else db.list_all_cards(uid, topic=topic)
            return JSONResponse(payloads(uid, rows[:200]))

        try:
            limit = int(request.query_params.get("limit", "50"))
            offset = int(request.query_params.get("offset", "0"))
            if not 1 <= limit <= 200 or not 0 <= offset <= 2**63 - 1:
                raise ValueError
        except ValueError:
            return JSONResponse({"error": "Invalid card pagination. Use limit 1–200 and a non-negative offset."},
                                status_code=400)

        if term:
            rows = db.search_cards(uid, term, topic=topic, limit=limit + 1, offset=offset)
        else:
            rows = db.list_all_cards(uid, topic=topic, limit=limit + 1, offset=offset)
        return JSONResponse({"cards": payloads(uid, rows[:limit]), "has_more": len(rows) > limit})

    @server.custom_route("/api/topics", methods=["GET"])
    async def topics(request: Request) -> Response:
        rows = db.list_topics(user_id(request))
        return JSONResponse([{"topic": t, "total": total, "due": due} for t, total, due in rows])

    def private_image_response(data: bytes) -> Response:
        return Response(data, media_type=image_media_type(data), headers={
            "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"
        })

    @server.custom_route("/api/cards/{card_id}/image", methods=["GET"])
    async def card_image_get(request: Request) -> Response:
        try:
            card_id = int(request.path_params["card_id"])
            data = await run_in_threadpool(card_media.read, user_id(request), card_id)
            return private_image_response(data)
        except (ValueError, LookupError):
            return JSONResponse({"error": "Image not found"}, status_code=404)
        except Exception:
            return JSONResponse({"error": "Image storage unavailable"}, status_code=503)

    @server.custom_route("/api/cards/{card_id}/image", methods=["POST"])
    async def card_image_post(request: Request) -> Response:
        try:
            card_id = int(request.path_params["card_id"])
            data = bytearray()
            async for chunk in request.stream():
                if len(data) + len(chunk) > MAX_BYTES:
                    raise ImageError("Image exceeds 5 MiB")
                data.extend(chunk)
            raster = await run_in_threadpool(normalize_image, bytes(data))
            await run_in_threadpool(card_media.attach, user_id(request), card_id, raster,
                                    request.query_params.get("placement", "answer"),
                                    request.query_params.get("alt", ""), replace_first=True)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        except LookupError:
            return JSONResponse({"error": "Card not found"}, status_code=404)
        except Exception:
            logger.exception("Card image upload failed for card %s", card_id)
            return JSONResponse({"error": "Image storage unavailable"}, status_code=503)
        return JSONResponse(payload(user_id(request), card_id))

    @server.custom_route("/api/cards/{card_id}/image", methods=["PATCH"])
    async def card_image_patch(request: Request) -> Response:
        try:
            card_id = int(request.path_params["card_id"])
            body = await request.json()
            if not isinstance(body, dict) or not isinstance(body.get("alt", ""), str):
                raise ImageError("Invalid image details")
            card_media.update_details(user_id(request), card_id, body.get("placement", "answer"), body.get("alt", ""))
        except (ValueError, TypeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        except LookupError:
            return JSONResponse({"error": "Image not found"}, status_code=404)
        return JSONResponse(payload(user_id(request), card_id))

    @server.custom_route("/api/cards/{card_id}/image", methods=["DELETE"])
    async def card_image_delete(request: Request) -> Response:
        try:
            card_id = int(request.path_params["card_id"])
            card_media.remove(user_id(request), card_id)
        except (ValueError, LookupError):
            return JSONResponse({"error": "Card not found"}, status_code=404)
        return JSONResponse(payload(user_id(request), card_id))

    @server.custom_route("/api/cards/{card_id}/images", methods=["POST"])
    async def add_card_image(request: Request) -> Response:
        try:
            card_id = int(request.path_params["card_id"])
            data = bytearray()
            async for chunk in request.stream():
                if len(data) + len(chunk) > MAX_BYTES:
                    raise ImageError("Image exceeds 5 MiB")
                data.extend(chunk)
            raster = await run_in_threadpool(normalize_image, bytes(data))
            uploaded_id = await run_in_threadpool(
                card_media.attach, user_id(request), card_id, raster,
                request.query_params.get("placement", "answer"), request.query_params.get("alt", ""),
            )
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        except LookupError:
            return JSONResponse({"error": "Card not found"}, status_code=404)
        except Exception:
            logger.exception("Card image upload failed for card %s", card_id)
            return JSONResponse({"error": "Image storage unavailable"}, status_code=503)
        updated = payload(user_id(request), card_id)
        if updated is None:
            return JSONResponse({"error": "Card not found"}, status_code=404)
        return JSONResponse({**updated, "uploaded_image_id": uploaded_id})

    @server.custom_route("/api/cards/{card_id}/images/{image_id}", methods=["GET", "PATCH", "DELETE"])
    async def card_image_item(request: Request) -> Response:
        try:
            card_id = int(request.path_params["card_id"])
            image_id = int(request.path_params["image_id"])
            uid = user_id(request)
            if request.method == "GET":
                data = await run_in_threadpool(card_media.read, uid, card_id, image_id)
                return private_image_response(data)
            if request.method == "DELETE":
                card_media.remove(uid, card_id, image_id)
            else:
                body = await request.json()
                if not isinstance(body, dict):
                    raise ImageError("Invalid image details")
                card_media.update_details(uid, card_id, body.get("placement", "answer"),
                                          body.get("alt", ""), image_id)
        except (ValueError, TypeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        except LookupError:
            return JSONResponse({"error": "Image not found"}, status_code=404)
        except Exception:
            logger.exception("Card image operation failed")
            return JSONResponse({"error": "Image storage unavailable"}, status_code=503)
        return JSONResponse(payload(uid, card_id))

    @server.custom_route("/api/cards/{card_id}", methods=["PATCH"])
    async def edit_card_route(request: Request) -> Response:
        try:
            card_id = int(request.path_params["card_id"])
        except (KeyError, ValueError):
            return JSONResponse({"error": "invalid card id"}, status_code=400)
        body = await request.json()
        ok = db.edit_card(
            user_id(request), card_id,
            question=body.get("question"), answer=body.get("answer"),
            tags=body.get("tags"), notes=body.get("notes"), topic=body.get("topic"),
        )
        if not ok:
            return JSONResponse({"error": "card not found"}, status_code=404)
        return JSONResponse(payload(user_id(request), card_id))

    @server.custom_route("/api/cards/{card_id}", methods=["DELETE"])
    async def delete_card_route(request: Request) -> Response:
        try:
            card_id = int(request.path_params["card_id"])
        except (KeyError, ValueError):
            return JSONResponse({"error": "invalid card id"}, status_code=400)
        if not db.delete_card(user_id(request), card_id):
            return JSONResponse({"error": "card not found"}, status_code=404)
        return JSONResponse({"ok": True})

    @server.custom_route("/api/answer", methods=["POST"])
    async def answer(request: Request) -> Response:
        body = await request.json()
        try:
            card_id, quality = int(body["id"]), int(body["quality"])
        except (KeyError, TypeError, ValueError):
            return JSONResponse({"error": "id and quality required"}, status_code=400)
        if quality not in (1, 3, 4, 5):
            return JSONResponse({"error": "quality must be 1, 3, 4 or 5"}, status_code=400)
        card = apply_review(user_id(request), card_id, quality)
        if card is None:
            return JSONResponse({"error": "card not found"}, status_code=404)
        return JSONResponse({
            "id": card["id"], "interval_days": card["interval_days"], "due_at": _iso(card["due_at"]),
        })

    @server.custom_route("/api/stats", methods=["GET"])
    async def stats(request: Request) -> Response:
        uid = user_id(request)
        return JSONResponse({
            "deck": db.get_stats(uid),
            "retention": db.get_retention_stats(uid, days=30),
            "streak": db.get_streak_info(uid)["current"],
            "forecast": [{"day": d, "due": n} for d, n in db.get_forecast(uid, days=7)],
        })

    @server.custom_route("/api/notes", methods=["GET"])
    async def notes(request: Request) -> Response:
        uid = user_id(request)
        term = request.query_params.get("q", "").strip()
        rows = db.search_session_notes(uid, term) if term else db.list_session_notes(uid)
        for r in rows:
            r["created_at"] = _iso(r["created_at"])
        return JSONResponse(rows)

    @server.custom_route("/api/notes", methods=["POST"])
    async def add_note(request: Request) -> Response:
        body = await request.json()
        topic = (body.get("topic") or "").strip()
        content = (body.get("content") or "").strip()
        if not topic or not content:
            return JSONResponse({"error": "topic and content required"}, status_code=400)
        tags = (body.get("tags") or "").strip() or None
        note_id = db.add_session_note(user_id(request), topic, content, tags=tags)
        return JSONResponse({"id": note_id, "topic": topic})

    @server.custom_route("/api/notes/{note_id}", methods=["PATCH"])
    async def edit_note_route(request: Request) -> Response:
        try:
            note_id = int(request.path_params["note_id"])
        except (KeyError, ValueError):
            return JSONResponse({"error": "invalid note id"}, status_code=400)
        body = await request.json()
        ok = db.edit_session_note(
            user_id(request), note_id,
            topic=body.get("topic"), content=body.get("content"), tags=body.get("tags"),
        )
        if not ok:
            return JSONResponse({"error": "note not found"}, status_code=404)
        return JSONResponse({"ok": True})

    @server.custom_route("/api/notes/{note_id}", methods=["DELETE"])
    async def delete_note_route(request: Request) -> Response:
        try:
            note_id = int(request.path_params["note_id"])
        except (KeyError, ValueError):
            return JSONResponse({"error": "invalid note id"}, status_code=400)
        if not db.delete_session_note(user_id(request), note_id):
            return JSONResponse({"error": "note not found"}, status_code=404)
        return JSONResponse({"ok": True})

    # --- MCP personal access tokens ---

    @server.custom_route("/api/tokens", methods=["GET"])
    async def list_tokens(request: Request) -> Response:
        rows = db.list_api_tokens(user_id(request))
        for r in rows:
            for key in ("created_at", "expires_at", "last_used_at", "revoked_at"):
                r[key] = _iso(r.get(key))
        return JSONResponse(rows)

    @server.custom_route("/api/tokens", methods=["POST"])
    async def create_token(request: Request) -> Response:
        body = await request.json()
        name = (body.get("name") or "").strip()
        if not name:
            return JSONResponse({"error": "name is required"}, status_code=400)
        expires_at = None
        if body.get("expires_days"):
            try:
                expires_at = datetime.now(timezone.utc) + timedelta(days=int(body["expires_days"]))
            except (TypeError, ValueError):
                return JSONResponse({"error": "expires_days must be a number"}, status_code=400)
        try:
            info, raw = db.create_api_token(user_id(request), name, expires_at=expires_at)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        for key in ("created_at", "expires_at", "last_used_at", "revoked_at"):
            info[key] = _iso(info.get(key))
        return JSONResponse({**info, "token": raw}, status_code=201)

    @server.custom_route("/api/tokens/{token_id}", methods=["DELETE"])
    async def revoke_token(request: Request) -> Response:
        try:
            token_id = int(request.path_params["token_id"])
        except (KeyError, ValueError):
            return JSONResponse({"error": "invalid token id"}, status_code=400)
        if not db.revoke_api_token(user_id(request), token_id):
            return JSONResponse({"error": "token not found"}, status_code=404)
        return JSONResponse({"ok": True})

    # --- auth: these stay reachable without a session (see _RequireAuth in
    # mcp/server.py, which special-cases /api/auth/*). Registration is open —
    # any number of accounts, no single-account gate. ---

    @server.custom_route("/api/auth/register", methods=["POST"])
    async def auth_register(request: Request) -> Response:
        body = await request.json()
        try:
            _, token = db.register_user(
                body.get("username", ""), body.get("password", ""), body.get("display_name"),
            )
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        return JSONResponse({"token": token}, status_code=201)

    @server.custom_route("/api/auth/login", methods=["POST"])
    async def auth_login(request: Request) -> Response:
        body = await request.json()
        token = db.login(body.get("username", ""), body.get("password", ""))
        if token is None:
            return JSONResponse({"error": "invalid username or password"}, status_code=401)
        return JSONResponse({"token": token})

    @server.custom_route("/api/auth/logout", methods=["POST"])
    async def auth_logout(request: Request) -> Response:
        auth = request.headers.get("authorization", "")
        token = auth[7:] if auth.startswith("Bearer ") else ""
        db.logout(token)
        return JSONResponse({"ok": True})

    @server.custom_route("/api/auth/change-password", methods=["POST"])
    async def auth_change_password(request: Request) -> Response:
        body = await request.json()
        try:
            ok = db.change_password(user_id(request), body.get("old_password", ""), body.get("new_password", ""))
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        if not ok:
            return JSONResponse({"error": "old password is incorrect"}, status_code=401)
        return JSONResponse({"ok": True})
