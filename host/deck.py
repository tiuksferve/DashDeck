"""O DashDeck³ no motor do DashDeck: transporte WebSocket, servidor e o que é só do cubo.

O DashDeck³ (ESP32-S3 AMOLED em cubo) liga-se ao uConsole por Wi-Fi. É mais uma sessão do mesmo motor
(dashd.App), ao lado do DashDeck pela USB; os providers são os mesmos. Aqui está:

  - WsLink: o transporte da sessão do cubo (WebSocket com token, a partir da thread do asyncio);
  - Server: GET /deck?id=..&token=.. (WebSocket do aparelho), GET /fw/deck3.bin (OTA, só durante uma
    atualização pedida pelo deckctl) e POST /ctl (controlo local, só 127.0.0.1: ver deckctl.py);
  - DeckMixin: o que muda quando a sessão atual é o cubo (tamanho da tela, hora com fuso, botões físicos,
    bateria, eventos de fora de casa, sliders, cartão SD, OTA, box Config).

Protocolo: docs/deck3/protocolo.md. Configuração: secções [deckd], [keys] e [about] do config.toml.
"""
from __future__ import annotations

import asyncio
import base64
import hmac
import json
import logging
import os
import queue
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import icons
import paths
import varanda
import ws
from session import Session, SessionEvents

log = logging.getLogger("deckd")
# token em ~/.config/dashd/deck3-token; bateria e eventos de fora de casa em ~/.local/state/dashd
STATE_DIR = paths.STATE
TOKEN_FILE = paths.DECK3_TOKEN


def lan_ip() -> str:
    """IP do uConsole na rede local (para o OTA quando o cubo está ligado pelo relay mas em casa)."""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))   # não envia nada: só escolhe a interface de saída
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def load_token() -> str:
    """Token partilhado com o aparelho (gravado nele pelo setup/provision.py)."""
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    if not TOKEN_FILE.exists():
        TOKEN_FILE.write_text(secrets.token_hex(16) + "\n")
        TOKEN_FILE.chmod(0o600)
    return TOKEN_FILE.read_text().strip()


def posix_tz() -> str:
    """A regra POSIX do fuso (última linha do /etc/localtime, formato TZif v2+): o ESP calcula a hora local
    e a mudança de hora sozinho."""
    try:
        tail = Path("/etc/localtime").read_bytes().rstrip(b"\n").rsplit(b"\n", 1)[-1].decode()
        return tail or "UTC0"
    except OSError:
        return "UTC0"


# --------------------------------------------------------------------------- transporte

class WsLink:
    """Transporte do motor (send, acks, jpg_acks) por WebSocket, a partir da thread do asyncio."""

    def __init__(self, events):
        self.events = events   # session.SessionEvents: os eventos saem marcados com a sessão do DashDeck³
        self.acks: queue.Queue = queue.Queue()
        self.jpg_acks: queue.Queue = queue.Queue()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.sock: ws.WebSocket | None = None
        self.dev_id = ""
        self.local_ip = ""
        self.safe = None   # engine.lcd_safe (texto adaptado às fontes do aparelho)
        self.relay = None  # fora de casa: envio pelo relay MQTT (relay.py), quando não há WebSocket
        self.on_jpgack = None
        self.on_ack = None

    def send(self, msg: dict, raw: bool = False) -> None:
        if not (self.sock and self.loop) and not self.relay:
            return
        data = json.dumps(msg if raw or not self.safe else self.safe(msg), ensure_ascii=False, separators=(",", ":"))
        sock = self.sock
        if sock and self.loop:
            asyncio.run_coroutine_threadsafe(self._send(sock, data), self.loop)
        elif self.relay:
            self.relay(data)

    def send_bin(self, data: bytes) -> bool:
        """Quadro binário (áudio do rádio). Só pela rede de casa: pelo relay não há áudio."""
        sock = self.sock
        if not (sock and self.loop):
            return False
        asyncio.run_coroutine_threadsafe(self._send_bytes(sock, data), self.loop)
        return True

    async def _send_bytes(self, sock, data: bytes) -> None:
        try:
            await sock.send_bytes(data)
        except Exception as e:
            log.debug("envio binário falhou: %s", e)

    def route(self, m: dict) -> None:
        """Uma mensagem do aparelho (WebSocket ou relay) para a fila certa."""
        if m.get("t") in ("bgack", "iconack", "emojiack", "file"):   # "file": cada pedaço escrito no cartão
            self.acks.put(m)
            if self.on_ack:   # também para o deckctl/deck3sd (last), sem tirar nada à fila
                self.on_ack(m)
        elif m.get("t") == "jpgack":
            self.jpg_acks.put(m)
            if self.on_jpgack:
                self.on_jpgack(m)
        else:
            self.events.put(("msg", m))

    async def _send(self, sock, data: str) -> None:
        try:
            await sock.send(data)
        except Exception as e:
            log.debug("envio falhou: %s", e)


class Dev:
    """O aparelho ligado, visto pelos providers do DashDeck³ (self.session nos providers do deckproviders.py)."""

    def __init__(self, app, sess: Session):
        self.app = app
        self.sess = sess
        self.id = ""
        self.hello: dict = {}
        self.last: dict[str, dict] = {}
        # ícones das boxes guardados no cartão do cubo (icons/<id>.bin), conhecidos por um "ls" no hello
        self.icons: set[str] = set()
        self.icons_known = False
        self.icon_queue: list[tuple[str, str]] = []
        self.icon_failed: set[str] = set()
        self.icon_busy = False
        # varanda do Romeu: imagens no cartão (varanda/), envio em curso, aberta no cubo
        self.var_files: set[str] | None = None
        self.var_busy = False
        self.var_open = False

    def send(self, msg: dict) -> None:
        # redes Wi-Fi: o texto vai tal e qual (o filtro das fontes do cubo estragaria uma palavra-passe)
        self.sess.link.send(msg, raw=msg.get("t") in ("wifi", "relay"))

    def set_bl(self, v: int) -> None:
        self.hello["bl"] = v
        self.sess.backlight = v
        self.send({"t": "bl", "v": v})

    def show(self) -> None:
        self.sess.link.events.put(("refresh", None))


