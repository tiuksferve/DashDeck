"""Testes da web (host/web.py): rede local, token, cookie, rotas e ficheiros da página.

Correm sem o dashd nem rede: /usr/bin/python3 -m pytest host/tests
"""
import asyncio
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import web  # noqa: E402

TOKEN = "0123456789abcdef0123456789abcdef"


class FakeWriter:
    def __init__(self, peer="192.168.1.50"):
        self.peer = peer
        self.buf = b""

    def write(self, data):
        self.buf += data

    def get_extra_info(self, name):
        return (self.peer, 50000) if name == "peername" else None

    @property
    def status(self):
        return int(self.buf.split(b" ", 2)[1])

    def header(self, name):
        head = self.buf.split(b"\r\n\r\n", 1)[0].decode()
        for line in head.split("\r\n")[1:]:
            k, _, v = line.partition(":")
            if k.strip().lower() == name.lower():
                return v.strip()
        return None

    @property
    def body(self):
        return self.buf.split(b"\r\n\r\n", 1)[1]


def run(path, method="GET", headers=None, body=b"", peer="192.168.1.50", ws_cb=None):
    w = web.Web(SimpleNamespace(web_session=SimpleNamespace(_icon_src={})), TOKEN)
    writer = FakeWriter(peer)

    async def go():
        reader = asyncio.StreamReader()
        reader.feed_data(body)
        reader.feed_eof()
        return await w.handle(reader, writer, method, path, headers or {}, ws_cb)

    handled = asyncio.run(go())
    return handled, writer


COOKIE = {"cookie": f"{web.COOKIE}={TOKEN}"}


@pytest.mark.parametrize("ip,ok", [
    ("192.168.1.10", True), ("10.0.0.5", True), ("172.16.3.4", True), ("127.0.0.1", True),
    ("169.254.1.1", True), ("fe80::1%wlan0", True), ("::ffff:192.168.1.2", True), ("fd00::5", True),
    ("8.8.8.8", False), ("100.101.1.2", False), ("2a00:1450::1", False), ("lixo", False),
])
def test_is_lan(ip, ok):
    assert web.is_lan(ip) is ok


def test_filter_items_nested():
    items = [{"id": "a"}, {"id": "jogos"}, {"id": "box", "items": [{"id": "snn"}, {"id": "b"}]}]
    out = web.filter_items(items, {"jogos", "snn"})
    assert [i["id"] for i in out] == ["a", "box"]
    assert [i["id"] for i in out[1]["items"]] == ["b"]
    assert len(items[2]["items"]) == 2   # o original não muda


def test_hello_size_clamps():
    assert web.hello_size({"w": 1280, "h": 714}) == (1280, 714)
    assert web.hello_size({"w": 10, "h": 99999}) == (280, 4000)
    assert web.hello_size({"w": "x"}) == (480, 480)


def test_web_cfg_defaults():
    c = web.web_cfg({})
    assert c["enabled"] is False and c["refresh"] == 2.0
    assert c["exclude"] == set(web.DEFAULT_EXCLUDE)
    c = web.web_cfg({"web": {"enabled": True, "exclude": ["x"], "refresh": 1}})
    assert c["enabled"] and c["exclude"] == {"x"} and c["refresh"] == 1.0


def test_load_token_creates_private_file(tmp_path, monkeypatch):
    f = tmp_path / "web-token"
    monkeypatch.setattr(web, "TOKEN_FILE", f)
    t = web.load_token()
    assert len(t) == 32 and f.read_text().strip() == t
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert web.load_token() == t   # o mesmo nas vezes seguintes


def test_load_token_keeps_own_token(tmp_path, monkeypatch):
    f = tmp_path / "web-token"
    monkeypatch.setattr(web, "TOKEN_FILE", f)
    f.write_text("abcdefghij\n")           # escolhido à mão: 10 caracteres servem
    assert web.load_token() == "abcdefghij"
    f.write_text("abc\n")                  # curto demais: é substituído por um gerado
    t = web.load_token()
    assert len(t) == 32 and f.read_text().strip() == t


def test_not_web_path():
    handled, w = run("/ctl")
    assert handled is False and w.buf == b""


def test_outside_lan_refused_even_with_cookie():
    _, w = run("/web/", headers=COOKIE, peer="8.8.8.8")
    assert w.status == 403


def test_redirect_to_slash():
    _, w = run("/web")
    assert w.status == 301 and w.header("Location") == "/web/"


def test_token_link_sets_cookie():
    _, w = run(f"/web/?token={TOKEN}")
    assert w.status == 303 and w.header("Location") == "/web/"
    ck = w.header("Set-Cookie")
    assert ck.startswith(f"{web.COOKIE}={TOKEN};") and "HttpOnly" in ck and "SameSite=Strict" in ck


def test_wrong_token_link_no_cookie():
    _, w = run("/web/?token=errado")
    assert w.status == 303 and w.header("Set-Cookie") is None


def test_login():
    _, w = run("/web/login", "POST", {"content-length": str(len(TOKEN))}, TOKEN.encode())
    assert w.status == 200 and w.header("Set-Cookie")
    _, w = run("/web/login", "POST", {"content-length": "6"}, b"errado")
    assert w.status == 403 and w.header("Set-Cookie") is None


def test_auth():
    assert run("/web/auth")[1].status == 401
    assert run("/web/auth", headers=COOKIE)[1].status == 200
    assert run("/web/auth", headers={"cookie": f"{web.COOKIE}=x"})[1].status == 401


def test_ws_needs_cookie_and_upgrade():
    called = []

    async def cb(reader, writer, headers):
        called.append(1)

    assert run("/web/ws", headers={"upgrade": "websocket"}, ws_cb=cb)[1].status == 403
    assert run("/web/ws", headers=COOKIE, ws_cb=cb)[1].status == 403
    run("/web/ws", headers={**COOKIE, "upgrade": "websocket"}, ws_cb=cb)
    assert called == [1]


def test_icon_needs_cookie():
    assert run("/web/icon/abc.png")[1].status == 403
    assert run("/web/icon/abc.png", headers=COOKIE)[1].status == 404   # id desconhecido


@pytest.mark.parametrize("path", ["/web/../config.toml", "/web/%2e%2e/config.toml", "/web/../web.py", "/web/nada.js"])
def test_static_no_traversal(path):
    assert run(path)[1].status == 404


@pytest.mark.parametrize("name,ctype", [
    ("", "text/html"), ("app.js", "text/javascript"), ("audio.js", "text/javascript"),
    ("scenes.js", "text/javascript"), ("style.css", "text/css"),
    ("img/logo.svg", "image/svg+xml"), ("img/logo-mark.svg", "image/svg+xml"), ("img/apple-touch-icon.png", "image/png"),
])
def test_static_files(name, ctype):
    _, w = run(f"/web/{name}")
    assert w.status == 200 and w.header("Content-Type").startswith(ctype)
    assert len(w.body) > 100


def test_wasm_served_as_wasm():
    if not (web.STATIC / "deck.wasm").exists():
        pytest.skip("deck.wasm por compilar (firmware/deck3-s3/wasm/build.sh)")
    _, w = run("/web/deck.wasm")
    assert w.status == 200 and w.header("Content-Type") == "application/wasm"
    assert w.body[:4] == b"\0asm"
