"""Authentification Photobox / Albelli (OIDC sur login.albelli.com).

Photobox n'a pas d'API publique : l'éditeur HTML5 utilise un client OIDC public
(PKCE + client_secret embarqué dans la page). On se connecte une fois via un vrai
navigateur (Playwright + Chrome), on récupère le refresh_token stocké par
l'éditeur dans le localStorage, puis on rafraîchit les jetons nous-mêmes.
"""

from __future__ import annotations

import base64
import json
import os
import time
from pathlib import Path

import httpx

TOKEN_ENDPOINT = "https://login.albelli.com/v2/connect/token"
EDITOR_PAGE = "https://editor.photobox.fr/html5/"

CONFIG_DIR = Path(os.environ.get("PHOTOBOX_MCP_HOME", Path.home() / ".config" / "photobox-mcp"))
TOKENS_FILE = CONFIG_DIR / "tokens.json"
CLIENT_FILE = CONFIG_DIR / "oidc-client.json"
PROFILE_DIR = CONFIG_DIR / "browser-profile"

DEFAULT_EDITOR_URL = "https://editor.photobox.fr/html5/?articleType=HardCoverPhotoBook"


def oidc_client(refresh: bool = False) -> tuple[str, str]:
    """client_id / client_secret du client OIDC public de l'éditeur web.
    Lus dans la page de l'éditeur (rien n'est stocké dans le code), puis mis en cache."""
    import re

    if CLIENT_FILE.exists() and not refresh:
        d = json.loads(CLIENT_FILE.read_text())
        return d["client_id"], d["client_secret"]
    html = httpx.get(EDITOR_PAGE, headers={"User-Agent": "Mozilla/5.0"}, timeout=30).text
    cid = re.search(r'client_id:\s*"([^"]+)"', html)
    sec = re.search(r'client_secret:\s*"([^"]+)"', html)
    if not (cid and sec):
        raise AuthError("Impossible de lire la configuration OIDC de l'éditeur Photobox (page modifiée ?).")
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CLIENT_FILE.write_text(json.dumps({"client_id": cid.group(1), "client_secret": sec.group(1)}))
    os.chmod(CLIENT_FILE, 0o600)
    return cid.group(1), sec.group(1)


class AuthError(RuntimeError):
    pass


def _jwt_claims(token: str) -> dict:
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload))
    except Exception:
        return {}


def _save(tokens: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    TOKENS_FILE.write_text(json.dumps(tokens, indent=2))
    os.chmod(TOKENS_FILE, 0o600)


def _normalize(raw: dict) -> dict:
    access = raw.get("access_token")
    claims = _jwt_claims(access) if access else {}
    expires_at = raw.get("expires_at") or claims.get("exp") or (time.time() + int(raw.get("expires_in", 3600)))
    return {
        "access_token": access,
        "refresh_token": raw.get("refresh_token"),
        "id_token": raw.get("id_token"),
        "expires_at": float(expires_at),
        "account_id": raw.get("account_id") or claims.get("sub") or _jwt_claims(raw.get("id_token") or "").get("sub"),
    }


def login_interactive(editor_url: str = DEFAULT_EDITOR_URL, timeout_s: int = 600) -> dict:
    """Ouvre Chrome sur l'éditeur, attend que l'utilisateur se connecte, capture les jetons."""
    from playwright.sync_api import sync_playwright

    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(PROFILE_DIR), channel="chrome", headless=False, viewport=None
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        captured: list[dict] = []

        def on_response(resp):
            # L'éditeur échange le code OIDC contre des jetons : on lit cette réponse.
            if resp.url.startswith(TOKEN_ENDPOINT) and resp.request.method == "POST":
                try:
                    d = resp.json()
                    if d.get("refresh_token"):
                        captured.append(d)
                except Exception:
                    pass

        ctx.on("response", on_response)
        page.goto(editor_url)
        deadline = time.time() + timeout_s
        found = None
        while time.time() < deadline and not found:
            if captured:
                found = captured[-1]
                break
            try:
                if "editor." in page.url:
                    entries = page.evaluate(
                        "() => [localStorage, sessionStorage].flatMap(s =>"
                        " Object.keys(s).map(k => [k, s.getItem(k)]))"
                    )
                    for _k, v in entries:
                        if v and "refresh_token" in v:
                            try:
                                d = json.loads(v)
                            except Exception:
                                continue
                            if isinstance(d, dict) and d.get("refresh_token"):
                                found = d
                                break
            except Exception:
                pass  # navigation en cours
            if not found:
                page.wait_for_timeout(1000)
        ctx.close()
    if not found:
        raise AuthError("Aucun jeton trouvé : connexion non terminée dans le délai imparti.")
    tokens = _normalize(found)
    _save(tokens)
    return tokens


def _refresh(tokens: dict) -> dict:
    if not tokens.get("refresh_token"):
        raise AuthError("Pas de refresh_token : relance `photobox-mcp login`.")
    def post(refresh_client: bool) -> httpx.Response:
        cid, secret = oidc_client(refresh=refresh_client)
        basic = base64.b64encode(f"{cid}:{secret}".encode()).decode()
        return httpx.post(
            TOKEN_ENDPOINT,
            data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]},
            headers={"Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"},
            timeout=30,
        )

    r = post(False)
    if r.status_code in (400, 401) and "invalid_client" in r.text:
        r = post(True)  # Photobox a peut-être changé la config de l'éditeur
    if r.status_code != 200:
        raise AuthError(f"Rafraîchissement refusé ({r.status_code}) : {r.text[:300]}. Relance `photobox-mcp login`.")
    new = _normalize({**r.json(), "account_id": tokens.get("account_id")})
    new["refresh_token"] = new["refresh_token"] or tokens["refresh_token"]
    _save(new)
    return new


def load_tokens() -> dict:
    if not TOKENS_FILE.exists():
        raise AuthError("Non connecté : lance `uv run photobox-mcp login` une première fois.")
    return json.loads(TOKENS_FILE.read_text())


def get_access_token() -> tuple[str, str]:
    """Retourne (access_token valide, account_id), en rafraîchissant si besoin."""
    tokens = load_tokens()
    if not tokens.get("access_token") or tokens.get("expires_at", 0) - time.time() < 120:
        tokens = _refresh(tokens)
    return tokens["access_token"], tokens["account_id"]