ICON_PX = 84   # tamanho dos ícones das boxes no cubo
# ícones das boxes sem imagem no config (o DashDeck usa os símbolos do LVGL pelo "icon"; no cubo, um emoji
# ou pixel art na cor da box, "pix:")
DECK_ICON = {"mail": "meshdeckweb.svg",   # o símbolo do MeshDeckWeb com relevo (host/icons)
              "gps": "emoji:🛰️", "wifi": "emoji:📶", "list": "emoji:🗂️", "power": "emoji:🔧",
             "settings": "emoji:🖥️", "bars": "emoji:📊", "folder": "emoji:📁", "bell": "emoji:🔔",
             "audio": "emoji:🔊", "image": "emoji:🖼️", "home": "emoji:🏠", "eye": "emoji:👁️"}


def _find_path(node: dict, nid: str) -> list[dict] | None:
    """Caminho (sem a raiz) até à box nid no menu, procurando dentro das boxes que são menus."""
    for it in node.get("items", []):
        if it.get("id") == nid:
            return [it]
        if it.get("type") == "submenu":
            sub = _find_path(it, nid)
            if sub:
                return [it] + sub
    return None


def order_items(items: list[dict], ids: list[str]) -> list[dict]:
    """Ordem das boxes na tela inicial do cubo ([deckd] order): primeiro as de ids, por essa ordem; as que não estão
    na lista ficam depois, na ordem do config."""
    pos = {k: i for i, k in enumerate(ids)}
    return sorted(items, key=lambda it: pos.get(it.get("id"), len(ids)))   # sorted é estável


def group_box(items: list[dict], ids: list[str], box: dict, summary=None) -> list[dict]:
    """Tela inicial do cubo: as boxes de ids passam para dentro de `box` (um submenu), posta onde estava a primeira
    delas. summary(inside) escolhe a box cujo resumo a de fora mostra."""
    inside = [next(i for i in items if i.get("id") == k) for k in ids if any(i.get("id") == k for i in items)]
    if not inside:
        return items
    box = {**box, "type": "submenu", "items": inside}
    src = summary(inside) if summary else None
    if src:
        box["summary_of"] = src
    out, placed = [], False
    for it in items:
        if it in inside:
            if not placed:
                out.append(box)
                placed = True
            continue
        out.append(it)
    return out


def group_uconsole(items: list[dict], ids: list[str]) -> list[dict]:
    """Box "uConsole": Partilhas, Aplicações, Serviços, Sistema, SDR, Captura, Bloquear... O resumo é o do Sistema."""
    return group_box(items, ids, {"id": "uconsole", "label": "uConsole", "img": "uconsole.png"},   # host/icons/
                     lambda ins: next((i for i in ins if i.get("type") == "provider" and i.get("provider") == "system"),
                                      None))


def group_satelites(items: list[dict], ids: list[str]) -> list[dict]:
    """Box "Satélites" (o satélite): dentro, o GPS com o mapa do céu (host/icons/ceu.png), o Tracker e os Starlink; o
    resumo é o do Tracker (próxima passagem) ou, sem ele, o do GPS."""
    items = [{**i, "img": "ceu.png"} if i.get("id") == "gps" and not i.get("img") else i for i in items]
    return group_box(items, ids, {"id": "satelites", "label": "Satélites", "img": "emoji:🛰️"},
                     lambda ins: next((i for i in ins if i.get("provider") == "sattrack"), None) or
                     next((i for i in ins if i.get("type") == "provider"), None))


