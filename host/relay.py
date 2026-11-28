"""Relay pela Internet para o DashDeck³ fora de casa: o dashd e o cubo ligam-se os dois a um broker MQTT com TLS
(ex.: EMQX Cloud) e trocam as mensagens JSON de sempre, cifradas de ponta a ponta (o broker só vê dados cifrados).

Configuração: ~/.config/dashd/mqtt.toml (fora do repositório, chmod 600):
    host = "xxxx.emqxsl.com"
    port = 8883
    [dashd]  user / password      credenciais do dashd
    [deck3]  user / password      credenciais do cubo (o dashd envia-as ao cubo pela USB ou pela rede de casa)

Protocolo (o mesmo do firmware, main/relay.h). Tópicos dashdeck/<id>/u (cubo → dashd) e dashdeck/<id>/d (dashd →
cubo). K = SHA-256("dashdeck-relay-v1" token). O cubo envia 'H' Nc; o dashd responde 'S' Nh HMAC(K, "S" Nc Nh) e a
sessão usa Ks = HMAC(K, "K" Nc Nh). Mensagens 'D' ctr[8] AES-256-GCM(Ks, nonce = dir[4] ctr[8]); dir 1 = dashd→cubo,
2 = cubo→dashd; ctr sempre a subir. 'R' (dashd → cubo): sessão desconhecida (o dashd reiniciou), o cubo recomeça. O cubo só conta como ligado depois da primeira mensagem 'D' válida (prova que
conhece o token).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import ssl
import threading
import time
import tomllib
import uuid
from pathlib import Path

log = logging.getLogger("dashd.relay")
CFG = Path.home() / ".config" / "dashd" / "mqtt.toml"
IDLE_S = 75   # sem mensagens do cubo durante isto: considera-o desligado (o dashd pinga-o a cada poucos segundos)


def load_cfg() -> dict | None:
    try:
        c = tomllib.loads(CFG.read_text())
    except (OSError, tomllib.TOMLDecodeError):
        return None
    if not c.get("host") or not c.get("dashd", {}).get("user") or not c.get("dashd", {}).get("password"):
        return None
    return c


def cube_credentials() -> dict | None:
    """{"t":"relay", host, port, user, pass} para o cubo (só se houver as credenciais [deck3])."""
    c = load_cfg()
    d = (c or {}).get("deck3", {})
    if not c or not d.get("user") or not d.get("password"):
        return None
    return {"t": "relay", "host": c["host"], "port": int(c.get("port", 8883)), "user": d["user"], "pass": d["password"]}


class Session:
    def __init__(self, ks: bytes):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        self.aes = AESGCM(ks)
        self.tx = 0
        self.rx = 0
        self.ok = False          # já chegou uma mensagem válida do cubo
        self.last = time.monotonic()
        self.lock = threading.Lock()


class Relay:
    def __init__(self, link, token: str):
        self.link = link           # deck.WsLink da sessão do cubo
        self.k = hashlib.sha256(b"dashdeck-relay-v1" + token.encode()).digest()
        self.cfg = load_cfg()
        self.cli = None
        self.sess: dict[str, Session] = {}
        self.active: str | None = None   # cubo ligado agora pelo relay

    def start(self) -> bool:
        self.cfg = load_cfg()
        if self.cli:
            return True
        if not self.cfg:
            log.info("relay desligado (sem %s)", CFG)
            return False
        import paho.mqtt.client as mqtt
        c = self.cfg
        self.cli = mqtt.Client(client_id=f"dashd-{uuid.uuid4().hex[:8]}")
        self.cli.username_pw_set(c["dashd"]["user"], c["dashd"]["password"])
        self.cli.tls_set(cert_reqs=ssl.CERT_REQUIRED)
        self.cli.on_connect = self._on_connect
        self.cli.on_message = self._on_message
        self.cli.reconnect_delay_set(2, 60)
        self.cli.connect_async(c["host"], int(c.get("port", 8883)), keepalive=30)
        self.cli.loop_start()
        if not getattr(self, "_watching", False):
            self._watching = True
            threading.Thread(target=self._watch, daemon=True, name="relay-watch").start()
        return True

    # ---- MQTT
    def _on_connect(self, cli, userdata, flags, rc):
        if rc == 0:
            cli.subscribe("dashdeck/+/u", qos=1)
            log.info("relay ligado ao broker %s", self.cfg["host"])
        else:
            log.warning("relay: broker recusou (%s)", rc)

    def _on_message(self, cli, userdata, m):
        parts = m.topic.split("/")
        if len(parts) != 3:
            return
        dev, p = parts[1][:16], m.payload
        if len(p) == 17 and p[:1] == b"H":            # o cubo começa uma sessão
            nc, nh = p[1:], os.urandom(16)
            mac = hmac.new(self.k, b"S" + nc + nh, hashlib.sha256).digest()
            self.sess[dev] = Session(hmac.new(self.k, b"K" + nc + nh, hashlib.sha256).digest())
            cli.publish(f"dashdeck/{dev}/d", b"S" + nh + mac, qos=1)
            return
        s = self.sess.get(dev)
        if len(p) < 25 or p[:1] != b"D":
            return
        if not s:   # sessão desconhecida (ex.: o dashd reiniciou): pede ao cubo que comece outra
            self._reset(dev)
            return
        ctr = int.from_bytes(p[1:9], "big")
        if ctr <= s.rx:
            return   # repetida ou fora de ordem
        try:
            pt = s.aes.decrypt((2).to_bytes(4, "big") + p[1:9], p[9:], None)
        except Exception:
            log.warning("relay: mensagem inválida de %s", dev)
            self._reset(dev)
            return
        s.rx = ctr
        s.last = time.monotonic()
        if not s.ok:                                   # o cubo provou que conhece o token: liga
            s.ok = True
            self._attach(dev)
        for line in pt.split(b"\n"):   # o cubo junta as rajadas num só envio
            if not line:
                continue
            try:
                m2 = json.loads(line)
            except ValueError:
                continue
            self.link.route(m2)

    def _reset(self, dev: str) -> None:
        """'R': o cubo recomeça a sessão (no máximo um pedido a cada 5 s por cubo)."""
        now = time.monotonic()
        last = getattr(self, "_rst", {}).get(dev, 0)
        if now - last < 5:
            return
        self._rst = {**getattr(self, "_rst", {}), dev: now}
        log.info("relay: sessão desconhecida de %s, a pedir outra", dev)
        self.cli.publish(f"dashdeck/{dev}/d", b"R", qos=1)

    # ---- ligação ao motor
    def _attach(self, dev: str) -> None:
        if self.link.sock:   # está ligado em casa (WebSocket): a ligação local tem prioridade
            return
        self.active = dev
        self.link.dev_id = dev
        self.link.relay = lambda data, d=dev: self.send(d, data)
        log.info("ligado pelo relay: %s", dev)
        self.link.events.put(("connected", None))

    def detach(self, why: str = "") -> None:
        if self.active is None:
            return
        log.info("desligado do relay: %s %s", self.active, why)
        self.sess.pop(self.active, None)
        self.active = None
        self.link.relay = None
        if not self.link.sock:
            self.link.events.put(("disconnected", None))

    def send(self, dev: str, data: str) -> None:
        s = self.sess.get(dev)
        if not s or not self.cli:
            return
        with s.lock:
            s.tx += 1
            ctr = s.tx.to_bytes(8, "big")
            ct = s.aes.encrypt((1).to_bytes(4, "big") + ctr, data.encode(), None)   # cifrado + tag
        self.cli.publish(f"dashdeck/{dev}/d", b"D" + ctr + ct, qos=0)

    def stop(self) -> None:
        """Interruptor desligado: sai do broker (o cubo deixa de o usar)."""
        self.detach("(relay desligado)")
        self.sess.clear()
        if self.cli:
            try:
                self.cli.disconnect()
                self.cli.loop_stop()
            except Exception:
                pass
            self.cli = None
            log.info("relay desligado do broker")

    @property
    def running(self) -> bool:
        return self.cli is not None

    def _watch(self) -> None:
        while True:
            time.sleep(10)
            s = self.sess.get(self.active) if self.active else None
            if s and time.monotonic() - s.last > IDLE_S:
                self.detach("(sem mensagens)")
