"""DashDeck Web — as telas do DashDeck³ num navegador da rede de casa (docs/web.md).

O navegador é mais uma sessão do motor (`dashd.App`), ao lado do DashDeck (USB) e do DashDeck³ (Wi-Fi): recebe
as mesmas telas em JSON (`screen`, `update`, `toast`...) e desenha-as em HTML/canvas (host/web/). Há uma só sessão
web, partilhada: o separador que se liga por último fica com ela (o anterior mostra "aberto noutro separador").

Servido pelo mesmo servidor do deckd (porta [deckd] port, 8765):
  GET  /web/                 a página (index.html, *.js, style.css, deck.wasm); ?token=... entra e guarda o cookie
  POST /web/login            corpo = token; responde com o cookie (HttpOnly, SameSite=Strict)
  GET  /web/icon/<id>.png    ícone de uma box (o mesmo desenho que vai para o cartão do cubo)
  GET  /web/auth             200 com o cookie certo, 401 sem ele
  GET  /web/ws               WebSocket da sessão (pede o cookie)

Só responde a endereços da rede local (127/8, 10/8, 172.16/12, 192.168/16, 169.254/16, fc00::/7, fe80::/10); nunca
pelo relay. O token fica em ~/.config/dashd/web-token (criado no primeiro arranque, permissões 600). Configuração:
secção [web] do config.toml (enabled, exclude, refresh).
"""
from __future__ import annotations

import hmac
import io
import ipaddress
import json
import logging
import mimetypes
mimetypes.add_type("application/wasm", ".wasm")   # o Python 3.11 não o conhece; sem ele não há instantiateStreaming
mimetypes.add_type("text/javascript", ".js")
import secrets
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import paths

log = logging.getLogger("web")
TOKEN_FILE = paths.CONFIG / "web-token"
STATIC = Path(__file__).with_name("web")
COOKIE = "dashdeck_web"
# o que fica só no cubo: Jogos, SNN e Varanda (decisão do utilizador) e a Config do cubo (Wi-Fi, brilho, bateria)
DEFAULT_EXCLUDE = ["jogos", "snn", "varanda", "config"]


MIN_TOKEN = 8   # um token escolhido à mão (no ficheiro) serve a partir de 8 caracteres; o gerado tem 32


def load_token() -> str:
    try:
        t = TOKEN_FILE.read_text().strip()
        if len(t) >= MIN_TOKEN:
            return t
        if t:
            log.warning("token da web em %s com menos de %d caracteres: substituído", TOKEN_FILE, MIN_TOKEN)
    except OSError:
        pass
    t = secrets.token_hex(16)
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(t + "\n")
    TOKEN_FILE.chmod(0o600)
    log.info("token da web criado em %s", TOKEN_FILE)
    return t