class DeckMixin:
    """O que é do DashDeck³ no motor. Cada método só muda o comportamento quando a sessão atual é a do cubo
    (self.session.kind == "deck3"); para o DashDeck passa ao motor (super())."""
    DECK_MSGS = {"key", "imu", "mic", "bat", "wifi_scan", "varanda", "radio", "game", "bat_low", "offline_log", "cfg", "sd", "ls",
                 "file", "rm", "get", "slider", "input", "ota", "pong"}

    def __init__(self, cfg: dict):
        super().__init__(cfg)
        self.deck_session: Session | None = None
        d = cfg.get("deckd")
        if not d or not d.get("enabled", True):
            return
        import deckproviders
        import providers
        from dashd import lcd_safe
        paths.migrate_deck3()   # token e estado que estavam em ~/.config/deck3 (cópia, só o que falta)
        # menu do cubo: o mesmo (os itens com devices = [...] escolhem o ecrã), mais os do dock do DashDeck,
        # que o cubo não tem (menos o Início e o brilho, que estão nos botões físicos)
        menu = cfg.get("menu", [])
        ids = {i.get("id") for i in menu}
        extra = [i for i in cfg.get("dock", []) if i.get("type") not in ("home", "backlight") and i.get("id") not in ids]
        items = group_uconsole(menu + extra, d.get("uconsole", []))
        items = order_items(group_satelites(items, d.get("satelites", ["gps", "tracker"])), d.get("order", []))
        sess = Session(kind="deck3", emojis=True, emoji_px=18, layout="grid", dock_screens=set(), screen_off=0,
                       refresh=float(d.get("refresh", 2.0)), backlight=int(d.get("backlight", 80)), rotation=0)
        sess.root = {"id": "home", "type": "submenu", "label": d.get("title", "DashDeck³"), "items": items}
        sess.stack = [sess.root]
        sess.link = WsLink(SessionEvents(self.events, sess))
        sess.link.safe = lambda v, s=sess: lcd_safe(v, s.emoji)
        sess.dev = Dev(self, sess)
        self.sessions.append(sess)
        self.deck_session = sess
        # DashDeck Web (web.py): o mesmo menu do cubo, sem o que só existe nele; uma sessão partilhada
        import web
        self.web_cfg = web.web_cfg(cfg)
        self.web_session: Session | None = None
        if self.web_cfg["enabled"]:
            ws_ = Session(kind="web", emojis=False, layout="grid", dock_screens=set(), screen_off=0,
                          refresh=self.web_cfg["refresh"], backlight=100, rotation=0)
            ws_.root = {"id": "home", "type": "submenu", "label": d.get("title", "DashDeck³"),
                        "items": web.filter_items(items, self.web_cfg["exclude"])}
            ws_.stack = [ws_.root]
            ws_.link = WsLink(SessionEvents(self.events, ws_))   # sem filtro de texto: o navegador tem as fontes todas
            ws_.esp_w, ws_.esp_h = 480, 480
            self.sessions.append(ws_)
            self.web_session = ws_
        self.cfg_deck = d
        self.tz = posix_tz()
        self.keys = {"boot_short": "back", "boot_long": "home", "user_short": "open:config", "pwr_short": "bl",
                     **cfg.get("keys", {})}
        self.bl_levels = d.get("bl_levels", [0, 25, 50, 75, 100])   # 0 = ecrã desligado (um toque acorda)
        self.fw_path: Path | None = None
        self._offline_n = 0
        self._bat_logged = 0.0
        for name, cls in deckproviders.REGISTRY.items():
            if name != "system":   # o Sistema é o do providers.py (mais completo)
                providers.REGISTRY[name] = cls
        import sattrack
        providers.REGISTRY["sattrack"] = sattrack.TrackerProvider   # Tracker de satélites (box Satélites)
        import starlink
        providers.REGISTRY["starlink"] = starlink.StarlinkProvider   # Starlink no céu (box Satélites)
        import aprs
        providers.REGISTRY["aprs"] = aprs.AprsProvider               # APRS: mapa, mensagens e pacotes

        def aprs_nodes(items):
            for n in items:
                if n.get("provider") == "aprs":
                    yield n
                yield from aprs_nodes(n.get("items", []))
        for n in aprs_nodes(cfg.get("menu", [])):   # a recolha (internet e rádio) começa já, com a box fechada
            threading.Timer(5, aprs.AprsProvider, (n, self)).start()
            break

    @staticmethod
    def relay_enabled() -> bool:
        """Interruptor do relay (Config › Wi-Fi), guardado em ~/.config/dashd/deck3.json; ligado por omissão."""
        import deckproviders
        return bool(deckproviders.load_state().get("relay", True))

    def set_relay_enabled(self, on: bool) -> None:
        """Liga/desliga o relay nos dois lados: o dashd entra/sai do broker e o cubo passa a usá-lo ou não."""
        import deckproviders
        st = deckproviders.load_state()
        st["relay"] = bool(on)
        deckproviders.save_state(st)
        if self.deck_session and self.deck_session.link:
            self.deck_session.link.send({"t": "relay", "enabled": bool(on)}, raw=True)
        if getattr(self, "relay", None):
            if on:
                self.relay.start()
            else:
                self.relay.stop()

    # --- varanda do Romeu (box da tela inicial)
    def activate(self, child: dict) -> None:
        if self.is_web() and child.get("type") in ("radio", "pomodoro"):   # desenhados no navegador (WebAssembly)
            self.link.send({"t": child["type"] if child["type"] == "radio" else "pomo", "show": True}, raw=True)
            return
        if self.is_web() and child.get("type") in ("varanda", "snn", "game"):
            self.toast(f"{child.get('label', '')}: só no DashDeck³", "warn")
            return
        if self.is_deck() and child.get("type") == "varanda":   # abre no cubo; a tela do dashd não muda
            self.link.send({"t": "varanda", "show": True})
            return
        if self.is_deck() and child.get("type") == "snn":       # rede de neurónios de impulsos, toda no cubo
            self.link.send({"t": "snn", "show": True})
            return
        if self.is_deck() and child.get("type") == "radio":     # FM pelo SDR, ouvido na coluna do cubo
            self.link.send({"t": "radio", "show": True})
            return
        if self.is_deck() and child.get("type") == "pomodoro":  # Pomodoro do cubo, direito (sem girar o cubo)
            self.link.send({"t": "pomo", "show": True, "box": True})
            return
        if self.is_deck() and child.get("type") == "game":      # Jogos: correm todos no cubo
            self.link.send({"t": "game", "show": child.get("game", child.get("id"))})
            return
        super().activate(child)

    VAR_RX = {"adsb": "ADS-B", "ais": "AIS", "sonde": "Sondas"}

    def _rx_provider(self, kind: str):
        for node in varanda._nodes(self.cfg.get("menu", []) + self.cfg.get("dock", [])):
            if node.get("provider") == kind:
                return self.provider(node)
        return None

    def _rx_current(self) -> str:
        """Receptor ligado agora (adsb, ais, sonde) ou ""."""
        for kind in self.VAR_RX:
            p = self._rx_provider(kind)
            try:
                if p and p.active():
                    return kind
            except Exception:
                pass
        return ""

    def _varanda_rx(self, sess: Session, kind: str) -> None:
        """Botão da barra da varanda: liga esse receptor (o SDR é um só: o anterior desliga-se) e responde o estado.
        Desliga-se quando a varanda fechar (defer_leave)."""
        prov = self._rx_provider(kind)
        name = self.VAR_RX.get(kind, kind)
        if not prov or not hasattr(prov, "_start"):
            sess.link.send({"t": "varanda", "rx": "", "rxs": f"{name}: não configurado"})
            return

        def run():
            try:
                if not prov.active():
                    prov._start()
                prov.defer_leave = True   # a varanda segura-o; ao fechar, desliga-se (se não estiver noutra tela)
                ok = False
                for _ in range(20):
                    prov._active = (0.0, False)
                    if prov.active():
                        ok = True
                        break
                    time.sleep(0.5)
                sess.link.send({"t": "varanda", "rx": kind if ok else "", "rxs": f"{name} ligado" if ok else
                                f"{name} não arrancou"})
            except Exception as e:
                log.warning("varanda: receptor %s: %s", kind, e)
                sess.link.send({"t": "varanda", "rx": "", "rxs": f"{name}: erro"})
        self.run_bg(run)

    def _relay_provision(self, hello: dict) -> None:
        """Em casa (não pelo relay), envia ao cubo as credenciais do broker se lhe faltarem ou mudaram de broker, e
        mantém o interruptor igual nos dois lados."""
        import relay
        on = self.relay_enabled()
        if "rlen" in hello and bool(hello["rlen"]) != on:
            self.link.send({"t": "relay", "enabled": on}, raw=True)
        creds = relay.cube_credentials()
        if not creds or hello.get("relay") or hello.get("rlhost") == creds["host"]:
            return
        log.info("a enviar ao cubo as credenciais do relay (%s)", creds["host"])
        self.link.send(creds, raw=True)

    def is_deck(self) -> bool:
        return self.session.kind == "deck3"

    def is_web(self) -> bool:
        return self.session.kind == "web"

    def visible(self, it: dict) -> bool:
        """Na web: o que o cubo vê (os itens com devices = ["deck3"] também)."""
        if self.is_web():
            devs = it.get("devices")
            return not devs or "deck3" in devs or "web" in devs
        return super().visible(it)

    def start_deck(self) -> None:
        """Servidor WebSocket (thread do asyncio) e o pedido da bateria a cada minuto."""
        if not self.deck_session:
            return
        token = load_token()
        srv = Server(self, int(self.cfg_deck.get("port", 8765)), token)
        link = self.deck_session.link

        def jpgack(m, dev=self.deck_session.dev):
            dev.last["jpgack"] = m   # deckctl.py last jpgack
        link.on_jpgack = jpgack

        def ack(m, dev=self.deck_session.dev):
            self._rx_n = getattr(self, "_rx_n", 0) + 1
            dev.last[m["t"]] = {**m, "_n": self._rx_n}
        link.on_ack = ack
        import relay
        self.relay = relay.Relay(link, token)   # fora de casa: o cubo liga-se pelo broker MQTT (relay.py)
        if self.relay_enabled():
            self.relay.start()
        else:
            log.info("relay desligado na Config")
        threading.Thread(target=lambda: asyncio.run(srv.main()), daemon=True, name="ws").start()

        def ticker():
            while True:
                time.sleep(60)
                self.deck_session.link.events.put(("tick60", None))
        threading.Thread(target=ticker, daemon=True, name="tick60").start()

    def run(self) -> None:
        self.start_deck()
        super().run()

    # --- compatibilidade com os providers do DashDeck³
    @property
    def bl(self) -> int:
        return self.deck_session.backlight if self.deck_session else self.backlight

    def any_session(self):
        ds = self.deck_session
        return ds.dev if ds and ds.esp_ready else None

    def provider(self, node: dict):
        import deckproviders
        p = super().provider(node)
        if isinstance(p, deckproviders.Provider) and self.deck_session:
            p.session = self.deck_session.dev
        return p

    def handle_result(self, res) -> None:
        if isinstance(res, str):   # os providers do DashDeck³ devolvem o aviso como texto
            self.toast(res, "info")
            self.show(full=False)
            return
        super().handle_result(res)

    # --- o ecrã
    @property
    def has_rotation(self) -> bool:
        return not self.is_deck()   # o cubo não roda (o Sistema não mostra a página do ecrã)

    @property
    def SHOT_PREFIX(self) -> str:
        return "deck3" if self.is_deck() else "dashdeck"

    def canvas_area(self) -> tuple[int, int]:
        """No DashDeck³: corpo da tela (480x480, cabeçalho de 56 px, margens), para os plots e mapas; deixa lugar
        para uma fila de botões por baixo (Ligar readsb, Centrar...) sem ter de rolar."""
        if self.is_web():   # o corpo da página no navegador (menos a fila de botões por baixo)
            w, h = self.esp_w, self.esp_h
            return min(w - 24, 1400), max(220, min(h - 110, 1000))
        return (444, 320) if self.is_deck() else super().canvas_area()

    def map_area(self) -> tuple[int, int]:
        """No DashDeck³ o mapa desce até perto dos pontos das páginas (os avisos aparecem por cima dele)."""
        if self.is_web():
            w, h = self.esp_w, self.esp_h
            return min(w - 24, 1400), max(240, min(h - 40, 1000))
        return (444, 384) if self.is_deck() else super().map_area()

    def send_time(self) -> None:
        if self.is_web():   # o navegador tem o relógio do sistema
            self.last_time = time.monotonic()
            return
        if not self.is_deck():
            return super().send_time()
        self.link.send({"t": "time", "epoch": int(time.time()), "tz": self.tz})
        self.last_time = time.monotonic()

    def item_view(self, it: dict) -> dict:
        if (self.is_deck() or self.is_web()) and it.get("summary_of"):   # boxes uConsole e Satélites: o resumo do Sistema / do GPS
            v = super().item_view(it)
            try:
                v["sub"] = self.provider(it["summary_of"]).summary() or v.get("sub", "")
            except Exception as e:
                log.debug("summary %s: %s", it["id"], e)
            return v
        if (self.is_deck() or self.is_web()) and it.get("type") == "radio":   # box Rádio: a última estação
            import radio
            v = super().item_view(it)
            r = getattr(self, "radio", None)
            v["sub"] = radio.summary(bool(r and r.open_ and r.proc))
            return v
        if (self.is_deck() or self.is_web()) and not it.get("img") and it.get("type") != "launch" \
                and it.get("icon") in DECK_ICON:
            img = DECK_ICON[it["icon"]]
            if img.startswith("pix:"):   # pixel art na cor da box, como o símbolo do DashDeck
                img += ":" + str(it.get("color") or "#67EA94")
            it = {**it, "img": img}
        return super().item_view(it)

    # --- ícones das boxes: imagens do LVGL no cartão do cubo, enviadas uma vez (em segundo plano)
    def send_icons(self, scr: dict) -> None:
        if self.is_web():   # o navegador pede o PNG pelo HTTP (/web/icon/<id>.png)
            for it in scr.get("items", []):
                iid = it.get("img")
                if iid and iid in self._icon_src:
                    it["img"] = f"icon/{iid}.png"
                else:
                    it.pop("img", None)
            return
        if not self.is_deck():
            return super().send_icons(scr)
        dev = self.session.dev
        sd = bool(dev.hello.get("sd"))
        for it in scr.get("items", []):
            iid = it.pop("img", None)
            if not iid or not sd:
                continue
            if iid in dev.icons:
                it["img"] = f"icons/{iid}.bin"
            elif iid not in dev.icon_failed and self._icon_src.get(iid) \
                    and all(q[0] != iid for q in dev.icon_queue):
                dev.icon_queue.append((iid, self._icon_src[iid]))
        if dev.icon_queue and not dev.icon_busy:
            dev.icon_busy = True
            self.run_bg(lambda s=self.session: self._icon_worker(s))

    def _icon_worker(self, sess: Session) -> None:
        """Envia os ícones em falta para o cartão (pedaços de 3 KB, cada um confirmado) e redesenha."""
        dev, link = sess.dev, sess.link
        try:
            t0 = time.monotonic()
            while not dev.icons_known and time.monotonic() - t0 < 3:   # a resposta ao "ls icons" do hello
                time.sleep(0.1)
            sent = 0
            while dev.icon_queue:
                iid, src = dev.icon_queue[0]
                if iid not in dev.icons:
                    data = icons.lvgl_bin(src, ICON_PX)
                    if data and self._upload(link, f"icons/{iid}.bin", data):
                        dev.icons.add(iid)
                        sent += 1
                    else:
                        dev.icon_failed.add(iid)
                        log.warning("ícone %s (%s) não foi para o cartão do DashDeck³", iid, src)
                dev.icon_queue.pop(0)
            if sent:
                log.info("%d ícone(s) enviados para o cartão do DashDeck³", sent)
                link.events.put(("refresh", None))
        finally:
            dev.icon_busy = False

    # --- varanda do Romeu: imagens para o cartão (uma vez por versão) e dados da vista enquanto está aberta
    def _varanda_upload(self, sess: Session) -> None:
        dev = sess.dev
        if dev.var_busy or not dev.hello.get("sd"):
            return
        dev.var_busy = True

        def work():
            try:
                ver, files = varanda.build()
                t0 = time.monotonic()
                for path, data in files.items():
                    if not self._upload(sess.link, path, data):
                        log.warning("varanda: %s não foi para o cartão do DashDeck³", path)
                        return
                self._upload(sess.link, "varanda/" + varanda.marker(), b"ok")
                log.info("varanda: %d ficheiros enviados em %.0f s (versão %s)", len(files), time.monotonic() - t0, ver)
                sess.link.send({"t": "varanda", "reload": True})
            except Exception as e:
                log.warning("varanda: envio falhou: %s", e)
            finally:
                dev.var_busy = False
        self.run_bg(work)

    def _varanda_view(self, sess: Session) -> None:
        dev = sess.dev
        if getattr(dev, "var_thread", False):
            return
        dev.var_thread = True

        def loop():
            try:
                while dev.var_open:
                    try:
                        sess.link.send(varanda.view(self))
                    except Exception as e:
                        log.debug("varanda: vista: %s", e)
                    time.sleep(varanda.VIEW_S)
            finally:
                dev.var_thread = False
        self.run_bg(loop)

    _upload_lock = threading.Lock()   # ícones e varanda partilham a fila de confirmações do link

    @staticmethod
    def _upload(link, path: str, data: bytes, chunk: int = 3072) -> bool:
        with DeckMixin._upload_lock:
            return DeckMixin._upload_nolock(link, path, data, chunk)

    @staticmethod
    def _upload_nolock(link, path: str, data: bytes, chunk: int = 3072) -> bool:
        while not link.acks.empty():
            link.acks.get_nowait()
        for off in range(0, len(data), chunk):
            link.send({"t": "file", "path": path, "data": base64.b64encode(data[off:off + chunk]).decode(),
                       "append": off > 0}, raw=True)
            try:
                ack = link.acks.get(timeout=5)
            except queue.Empty:
                return False
            if ack.get("t") != "file" or not ack.get("ok"):
                return False
        return True

    # o que o firmware do DashDeck³ ainda não tem (dock, cabeçalho)

    def send_dock(self) -> None:
        if not self.is_deck() and not self.is_web():
            super().send_dock()

    def send_header(self) -> None:
        if not self.is_deck() and not self.is_web():
            super().send_header()

    # --- botões físicos
    def key_action(self, key: str, ev: str) -> None:
        act = self.keys.get(f"{key}_{ev}", "")
        if not act or act == "none":
            return
        if act == "back":
            self.on_back()
        elif act == "home":
            self.stack = [self.root]
            self.show()
        elif act == "bl":
            dev = self.session.dev
            cur = dev.hello.get("bl", self.backlight)
            nxt = next((x for x in self.bl_levels if x > cur), self.bl_levels[0])
            dev.set_bl(nxt)
            if nxt > 0:
                self.toast(f"Brilho {nxt}%", "info")
        elif act.startswith("open:"):
            path = _find_path(self.root, act[5:])   # também dentro de uma box (ex.: o Sistema no uConsole)
            if path:
                self.stack = [self.root] + [p for p in path[:-1] if p.get("type") == "submenu"]
                self.activate(path[-1])
        elif act.startswith("shell:"):
            self.run_bg(lambda: self._shell({"cmd": act[6:]}))
        elif act.startswith("launch:"):
            from dashd import launch
            launch(act[7:])

    # --- giro do cubo (Config › Girar): a box de cada lado
    TURN_NO = ("game", "home", "backlight", "launch", "shell")   # os jogos usam o IMU; o resto não é uma tela

    def turn_choice(self, side: str) -> dict | None:
        """A box escolhida para o giro (side "r" ou "l") no menu do cubo, ou None."""
        import deckproviders
        nid = deckproviders.turn_cfg(self.session.dev.id)[side]
        path = _find_path(self.root, nid) if nid else None
        return path[-1] if path and path[-1].get("type") not in self.TURN_NO else None

    def send_turns(self) -> None:
        """Diz ao cubo o que fazer em cada giro: 0 nada, 1 o Pomodoro dele, 2 rodar o ecrã (a box vem do dashd)."""
        modes = {}
        for k in "rl":
            n = self.turn_choice(k)
            modes[k] = 0 if not n else 1 if n.get("type") == "pomodoro" else 2
        self.link.send({"t": "turns", **modes})

    def turn_event(self, ori: str) -> None:
        """{"t":"imu","ori":"up|left|right"} (o cubo em pé, parado, depois de girar). De em pé para um lado abre a
        box escolhida para esse lado; ao voltar a em pé, volta ao ecrã que estava aberto."""
        dev = self.session.dev
        prev, dev.turn_prev = getattr(dev, "turn_prev", "up"), ori
        if prev == "up" and ori in ("left", "right"):
            node = self.turn_choice(ori[0])
            if not node or node.get("type") == "pomodoro":   # o Pomodoro é o cubo que o abre
                return
            dev.turn_saved, dev.turn_node = list(self.stack), node
            path = _find_path(self.root, node["id"]) or [node]
            self.stack = [self.root] + [p for p in path[:-1] if p.get("type") == "submenu"]
            self.activate(node)
        elif ori == "up" and prev in ("left", "right") and getattr(dev, "turn_saved", None):
            t = dev.turn_node.get("type")
            if t in ("varanda", "snn", "radio"):   # abertos por cima, no próprio cubo
                self.link.send({"t": t, "show": False})
            self.stack, dev.turn_saved = dev.turn_saved, None
            self.show()

    def turn_targets(self) -> list[tuple[dict, str]]:
        """Boxes que se podem escolher para o giro: (box, nome com o grupo), pela ordem do menu do cubo."""
        out = []

        def walk(node, prefix):
            for it in self.menu_items(node):
                if it.get("type") in self.TURN_NO or it.get("id") == "config":
                    continue
                if it.get("type") == "submenu" and all(c.get("type") in self.TURN_NO for c in self.menu_items(it)):
                    continue   # ex.: a box Jogos
                name = prefix + it.get("label", it["id"])
                out.append((it, name))
                if it.get("type") == "submenu":
                    walk(it, name + " · ")
        walk(self.root, "")
        return out

    def current_provider(self):
        cur = self.node()
        owner = cur["id"] if cur.get("type") == "provider" else cur.get("owner") if cur.get("type") == "detail" else None
        return self.providers.get(owner) if owner else None

    # --- mensagens do aparelho
    def handle(self, kind: str, data) -> None:
        if self.is_web():
            return self.handle_web(kind, data)
        if not self.is_deck():
            return super().handle(kind, data)
        import deckproviders
        dev = self.session.dev
        if kind == "tick60":
            if self.esp_ready:
                self.link.send({"t": "bat?", "n": 2})
            return
        if kind != "msg":
            return super().handle(kind, data)
        t = data.get("t")
        if t:
            self._rx_n = getattr(self, "_rx_n", 0) + 1
            dev.last[t] = {**data, "_n": self._rx_n}   # _n: ordem de chegada (deck3sd.py sabe se a resposta é nova)
        if t == "hello":
            dev.hello = data
            dev.id = self.link.dev_id
            dev.icons_known, dev.icon_failed = False, set()   # o cartão pode ter mudado
            if "bl" in data:   # o brilho fica guardado no aparelho
                self.backlight = int(data["bl"])
            super().handle(kind, data)
            if self.esp_ready:
                st = deckproviders.load_state().get("devices", {}).get(dev.id, {})
                self.link.send({"t": "idle", "dim": int(st.get("dim", self.cfg_deck.get("dim", 60))),
                                "off": int(st.get("off", self.cfg_deck.get("off", 300)))})
                ab = self.cfg.get("about", {})
                from dashd import host_version
                self.link.send({"t": "about", "lines": ab.get("lines", []), "host": host_version()})
                self.link.send({"t": "bat?", "n": 2})
                self.link.send({"t": "ls", "path": "icons"})   # ícones que o cartão já tem
                self.link.send({"t": "ls", "path": "varanda"})   # imagens da varanda do Romeu
                self.send_turns()
                self._relay_provision(data)
            return
        if t == "ls" and data.get("path") == "varanda":
            dev.var_files = {n for n, _size, _d in data.get("items", [])} if data.get("ok") else set()
            if varanda.marker() not in dev.var_files:
                self._varanda_upload(self.session)
            return
        if t == "bl":   # o cubo acordou do 0% (toque): o ciclo do botão segue a partir deste brilho
            dev.hello["bl"] = int(data.get("v", dev.hello.get("bl", 50)))
            return
        if t == "game":   # Jogos: abrir/fechar (fica em dev.last; nada a fazer)
            return
        if t == "radio":   # box Rádio: abrir/fechar, sintonizar, libertar o SDR
            self.radio_msg(data)
            return
        if t == "varanda" and data.get("rx"):   # botão da barra: ligar esse receptor
            self._varanda_rx(self.session, str(data["rx"]))
            return
        if t == "varanda":
            was = getattr(dev, "var_open", False)
            dev.var_open = str(data.get("open")) == "1"
            if dev.var_open and not was:   # abriu: realça o receptor que já estiver ligado
                cur = self._rx_current()
                self.link.send({"t": "varanda", "rx": cur, "rxs": f"{self.VAR_RX[cur]} ligado" if cur else
                                "Escolha o que receber"})
            if was and not dev.var_open:   # fechou: os receptores que ela segurava podem desligar-se agora
                for prov in list(self.providers.values()):
                    if getattr(prov, "defer_leave", False):
                        prov.defer_leave = False
                        if prov.node.get("id") not in {n.get("id") for s in self.sessions for n in s.stack}:
                            prov.on_leave()
            if dev.var_open and data.get("need"):
                self._varanda_upload(self.session)
            if dev.var_open:
                self._varanda_view(self.session)
            return
        if t == "ls" and data.get("path") == "icons":
            dev.icons = {n[:-4] for n, _size, is_dir in data.get("items", []) if n.endswith(".bin") and not is_dir}
            dev.icons_known = True
            return
        if t == "clkpal":   # cor da face retro do relógio, mudada no cubo (toque longo)
            dev.hello["clkpal"] = int(data.get("v", 0))
            return
        if t not in self.DECK_MSGS:
            return super().handle(kind, data)
        if not self.esp_ready:
            return
        if t == "imu" and data.get("ori"):
            self.turn_event(str(data["ori"]))
        prov = self.current_provider()
        if t == "key":
            if prov and hasattr(prov, "on_event") and isinstance(prov, deckproviders.Provider):
                prov.on_event(data)
            self.key_action(data.get("k", ""), data.get("ev", ""))
        elif t == "input":   # texto do teclado (tela "input"), para o provider da tela
            if prov and hasattr(prov, "on_input"):
                self.handle_result(prov.on_input(str(data.get("text", ""))))
        elif t == "slider":
            if prov and hasattr(prov, "on_slider"):
                self.handle_result(prov.on_slider(data.get("item", ""), int(data.get("v", 0))))
        elif t == "offline_log":
            self.offline_log(data)
        else:
            if t == "bat":
                self.log_battery(data)
            elif t == "bat_low":
                log.warning("bateria fraca no DashDeck³: %s%%", data.get("pct"))
                import notifications
                notifications.add(f"Bateria fraca: {data.get('pct')}%", "warn", "DashDeck³", "bateria")
                os.spawnvp(os.P_NOWAIT, "notify-send", ["notify-send", "-u", "critical", "DashDeck³",
                                                        f"Bateria fraca: {data.get('pct')}%"])
            elif t in ("ota", "cfg"):
                log.info("%s", data)
            if prov and hasattr(prov, "on_event") and isinstance(prov, deckproviders.Provider):
                prov.on_event(data)
        if t != "pong":
            self.show(full=False)

    def radio_msg(self, data: dict) -> None:
        """Box Rádio do cubo ou da web. O SDR é um só: o Rádio fica com o último ecrã que o abriu; o outro fecha-o."""
        import radio
        if not getattr(self, "radio", None):
            self.radio = radio.Radio(self)
        r = self.radio
        mine = r.sess is self.session
        if str(data.get("open")) == "1":
            old = r.sess
            if r.open_ and old is not None and old is not self.session and old.link:
                old.link.send({"t": "radio", "show": False}, raw=True)
                old.link.send({"t": "toast", "text": "Rádio aberto noutro ecrã", "level": "info"})
            r.open(self.session)
            return
        if not mine:   # mensagens atrasadas do ecrã que perdeu o Rádio (ex.: o "open 0" ao fechá-lo)
            return
        if str(data.get("open")) == "0":
            self.run_bg(r.close)
        if data.get("tune") is not None:
            try:
                r.tune(int(data["tune"]))
            except (TypeError, ValueError):
                pass
        if str(data.get("free")) == "1":
            r.free()

    def handle_web(self, kind: str, data) -> None:
        """Mensagens do navegador: as do motor (hello, tap, btn, back, swipe) e as da web (size, input, slider)."""
        import web
        if kind == "disconnected":   # o separador fechou: larga as telas (os receptores que segurava podem parar)
            r = getattr(self, "radio", None)
            if r and r.open_ and r.sess is self.session:
                self.run_bg(r.close)
            super().handle(kind, data)
            self.stack = [self.root]
            self._check_left()
            return
        if kind == "msg":
            t = data.get("t")
            if t == "hello":
                data = {**data, "rot": self.rotation}   # a web não roda (o motor não lhe pede rotação)
                w, h = web.hello_size(data)
                data["w"], data["h"] = w, h
                self.last_hello = 0.0   # cada hello do navegador (separador novo) refaz a tela
            elif t == "size" and self.esp_ready:   # a janela mudou de tamanho: as telas refazem-se para ele
                w, h = web.hello_size(data)
                if (w, h) != (self.esp_w, self.esp_h):
                    self.esp_w, self.esp_h = w, h
                    self.bg_sent = None
                    self.show()
                return
            elif t == "diag":   # estado do som no navegador (audio.js), para diagnóstico no registo
                log.info("web: som no navegador: %s", {k: v for k, v in data.items() if k != "t"})
                return
            elif t == "home" and self.esp_ready:
                self.stack = [self.root]
                self.show()
                return
            elif t in ("input", "slider") and self.esp_ready:
                prov = self.current_provider()
                if t == "input" and prov and hasattr(prov, "on_input"):
                    self.handle_result(prov.on_input(str(data.get("text", ""))))
                elif t == "slider" and prov and hasattr(prov, "on_slider"):
                    self.handle_result(prov.on_slider(data.get("item", ""), int(data.get("v", 0))))
                return
            elif t == "radio" and self.esp_ready:
                self.radio_msg(data)
                return
            elif t in ("pong", "jpgack", "bgack"):
                return
        return super().handle(kind, data)

    def offline_log(self, msg: dict) -> None:
        dev = self.session.dev
        evs = msg.get("events", [])
        f = STATE_DIR / f"eventos-{dev.id}.jsonl"
        f.parent.mkdir(parents=True, exist_ok=True)
        with f.open("a") as fh:
            for e in evs:
                fh.write(json.dumps(e, ensure_ascii=False) + "\n")
        self._offline_n += len(evs)
        low = [e for e in evs if e.get("t") == "bat_low"]
        if low:
            os.spawnvp(os.P_NOWAIT, "notify-send", ["notify-send", "DashDeck³",
                                                    f"Enquanto esteve fora a bateria desceu a {low[-1].get('pct')}%"])
        if msg.get("last"):
            n, self._offline_n = self._offline_n, 0
            log.info("%d eventos de fora de casa (%s)", n, f)
            self.toast(f"{n} evento{'s' if n != 1 else ''} de quando esteve fora", "info")

    def log_battery(self, b: dict) -> None:
        """~/.local/state/dashd/bateria-<id>.csv, uma linha por minuto."""
        dev = self.session.dev
        if b.get("pct", -1) < 0:
            return
        dev.hello.update(bat=b["pct"], chg=b.get("chg"))
        now = time.time()
        if now - self._bat_logged < 55:
            return
        self._bat_logged = now
        f = STATE_DIR / f"bateria-{dev.id}.csv"
        f.parent.mkdir(parents=True, exist_ok=True)
        new = not f.exists()
        with f.open("a") as fh:
            if new:
                fh.write("hora,pct,mv,a_carregar,usb\n")
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')},{b['pct']},{b.get('mv', 0)},"
                     f"{int(bool(b.get('chg')))},{int(bool(b.get('usb')))}\n")

    # --- controlo local (deckctl), chamado da thread do asyncio: só lê a sessão do cubo
    def control(self, req: dict) -> dict:
        ds = self.deck_session
        dev, link = ds.dev, ds.link
        cmd = req.get("cmd")
        if cmd == "status":
            devs = [{"id": dev.id, "screen": ds.stack[-1].get("id"), **dev.hello}] if link.sock or link.relay else []
            return {"ok": True, "devices": devs, "port": int(self.cfg_deck.get("port", 8765))}
        if not link.sock and not link.relay:
            return {"ok": False, "err": "nenhum DashDeck³ ligado"}
        if cmd == "last":
            return {"ok": True, "last": {dev.id: dev.last.get(req["t"]) if req.get("t") else dev.last}}
        if cmd == "inject":   # simula uma mensagem do aparelho (testes: deckctl.py tap/swipe/back)
            link.events.put(("msg", req["msg"]))
        elif cmd == "send":
            link.send(req["msg"], raw=True)
        elif cmd == "shot":   # captura do ecrã do cubo para req["path"] (ou ~/Pictures/deck3-<data>.png)
            link.events.put(("shot", req.get("path")))
        elif cmd == "ota":
            self.fw_path = Path(req["path"]).resolve()
            port = int(self.cfg_deck.get("port", 8765))
            ip = link.local_ip if link.sock else lan_ip()   # pelo relay: o cubo em casa vai buscá-lo à rede local
            link.send({"t": "ota", "url": f"http://{ip}:{port}/fw/deck3.bin"})
        else:
            return {"ok": False, "err": f"comando desconhecido: {cmd}"}
        return {"ok": True, "devices": 1}


