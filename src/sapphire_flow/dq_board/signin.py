# ruff: noqa: E501
import json

from sapphire_flow.dq_board.settings import BoardSettings

# Plan 2026-12-09-local-human-sign-in M4. Read-only: the only call made with the bearer is a GET.
# Access/refresh/id tokens live in JS variables only (never storage); sessionStorage holds the
# one-shot PKCE transaction and a non-secret "was signed in" flag used to re-enter silently.
_SCRIPT = """
(function(){
const C=__CONFIG__, box=document.getElementById('who'), redirect=location.origin+'/';
const b64=a=>btoa(String.fromCharCode(...new Uint8Array(a))).replace(/\\+/g,'-').replace(/\\//g,'_').replace(/=+$/,'');
const rnd=()=>b64(crypto.getRandomValues(new Uint8Array(32)));
const ep=p=>C.issuer+'/protocol/openid-connect/'+p;
let tokens=null, timer=null;
const say=(t,btn)=>{box.textContent=t+' ';if(btn){const b=document.createElement('button');b.textContent=btn[0];b.onclick=btn[1];box.appendChild(b);}};
async function login(silent){
  const v=rnd(), s=rnd();
  sessionStorage.setItem('oidc_tx',JSON.stringify({v:v,s:s}));
  const ch=b64(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(v)));
  const q=new URLSearchParams({client_id:C.clientId,response_type:'code',redirect_uri:redirect,
    scope:'openid',state:s,code_challenge:ch,code_challenge_method:'S256'});
  if(silent)q.set('prompt','none');
  location.assign(ep('auth')+'?'+q);
}
async function token(form){
  const r=await fetch(ep('token'),{method:'POST',body:new URLSearchParams(Object.assign({client_id:C.clientId},form))});
  if(!r.ok)throw new Error('token endpoint '+r.status);
  return r.json();
}
function accept(t){
  tokens=t;clearTimeout(timer);
  timer=setTimeout(refresh,Math.max(5,t.expires_in-30)*1000);
}
async function refresh(){
  try{accept(await token({grant_type:'refresh_token',refresh_token:tokens.refresh_token}));show();}
  catch(e){tokens=null;sessionStorage.removeItem('signed_in');say('Your sign-in expired.',['Sign in',()=>login(false)]);}
}
function claims(){return JSON.parse(atob(tokens.access_token.split('.')[1].replace(/-/g,'+').replace(/_/g,'/')));}
async function show(){
  const c=claims(), name=c.name||c.preferred_username||c.sub;
  say('Signed in as '+name+'.',['Sign out',logout]);
  const nil='00000000-0000-0000-0000-000000000000', now=new Date(), ago=new Date(now-864e5);
  try{
    const r=await fetch(C.apiBase+'/api/v1/review/forecasts?station_id='+nil+'&limit=1&start='+
      encodeURIComponent(ago.toISOString())+'&end='+encodeURIComponent(now.toISOString()),
      {headers:{Authorization:'Bearer '+tokens.access_token}});
    box.append(r.status===401?'The API did not accept this sign-in.':'The API accepted this sign-in (HTTP '+r.status+').');
  }catch(e){box.append('Could not reach the API.');}
}
function logout(){
  const hint=tokens&&tokens.id_token;tokens=null;clearTimeout(timer);sessionStorage.removeItem('signed_in');
  const q=new URLSearchParams({client_id:C.clientId,post_logout_redirect_uri:redirect});
  if(hint)q.set('id_token_hint',hint);
  location.assign(ep('logout')+'?'+q);
}
async function start(){
  if(!window.crypto||!crypto.subtle){say('Sign-in needs HTTPS or localhost.');return;}
  const p=new URLSearchParams(location.search);
  if(p.has('code')||p.has('error')){
    history.replaceState(null,'',location.pathname);
    const tx=JSON.parse(sessionStorage.getItem('oidc_tx')||'null');sessionStorage.removeItem('oidc_tx');
    if(p.get('error')){sessionStorage.removeItem('signed_in');say(p.get('error')==='login_required'?'Not signed in.':'Sign-in failed.',['Sign in',()=>login(false)]);return;}
    if(!tx||p.get('state')!==tx.s){say('Sign-in response rejected.',['Sign in',()=>login(false)]);return;}
    try{accept(await token({grant_type:'authorization_code',code:p.get('code'),redirect_uri:redirect,code_verifier:tx.v}));}
    catch(e){say('Sign-in failed.',['Sign in',()=>login(false)]);return;}
    sessionStorage.setItem('signed_in','1');show();return;
  }
  if(sessionStorage.getItem('signed_in')){login(true);return;}
  say('Not signed in.',['Sign in',()=>login(false)]);
}
start();
})();
"""


def signin_html(settings: BoardSettings) -> tuple[str, str]:
    """Return (markup, script); both empty when sign-in is not configured."""
    if settings.signin_issuer is None or settings.signin_api_base_url is None:
        return "", ""
    config = json.dumps(
        {
            "issuer": settings.signin_issuer,
            "clientId": settings.signin_client_id,
            "apiBase": settings.signin_api_base_url,
        }
    ).replace("</", "<\\/")
    return (
        '<p id="who">Checking sign-in...</p>',
        f"<script>{_SCRIPT.replace('__CONFIG__', config)}</script>",
    )