def is_lan(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return False
    if a.version == 6 and a.ipv4_mapped:
        a = a.ipv4_mapped
    return a.is_private or a.is_loopback or a.is_link_local


def filter_items(items: list[dict], exclude: set[str]) -> list[dict]:
    out = []
    for it in items:
        if it.get("id") in exclude:
            continue
        if it.get("items"):
            it = {**it, "items": filter_items(it["items"], exclude)}
        out.append(it)
    return out


class Web:
    """Rotas HTTP da web, chamadas pelo deck.Server (thread do asyncio)."""

    def __init__(self, app, token: str):
        self.app = app
        self.token = token

    # ---- autenticação
    def authed(self, headers: dict) -> bool:
        c = SimpleCookie()
        try:
            c.load(headers.get("cookie", ""))
        except Exception:
            return False
        v = c.get(COOKIE)
        return bool(v) and hmac.compare_digest(v.value, self.token)

    def _cookie(self) -> str:
        return f"{COOKIE}={self.token}; Path=/web; HttpOnly; SameSite=Strict; Max-Age=31536000"

    @staticmethod
    def _resp(writer, code: str, body: bytes = b"", ctype: str = "text/plain; charset=utf-8", extra: str = "") -> None:
        writer.write(f"HTTP/1.1 {code}\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\n"
                     f"Cache-Control: no-cache\r\nX-Content-Type-Options: nosniff\r\n{extra}Connection: close\r\n\r\n"
                     .encode() + body)

    # ---- pedidos
    async def handle(self, reader, writer, method: str, path: str, headers: dict, ws_cb) -> bool:
        """Trata /web...; devolve False se o caminho não é da web."""
        url = urlsplit(path)
        if url.path != "/web" and not url.path.startswith("/web/"):
            return False
        peer = writer.get_extra_info("peername")[0]
        if not is_lan(peer):
            log.warning("web: pedido de fora da rede local (%s) recusado", peer)
            self._resp(writer, "403 Forbidden", b"So na rede local")
            return True
        p = url.path
        if p == "/web":
            self._resp(writer, "301 Moved Permanently", extra="Location: /web/\r\n")
            return True
        if p == "/web/" and "token" in parse_qs(url.query):   # link com o token (ex.: do telemóvel)
            tok = parse_qs(url.query)["token"][0]
            if hmac.compare_digest(tok, self.token):
                self._resp(writer, "303 See Other", extra=f"Location: /web/\r\nSet-Cookie: {self._cookie()}\r\n")
            else:
                self._resp(writer, "303 See Other", extra="Location: /web/\r\n")
            return True
        if p == "/web/login" and method == "POST":
            body = await reader.readexactly(min(int(headers.get("content-length", "0") or 0), 256))
            if hmac.compare_digest(body.decode("utf-8", "replace").strip(), self.token):
                self._resp(writer, "200 OK", b"ok", extra=f"Set-Cookie: {self._cookie()}\r\n")
            else:
                log.warning("web: token errado de %s", peer)
                self._resp(writer, "403 Forbidden", b"token errado")
            return True
        if p == "/web/auth":   # a página pergunta se já tem o cookie (senão mostra a entrada)
            self._resp(writer, "200 OK" if self.authed(headers) else "401 Unauthorized", b"")
            return True
        if p == "/web/ws":
            if headers.get("upgrade", "").lower() != "websocket" or not self.authed(headers):
                self._resp(writer, "403 Forbidden")
                return True
            await ws_cb(reader, writer, headers)
            return True
        if p.startswith("/web/icon/") and p.endswith(".png"):
            if not self.authed(headers):
                self._resp(writer, "403 Forbidden")
                return True
            data = self.icon_png(p[len("/web/icon/"):-4])
            if data:
                writer.write(f"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nContent-Length: {len(data)}\r\n"
                             "Cache-Control: max-age=3600\r\nConnection: close\r\n\r\n".encode() + data)
            else:
                self._resp(writer, "404 Not Found")
            return True
        # ficheiros da página (públicos: não têm nada privado; os dados só vêm pelo WebSocket)
        name = "index.html" if p == "/web/" else p[len("/web/"):]
        f = (STATIC / name).resolve()
        if STATIC.resolve() not in f.parents or not f.is_file():
            self._resp(writer, "404 Not Found")
            return True
        ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        self._resp(writer, "200 OK", f.read_bytes(), ctype)
        return True

    def icon_png(self, iid: str) -> bytes | None:
        import icons
        src = self.app.web_session._icon_src.get(iid)   # o _icon_src do App é o da sessão atual (outra thread)
        if not src:
            return None
        img = icons._load(src, 128)
        if img is None:
            return None
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return buf.getvalue()


def web_cfg(cfg: dict) -> dict:
    w = cfg.get("web", {})
    return {"enabled": bool(w.get("enabled", False)), "exclude": set(w.get("exclude", DEFAULT_EXCLUDE)),
            "refresh": float(w.get("refresh", 2.0))}


def hello_size(data: dict) -> tuple[int, int]:
    """Tamanho útil do corpo da página (o navegador manda-o no hello e ao mudar de tamanho)."""
    try:
        w, h = int(data.get("w", 480)), int(data.get("h", 480))
    except (TypeError, ValueError):
        w, h = 480, 480
    return max(280, min(w, 4000)), max(280, min(h, 4000))


def dumps(msg: dict) -> str:
    return json.dumps(msg, ensure_ascii=False, separators=(",", ":"))