# --------------------------------------------------------------------------- servidor

class Server:
    def __init__(self, app, port: int, token: str):
        self.app = app
        self.port = port
        self.token = token
        self.web = None
        if getattr(app, "web_session", None):
            import web
            self.web = web.Web(app, web.load_token())

    async def serve_web_ws(self, reader, writer, headers: dict) -> None:
        """WebSocket do navegador (sessão web partilhada: o separador mais recente fica com ela)."""
        writer.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      f"Sec-WebSocket-Accept: {ws.accept_key(headers.get('sec-websocket-key', ''))}\r\n\r\n").encode())
        await writer.drain()
        sock = ws.WebSocket(reader, writer)
        link = self.app.web_session.link
        old = link.sock
        if old:
            try:
                await old.send(json.dumps({"t": "taken"}))   # o separador antigo diz "aberto noutro separador"
                await old.close()
            except Exception:
                pass
        link.sock, link.dev_id = sock, "web"
        link.local_ip = writer.get_extra_info("sockname")[0]
        log.info("web: navegador ligado de %s", writer.get_extra_info("peername")[0])
        link.events.put(("connected", None))
        try:
            while True:
                raw = await sock.recv()
                try:
                    m = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if isinstance(m, dict):
                    link.route(m)
        except (ws.Closed, asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            if link.sock is sock:
                link.sock = None
                link.events.put(("disconnected", None))
            log.info("web: navegador desligado")

    async def serve_ws(self, reader, writer, path: str, headers: dict) -> None:
        q = parse_qs(urlsplit(path).query)
        dev_id = q.get("id", ["?"])[0][:16]
        if not hmac.compare_digest(q.get("token", [""])[0], self.token):
            log.warning("token errado de %s (%s)", writer.get_extra_info("peername"), dev_id)
            writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            writer.close()
            return
        writer.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      f"Sec-WebSocket-Accept: {ws.accept_key(headers.get('sec-websocket-key', ''))}\r\n\r\n").encode())
        await writer.drain()
        sock = ws.WebSocket(reader, writer)
        link = self.app.deck_session.link
        if link.sock:
            try:
                await link.sock.close()
            except Exception:
                pass
        link.sock, link.dev_id, link.local_ip = sock, dev_id, writer.get_extra_info("sockname")[0]
        log.info("ligado: %s de %s", dev_id, writer.get_extra_info("peername")[0])
        if getattr(self.app, "relay", None):
            self.app.relay.detach("(ligou-se em casa)")   # a ligação local tem prioridade
        link.events.put(("connected", None))
        try:
            while True:
                raw = await sock.recv()
                try:
                    m = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                link.route(m)
        except (ws.Closed, asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            if link.sock is sock:
                link.sock = None
                link.events.put(("disconnected", None))
            log.info("desligado: %s", dev_id)

    async def serve_fw(self, writer, path: str) -> None:
        fw = self.app.fw_path
        if not fw or not path.startswith("/fw/") or not fw.exists():
            writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
            return
        data = fw.read_bytes()
        writer.write(f"HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\nContent-Length: {len(data)}\r\n"
                     f"Connection: close\r\n\r\n".encode())
        writer.write(data)
        log.info("firmware enviado (%d bytes)", len(data))

    async def serve_ctl(self, reader, writer, headers: dict) -> None:
        if writer.get_extra_info("peername")[0] not in ("127.0.0.1", "::1"):
            writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            return
        body = await reader.readexactly(int(headers.get("content-length", "0")))
        try:
            res = self.app.control(json.loads(body or b"{}"))
        except Exception as e:
            res = {"ok": False, "err": str(e)}
        out = json.dumps(res, ensure_ascii=False).encode()
        writer.write(f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {len(out)}\r\n\r\n".encode()
                     + out)

    async def handle_conn(self, reader, writer) -> None:
        try:
            method, path, headers = await asyncio.wait_for(ws.read_http_head(reader), 10)
            if self.web and (path == "/web" or path.startswith("/web/") or path.startswith("/web?")):
                await self.web.handle(reader, writer, method, path, headers, self.serve_web_ws)
                await writer.drain()
                return
            if path.startswith("/deck") and headers.get("upgrade", "").lower() == "websocket":
                await self.serve_ws(reader, writer, path, headers)
                return
            if method == "GET" and path.startswith("/fw/"):
                await self.serve_fw(writer, path)
            elif method == "POST" and path == "/ctl":
                await self.serve_ctl(reader, writer, headers)
            else:
                writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
            pass
        finally:
            if not writer.is_closing():
                writer.close()

    async def main(self) -> None:
        self.app.deck_session.link.loop = asyncio.get_running_loop()
        if getattr(self.app, "web_session", None):
            self.app.web_session.link.loop = self.app.deck_session.link.loop
            log.info("DashDeck Web em http://%s:%d/web/ (token em ~/.config/dashd/web-token)", lan_ip(), self.port)
        server = await asyncio.start_server(self.handle_conn, host=None, port=self.port, limit=1 << 20)
        log.info("deckd a ouvir na porta %d (token em %s)", self.port, TOKEN_FILE)
        async with server:
            await server.serve_forever()
