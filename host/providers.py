"""Fontes de dados das telas do DashDeck.

Cada provider devolve em render(page) os campos de uma tela (tpl, rows/items/lines/text/plot, buttons).
pages() diz quantas páginas tem (mudadas com swipe lateral). summary() é o subtítulo do card no menu.
"""
from __future__ import annotations

import base64
import io
import json
import logging
import math
import re
import os
import queue
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import camclient
import notifications
import maptiles
import meshbridge
import routes
import stocks
import wltop
import xdgapps
import paths

log = logging.getLogger("dashd.providers")


def spawn_detached(cmd, shell: bool = False, env: dict | None = None) -> None:
    """Abre um programa fora do serviço dashd (num scope próprio do systemd), para não ser fechado
    quando o dashd reinicia ou pára (o systemd mata todo o grupo do serviço)."""
    argv = ["/bin/sh", "-c", cmd] if shell else list(cmd)
    if shutil.which("systemd-run"):
        argv = ["systemd-run", "--user", "--scope", "--collect", "--quiet", "--"] + argv
    subprocess.Popen(argv, env=env, start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def battery() -> tuple[int, str] | None:
    for d in Path("/sys/class/power_supply").glob("*battery*"):
        try:
            return int((d / "capacity").read_text()), (d / "status").read_text().strip()
        except (OSError, ValueError):
            pass
    return None


def fmt_dur(sec: float) -> str:
    sec = int(sec)
    d, sec = divmod(sec, 86400)
    h, sec = divmod(sec, 3600)
    m = sec // 60
    return f"{d}d {h}h{m:02d}" if d else f"{h}h{m:02d}"



def cube_like(app) -> bool:
    """A sessão atual desenha como o DashDeck³: o próprio cubo ou a web (que recebe as mesmas telas)."""
    return getattr(getattr(app, "session", None), "kind", "") in ("deck3", "web")

class Provider:
    def __init__(self, node: dict, app):
        self.node = node
        self.app = app

    def summary(self) -> str:
        return ""

    def badge(self) -> str:
        """Número no selo vermelho do box (ex.: mensagens não lidas); "" = sem selo."""
        return ""

    def pages(self) -> int:
        return 1

    def render(self, page: int = 0) -> dict:
        return {"tpl": "text", "text": "—"}

    def on_tap(self, item_id: str):
        return None

    def on_button(self, btn_id: str):
        return None


# ------------------------------------------------------------------ sistema

class SystemProvider(Provider):
    def __init__(self, node, app):
        super().__init__(node, app)
        self._cpu_prev = self._cpu_times()

    @staticmethod
    def _cpu_times() -> tuple[int, int]:
        f = Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:]
        vals = list(map(int, f))
        idle = vals[3] + vals[4]
        return idle, sum(vals)

    def _cpu_pct(self) -> float:
        idle, total = self._cpu_times()
        pi, pt = self._cpu_prev
        self._cpu_prev = (idle, total)
        dt = total - pt
        return 100.0 * (1 - (idle - pi) / dt) if dt > 0 else 0.0

    @staticmethod
    def _temp() -> float | None:
        try:
            return int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000
        except (OSError, ValueError):
            return None

    @staticmethod
    def _mem() -> tuple[int, int]:
        info = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            k, v = line.split(":", 1)
            info[k] = int(v.split()[0])
        return info["MemTotal"] - info["MemAvailable"], info["MemTotal"]

    @staticmethod
    def _ips() -> list[tuple[str, str]]:
        try:
            out = subprocess.run(["ip", "-4", "-o", "addr", "show"], capture_output=True, text=True, timeout=3).stdout
        except Exception:
            return []
        res = []
        for line in out.splitlines():
            p = line.split()
            if p[1] != "lo":
                res.append((p[1], p[3].split("/")[0]))
        return res

    def summary(self) -> str:
        t = self._temp()
        used, total = self._mem()
        return f"{t:.0f}°C · RAM {100 * used / total:.0f}%" if t else ""

    # ---- página DashDeck: o próprio ecrã (firmware, rotação). Só em ecrãs que rodam (o C6); o estado do
    # DashDeck³ está na box Config › Aparelho
    ROT_NAMES = {0: "vertical", 1: "horizontal", 2: "vertical invertida", 3: "horizontal invertida"}

    def pages(self) -> int:
        return 2 if getattr(self.app, "has_rotation", True) else 1

    def _deck(self) -> dict:
        a = self.app
        e = getattr(a, "esp_info", {}) or {}
        rot = a.rotation
        rows = [["Firmware", str(e.get("fw", "?"))],
                ["Ecrã", f"{a.esp_w}×{a.esp_h} · {self.ROT_NAMES.get(rot, rot)}"],
                ["Cartão SD", f"{e['sd']} MB livres" if e.get("sd", -1) >= 0 else "ausente",
                 None if e.get("sd", -1) >= 0 else "sub"],
                ["Rodar", "o DashDeck reinicia (~5 s)", "sub"]]
        land = rot in (1, 3)
        btns = [{"id": "rot_v" if land else "rot_h", "label": "Vertical" if land else "Horizontal",
                 "color": "#2F81F7",
                 "confirm": f"Pôr o DashDeck na {'vertical' if land else 'horizontal'}? Reinicia."},
                {"id": "rot_flip", "label": "Inverter", "color": "#8957E5",
                 "confirm": "Rodar o DashDeck 180°? Reinicia."}]
        return {"tpl": "kv", "rows": [r if r[2:] and r[2] else r[:2] for r in rows], "buttons": btns}

    def on_button(self, btn_id: str):
        if not getattr(self.app, "has_rotation", True):
            return None
        rot = self.app.rotation
        if btn_id == "rot_flip":
            nv = rot ^ 2                       # 1 <-> 3, 0 <-> 2
        elif btn_id == "rot_v":
            nv = 0 if rot == 1 else 2          # horizontal -> vertical, mantendo o lado
        elif btn_id == "rot_h":
            nv = 1 if rot == 0 else 3
        else:
            return None
        self.app.set_rotation(nv)
        return None

    def render(self, page: int = 0) -> dict:
        if page == 1 and self.pages() > 1:
            out = self._deck()
            out["title"] = "Sistema · DashDeck"
            return out
        used, total = self._mem()
        du = shutil.disk_usage("/")
        t = self._temp()
        cpu = self._cpu_pct()
        up = float(Path("/proc/uptime").read_text().split()[0])
        rows = [
            ["Host", socket.gethostname()],
            ["Uptime", fmt_dur(up)],
            ["CPU", f"{cpu:.0f}% · {os.getloadavg()[0]:.2f}", "warn" if cpu > 80 else None],
            ["Temp", f"{t:.1f} °C" if t else "?", "err" if t and t > 75 else ("warn" if t and t > 65 else None)],
            ["RAM", f"{used / 1048576:.1f}/{total / 1048576:.1f} GB"],
            ["Disco /", f"{du.free / 1e9:.1f} GB livres", "err" if du.free < 1e9 else None],
        ]
        bat = battery()
        if bat:
            rows.append(["Bateria", f"{bat[0]}% {'carregando' if bat[1] == 'Charging' else ''}".strip(),
                         "err" if bat[0] < 15 else None])
        for ifname, ip in self._ips():
            rows.append([ifname, ip])
        return {"title": "Sistema · uConsole", "tpl": "kv",
                "rows": [[r[0], r[1]] + ([r[2]] if len(r) > 2 and r[2] else []) for r in rows]}


# ------------------------------------------------------------------ GPS
#
# Regra: se o GPS estiver ativo no Meshtastic (meshtasticd ligado e com GPS.SerialPath no config.yaml),
# o tty pertence ao meshtasticd e a posição vem do Meshtastic. Caso contrário, lemos NMEA direto do tty.
# Nunca abrimos o tty enquanto o meshtasticd o usa: dois leitores na mesma porta corrompem os dados.

def meshtastic_gps_path(cfg="/etc/meshtasticd/config.yaml") -> str | None:
    """SerialPath do GPS configurado no meshtasticd (None se comentado/ausente)."""
    try:
        lines = Path(cfg).read_text().splitlines()
    except OSError:
        return None
    in_gps = False
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line.startswith((" ", "\t")):
            in_gps = line.split(":", 1)[0].strip() == "GPS"
            continue
        if in_gps and line.strip().startswith("SerialPath:"):
            return line.split(":", 1)[1].split("#", 1)[0].strip() or None
    return None


def unit_active(unit: str) -> bool:
    try:
        return subprocess.run(["systemctl", "is-active", "--quiet", unit], timeout=3).returncode == 0
    except subprocess.TimeoutExpired:
        return False


# Talkers NMEA -> nome; letras RINEX para o rótulo do satélite
SYSTEMS = {"GP": ("GPS", "G"), "GL": ("GLONASS", "R"), "GA": ("Galileo", "E"), "GB": ("BeiDou", "C"),
           "GQ": ("QZSS", "J"), "GI": ("NavIC", "I")}
GSA_SYSID = {"1": "GP", "2": "GL", "3": "GA", "4": "GB", "5": "GQ", "6": "GI"}


def norm_talker(t: str, prn: int | None = None) -> str:
    if t == "BD":
        return "GB"
    if t == "GN" and prn is not None:  # GSA combinado sem system id: adivinha pela faixa do PRN
        return "GL" if 65 <= prn <= 96 else "GP"
    return t


def _nmea_coord(val: str, hemi: str) -> float | None:
    if not val:
        return None
    dot = val.index(".")
    deg = float(val[:dot - 2]) + float(val[dot - 2:]) / 60
    return -deg if hemi in ("S", "W") else deg


class NmeaReader:
    """Lê NMEA numa thread: pelo gpsmux do MeshDeckWeb (TCP, partilhado) se estiver a correr, senão
    direto do tty. Pára (e fecha a ligação) quando should_run() fica falso.

    O gpsmux tem o tty aberto para o partilhar com o meshtasticd; abri-lo também aqui fazia os dois
    disputarem os bytes (o dashd ficava a reabrir a porta sem receber nada)."""

    def __init__(self, port: str, baud: int, should_run, tcp: str = ""):
        self.port, self.baud, self.should_run = port, baud, should_run
        self.tcp = tcp                 # "host:porta" do gpsmux ("" = só o tty)
        self.via = ""                  # por onde está a ler agora ("gpsmux" ou o tty)
        self.fix: dict = {}
        self.sats_view: dict[str, int] = {}
        self.sats: dict[tuple[str, int], dict] = {}   # (sistema, prn) -> el, az, snr, t
        self.used: dict[tuple[str, int], float] = {}  # (sistema, prn) -> último GSA
        self.last_rx = 0.0
        self.error = ""
        threading.Thread(target=self._run, daemon=True, name="nmea").start()

    @staticmethod
    def _valid(line: str) -> bool:
        if not line.startswith("$") or "*" not in line:
            return False
        body, cks = line[1:].rsplit("*", 1)
        x = 0
        for ch in body:
            x ^= ord(ch)
        try:
            return x == int(cks[:2], 16)
        except ValueError:
            return False

    def _parse(self, line: str) -> None:
        f = line[1:].split("*", 1)[0].split(",")
        kind = f[0][2:]
        try:
            if kind == "GGA" and len(f) > 9:
                self.fix.update(time=f[1], quality=int(f[6] or 0), used=int(f[7] or 0),
                                hdop=float(f[8]) if f[8] else None,
                                alt=float(f[9]) if f[9] else None,
                                lat=_nmea_coord(f[2], f[3]), lon=_nmea_coord(f[4], f[5]))
            elif kind == "RMC" and len(f) > 9:
                self.fix.update(valid=f[2] == "A", date=f[9],
                                speed=float(f[7]) * 1.852 if f[7] else None,
                                track=float(f[8]) if f[8] else None)
            elif kind == "GSA" and len(f) > 2:
                self.fix["mode"] = int(f[2] or 1)
                sysid = f[18] if len(f) > 18 else ""
                talker = GSA_SYSID.get(sysid, f[0][:2])
                now = time.time()
                for prn in f[3:15]:
                    if prn.isdigit():
                        self.used[(norm_talker(talker, int(prn)), int(prn))] = now
            elif kind == "GSV" and len(f) > 3:
                talker = norm_talker(f[0][:2])
                self.sats_view[talker] = int(f[3] or 0)
                now = time.time()
                for i in range(4, len(f) - 3, 4):
                    if f[i].isdigit():
                        self.sats[(talker, int(f[i]))] = {
                            "el": int(f[i + 1]) if f[i + 1] else None,
                            "az": int(f[i + 2]) if f[i + 2] else None,
                            "snr": int(f[i + 3]) if f[i + 3] else None, "t": now}
        except (ValueError, IndexError):
            pass

    def _line(self, raw: bytes) -> None:
        line = raw.decode("ascii", errors="ignore").strip()
        if self._valid(line):
            self.last_rx = time.time()
            self._parse(line)

    def _run_tcp(self) -> bool:
        """Lê do gpsmux enquanto houver ligação. False se o gpsmux não responde."""
        host, _, port = self.tcp.rpartition(":")
        try:
            sock = socket.create_connection((host or "127.0.0.1", int(port)), timeout=2)
        except (OSError, ValueError):
            return False
        self.error, self.via = "", "gpsmux"
        log.info("GPS: lendo o gpsmux em %s", self.tcp)
        buf = b""
        with sock:
            sock.settimeout(3)
            while self.should_run():
                try:
                    data = sock.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not data:
                    break
                buf += data
                while b"\n" in buf:
                    raw, buf = buf.split(b"\n", 1)
                    self._line(raw)
        log.info("GPS: largando o gpsmux")
        return True

    def _run(self) -> None:
        import serial  # pyserial
        while True:
            if not self.should_run():
                self.via = ""
                time.sleep(2)
                continue
            if self.tcp and self._run_tcp():
                continue
            if not self.port:   # tty = "" no config: só o gpsmux (o tty fica para outro programa)
                self.via, self.error = "", "sem gpsmux"
                time.sleep(3)
                continue
            try:
                with serial.Serial(self.port, self.baud, timeout=1) as s:
                    self.error, self.via = "", self.port
                    log.info("GPS: lendo %s a %d baud", self.port, self.baud)
                    t_open = time.time()
                    while self.should_run():
                        raw = s.readline()
                        if raw:
                            self._line(raw)
                        # entretanto o gpsmux arrancou: passa a lê-lo (ele precisa do tty só para si)
                        if self.tcp and time.time() - t_open > 10 and not self.alive():
                            break
                    log.info("GPS: libertando %s", self.port)
            except Exception as e:  # porta inexistente, sem permissão, etc.
                self.error = str(e)
                log.debug("GPS tty: %s", e)
                time.sleep(5)

    def alive(self) -> bool:
        return time.time() - self.last_rx < 5

    def sky(self) -> list[tuple[str, int, dict, bool]]:
        """Satélites vistos nos últimos 10 s: (sistema, prn, dados, em uso)."""
        now = time.time()
        return [(k[0], k[1], v, now - self.used.get(k, 0) < 5)
                for k, v in list(self.sats.items()) if now - v["t"] < 10]


# Nome do sistema (MeshDeckWeb) -> talker, para reaproveitar o desenho do modo tty.
SYSTEM_TALKER = {"GPS": "GP", "GLONASS": "GL", "Galileo": "GA", "BeiDou": "GB", "QZSS": "GQ", "NavIC": "GI"}


class MeshDeckGps:
    """GPS ao vivo vindo do MeshDeckWeb (/api/local/gps), com a interface do NmeaReader.

    Com o gpsmux instalado, o MeshDeckWeb lê o mesmo GPS que o meshtasticd usa e
    dá fix, DOP e céu. O dashd não abre o tty.
    """

    def __init__(self, data: dict):
        f = data.get("fix") or {}
        self.error = data.get("error", "")
        self.source = data.get("source", "")
        utc = time.gmtime(f["time"]) if f.get("time") else None
        self.fix = {
            "quality": f.get("fix_quality") or (1 if f.get("fix") else 0),
            "valid": bool(f.get("fix")), "used": f.get("sats_used") or 0,
            "hdop": f.get("hdop"), "alt": f.get("alt"), "lat": f.get("lat"), "lon": f.get("lon"),
            "mode": f.get("fix_type") or 1,
            "speed": f["speed_mps"] * 3.6 if f.get("speed_mps") is not None else None,
            "track": f.get("course"),
            "time": time.strftime("%H%M%S", utc) if utc else "",
        }
        self.sats_view = {"GN": f.get("sats_in_view") or 0}
        self._sky = data.get("sky") or []

    def alive(self) -> bool:
        return True

    def sky(self) -> list[tuple[str, int, dict, bool]]:
        return [(SYSTEM_TALKER.get(s.get("system"), s.get("system", "?")), s["prn"],
                 {"el": s.get("el"), "az": s.get("az"), "snr": s.get("snr")}, bool(s.get("used")))
                for s in self._sky]


GPS_LAST = paths.CONFIG / "gps_last.json"   # última posição com fix (para quando o GPS ainda não tem fix)


def gps_provider(app) -> "GpsProvider | None":
    """O provider do GPS do menu, o mesmo para os dois ecrãs. Se a box ainda não foi aberta (no cubo o GPS fica dentro
    da box Satélites e não aparece na tela inicial), cria-o já: o Relógio, a Varanda, os mapas e o Tracker têm
    posição pelas mesmas regras do DashDeck sem ser preciso abrir o GPS."""
    for prov in app.providers.values():
        if isinstance(prov, GpsProvider):
            return prov
    node = next((n for n in getattr(app, "cfg", {}).get("menu", []) if n.get("provider") == "gps"), None)
    if not node:
        return None
    try:
        prov = app.provider(node)
    except Exception as e:
        log.debug("gps_provider: %s", e)
        return None
    return prov if isinstance(prov, GpsProvider) else None


def gps_position(app) -> tuple[float, float] | None:
    g = gps_provider(app)
    return g.position() if g else None


class GpsProvider(Provider):
    def __init__(self, node, app):
        super().__init__(node, app)
        self.tty = node.get("tty", "/dev/ttyAMA0")
        self.baud = int(node.get("baud", 9600))
        self._src = "?"
        self._src_t = 0.0
        self.reader = NmeaReader(self.tty, self.baud, lambda: self.source() == "tty",
                                 tcp=str(node.get("gpsmux", "127.0.0.1:10110")))
        try:
            d = json.loads(GPS_LAST.read_text())
            self._last: tuple[float, float, float] | None = (float(d["lat"]), float(d["lon"]), float(d["t"]))
        except (OSError, ValueError, KeyError, TypeError):
            self._last = None
        self.reading = False

    def _meshdeck(self) -> MeshDeckGps | None:
        """GPS ao vivo do MeshDeckWeb, se ele o estiver a ler (gpsmux ou tty dele)."""
        d = meshbridge.shared().gps()
        if d and d.get("state") in ("fix", "searching"):
            return MeshDeckGps(d)
        return None

    def source(self) -> str:
        """De onde vem o GPS (o GPS usa-se sempre; só fica para o meshtasticd se ele o bloquear):
        'meshdeck' se o MeshDeckWeb o tem ao vivo; senão 'tty' (o NmeaReader lê o gpsmux por TCP ou, sem ele, o
        tty); 'meshtastic' só quando o meshtasticd tem o tty real aberto (SerialPath no config.yaml sem gpsmux
        a partilhá-lo): aí a posição vem do nó, pela ponte. O 'meshdeck' vê-se a cada pedido (cache de 1 s); o
        resto reavalia-se a cada 10 s."""
        if self._meshdeck() is not None:
            return "meshdeck"
        now = time.monotonic()
        if now - self._src_t > 10:
            path = meshtastic_gps_path()
            blocked = bool(path) and unit_active("meshtasticd") and not self._gpsmux_up(path)
            self._src = "meshtastic" if blocked else "tty"
            self._src_t = now
        return self._src

    def _gpsmux_up(self, path: str | None = None) -> bool:
        """O gpsmux está a partilhar o GPS: o meshtasticd lê o pty dele (/run/meshdeck-gps/...) e o TCP responde."""
        tcp = str(self.node.get("gpsmux", "127.0.0.1:10110"))
        if not tcp:
            return False
        host, _, port = tcp.rpartition(":")
        try:
            with socket.create_connection((host or "127.0.0.1", int(port)), timeout=0.5):
                return True
        except (OSError, ValueError):
            return False

    def _live(self):
        """Leitor do modo actual com fix/céu: MeshDeckWeb ou o tty."""
        md = self._meshdeck()
        return md if md is not None else self.reader

    def _source_label(self) -> str:
        if self.source() == "meshdeck":
            md = self._meshdeck()
            return "MeshDeckWeb" + (" · gpsmux" if md and md.source == "gpsmux" else "")
        return "gpsmux (partilhado)" if self.reader.via == "gpsmux" else self.tty

    def _fix_label(self) -> tuple[str, str]:
        f = self._live().fix
        if not f.get("quality") and not f.get("valid"):
            return "Sem fix", "err"
        return ("3D", "ok") if f.get("mode") == 3 else ("2D", "warn")

    def summary(self) -> str:
        if self.source() == "meshtastic":
            return "Meshtastic · " + ("com posição" if meshbridge.shared().position() else "sem posição")
        r = self._live()
        if not r.alive():
            return "sem dados do GPS"
        return f"{self._fix_label()[0]} · {r.fix.get('used', 0)} sat"

    def pages(self) -> int:
        return 2

    def position(self) -> tuple[float, float] | None:
        p = self._position_now()
        if p and (not self._last or abs(p[0] - self._last[0]) + abs(p[1] - self._last[1]) > 0.001 or
                  time.time() - self._last[2] > 600):
            self._last = (round(p[0], 4), round(p[1], 4), time.time())
            try:
                GPS_LAST.parent.mkdir(parents=True, exist_ok=True)
                GPS_LAST.write_text(json.dumps({"lat": self._last[0], "lon": self._last[1], "t": self._last[2]}))
            except OSError:
                pass
        return p

    def force_read(self) -> tuple[str, str]:
        """Botão "Ler posição" (cubo): esquece as caches (fonte, MeshDeckWeb, nó Meshtastic) e espera até 10 s por
        um fix. Devolve o aviso (texto, nível)."""
        self.reading = True
        try:
            self._src_t = 0.0
            br = meshbridge.shared()
            t0 = time.monotonic()
            while time.monotonic() - t0 < 10:
                br.gps(ttl=0)
                br.dash(force=True)
                self._src_t = 0.0
                p = self._position_now()
                if p:
                    self.position()
                    if self.source() == "meshtastic":
                        return f"Posição do Meshtastic: {p[0]:.4f}, {p[1]:.4f}", "ok"
                    f = self._live().fix
                    return (f"Posição: {p[0]:.4f}, {p[1]:.4f} ({self._fix_label()[0]}, {f.get('used', 0)} sat)"
                            .replace(".", ","), "ok")
                time.sleep(1)
            if self.source() == "meshtastic":
                return "O nó Meshtastic ainda não tem posição", "warn"
            r = self._live()
            if not r.alive():
                return "Sem dados do GPS: está ligado na AIO?", "err"
            vis = sum(r.sats_view.values())
            msg = f"Sem fix: {vis} satélites à vista, {r.fix.get('used', 0)} em uso"
            if self._last:
                msg += f" · última posição há {fmt_dur(time.time() - self._last[2])}"
            return msg, "warn"
        finally:
            self.reading = False

    def on_button(self, btn_id: str):
        if btn_id == "gpsread":
            if self.reading:
                return ("Já a ler a posição...", "info")

            def run():
                text, level = self.force_read()
                self.app.events.put(("toast", (text, level)))
                self.app.events.put(("refresh", None))
            threading.Thread(target=run, daemon=True, name="gps-read").start()
            return ("A ler a posição (até 10 s)...", "info")
        return None

    def last_fix(self) -> tuple[float, float, float] | None:
        """Última posição com fix (lat, lon, quando): fica em ~/.config/dashd/gps_last.json entre arranques."""
        return self._last

    def _position_now(self) -> tuple[float, float] | None:
        if self.source() == "meshtastic":
            p = meshbridge.shared().position()
            return (p[0], p[1]) if p else None
        r = self._live()
        f = r.fix
        if self.source() in ("tty", "meshdeck") and r.alive() and f.get("lat") is not None and \
                (f.get("quality") or f.get("valid")):
            return f["lat"], f["lon"]
        return None

    @staticmethod
    def _snr_color(snr) -> str:
        return "#3FB950" if snr >= 30 else ("#D29922" if snr >= 20 else "#F85149")

    def render_sky(self) -> dict:
        if cube_like(self.app):
            return self._render_sky_deck()
        W, H = self.app.canvas_area()
        S = min(W, H)
        c, R = S // 2, S // 2 - 3
        plot = {"w": S, "h": S, "R": R, "rings": [R // 3, 2 * R // 3, R], "rlabels": ["60°", "30°", ""],
                "cardinal": True, "pts": []}
        out = {"tpl": "plot", "title": "GPS · Céu", "plot": plot}
        if self.source() == "meshtastic":
            plot["msg"] = "GPS em uso pelo meshtasticd\nsem dados de satélites"
            out["rows"] = [["Fonte", "Meshtastic"]]
            return out
        r = self._live()
        if not r.alive():
            plot["msg"] = f"Sem NMEA em {self.tty}"
            out["rows"] = [["Fonte", self.tty]]
            return out
        sky = sorted(r.sky(), key=lambda s: (s[3], s[2]["snr"] or 0))  # usados por cima
        per: dict[str, list[int]] = {}
        for talker, prn, d, used in sky:
            cnt = per.setdefault(talker, [0, 0])
            cnt[1] += 1
            cnt[0] += used
            if d["el"] is None or d["az"] is None or d["snr"] is None:
                continue   # sem sinal (cinza): não vai para o gráfico, mas conta nos totais
            r = (90 - max(0, min(90, d["el"]))) / 90 * R
            a = math.radians(d["az"])
            letter = SYSTEMS.get(talker, (talker, "?"))[1]
            plot["pts"].append([round(c + r * math.sin(a)), round(c - r * math.cos(a)), self._snr_color(d["snr"]),
                                f"{letter}{prn}", None, 1 if used else 0])
        if not plot["pts"]:
            plot["msg"] = "Nenhum satélite com sinal" if sky else "Nenhum satélite visível"
        out["rows"] = [[SYSTEMS.get(t, (t,))[0], f"{u}/{v} em uso"] for t, (u, v) in sorted(per.items())]
        return out

    def _render_sky_deck(self) -> dict:
        """Céu no DashDeck³: o cubo desenha o disco ("sky") a partir de azimute, elevação e SNR; as constelações
        ficam ao lado, numa coluna estreita."""
        # 300 de largura e a altura toda: o disco em cima e a legenda em baixo, onde aparecem os avisos
        W, H = self.app.map_area()
        sw = 300 if getattr(getattr(self.app, "session", None), "kind", "") == "deck3" else \
            max(260, min(int(W * 0.55), H - 150))   # web: o disco em cima e o cartão de dados por baixo
        plot = {"w": sw, "h": H, "sky": True, "sats": [], "noleg": True,
                # legendas na coluna da direita, por baixo dos contadores (o cubo desenha os cartões)
                "legend": [{"t": "Sinal (dB)", "items": [["#3FB950", "30+", 1], ["#D29922", "20+", 1], ["#F85149", "<20", 1]]},
                           {"t": "Satélite", "row": True, "items": [["#E8F0FF", "uso", 1], ["#8A97A8", "não", 0]]}]}
        out = {"tpl": "plot", "title": "GPS · Céu", "plot": plot}
        if self.source() == "meshtastic":
            plot["msg"] = "GPS do meshtasticd"
            out["rows"] = [["Fonte", "Meshtastic"], ["Satélites", "sem dados", "sub"]]
            return out
        r = self._live()
        if not r.alive():
            plot["msg"] = "Sem NMEA"
            out["rows"] = [["Fonte", self.tty]]
            return out
        sky = r.sky()
        per: dict[str, list[int]] = {}
        for talker, prn, d, used in sky:
            cnt = per.setdefault(talker, [0, 0])
            cnt[1] += 1
            cnt[0] += used
            if d["el"] is None or d["az"] is None or d["snr"] is None:
                continue
            letter = SYSTEMS.get(talker, (talker, "?"))[1]
            plot["sats"].append([d["az"], d["el"], d["snr"], f"{letter}{prn}", 1 if used else 0])
        if not plot["sats"]:
            plot["msg"] = "Nenhum satélite com sinal" if sky else "Nenhum satélite visível"
        # por baixo do disco: fix, altitude e HDOP
        f = r.fix
        fix, fcol = self._fix_label()
        alt = f"{f['alt']:.0f} m" if f.get("alt") is not None and fix != "Sem fix" else "-"
        hd = f.get("hdop")
        plot["info"] = [["Fix", fix, {"ok": "#3FB950", "warn": "#D29922", "err": "#F85149"}[fcol]],
                        ["Altitude", alt],
                        ["HDOP", f"{hd:.1f}".replace(".", ",") if hd is not None else "-",
                         "#3FB950" if hd is not None and hd < 2 else "#D29922" if hd is not None and hd < 5 else "#F85149"]]
        used = sum(u for u, _ in per.values())
        rows = [["Em uso", f"{used} de {len(sky)}", "ok" if used >= 4 else "warn" if used else "err"]]
        for t, (u, v) in sorted(per.items()):
            rows.append([SYSTEMS.get(t, (t,))[0], f"{u}/{v}"] + ([] if u else ["sub"]))
        out["rows"] = rows
        return out

    def render(self, page: int = 0) -> dict:
        if page == 1:
            return self.render_sky()
        out = self._render_main()
        if cube_like(self.app):   # cubo: forçar a leitura
            if out.get("tpl") == "text":
                out = {"tpl": "kv", "rows": [["GPS", out.get("text", "").split("\n")[0], "err"]]}
            out["buttons"] = [{"id": "gpsread", "label": "A ler..." if self.reading else "Ler posição",
                               "color": "#8CC8FF" if self.reading else "accent"}]
        return out

    def _last_row(self) -> list | None:
        if not self._last or self._position_now():
            return None
        return ["Última posição", f"{self._last[0]:.4f}, {self._last[1]:.4f} · há {fmt_dur(time.time() - self._last[2])}",
                "sub"]

    def _render_main(self) -> dict:
        if self.source() == "meshtastic":
            # O tty é do meshtasticd; a posição do nó local vem pela ponte do MeshDeckWeb.
            br = meshbridge.shared()
            d = br.dash()
            rows = [["Fonte", "Meshtastic"], ["tty", meshtastic_gps_path() or "?"]]
            if d is None:
                rows.append(["Posição", br.error or "sem ponte", "err"])
                return {"tpl": "kv", "rows": rows}
            pos = br.position()
            ln = d.get("local_node") or {}
            rows.append(["GPS do nó", "ligado" if ln.get("gps_enabled") else "desligado",
                         None if ln.get("gps_enabled") else "warn"])
            if pos:
                rows += [["Fix", "sim", "ok"], ["Lat", f"{pos[0]:.6f}"], ["Lon", f"{pos[1]:.6f}"]]
                if pos[2] is not None:
                    rows.append(["Alt", f"{pos[2]:.0f} m"])
            else:
                rows.append(["Fix", "sem posição", "err"])
                if self._last_row():
                    rows.append(self._last_row())
            return {"tpl": "kv", "rows": [r if len(r) < 3 or r[2] else r[:2] for r in rows]}
        r = self._live()
        if not r.alive():
            return {"tpl": "text", "text": f"Sem NMEA em {self.tty} ({self.baud} baud).\n{r.error}"}
        f = r.fix
        fix, col = self._fix_label()
        vis = sum(r.sats_view.values())
        rows = [["Fonte", self._source_label()], ["Fix", fix, col],
                ["Satélites", f"{f.get('used', 0)} usados / {vis}"]]
        if f.get("lat") is not None and fix != "Sem fix":
            rows += [["Lat", f"{f['lat']:.6f}"], ["Lon", f"{f['lon']:.6f}"]]
            if f.get("alt") is not None:
                rows.append(["Alt", f"{f['alt']:.0f} m"])
            if f.get("speed") is not None:
                rows.append(["Veloc.", f"{f['speed']:.1f} km/h"])
            if f.get("track") is not None:
                rows.append(["Rumo", f"{f['track']:.0f}°"])
        elif self._last_row():
            rows.append(self._last_row())
        if f.get("hdop") is not None:
            rows.append(["HDOP", f"{f['hdop']:.1f}"])
        t = f.get("time", "")
        if len(t) >= 6:
            rows.append(["UTC", f"{t[0:2]}:{t[2:4]}:{t[4:6]}"])
        return {"tpl": "kv", "rows": rows}


# ------------------------------------------------------------------ ADS-B (readsb/dump1090 JSON)

# ------------------------------------------------------------------ Meshtastic (pela ponte do MeshDeckWeb)

KT_KMH, FT_M = 1.852, 0.3048


def kmh(kt) -> str:
    """Velocidade em nós (ADS-B, AIS) -> texto em km/h."""
    return f"{kt * KT_KMH:.0f} km/h"


def metres(ft) -> str:
    """Altitude em pés (ADS-B) -> texto em metros (ex.: "10 670 m")."""
    return f"{round(ft * FT_M):,} m".replace(",", " ")


def fmt_ago(sec: float | None) -> str:
    if sec is None:
        return "?"
    sec = max(0, sec)
    if sec < 60:
        return "agora"
    if sec < 3600:
        return f"{int(sec // 60)} min"
    if sec < 86400:
        return f"{int(sec // 3600)} h"
    return f"{int(sec // 86400)} d"


def haversine_km(a: tuple, b: tuple) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(h))


def bat_text(level) -> str:
    if level is None:
        return ""
    return "externa" if level > 100 else f"{level}%"


class MeshtasticProvider(Provider):
    PAGES = ["Painel", "Nós", "Conversas", "Mapa"]
    # Fundo dos cards (sutil, sobre o C_CARD #18202A): verde = recebido por RF, lilás = via MQTT
    BG_RF, BG_MQTT, BG_DEST = "#16271F", "#241D33", "#172638"
    STATUS = {"sending": "a enviar", "ack": "entregue", "ack_implicit": "retransmitida",
              "nak": "falhou", "unconfirmed": "sem confirmação"}

    def __init__(self, node, app):
        super().__init__(node, app)
        self.br = meshbridge.shared()
        self.quick = list(node.get("quick", ["OK", "A caminho", "Cheguei", "Preciso de ajuda"]))[:12]
        self.dest: tuple[str, int | str] = ("ch", int(node.get("channel", 0)))   # ("ch", idx) ou ("dm", "!id")
        self.start_cmd = node.get("start_cmd", "")
        self._nodes: dict[str, dict] = {}
        self._msgs: dict[str, dict] = {}
        self._sent: dict[int, tuple[float, str]] = {}   # frase -> (hora, texto enviado)
        self._detail_msg: dict | None = None    # mensagem aberta (para o Responder)
        self._detail_node: str | None = None    # nó aberto (para a Mensagem direta)
        self._dm_seen: set | None = None         # diretas recebidas já conhecidas (para o aviso)
        self._ch_seen: set | None = None         # mensagens de canal recebidas já conhecidas (para o som)
        self._conv_key: str = ""                 # conversa aberta ("ch:0" ou "dm:!id")
        self.sound = self._load_sound()          # som ao receber mensagens (no cubo); fica em mesh.json
        self.map = MeshMap(node, app, self)      # página Mapa

    STATE = paths.CONFIG / "mesh.json"

    def _load_sound(self) -> bool:
        try:
            return bool(json.loads(self.STATE.read_text()).get("sound", True))
        except (OSError, ValueError, AttributeError):
            return True

    def _save_sound(self) -> None:
        try:
            self.STATE.parent.mkdir(parents=True, exist_ok=True)
            self.STATE.write_text(json.dumps({"sound": self.sound}))
        except OSError:
            pass

    def pages(self) -> int:
        return len(self.PAGES)

    def badge(self) -> str:
        d = self.br.dash()
        n = (d or {}).get("unread_total", 0)
        return str(n) if n else ""

    def summary(self) -> str:
        d = self.br.dash()
        if d is None:
            return self.br.error
        if not d.get("connected"):
            return "MeshDeckWeb sem nó"
        c = d.get("counts", {})
        return f"{c.get('online', 0)} ativos · {c.get('total', 0)} nós"

    def _chan_name(self, d: dict, idx: int) -> str:
        return next((c["name"] for c in d.get("channels", []) if c["index"] == idx), f"Canal {idx}")

    def _node_name(self, d: dict, nid: str) -> str:
        n = next((n for n in d.get("nodes", []) if n.get("id_string") == nid), {})
        return n.get("short_name") or n.get("long_name") or nid

    def _dest_name(self, d: dict) -> str:
        kind, v = self.dest
        return f"#{self._chan_name(d, v)}" if kind == "ch" else self._node_name(d, v)

    def _offline(self, d) -> dict:
        btns = [{"id": "start", "label": "Iniciar MeshDeckWeb", "color": "ok"}] if self.start_cmd else []
        if d is None:
            return {"tpl": "text", "text": f"{self.br.error}.\nO módulo Meshtastic usa o MeshDeckWeb como ponte "
                                           "(a API do meshtasticd só aceita um cliente).", "buttons": btns}
        return {"tpl": "text", "text": "O MeshDeckWeb não está ligado ao nó.\nLigue-o no MeshDeckWeb.",
                "buttons": btns}

    def render(self, page: int = 0) -> dict:
        d = self.br.dash()
        title = f"{self.node.get('label', 'Meshtastic')} · {self.PAGES[page]}"
        if d is None or not d.get("connected"):
            return {"title": title, **self._offline(d)}
        out = [self._painel, self._nos, self._mensagens, lambda _d: self.map.render_map()][page](d)
        out["title"] = title
        return out

    def _msg_mqtt(self, d: dict, m: dict) -> bool:
        t = m.get("transport")
        if t in ("rf", "mqtt"):
            return t == "mqtt"
        # pki/psk (ou MeshDeckWeb antigo): usa o último pacote do remetente
        n = next((n for n in d.get("nodes", []) if n.get("id_string") == m.get("from_id")), {})
        return bool(n.get("via_mqtt"))

    # ---- páginas
    def _painel(self, d: dict) -> dict:
        now = time.time()
        ln, loc, c = d.get("local_node") or {}, d.get("local") or {}, d.get("counts", {})
        unread = d.get("unread_total", 0)
        rows = [["Nó local", f"{ln.get('short_name', '?')} · {ln.get('node_id', '')}"],
                ["Ativos (2 h)", f"{c.get('online', 0)} de {c.get('total', 0)}", "ok" if c.get("online") else None],
                ["Não lidas", str(unread), "err" if unread else "sub"]]
        nodes = d.get("nodes", [])
        if nodes and nodes[0].get("last_heard"):
            n = nodes[0]
            rows.append(["Último ouvido", f"{n.get('short_name') or n['id_string']} · {fmt_ago(now - n['last_heard'])}"])
        if loc.get("battery_level") is not None:
            rows.append(["Bateria", bat_text(loc["battery_level"])])
        if loc.get("channel_utilization") is not None:
            rows.append(["Uso do canal", f"{loc['channel_utilization']:.1f}%"])
        if loc.get("air_util_tx") is not None:
            rows.append(["Air TX", f"{loc['air_util_tx']:.1f}%"])
        pos = self.br.position()
        rows.append(["Posição", f"{pos[0]:.4f}, {pos[1]:.4f}" if pos else "sem fix", None if pos else "warn"])
        out = {"tpl": "kv", "rows": [r if len(r) < 3 or r[2] else r[:2] for r in rows]}
        if self._deck():   # no cubo: ligar/desligar o som das mensagens recebidas
            out["buttons"] = [{"id": "sound", "label": "Som das mensagens: " + ("ligado" if self.sound else "desligado"),
                               "color": "ok" if self.sound else "#8B98A5"}]
        return out

    def _nos(self, d: dict) -> dict:
        now = time.time()
        pos = self.br.position()
        items = []
        self._nodes = {}
        for n in d.get("nodes", [])[:30]:   # cada linha JSON para o ESP tem de caber em 8 KB
            nid = n["id_string"]
            self._nodes[nid] = n
            ago = now - n["last_heard"] if n.get("last_heard") else None
            parts = [fmt_ago(ago)]
            if n.get("via_mqtt"):
                parts.append("MQTT")
            else:
                if n.get("snr") is not None:
                    parts.append(f"SNR {n['snr']:.0f}")
                if n.get("hops_away") is not None:
                    parts.append({0: "direto", 1: "1 salto"}.get(n["hops_away"], f"{n['hops_away']} saltos"))
            if pos and n.get("latitude") is not None:
                parts.append(f"{haversine_km(pos, (n['latitude'], n['longitude'])):.1f} km")
            active = ago is not None and ago < 7200
            items.append({"id": nid, "label": f"{n.get('short_name') or '?'} · {n.get('long_name') or nid}",
                          "sub": " · ".join(parts), "right": bat_text(n.get("battery_level")),
                          "color": "#E6EDF3" if active else "#8B98A5",
                          "bg": self.BG_MQTT if n.get("via_mqtt") else self.BG_RF})
        return {"tpl": "list", "items": items, "empty": "Nenhum nó"}

    def _conv_name(self, d: dict, key: str) -> str:
        if key.startswith("ch:") and key[3:].isdigit():
            return f"#{self._chan_name(d, int(key[3:]))}"
        return self._node_name(d, key[3:]) if key.startswith("dm:") else key

    def _mensagens(self, d: dict) -> dict:
        """Conversas: cada canal e cada nó com mensagens diretas. As com não lidas vêm primeiro."""
        now = time.time()
        unread = d.get("unread", {}) or {}
        last: dict[str, dict] = {}
        for m in d.get("messages", []):          # vêm da mais recente para a mais antiga
            last.setdefault(m["key"], m)
        keys = [f"ch:{c['index']}" for c in d.get("channels", [])]
        keys += [k for k in list(last) + list(unread) if k.startswith("dm:") and k not in keys]
        seen = []
        for k in keys:
            if k not in seen:
                seen.append(k)
        seen.sort(key=lambda k: (-(unread.get(k, 0) > 0), -(last[k]["time"] if k in last else 0)))
        items = []
        for k in seen:
            m, n = last.get(k), unread.get(k, 0)
            direct = k.startswith("dm:")
            if m:
                who = "eu" if m["outgoing"] else m["from"]
                sub = f"{who}: {m['text']}" if not direct or m["outgoing"] else m["text"]
            else:
                sub = "sem mensagens · toque para escrever"
            items.append({"id": f"conv:{k}", "label": self._conv_name(d, k) + (" · direta" if direct else ""),
                          "sub": sub, "right": f"{n} nova{'s' if n > 1 else ''}" if n else (fmt_ago(now - m["time"]) if m else ""),
                          "color": "#F0883E" if n else ("#E6EDF3" if m else "#8B98A5"),
                          **({"bg": self.BG_DEST} if direct else {})})
        return {"tpl": "list", "items": items, "empty": "Sem canais"}

    def _conversation(self) -> dict:
        """Mensagens de uma conversa (da mais recente), com o card para escrever no topo."""
        d = self.br.dash() or {}
        now = time.time()
        k = self._conv_key
        items = [{"id": "write", "label": f"Escrever para {self._conv_name(d, k)}",
                  "sub": "Teclado" if self._deck() else "Respostas rápidas",
                  "right": "Escrever", "color": "#58A6FF", "bg": self.BG_DEST}]
        self._msgs = {}
        for i, m in enumerate([m for m in d.get("messages", []) if m["key"] == k]):
            mid = f"m{i}"
            self._msgs[mid] = m
            it = {"id": mid, "label": "eu" if m["outgoing"] else m["from"], "sub": m["text"],
                  "right": fmt_ago(now - m["time"]), "color": "#58A6FF" if m["outgoing"] else "#E6EDF3"}
            if not m["outgoing"]:
                it["bg"] = self.BG_MQTT if self._msg_mqtt(d, m) else self.BG_RF
            items.append(it)
        if len(items) == 1:
            items.append({"id": "none", "label": "Sem mensagens", "sub": "desde que o MeshDeckWeb arrancou",
                          "color": "#8B98A5"})
        return {"tpl": "list", "items": items}

    def open_conversation(self, key: str) -> dict:
        self._conv_key = key
        d = self.br.dash() or {}
        if (d.get("unread") or {}).get(key):
            if self.node.get("mark_read", True):   # abrir a conversa = ler (também no MeshDeckWeb)
                self.br.mark_read(key)
        return {"id": "mesh_conv", "label": self._conv_name(d, key), "dynamic": "conv", "owner": self.node["id"],
                **self._conversation()}

    def _expand(self, text: str) -> str:
        if "{pos}" in text:
            pos = self.br.position()
            text = text.replace("{pos}", f"{pos[0]:.5f},{pos[1]:.5f}" if pos else "sem posição")
        return text

    def _reply_screen(self, dest: tuple[str, int | str], about: str = "") -> dict:
        """Respostas rápidas para um destino (canal ou nó). Cada frase pede confirmação e é enviada."""
        self.dest = dest
        self._reply_about = about
        return {"id": "mesh_reply", "label": "Responder" if about else "Nova mensagem", "dynamic": "reply",
                "owner": self.node["id"], **self.render_detail("reply")}

    MAX_BYTES = 200   # texto de uma mensagem (o Meshtastic aceita pouco mais de 200 bytes)

    def _deck(self) -> bool:
        """O ecrã atual é o DashDeck³ (tem teclado); o DashDeck (C6) fica com as respostas rápidas."""
        return cube_like(self.app)

    def render_detail(self, kind: str) -> dict:
        """Telas de detalhe refeitas a cada atualização (conversa aberta; resposta, que muda com o destino)."""
        if kind == "conv":
            return self._conversation()
        d = self.br.dash() or {}
        name = self._dest_name(d)
        kind_, v = self.dest
        about = getattr(self, "_reply_about", "")
        if self._deck():   # teclado no cubo: o card do destino (toque para mudar) e a caixa de texto
            return {"tpl": "input", "to": f"Para: {name}",
                    "to_sub": ("Canal " + str(v) if kind_ == "ch" else "Mensagem direta") + (f" · {about}" if about else ""),
                    "placeholder": "Escreva a mensagem", "max": self.MAX_BYTES}
        items = [{"id": "dest", "label": f"Para: {name}",
                  "sub": (f"Canal {v}" if kind_ == "ch" else "Mensagem direta") + (f" · {about}" if about else "")
                  + " · toque para mudar", "right": "Mudar", "color": "#58A6FF", "bg": self.BG_DEST}]
        for i, q in enumerate(self.quick):
            text = self._expand(q)
            short = text if len(text) <= 28 else text[:27] + "…"
            items.append({"id": f"q{i}", "label": text, "sub": "Toque para enviar", "right": "Enviar",
                          "confirm": f"Enviar \"{short}\" para {name[:20]}?"})
        return {"tpl": "list", "items": items}

    @staticmethod
    def _reply_dest(m: dict) -> tuple[str, int | str]:
        """Para onde vai a resposta: a mesma conversa (o canal da mensagem ou o outro lado da direta)."""
        if m.get("direct"):
            return "dm", (m.get("to_id") if m.get("outgoing") else m.get("from_id"))
        key = m.get("key", "")
        return "ch", int(key[3:]) if key.startswith("ch:") and key[3:].isdigit() else 0

    def _dest_picker(self) -> dict:
        d = self.br.dash() or {}
        now = time.time()
        items = []
        for c in d.get("channels", []):
            cur = self.dest == ("ch", c["index"])
            items.append({"id": f"ch:{c['index']}", "label": f"#{c['name']}", "sub": f"Canal {c['index']}",
                          "right": "atual" if cur else "", "bg": self.BG_DEST if cur else None})
        # mensagem direta: quem já conversou comigo primeiro, depois os nós ativos
        dm = [m["from_id"] if not m["outgoing"] else m["to_id"] for m in d.get("messages", []) if m["direct"]]
        active = [n["id_string"] for n in d.get("nodes", [])
                  if n.get("last_heard") and now - n["last_heard"] < 7200]
        seen = []
        for nid in dm + active:
            if nid and nid not in seen:
                seen.append(nid)
        nodes = {n["id_string"]: n for n in d.get("nodes", [])}
        for nid in seen[:15]:
            n = nodes.get(nid, {})
            cur = self.dest == ("dm", nid)
            ago = fmt_ago(now - n["last_heard"]) if n.get("last_heard") else "?"
            items.append({"id": f"dm:{nid}", "label": f"{n.get('short_name') or '?'} · {n.get('long_name') or nid}",
                          "sub": f"Direta · {ago}" + (" · MQTT" if n.get("via_mqtt") else ""),
                          "right": "atual" if cur else "",
                          "bg": self.BG_DEST if cur else (self.BG_MQTT if n.get("via_mqtt") else self.BG_RF)})
        for it in items:
            if it.get("bg") is None:
                it.pop("bg")
        return {"id": "mesh_dest", "label": "Enviar para", "tpl": "list", "items": items,
                "owner": self.node["id"]}

    # ---- ações
    def on_input(self, text: str):
        """Texto escrito no teclado do cubo (✓): envia para o destino e volta à conversa."""
        text = text.strip()
        if not text:
            return None
        if len(text.encode()) > self.MAX_BYTES:
            return (f"Mensagem longa demais ({len(text.encode())} de {self.MAX_BYTES} bytes)", "err")
        res = self._send(text)
        if res[1] == "ok":
            return ("back", f"Enviada para {self._dest_name(self.br.dash() or {})}")
        return res

    def _send(self, text: str):
        kind, v = self.dest
        ok, err = (self.br.send(text, channel=v) if kind == "ch" else self.br.send(text, dest=v))
        return ("Enviada", "ok") if ok else (f"Falhou: {err}", "err")

    def on_button(self, btn_id: str):
        if btn_id in ("zin", "zout", "recenter", "unfollow", "mapinfo") or btn_id.startswith(("pan_", "pan:", "tap:", "follow:")):
            return self.map.on_button(btn_id)       # botões do mapa (e "Seguir no mapa" no detalhe do nó)
        if btn_id == "reply" and self._detail_msg:
            m = self._detail_msg
            return self._reply_screen(self._reply_dest(m), "resposta a " + ("mim" if m["outgoing"] else m["from"])[:12])
        if btn_id == "dm" and self._detail_node:
            return self._reply_screen(("dm", self._detail_node))
        if btn_id == "start" and self.start_cmd:
            spawn_detached(self.start_cmd, shell=True)
            return ("A iniciar o MeshDeckWeb...", "info")
        if btn_id == "sound":
            self.sound = not self.sound
            self._save_sound()
            return ("Som das mensagens " + ("ligado" if self.sound else "desligado"), "info")
        return None

    def on_tap(self, item_id: str):
        now = time.time()
        if item_id.startswith("conv:"):
            return self.open_conversation(item_id[5:])
        if item_id == "write" and self._conv_key:
            k = self._conv_key
            return self._reply_screen(("ch", int(k[3:])) if k.startswith("ch:") else ("dm", k[3:]))
        if item_id == "dest":
            return self._dest_picker()
        if item_id.startswith(("ch:", "dm:")):          # escolhido no seletor de destino
            kind, v = item_id.split(":", 1)
            self.dest = ("ch", int(v)) if kind == "ch" else ("dm", v)
            d = self.br.dash() or {}
            return ("back", f"Para {self._dest_name(d)}")
        if item_id.startswith("q") and item_id[1:].isdigit() and int(item_id[1:]) < len(self.quick):
            i = int(item_id[1:])
            text = self._expand(self.quick[i])
            res = self._send(text)
            if res[1] == "ok":
                self._sent[i] = (now, text)
                return ("back", f"Enviada para {self._dest_name(self.br.dash() or {})}")   # volta à mensagem
            return res
        if item_id in self._nodes:
            n = self._nodes[item_id]
            rows = [["ID", item_id], ["Nome", n.get("long_name") or "?"], ["Curto", n.get("short_name") or "?"]]
            if n.get("hw_model"):
                rows.append(["Hardware", n["hw_model"]])
            rows.append(["Ouvido", fmt_ago(now - n["last_heard"]) if n.get("last_heard") else "?"])
            rows.append(["Via", "MQTT" if n.get("via_mqtt") else "RF", "#B392F0" if n.get("via_mqtt") else "ok"])
            if n.get("snr") is not None:
                rows.append(["SNR", f"{n['snr']:.1f} dB"])
            if n.get("hops_away") is not None:
                rows.append(["Saltos", str(n["hops_away"])])
            if n.get("battery_level") is not None:
                rows.append(["Bateria", bat_text(n["battery_level"])])
            if n.get("voltage"):
                rows.append(["Tensão", f"{n['voltage']:.2f} V"])
            if n.get("latitude") is not None:
                rows += [["Lat", f"{n['latitude']:.5f}"], ["Lon", f"{n['longitude']:.5f}"]]
                pos = self.br.position()
                if pos:
                    rows.append(["Distância", f"{haversine_km(pos, (n['latitude'], n['longitude'])):.1f} km"])
            self._detail_node = item_id
            btns = [{"id": "dm", "label": "Mensagem direta", "color": "ok"}]
            if n.get("latitude") is not None:
                btns.append({"id": "unfollow", "label": "Deixar de seguir", "color": "#30363D"} if self.map.follow == item_id
                            else {"id": f"follow:{item_id}", "label": "Seguir no mapa", "color": "accent"})
            return {"id": f"node_{item_id}", "label": n.get("short_name") or item_id, "tpl": "kv", "rows": rows,
                    "buttons": btns, "owner": self.node["id"]}
        if item_id in self._msgs:
            return self.message_detail(self._msgs[item_id])
        return None

    def new_direct(self) -> list[dict]:
        """Mensagens diretas recebidas desde a última vez (as que existiam no arranque não contam)."""
        d = self.br.dash()
        if not d or not d.get("connected"):
            return []
        dms = [m for m in d.get("messages", []) if m.get("direct") and not m.get("outgoing")]
        keys = {(m.get("from_id"), m.get("time"), m.get("text")) for m in dms}
        if self._dm_seen is None:
            self._dm_seen = keys
            return []
        new = [m for m in dms if (m.get("from_id"), m.get("time"), m.get("text")) not in self._dm_seen]
        self._dm_seen |= keys
        return new

    def new_channel(self) -> list[dict]:
        """Mensagens de canal recebidas desde a última vez (as que existiam no arranque não contam)."""
        d = self.br.dash()
        if not d or not d.get("connected"):
            return []
        ms = [m for m in d.get("messages", []) if not m.get("direct") and not m.get("outgoing")]
        keys = {(m.get("from_id"), m.get("time"), m.get("text")) for m in ms}
        if self._ch_seen is None:
            self._ch_seen = keys
            return []
        new = [m for m in ms if (m.get("from_id"), m.get("time"), m.get("text")) not in self._ch_seen]
        self._ch_seen |= keys
        return new

    def sender_name(self, m: dict) -> str:
        return self._node_name(self.br.dash() or {}, m.get("from_id", "")) or m.get("from", "?")

    def message_detail(self, m: dict) -> dict:
        """Detalhe de uma mensagem, com o botão Responder."""
        now = time.time()
        who = "eu" if m["outgoing"] else f"{m['from']} ({m['from_id']})"
        where = m["channel"] or "mensagem direta"
        head = f"{who}\n{where} · {fmt_ago(now - m['time'])}"
        if m["outgoing"]:
            st = self.STATUS.get(m.get("status", ""), m.get("status", ""))
            if st:
                head += f" · {st}"
        else:
            d = self.br.dash() or {}
            head += " · MQTT" if self._msg_mqtt(d, m) else " · RF"
            if m.get("hops") is not None and not self._msg_mqtt(d, m):
                head += {0: " direto", 1: " 1 salto"}.get(m["hops"], f" {m['hops']} saltos")
        self._detail_msg = m
        return {"id": f"msg_{int(m.get('time', 0))}", "label": "Mensagem", "tpl": "text", "owner": self.node["id"],
                "text": f"{head}\n\n{m['text']}", "buttons": [{"id": "reply", "label": "Responder", "color": "ok"}]}


# ------------------------------------------------------------------ SDR: quem está a usar o RTL-SDR

SDR_USB_IDS = {("0bda", "2832"), ("0bda", "2838")}     # RTL2832U


def sdr_devices() -> list[str]:
    """Caminhos /dev/bus/usb/BBB/DDD dos RTL-SDR ligados."""
    out = []
    for dev in Path("/sys/bus/usb/devices").glob("*"):
        try:
            ids = ((dev / "idVendor").read_text().strip(), (dev / "idProduct").read_text().strip())
            if ids in SDR_USB_IDS:
                bus, num = int((dev / "busnum").read_text()), int((dev / "devnum").read_text())
                out.append(f"/dev/bus/usb/{bus:03d}/{num:03d}")
        except (OSError, ValueError):
            continue
    return out


def proc_name(pid: int) -> str:
    """Nome legível de um processo (para Python, o script: intercept.py em vez de python)."""
    try:
        args = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        args = [a.decode(errors="replace") for a in args if a]
        comm = Path(f"/proc/{pid}/comm").read_text().strip()
    except OSError:
        return str(pid)
    if comm.startswith("python") or comm in ("sudo",):
        script = next((os.path.basename(a) for a in args[1:] if not a.startswith("-")), comm)
        return script
    return comm


def sdr_users() -> dict[int, str]:
    """PID -> nome dos processos com o RTL-SDR aberto (sudo fuser, porque são de outros utilizadores)."""
    users: dict[int, str] = {}
    for dev in sdr_devices():
        try:
            r = subprocess.run(["sudo", "-n", "fuser", dev], capture_output=True, text=True, timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            continue
        for tok in r.stdout.split():
            if tok.isdigit():
                users[int(tok)] = proc_name(int(tok))
    return users


def unit_pid(unit: str) -> int:
    try:
        out = subprocess.run(["systemctl", "show", unit, "-p", "MainPID", "--value"],
                             capture_output=True, text=True, timeout=3).stdout.strip()
        return int(out or 0)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return 0


def sdr_unit(pid: int) -> str:
    """Serviço systemd do processo (system.slice/x.service), ou "" se não for de um serviço do sistema."""
    try:
        cg = Path(f"/proc/{pid}/cgroup").read_text()
    except OSError:
        return ""
    for part in cg.strip().split("/"):
        if part.endswith(".service") and "system.slice" in cg and not part.startswith("user@"):
            return part
    return ""


def proc_age(pid: int) -> float | None:
    """Segundos desde que o processo arrancou."""
    try:
        ticks = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19])
        up = float(Path("/proc/uptime").read_text().split()[0])
        return up - ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError):
        return None


def sdr_freq(pid: int, name: str) -> str:
    """Frequência em uso, quando se consegue saber."""
    low = name.lower()
    if low.startswith(("readsb", "dump1090")):
        return "1090 MHz (ADS-B)"
    if "ais" in low:
        return "161,975 / 162,025 MHz (AIS)"
    if low.startswith("gqrx"):
        try:   # controlo remoto do Gqrx (Ferramentas > Remote control), porta 7356
            with socket.create_connection(("127.0.0.1", 7356), timeout=0.5) as c:
                c.sendall(b"f\n")
                hz = int(c.recv(64).split()[0])
                return f"{hz / 1e6:.4f} MHz".replace(".", ",")
        except (OSError, ValueError, IndexError):
            return "? (ligue o Remote control do Gqrx)"
    try:
        args = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        args = [a.decode(errors="replace") for a in args if a]
    except OSError:
        args = []
    if "-f" in args[:-1]:
        v = args[args.index("-f") + 1]
        try:
            f = float(v.rstrip("MmKk")) * (1e6 if v[-1:] in "Mm" else 1e3 if v[-1:] in "Kk" else 1)
            return f"{f / 1e6:.3f} MHz".replace(".", ",")
        except ValueError:
            return v
    if low.startswith("rtl_tcp"):
        return "escolhida pelo cliente (rtl_tcp)"
    if low.startswith("rtl_433"):
        return "433,92 MHz (rtl_433)"
    return "?"


def sdr_info() -> dict:
    """Dongle ligado (nome, série) e a alimentação do SDR na placa AIO v2 (GPIO7)."""
    info = {"present": False, "name": "", "serial": "", "rail": None}
    for dev in Path("/sys/bus/usb/devices").glob("*"):
        try:
            ids = ((dev / "idVendor").read_text().strip(), (dev / "idProduct").read_text().strip())
        except OSError:
            continue
        if ids in SDR_USB_IDS:
            rd = lambda f: (dev / f).read_text().strip() if (dev / f).exists() else ""
            info.update(present=True, name=rd("product") or "RTL2832U", serial=rd("serial"))
            break
    try:
        out = subprocess.run(["pinctrl", "get", "7"], capture_output=True, text=True, timeout=2).stdout
        info["rail"] = True if " hi" in out else False if " lo" in out else None
    except (OSError, subprocess.TimeoutExpired):
        pass
    return info


class SdrProvider(Provider):
    """Monitor do RTL-SDR: se o dongle está ligado e alimentado, quem o usa, em que frequência e há quanto
    tempo, e o histórico recente. "Libertar SDR" pára o serviço (ou fecha o programa) que o tem aberto."""

    def __init__(self, node, app):
        super().__init__(node, app)
        self.users: dict[int, str] = {}
        self.info: dict = sdr_info()
        self.history: list[tuple[float, str]] = []
        self._prev: set[str] = set()
        threading.Thread(target=self._poll, daemon=True, name="sdr").start()

    def _poll(self) -> None:
        while True:
            try:
                self.info = sdr_info()
                self.users = sdr_users() if self.info["present"] else {}
                now = {n for n in self.users.values()}
                for n in sorted(now - self._prev):
                    self.history.insert(0, (time.time(), f"{n} abriu"))
                for n in sorted(self._prev - now):
                    self.history.insert(0, (time.time(), f"{n} libertou"))
                del self.history[8:]
                if now != self._prev:
                    self.app.events.put(("refresh", None))
                self._prev = now
            except Exception as e:
                log.debug("sdr: %s", e)
            time.sleep(4)

    def summary(self) -> str:
        if not self.info.get("present"):
            return "sem dongle" if self.info.get("rail") is not False else "desligado (AIO)"
        if not self.users:
            return "livre"
        pid, name = next(iter(self.users.items()))
        f = sdr_freq(pid, name).split(" (")[0]
        return f"{name} · {f}" if f != "?" else name

    def render(self, page: int = 0) -> dict:
        info, rows = self.info, []
        rail = {True: ("ligada", "ok"), False: ("desligada", "err"), None: ("?", "sub")}[info.get("rail")]
        rows.append(["Alimentação (AIO)", rail[0], rail[1]])
        if info.get("present"):
            rows.append(["Dongle", f"{info['name']}" + (f" · SN {info['serial'][-6:]}" if info.get("serial") else "")])
        else:
            rows.append(["Dongle", "não encontrado", "err"])
        btns = []
        if info.get("present") and not self.users:
            rows.append(["Estado", "livre para outros programas", "ok"])
        for pid, name in self.users.items():
            unit = sdr_unit(pid)
            rows.append(["Em uso por", f"{name} (PID {pid})" + (f" · {unit}" if unit else ""), "warn"])
            rows.append(["Frequência", sdr_freq(pid, name)])
            age = proc_age(pid)
            if age is not None:
                rows.append(["Há", f"{age:.0f} s" if age < 60 else fmt_dur(age)])
        for t, txt in self.history[:5]:
            rows.append([time.strftime("%H:%M", time.localtime(t)), txt, "sub"])
        if self.users:
            names = ", ".join(sorted(set(self.users.values())))[:40]
            btns.append({"id": "free", "label": "Libertar SDR", "color": "err",
                         "confirm": f"Fechar {names} e libertar o SDR?"})
        return {"tpl": "kv", "rows": rows, "buttons": btns}

    def _free(self) -> None:
        stopped = set()
        for pid, name in list(self.users.items()):
            unit = sdr_unit(pid)
            if unit:
                if unit not in stopped:
                    subprocess.run(["sudo", "-n", "systemctl", "stop", unit], capture_output=True, timeout=30)
                    stopped.add(unit)
            else:
                subprocess.run(["sudo", "-n", "kill", str(pid)], capture_output=True, timeout=5)
        # quem ligou o ADS-B/AIS pelo DashDeck já não tem de o desligar ao sair
        for prov in self.app.providers.values():
            if isinstance(prov, TargetMapProvider) and prov.unit in stopped:
                prov.started_here = False
        time.sleep(1.5)
        self.users = sdr_users()
        ok = not self.users
        self.app.events.put(("toast", ("SDR livre" if ok else "O SDR continua em uso", "ok" if ok else "err")))
        self.app.events.put(("refresh", None))

    def on_button(self, btn_id: str):
        if btn_id == "free" and self.users:
            threading.Thread(target=self._free, daemon=True).start()
            return ("A libertar o SDR...", "info")
        return None


# ------------------------------------------------------------------ trajetos

class Tracker:
    """Posições por alvo para desenhar o trajeto: id -> [(t, lat, lon)], do mais antigo para o mais novo."""

    def __init__(self, max_age: float = 3600, max_pts: int = 600):
        self.max_age, self.max_pts = max_age, max_pts
        self.tracks: dict[str, list[tuple[float, float, float]]] = {}
        self.lock = threading.Lock()

    def add(self, tid: str, lat: float, lon: float, t: float | None = None) -> None:
        t = time.time() if t is None else t
        with self.lock:
            tr = self.tracks.setdefault(tid, [])
            if tr:
                lt, la, lo = tr[-1]
                if abs(la - lat) < 2e-4 and abs(lo - lon) < 2e-4 and t - lt < 60:
                    return          # parado (menos de ~20 m): não acumula pontos repetidos
            tr.append((t, lat, lon))
            if len(tr) > self.max_pts:
                del tr[: len(tr) - self.max_pts]

    def prune(self) -> None:
        cut = time.time() - self.max_age
        with self.lock:
            for tid in list(self.tracks):
                tr = [p for p in self.tracks[tid] if p[0] >= cut]
                if tr:
                    self.tracks[tid] = tr
                else:
                    del self.tracks[tid]

    def get(self, tid: str) -> list[tuple[float, float]]:
        with self.lock:
            return [(la, lo) for _, la, lo in self.tracks.get(tid, ())]

    def last(self, tid: str) -> tuple[float, float, float] | None:
        with self.lock:
            tr = self.tracks.get(tid)
            return tr[-1] if tr else None


B64URL = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"


def enc_px(x: float, y: float) -> str:
    """Um ponto do trajeto para o firmware: 2 caracteres por coordenada, valor px+1024."""
    out = ""
    for v in (x, y):
        v = max(0, min(4095, round(v) + 1024))
        out += B64URL[v >> 6] + B64URL[v & 63]
    return out


def dim(color: str, k: float = 0.55, bg=(0x0B, 0x0F, 0x14)) -> str:
    """Mistura a cor com o fundo (trajetos dos alvos não seguidos ficam mais discretos)."""
    c = color.lstrip("#")
    r, g, b = int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
    return "#%02X%02X%02X" % tuple(round(v * k + w * (1 - k)) for v, w in zip((r, g, b), bg))


# ------------------------------------------------------------------ mapa de alvos (ADS-B, AIS)

class TargetMapProvider(Provider):
    """Base do ADS-B e do AIS: serviço no SDR, lista, detalhe e mapa com trajetos e alvo seguido.

    A subclasse define load() (preenche self.targets e devolve True se há dados), station(),
    track(tid), target_row(t), target_detail(t), color(t), e os textos (NOUN, UNIT_DEFAULT...).
    Cada alvo é um dict com "id", "name", "lat", "lon", "heading" e os campos originais em "raw".
    """
    NOUN, NOUN_PL = "alvo", "alvos"
    UNIT_DEFAULT = ""
    ZMIN, ZMAX, FOLLOW_ZOOM, IDLE_ZOOM = 3, 15, 11, 9
    NICE = [0.25, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500]   # passos dos anéis (nm)
    TRACK_BUDGET = 2800        # caracteres de trajetos por tela (a linha JSON tem até 8 KB)
    LEGEND = ""
    CTRL_PAGE, LIST_PAGE = 0, 1   # páginas: Controlo (ligar/desligar, resumo) · Lista · Mapa
    MAP_PAGE = 2               # página do mapa (o "Seguir no mapa" abre-a)
    UNIT, UNIT_PER_NM = "nm", 1.0   # unidade dos anéis e distâncias (o Meshtastic usa km)
    STATION_LABEL = "receptor"

    def __init__(self, node, app):
        super().__init__(node, app)
        self.unit = node.get("unit", self.UNIT_DEFAULT)
        self.group = node.get("group", "sdr")
        self.targets: list[dict] = []
        self.zoom: int | None = None        # None = automático
        self.follow: str | None = None      # id do alvo seguido no mapa
        self._view: tuple[float, float, int] | None = None   # centro fixo enquanto segue
        self._pan: tuple[float, float] | None = None          # centro escolhido com as setas
        self._last_center: tuple[float, float, int, int, int] | None = None
        self._map = None
        self._prefetched = None
        self._eff_zoom = self.IDLE_ZOOM
        self._active = (0.0, False)
        self.started_here = False   # o DashDeck ligou o serviço (e desliga-o ao sair da tela)
        self.info = False           # mapa: dois toques mostram os dados em vez do mapa
        self._hit: list = []        # (x, y, id) dos alvos desenhados no último mapa

    # ---- serviço
    def active(self) -> bool:
        t, v = self._active
        if time.monotonic() - t > 3:        # systemctl a cada refresh seria caro
            self._active = (time.monotonic(), unit_active(self.unit))
        return self._active[1]

    def _foreign_users(self) -> dict[int, str]:
        """Processos com o SDR que não são serviços do grupo (esses o service_action já pára)."""
        own = {unit_pid(u) for u in self.app.service_groups().get(self.group, [])} - {0}
        # processos de um serviço do utilizador (ex.: o receptor das Sondas) aparecem com o nome dele
        return {p: (user_unit(p).removesuffix(".service") or n) for p, n in sdr_users().items() if p not in own}

    def _start_confirm(self) -> str:
        t, v = getattr(self, "_conf_cache", (0.0, ""))
        if time.monotonic() - t < 4:
            return v
        v = self._start_confirm_now()
        self._conf_cache = (time.monotonic(), v)
        return v

    def _start_confirm_now(self) -> str:
        users = self._foreign_users()
        busy = [u for u in self.app.service_groups().get(self.group, []) if u != self.unit and unit_active(u)]
        names = sorted(set(users.values()) | set(busy))
        return f"O SDR está em uso por {', '.join(names)[:40]}. Fechar e ligar {self.unit}?" if names else ""

    def _start(self) -> None:
        for pid, name in self._foreign_users().items():
            self.app.events.put(("toast", (f"Fechando {name}", "warn")))
            uu = user_unit(pid)
            if uu:   # serviço do utilizador (receptor das Sondas): pára-o pelo systemd
                subprocess.run(["systemctl", "--user", "stop", uu], capture_output=True, timeout=15)
            else:
                subprocess.run(["sudo", "-n", "kill", str(pid)], capture_output=True, timeout=5)
        if self._foreign_users():
            time.sleep(1.5)
        self.app.service_action("start", self.unit, self.group)
        self._active = (0.0, False)
        self.started_here = True

    def _stop(self) -> None:
        self.app.service_action("stop", self.unit)
        self._active = (0.0, False)
        self.started_here = False

    def _varanda_holds(self) -> bool:
        """A varanda do Romeu está aberta no cubo: o receptor continua (ela mostra o que ele recebe); desliga-se quando
        ela fechar (deck.py chama on_leave outra vez)."""
        dev = getattr(getattr(self.app, "deck_session", None), "dev", None)
        if dev is not None and getattr(dev, "var_open", False):
            self.defer_leave = True
            return True
        self.defer_leave = False
        return False

    def on_leave(self) -> None:
        """Saiu-se da tela (e dos detalhes): se foi o DashDeck a ligar o serviço, desliga-o para o SDR
        ficar livre para outros programas. keep_running = true no config mantém-no ligado."""
        if not self.started_here or self.node.get("keep_running", False):
            return
        if self._varanda_holds():
            return
        self.started_here = False

        def stop():
            self.app.service_action("stop", self.unit)
            self._active = (0.0, False)
            self.app.events.put(("toast", (f"{self.node.get('label', self.unit)} desligado: SDR livre", "ok")))
        threading.Thread(target=stop, daemon=True).start()

    def svc_item(self) -> dict:
        """Primeiro card da lista: estado do serviço; tocar liga ou desliga."""
        if self.active():
            return {"id": "svc", "label": f"{self.unit} ligado", "sub": "Toque para desligar e libertar o SDR",
                    "right": "Desligar", "color": "#3FB950", "bg": "#16271F",
                    "confirm": f"Desligar {self.unit}? O SDR fica livre."}
        it = {"id": "svc", "label": f"{self.unit} desligado", "sub": "Toque para ligar (usa o SDR)",
              "right": "Ligar", "color": "#8B98A5", "bg": "#2A1F16"}
        conf = self._start_confirm()
        if conf:
            it["confirm"] = conf
        return it

    # ---- a definir pelas subclasses
    def load(self) -> bool:
        return False

    def station(self) -> tuple[float, float] | None:
        return None

    def track(self, tid: str) -> list[tuple[float, float]]:
        return []

    def color(self, t: dict) -> str:
        return "#E6EDF3"

    def list_item(self, t: dict) -> dict:
        return {"id": t["id"], "label": t["name"]}

    def detail_rows(self, t: dict) -> list:
        return []

    def shape(self, t: dict) -> str | None:
        """Ícone do ponto no mapa ("plane", "ship", "balloon"); None = ponto redondo."""
        return None

    def tag_lines(self, t: dict) -> list[str]:
        """Linhas da etiqueta do alvo seguido no mapa (a 1.ª na cor do alvo); [] = só o nome."""
        return []

    def follow_rows(self, t: dict) -> list:
        return []

    # ---- comuns
    def find(self, tid: str | None) -> dict | None:
        return next((t for t in self.targets if t["id"] == tid), None) if tid else None

    def pages(self) -> int:
        return 3

    def summary(self) -> str:
        if not self.load():
            return f"{self.unit} parado" if not self.active() else "sem dados"
        pos = sum(1 for t in self.targets if t.get("lat") is not None)
        return f"{len(self.targets)} {self.NOUN_PL} · {pos} no mapa"

    def _tiles(self):
        if self.node.get("map", True) is False:
            return None
        if self._map is None:
            self._map = maptiles.TileMap(self.node.get("map_style", maptiles.DEFAULT_STYLE),
                                         url=self.node.get("map_url"),
                                         on_ready=lambda: self.app.events.put(("refresh", None)))
        return self._map

    def _center(self, with_pos: list[dict]) -> tuple[tuple[float, float] | None, str]:
        st = self.station()
        if st:
            return st, self.STATION_LABEL
        p = gps_position(self.app)
        if p:
            return p, "GPS"
        if with_pos:
            return (sum(t["lat"] for t in with_pos) / len(with_pos),
                    sum(t["lon"] for t in with_pos) / len(with_pos)), "média"
        return None, "?"

    def render(self, page: int = 0) -> dict:
        label = self.node.get("label", self.NOUN_PL)
        if page == self.MAP_PAGE:
            return {"title": f"{label} · Mapa", **self.render_map()}
        if page == self.LIST_PAGE:
            out = self.render_list()
            return {"title": f"{label} · Lista ({len(self.targets)})" if self.targets else f"{label} · Lista", **out}
        return {"title": label, **self.render_ctrl()}

    def ctrl_items(self) -> list[dict]:
        """Cartões da página Controlo (a subclasse pode acrescentar, ex.: o monitor do ADS-B)."""
        return [self.svc_item()]

    def render_ctrl(self) -> dict:
        """Página Controlo: ligar/desligar o serviço, o alvo seguido e o resumo (toque abre a lista ou o mapa)."""
        has = self.load()
        items = self.ctrl_items()
        t = self.find(self.follow)
        if t:
            items.append({"id": "unfollow", "label": f"Seguindo {t['name']}", "sub": "Toque para deixar de seguir",
                          "right": "Soltar", "color": "#58A6FF", "bg": "#172638"})
        if has:
            pos = sum(1 for x in self.targets if x.get("lat") is not None)
            items.append({"id": "go_list", "label": f"{len(self.targets)} {self.NOUN_PL if len(self.targets) != 1 else self.NOUN}",
                          "sub": "Toque para ver a lista (ou deslize)", "right": "Lista", "color": "#E6EDF3"})
            items.append({"id": "go_map", "label": f"{pos} com posição", "sub": "Toque para ver o mapa",
                          "right": "Mapa", "color": "#E6EDF3"})
        elif self.active():
            items.append({"id": "wait", "label": "Sem dados", "sub": f"A aguardar o {self.unit}...", "color": "#8B98A5"})
        return {"tpl": "list", "items": items}

    def render_list(self) -> dict:
        has = self.load()
        items = [self.list_item(t) for t in self.targets[:40]]
        if has:
            empty = f"Nenhum {self.NOUN} recebido por agora"
        elif self.active():
            empty = f"Sem dados. A aguardar o {self.unit}..."
        else:
            empty = f"{self.unit} desligado. Ligue-o na página anterior (deslize para a direita)."
        return {"tpl": "list", "items": items, "empty": empty}

    def _goto(self, page: int):
        self.app.page[self.node["id"]] = page
        self.app.show()
        return None

    def render_map(self) -> dict:
        return self.map_view(self.build_map())

    def map_view(self, out: dict) -> dict:
        """Mapa arrastável a toda a área: os dados (rows) só aparecem com dois toques (vista "mapinfo"),
        e Centrar/Soltar passam a botões por cima do mapa."""
        if out.get("tpl") != "plot":
            return out
        plot = out["plot"]
        btns = out.get("buttons", [])
        overlay = [b for b in btns if b["id"] in ("recenter", "unfollow")]
        if self.info and plot.get("ctrl"):
            rows = out.get("rows", [])
            return {"tpl": "kv", "rows": rows,
                    "buttons": [{"id": "mapinfo", "label": "Ver mapa", "color": "#1F6FEB"}] + overlay}
        if plot.get("ctrl"):
            plot["drag"] = True
            pos = iter(("bl", "br"))
            plot["ctrl"] += [[b["id"], next(pos), b["label"]] for b in overlay[:2]]
            out["buttons"] = [b for b in btns if b not in overlay]
            out.pop("rows", None)
        return out

    def map_tap(self, xy: str):
        """Um toque no mapa: no ícone de um alvo passa a segui-lo; no alvo já seguido abre o detalhe."""
        try:
            x, y = (int(v) for v in xy.split(","))
        except ValueError:
            return None
        near = [(math.hypot(px - x, py - y), tid) for px, py, tid in self._hit]
        near = [n for n in near if n[0] <= 18]
        if not near:
            return None
        tid = min(near)[1]
        t = self.find(tid)
        name = t["name"] if t else tid
        if tid == self.follow:
            try:
                return self.on_tap(tid)
            except (AttributeError, KeyError):
                return (f"Seguindo {name}", "info")
        self.follow, self._view, self._pan = tid, None, None
        return (f"Seguindo {name}", "info")

    def build_map(self) -> dict:
        W, H = self.app.map_area()
        if W < H:
            H = min(H, 220)
        plot = {"w": W, "h": H, "center": True, "cross": False, "pts": []}
        out = {"tpl": "plot", "plot": plot, "buttons": []}
        if not self.load():
            return self.no_data(out, plot)
        return self._render_map(W, H, plot, out)

    def no_data(self, out: dict, plot: dict) -> dict:
        """Mapa sem dados: o estado do serviço e o botão para o ligar ou desligar."""
        plot["msg"] = f"Sem dados\n{self.unit} {'a arrancar...' if self.active() else 'desligado'}"
        plot["h"] = min(plot["h"], self.app.canvas_area()[1])   # o botão por baixo cabe sem rolar
        if self.active():
            out["buttons"] = [{"id": "stop", "label": f"Desligar {self.unit}", "color": "err",
                               "confirm": f"Desligar {self.unit}? O SDR fica livre."}]
        else:
            b = {"id": "start", "label": f"Ligar {self.unit}", "color": "ok"}
            conf = self._start_confirm()
            if conf:
                b["confirm"] = conf
            out["buttons"] = [b]
        return out

    def _render_map(self, W: int, H: int, plot: dict, out: dict) -> dict:
        with_pos = [t for t in self.targets if t.get("lat") is not None and t.get("lon") is not None]
        ft = self.find(self.follow)
        fpos = None
        if self.follow:
            if ft and ft.get("lat") is not None:
                fpos = (ft["lat"], ft["lon"])
            else:
                last = self.track(self.follow)
                fpos = last[-1] if last else None

        if self._pan:                           # deslocado com as setas: centro e zoom fixos
            self._view = None
            lat0, lon0 = self._pan
            z = self.zoom if self.zoom is not None else self._eff_zoom
            src = "manual"
        elif fpos:
            z = self.zoom if self.zoom is not None else self.FOLLOW_ZOOM
            # o mapa só se move quando o alvo se afasta do centro: evita refazer o fundo a cada refresh
            if self._view and self._view[2] == z:
                vx, vy = maptiles.world_px(self._view[0], self._view[1], z)
                fx, fy = maptiles.world_px(fpos[0], fpos[1], z)
                if abs(fx - vx) > W * 0.3 or abs(fy - vy) > H * 0.3:
                    self._view = None
            if not self._view or self._view[2] != z:
                self._view = (round(fpos[0], 4), round(fpos[1], 4), z)
            lat0, lon0, src = self._view[0], self._view[1], "alvo"
        else:
            self._view = None
            center, src = self._center(with_pos)
            if not center:
                plot["msg"] = f"Nenhum {self.NOUN} com posição"
                out["rows"] = [[self.NOUN_PL.capitalize(), str(len(self.targets))]]
                return out
            nd = 2 if src == "média" else 3     # centro arredondado: não refaz o mapa a cada variação
            lat0, lon0 = round(center[0], nd), round(center[1], nd)
            z = self.zoom
            if z is None and not with_pos:
                z = self.IDLE_ZOOM
            if z is None:                       # maior zoom em que todos cabem
                z = self.ZMIN
                for zz in range(self.ZMAX, self.ZMIN - 1, -1):
                    cx, cy = maptiles.world_px(lat0, lon0, zz)
                    if all(abs(maptiles.world_px(t["lat"], t["lon"], zz)[0] - cx) < W / 2 - 6 and
                           abs(maptiles.world_px(t["lat"], t["lon"], zz)[1] - cy) < H / 2 - 6 for t in with_pos):
                        z = zz
                        break
        self._eff_zoom = z
        self._last_center = (lat0, lon0, z, W, H)
        # zoom nos cantos de cima, setas no meio de cada borda
        plot["ctrl"] = [["zout", "tl", "\u2212"], ["zin", "tr", "+"]]   # deslocar: arrastar o mapa com o dedo
        cx, cy = maptiles.world_px(lat0, lon0, z)
        ppn = maptiles.px_per_nm(lat0, z) / self.UNIT_PER_NM   # píxeis por unidade (nm ou km)

        def to_px(lat, lon):
            x, y = maptiles.world_px(lat, lon, z)
            return x - cx + W / 2, y - cy + H / 2

        half_nm = min(W, H) / 2 / ppn
        step = max([n for n in self.NICE if 2 * n <= half_nm] or [self.NICE[0]])
        if not fpos or self._pan:
            plot.update(rings=[round(step * ppn), round(2 * step * ppn)], rlabels=[f"{step:g}", f"{2 * step:g}{self.UNIT}"])
        else:
            plot["center"] = False

        tiles = self._tiles()
        map_state = "desligado"
        if tiles:
            if self._prefetched != (lat0, lon0, z, W, H):
                self._prefetched = (lat0, lon0, z, W, H)
                tiles.prefetch(lat0, lon0, [zz for zz in (z - 1, z + 1) if self.ZMIN <= zz <= self.ZMAX], W, H)
            bg = tiles.render(lat0, lon0, z, W, H)
            if bg:
                plot["bg"] = bg[0]
                out["_bg"] = (bg[0], W, H, bg[1], bg[2])
                map_state = tiles.credit
            else:
                map_state = "a carregar..." if tiles.online else "offline, sem cache"

        # pontos: os mais próximos do centro por cima; o seguido por último
        dist = []
        for t in with_pos:
            px, py = to_px(t["lat"], t["lon"])
            dist.append((math.hypot(px - W / 2, py - H / 2) / ppn, t, px, py))
        dist.sort(key=lambda d: (d[1]["id"] == self.follow, -d[0]))
        hidden = 0
        shown = []
        self._hit = []          # posições no canvas, para um toque no ícone escolher o alvo
        for d, t, px, py in dist:
            if not (-4 <= px < W + 4 and -4 <= py < H + 4):
                hidden += 1
                continue
            shown.append(t)
            self._hit.append((px, py, t["id"]))
            hd = t.get("heading")
            followed = t["id"] == self.follow
            tag = self.tag_lines(t) if followed else []
            label = t["name"][:8].strip() if not tag and (followed or t.get("label", True)) else ""
            pt = [round(px), round(py), self.color(t), label, round(hd) if isinstance(hd, (int, float)) else None, 1]
            shape = self.shape(t)
            if shape:
                pt.append(shape)
            plot["pts"].append(pt)
            if tag:
                plot["tag"] = [round(px), round(py), self.color(t), "\n".join(x for x in tag if x)[:150]]
        plot["pts"] = plot["pts"][-80:]

        # trajetos: o seguido primeiro (mais longo e grosso), depois os outros visíveis
        tracks, budget = [], self.TRACK_BUDGET
        order = ([self.follow] if self.follow else []) + [t["id"] for t in shown if t["id"] != self.follow]
        for tid in order:
            pts = self.track(tid)
            t = self.find(tid)
            if t and t.get("lat") is not None:
                pts = pts + [(t["lat"], t["lon"])]
            if len(pts) < 2:
                continue
            followed = tid == self.follow
            keep, lx, ly = [], None, None
            for la, lo in reversed(pts):            # do mais novo para o mais antigo
                x, y = to_px(la, lo)
                if lx is None or abs(x - lx) + abs(y - ly) >= 3:
                    keep.append(enc_px(x, y))
                    lx, ly = x, y
                if len(keep) >= (150 if followed else 30):
                    break
            if len(keep) < 2:
                continue
            s = "".join(reversed(keep))
            if len(s) > budget:
                if followed:
                    s = s[-(budget // 4) * 4:]
                else:
                    break
            budget -= len(s)
            col = self.color(t) if t else "#8B98A5"
            tracks.append([col if followed else dim(col), 2 if followed else 1, s])
        if tracks:
            plot["tracks"] = tracks

        rows = []
        if self.follow:
            name = ft["name"] if ft else self.follow
            rows.append(["Seguindo", name, "accent"])
            if ft:
                rows += self.follow_rows(ft)
            else:
                rows.append(["Estado", "sem sinal" if fpos else "sem posição", "warn"])
        rings = not fpos or self._pan
        rows.append(["Zoom", f"{z}" + (" (auto)" if self.zoom is None and not fpos and not self._pan else "")
                     + (f" · anel {step:g} {self.UNIT}" if rings else "")])
        if not fpos or self._pan:
            rows.append(["Centro", src, "warn" if src == "média" else None])
        rows.append(["No mapa", f"{len(plot['pts'])} de {len(self.targets)}"])
        if hidden:
            rows.append(["Fora do mapa", str(hidden), "sub"])
        if dist and not self.follow:
            d, t, *_ = min(dist, key=lambda x: x[0])
            rows.append(["Mais próximo", f"{t['name']} {d:.1f} {self.UNIT}"])
        if self.LEGEND:
            rows.append(["Cores", self.LEGEND, "sub"])
        rows.append(["Mapa", map_state, "sub"])
        out["rows"] = [r if r[-1] is not None else r[:-1] for r in rows]
        if self._pan:
            out["buttons"].append({"id": "recenter", "label": "Centrar", "color": "#30363D"})
        if self.follow:
            out["buttons"].append({"id": "unfollow", "label": "Soltar", "color": "#30363D"})
        return out

    def on_tap(self, item_id: str):
        if item_id == "svc":
            if self.active():
                self.app.run_bg(self._stop)
                return (f"Desligando {self.unit}...", "info")
            self.app.run_bg(self._start)
            return (f"Ligando {self.unit}...", "info")
        if item_id == "unfollow":
            return self.on_button("unfollow")
        if item_id == "go_list":
            return self._goto(self.LIST_PAGE)
        if item_id == "go_map":
            return self._goto(self.MAP_PAGE)
        if item_id == "wait":
            return None
        t = self.find(item_id)
        if not t:
            return None
        following = self.follow == t["id"]
        return {"id": f"tg_{t['id']}", "label": t["name"], "tpl": "kv", "rows": self.detail_rows(t),
                "owner": self.node["id"],
                "buttons": [{"id": "unfollow", "label": "Deixar de seguir", "color": "#30363D"} if following else
                            {"id": f"follow:{t['id']}", "label": "Seguir no mapa", "color": "accent"}]}

    def on_button(self, btn_id: str):
        if btn_id == "start":
            self.app.run_bg(self._start)
            return (f"Ligando {self.unit}...", "info")
        if btn_id == "stop":
            self.app.run_bg(self._stop)
            return (f"Desligando {self.unit}...", "info")
        if btn_id.startswith("follow:"):
            self.follow = btn_id.split(":", 1)[1]
            self.zoom, self._view, self._pan = None, None, None
            self.app.page[self.node["id"]] = self.MAP_PAGE   # abre o mapa
            t = self.find(self.follow)
            return ("back", f"Seguindo {t['name'] if t else self.follow}")
        if btn_id == "recenter":
            self._pan, self.zoom = None, None
            return ("Mapa centrado", "info")
        if btn_id == "mapinfo":
            self.info = not self.info
            return None
        if btn_id.startswith("tap:"):
            return self.map_tap(btn_id[4:])
        if btn_id.startswith("pan:") and self._last_center:
            try:
                dx, dy = (int(v) for v in btn_id[4:].split(","))
            except ValueError:
                return None
            lat0, lon0, z, W, H = self._last_center
            x, y = maptiles.world_px(lat0, lon0, z)
            lat, lon = maptiles.latlon(x - dx, y - dy, z)    # o conteúdo segue o dedo
            self._pan = (round(lat, 5), round(lon, 5))
            if self.zoom is None:
                self.zoom = z
            return None
        if btn_id.startswith("pan_") and self._last_center:
            lat0, lon0, z, W, H = self._last_center
            x, y = maptiles.world_px(lat0, lon0, z)
            dx, dy = {"pan_l": (-W / 3, 0), "pan_r": (W / 3, 0), "pan_u": (0, -H / 3), "pan_d": (0, H / 3)}[btn_id]
            lat, lon = maptiles.latlon(x + dx, y + dy, z)
            self._pan = (round(lat, 5), round(lon, 5))
            if self.zoom is None:
                self.zoom = z
            return None
        if btn_id == "unfollow":
            self.follow, self._view, self._pan = None, None, None
            return ("back", "Mapa livre") if self.app.node().get("type") == "detail" else ("Mapa livre", "info")
        if btn_id in ("zin", "zout"):
            cur = self.zoom if self.zoom is not None else self._eff_zoom
            nxt = cur + (1 if btn_id == "zin" else -1)
            if not self.ZMIN <= nxt <= self.ZMAX:
                if self._pan:               # com o mapa deslocado não há zoom automático
                    return (f"Zoom {'máximo' if nxt > self.ZMAX else 'mínimo'}", "info")
                self.zoom = None
                return ("Zoom automático", "info")
            self.zoom = nxt
            return (f"Zoom {nxt}", "info")
        return None


def _fmt_rows(raw: dict, spec) -> list:
    rows = []
    for key, label, fmt in spec:
        v = raw.get(key)
        if v is None or v == "":
            continue
        try:
            rows.append([label, fmt.format(v).strip()])
        except (ValueError, TypeError):
            rows.append([label, str(v)])
    return rows


class AdsbProvider(TargetMapProvider):
    NOUN, NOUN_PL = "aeronave", "aeronaves"
    UNIT_DEFAULT = "readsb"
    FOLLOW_ZOOM = 10
    LEGEND = "verde <3 km · azul <7,6 km · roxo acima"
    PATHS = ["/run/readsb/aircraft.json", "/run/dump1090-mutability/aircraft.json",
             "/run/dump1090-fa/aircraft.json", "/run/dump1090/aircraft.json"]

    def __init__(self, node, app):
        super().__init__(node, app)
        self.paths = [node["json"]] if node.get("json") else self.PATHS
        self.receiver: tuple[float, float] | None = None
        self.tracker = Tracker(max_age=float(node.get("track_minutes", 30)) * 60)
        self.routes = routes.Routes(enabled=bool(node.get("routes", True)))   # origem e destino (adsbdb/hexdb)
        self._loaded = (0.0, False)
        # Monitor de emergências: o readsb fica ligado fora da tela e o dashd avisa em qualquer tela
        # quando um avião transmite 7500/7600/7700. Gravado em ~/.config/dashd/state.json.
        self.monitor = bool(node.get("squawk_alert", True)) and bool(app.load_state().get("adsb_monitor"))
        self.monitor_since = time.monotonic()
        threading.Thread(target=self._poll, daemon=True).start()

    def set_monitor(self, on: bool, why: str = "") -> None:
        self.monitor = on
        self.monitor_since = time.monotonic()
        self.app.save_state(adsb_monitor=on)
        log.info("monitor de emergências %s%s", "ligado" if on else "desligado", f" ({why})" if why else "")
        self.app.send_header()

    def mon_item(self) -> dict:
        """Segundo card: monitor de emergências (o readsb fica ligado em qualquer tela)."""
        if self.monitor:
            return {"id": "mon", "label": "Monitor de emergências ligado",
                    "sub": "Avisa em qualquer tela (7500, 7600, 7700). Toque para desligar",
                    "right": "Desligar", "color": "#F0883E", "bg": "#2D1E10"}
        it = {"id": "mon", "label": "Monitor de emergências",
              "sub": "Liga o ADS-B e avisa em qualquer tela, mesmo fora daqui",
              "right": "Ligar", "color": "#8B98A5", "bg": "#1C2128"}
        conf = "" if self.active() else self._start_confirm()
        it["confirm"] = conf or "Ligar o monitor? O SDR fica ocupado pelo ADS-B até o desligar."
        return it

    def ctrl_items(self) -> list[dict]:
        items = super().ctrl_items()
        if self.node.get("squawk_alert", True):
            items.append(self.mon_item())
        return items

    def on_leave(self) -> None:
        if self.monitor:   # o monitor mantém o readsb ligado
            self.started_here = False
            return
        super().on_leave()

    def on_tap(self, item_id: str):
        if item_id == "mon":
            if self.monitor:
                self.set_monitor(False, "pelo utilizador")
                if self.active():
                    self.started_here = True   # desliga-se ao sair da tela, como um arranque normal
                return ("Monitor desligado (o ADS-B desliga-se ao sair desta tela)", "info")
            if not self.active():
                self.app.run_bg(self._start)
            self.set_monitor(True)
            return ("Monitor de emergências ligado", "ok")
        if item_id == "svc" and self.active() and self.monitor:
            self.set_monitor(False, "ADS-B desligado")
        return super().on_tap(item_id)

    def on_button(self, btn_id: str):
        if btn_id == "stop" and self.monitor:
            self.set_monitor(False, "ADS-B desligado")
        return super().on_button(btn_id)

    def _poll(self) -> None:
        """Acumula os trajetos mesmo com a tela fechada (o readsb só dá a posição atual)."""
        n = 0
        while True:
            try:
                self.load(force=True)
                n += 1
                if n % 30 == 0:
                    self.tracker.prune()
            except Exception as e:
                log.debug("adsb poll: %s", e)
            time.sleep(2)

    def _read_receiver(self, path: str) -> tuple[float, float] | None:
        try:
            with open(os.path.join(os.path.dirname(path), "receiver.json")) as f:
                r = json.load(f)
            if r.get("lat") is not None and r.get("lon") is not None and (r["lat"] or r["lon"]):
                return float(r["lat"]), float(r["lon"])
        except (OSError, json.JSONDecodeError, ValueError, TypeError):
            pass
        return None

    def load(self, force: bool = False) -> bool:
        t, ok = self._loaded
        if not force and time.monotonic() - t < 1:
            return ok
        for p in self.paths:
            try:
                st = os.stat(p)
                if time.time() - st.st_mtime > 60:
                    continue
                with open(p) as f:
                    data = json.load(f)
            except (OSError, json.JSONDecodeError):
                continue
            now = data.get("now", time.time())
            out = []
            for a in data.get("aircraft", []):
                if a.get("seen", 999) >= 60:
                    continue
                hexid = a.get("hex", "")
                name = (a.get("flight") or "").strip() or hexid.upper()
                trk = a.get("track")
                tg = {"id": hexid, "name": name, "lat": a.get("lat"), "lon": a.get("lon"),
                      "heading": trk, "label": bool((a.get("flight") or "").strip()), "raw": a}
                if tg["lat"] is not None and a.get("seen_pos", 0) < 30:
                    self.tracker.add(hexid, tg["lat"], tg["lon"], now - a.get("seen_pos", 0))
                if tg["label"]:
                    self.routes.want(name)
                out.append(tg)
            out.sort(key=lambda t: (t["lat"] is None, t["raw"].get("seen", 999)))
            self.targets = out
            self.receiver = self._read_receiver(p)
            self._loaded = (time.monotonic(), True)
            return True
        self.targets = []
        self._loaded = (time.monotonic(), False)
        return False

    def station(self):
        return self.receiver

    def track(self, tid):
        return self.tracker.get(tid)

    def color(self, t):
        a = t["raw"]
        if a.get("squawk") in ("7500", "7600", "7700"):
            return "#F85149"
        alt = a.get("alt_baro", a.get("altitude"))
        if alt == "ground":
            return "#8B98A5"
        if not isinstance(alt, (int, float)):
            return "#E6EDF3"
        return "#3FB950" if alt < 10000 else ("#58A6FF" if alt < 25000 else "#D2A8FF")

    @staticmethod
    def _alt(a: dict) -> str:
        alt = a.get("alt_baro", a.get("altitude"))
        return "solo" if alt == "ground" else (metres(alt) if isinstance(alt, (int, float)) else "")

    def list_item(self, t):
        a = t["raw"]
        gs = a.get("gs", a.get("speed"))
        sub = " · ".join(x for x in [self._alt(a), kmh(gs) if isinstance(gs, (int, float)) else ""] if x)
        emerg = a.get("squawk") in ("7500", "7600", "7700")
        rt = self.routes.short(t["name"]) if t["label"] else ""
        return {"id": t["id"], "label": f"{t['name']}  {rt}" if rt else t["name"], "sub": sub,
                "right": a.get("squawk", ""),
                "color": "#F85149" if emerg else ("#58A6FF" if t["id"] == self.follow else
                                                 "#E6EDF3" if t["lat"] is not None else "#8B98A5")}

    def shape(self, t):
        return "plane"

    def tag_lines(self, t):
        a = t["raw"]
        gs = a.get("gs", a.get("speed"))
        rt = self.routes.short(t["name"]) if t["label"] else ""
        vs = a.get("baro_rate")
        alt = self._alt(a)
        if alt and alt != "solo" and isinstance(vs, (int, float)) and abs(vs) >= 300:
            alt += " ↑" if vs > 0 else " ↓"
        return [t["name"], rt or ("rota ?" if t["label"] else ""),
                " · ".join(x for x in [alt, kmh(gs) if isinstance(gs, (int, float)) else ""] if x)]

    def follow_rows(self, t):
        a = t["raw"]
        gs = a.get("gs")
        rows = []
        rt = self.routes.short(t["name"]) if t["label"] else ""
        if rt:
            rows.append(["Rota", rt])
        rows.append(["Altitude", self._alt(a) or "?"])
        if isinstance(gs, (int, float)):
            rows.append(["Veloc.", kmh(gs) + (f" · {a['track']:.0f}°" if a.get("track") is not None else "")])
        return rows

    @staticmethod
    def _metric_rows(a: dict) -> list:
        """Altitudes em metros, velocidade em km/h e razão de subida em m/s (o readsb dá pés e nós)."""
        rows = []
        for k, label in (("alt_baro", "Alt baro"), ("alt_geom", "Alt GNSS")):
            v = a.get(k)
            if v == "ground":
                rows.append([label, "solo"])
            elif isinstance(v, (int, float)):
                rows.append([label, metres(v)])
        if isinstance(a.get("gs"), (int, float)):
            rows.append(["Veloc.", kmh(a["gs"])])
        if isinstance(a.get("baro_rate"), (int, float)):
            rows.append(["V/S", f"{a['baro_rate'] * FT_M / 60:+.1f} m/s".replace(".", ",")])
        return rows

    def detail_rows(self, t):
        a = t["raw"]
        r = self.routes.get(t["name"]) if t["label"] else None
        route = []
        if r:
            col = "sub" if r["old"] else None
            route = [["Origem", routes.Routes.place(r["from"])] + ([col] if col else []),
                     *[["Escala", routes.Routes.place(v)] + ([col] if col else []) for v in r["via"]],
                     ["Destino", routes.Routes.place(r["to"])] + ([col] if col else [])]
            if r["old"]:
                route.append(["", "rota registada há mais de 2 anos", "sub"])
            if r.get("airline"):
                route.insert(0, ["Companhia", r["airline"]])
        elif t["label"] and self.routes.enabled:
            route = [["Rota", "desconhecida" if (t["name"].upper() in self.routes.routes)
                      else "a procurar...", "sub"]]
        return [["Hex", t["id"].upper()]] + _fmt_rows(a, [("flight", "Voo", "{}")]) + route + _fmt_rows(a, [
            ("r", "Matrícula", "{}"), ("t", "Tipo", "{}"),
            ("squawk", "Squawk", "{}")]) + self._metric_rows(a) + _fmt_rows(a, [
            ("track", "Rumo", "{:.0f}°"),
            ("lat", "Lat", "{:.4f}"), ("lon", "Lon", "{:.4f}"), ("r_dst", "Dist.", "{:.1f} nm"),
            ("rssi", "RSSI", "{:.1f} dBFS"), ("seen", "Visto", "{:.0f} s")]) + \
            [["Trajeto", f"{len(self.track(t['id']))} pontos", "sub"]]


AIS_TYPES = [  # (de, até, nome, cor)
    (20, 29, "WIG", "#8B98A5"), (30, 30, "Pesca", "#F0883E"), (31, 32, "Reboque", "#39C5CF"),
    (33, 35, "Serviço", "#39C5CF"), (36, 36, "Veleiro", "#D2A8FF"), (37, 37, "Recreio", "#D2A8FF"),
    (40, 49, "Alta velocidade", "#E3B341"), (50, 59, "Serviço", "#39C5CF"), (60, 69, "Passageiros", "#58A6FF"),
    (70, 79, "Carga", "#3FB950"), (80, 89, "Tanque", "#F85149"), (90, 99, "Outro", "#E6EDF3")]
AIS_STATUS = {0: "a navegar (motor)", 1: "fundeado", 2: "sem governo", 3: "manobra restrita",
              4: "condicionado pelo calado", 5: "atracado", 6: "encalhado", 7: "a pescar", 8: "a navegar (vela)",
              14: "AIS-SART", 15: ""}


_COUNTRY_FIX = {"GB": "Reino Unido", "HK": "Hong Kong", "MO": "Macau", "US": "EUA"}
_COUNTRY_CACHE: dict[str, str] = {}


def country_name(code: str) -> str:
    """Nome em português de um código ISO de país (ex.: "DK" → "Dinamarca"); o próprio código se não se souber.
    Usa o babel (python3-babel) se estiver instalado."""
    code = (code or "").strip().upper()
    if not code:
        return ""
    if code in _COUNTRY_FIX:
        return _COUNTRY_FIX[code]
    if code not in _COUNTRY_CACHE:
        name = ""
        try:
            from babel import Locale
            for loc in (Locale("pt", "PT"), Locale("pt")):
                name = loc.territories.get(code) or ""
                if name and name != code:
                    break
        except Exception:                       # sem babel ou locale em falta: fica o código
            name = ""
        _COUNTRY_CACHE[code] = name if name and name != code else code
    return _COUNTRY_CACHE[code]


class AisProvider(TargetMapProvider):
    NOUN, NOUN_PL = "navio", "navios"
    UNIT_DEFAULT = "ais-catcher"
    FOLLOW_ZOOM, IDLE_ZOOM, ZMAX = 13, 11, 16
    LEGEND = "carga · tanque · passag. · pesca · recreio"
    MAX_AGE = 900              # navios sem sinal há mais de 15 min saem da lista

    def __init__(self, node, app):
        super().__init__(node, app)
        self.url = node.get("url", "http://127.0.0.1:8119").rstrip("/")
        self._station = None
        self._loaded = (0.0, False)
        self._paths: tuple[float, dict] = (0.0, {})

    def _get(self, path: str):
        import urllib.request
        with urllib.request.urlopen(self.url + path, timeout=2) as r:
            return json.loads(r.read())

    def load(self, force: bool = False) -> bool:
        t, ok = self._loaded
        if not force and time.monotonic() - t < 1.5:
            return ok
        try:
            data = self._get("/api/ships.json")
        except (OSError, ValueError) as e:
            log.debug("ais: %s", e)
            self.targets = []
            self._loaded = (time.monotonic(), False)
            return False
        st = data.get("station") or {}
        self._station = (st["lat"], st["lon"]) if st.get("lat") or st.get("lon") else None
        out = []
        for s in data.get("ships", []):
            if (s.get("last_signal") or 0) > self.MAX_AGE:
                continue
            mmsi = str(s.get("mmsi", ""))
            spd = s.get("speed")
            hdg = s.get("cog") if isinstance(spd, (int, float)) and spd >= 0.5 else s.get("heading")
            if hdg is not None and not 0 <= hdg < 360:
                hdg = None
            out.append({"id": mmsi, "name": (s.get("shipname") or "").strip() or mmsi,
                        "lat": s.get("lat"), "lon": s.get("lon"), "heading": hdg,
                        "label": bool((s.get("shipname") or "").strip()) and self.type_info(s)[0] not in
                        ("Baliza (AtoN)", "Estação costeira"), "raw": s})
        out.sort(key=lambda t: (t["lat"] is None, t["raw"].get("last_signal") or 0))
        self.targets = out
        self._loaded = (time.monotonic(), True)
        return True

    def station(self):
        return self._station

    def track(self, tid):
        t, paths = self._paths
        if time.monotonic() - t > 5:
            try:
                paths = self._get("/api/allpath.json")
            except (OSError, ValueError):
                paths = {}
            self._paths = (time.monotonic(), paths)
        # [[lat, lon, t_primeiro, t_último], ...] do mais novo para o mais antigo
        return [(p[0], p[1]) for p in reversed(paths.get(tid, [])) if p[0] is not None]

    @staticmethod
    def type_info(s: dict) -> tuple[str, str]:
        if s.get("shipclass") == 12 or str(s.get("mmsi", "")).startswith("99"):
            return "Baliza (AtoN)", "#8B98A5"
        if str(s.get("mmsi", "")).startswith("00"):
            return "Estação costeira", "#8B98A5"
        st = s.get("shiptype") or 0
        for lo, hi, name, col in AIS_TYPES:
            if lo <= st <= hi:
                return name, col
        return "Desconhecido", "#E6EDF3"

    def color(self, t):
        return self.type_info(t["raw"])[1]

    @staticmethod
    def dest(s: dict) -> str:
        """Destino escrito pela tripulação (texto livre, ex.: "LISBOA" ou "PT LIS")."""
        d = " ".join((s.get("destination") or "").replace("@", " ").split())
        return d if d and d not in ("-", "NONE", "N/A") else ""

    @staticmethod
    def eta(s: dict) -> str:
        """ETA do AIS (UTC, sem ano) na hora local, ex.: "21/11 14:30". "" se não for indicada."""
        mo, d, h, mi = (s.get(k) for k in ("eta_month", "eta_day", "eta_hour", "eta_minute"))
        if not all(isinstance(v, int) for v in (mo, d, h, mi)) or not (1 <= mo <= 12 and 1 <= d <= 31) \
                or h > 23 or mi > 59:
            return ""
        import calendar
        now = time.gmtime()
        year = now.tm_year
        try:
            ts = calendar.timegm((year, mo, d, h, mi, 0))
            if ts < time.time() - 180 * 86400:      # passou há muito: é do ano seguinte
                ts = calendar.timegm((year + 1, mo, d, h, mi, 0))
        except (ValueError, OverflowError):
            return ""
        lt = time.localtime(ts)
        txt = time.strftime("%d/%m %H:%M", lt)
        return txt + (" (passou)" if ts < time.time() - 3600 else "")

    def list_item(self, t):
        s = t["raw"]
        kind = self.type_info(s)[0]
        spd = s.get("speed")
        parts = [kind]
        if s.get("country"):
            parts.append(country_name(s["country"]))
        if isinstance(spd, (int, float)):
            parts.append(kmh(spd))
        if s.get("distance") is not None:
            parts.append(f"{s['distance']:.1f} nm")
        parts.append(fmt_ago(s.get("last_signal")))
        dest = self.dest(s)
        return {"id": t["id"], "label": f"{t['name']}  » {dest}" if dest else t["name"], "sub": " · ".join(parts),
                "right": s.get("country") or "",
                "color": "#58A6FF" if t["id"] == self.follow else
                ("#E6EDF3" if t["lat"] is not None else "#8B98A5")}

    def shape(self, t):
        return None if self.type_info(t["raw"])[0] in ("Baliza (AtoN)", "Estação costeira") else "ship"

    def tag_lines(self, t):
        s = t["raw"]
        spd = s.get("speed")
        moving = isinstance(spd, (int, float)) and spd >= 0.5 and s.get("status") not in (1, 5, 6)
        st = AIS_STATUS.get(s.get("status")) if s.get("status") in (1, 5, 6) else ""
        state = f"em movimento · {kmh(spd)}" if moving else (st or "parado")
        dest = self.dest(s)
        return [t["name"], state, f"» {dest}" if dest else "sem destino"]

    def follow_rows(self, t):
        s = t["raw"]
        rows = [["Tipo", self.type_info(s)[0]]]
        if s.get("country"):
            rows.append(["Bandeira", country_name(s["country"])])
        if self.dest(s):
            rows.append(["Destino", self.dest(s)])
        if isinstance(s.get("speed"), (int, float)):
            rows.append(["Veloc.", kmh(s["speed"]) + (f" · {s['cog']:.0f}°" if s.get("cog") is not None else "")])
        st = AIS_STATUS.get(s.get("status"))
        if st:
            rows.append(["Estado", st])
        return rows

    def detail_rows(self, t):
        s = t["raw"]
        rows = [["MMSI", t["id"]], ["Tipo", self.type_info(s)[0]]]
        rows += _fmt_rows(s, [("shipname", "Nome", "{}"), ("callsign", "Indicativo", "{}"), ("imo", "IMO", "{}")])
        if s.get("country"):
            cn = country_name(s["country"])
            rows.append(["Bandeira", cn if cn == s["country"] else f"{cn} ({s['country']})"])
        if self.dest(s):
            rows.append(["Destino", self.dest(s)])
        if self.eta(s):
            rows.append(["Chegada", self.eta(s), "sub" if "passou" in self.eta(s) else None])
        rows = [r if len(r) < 3 or r[2] else r[:2] for r in rows]
        st = AIS_STATUS.get(s.get("status"))
        if st:
            rows.append(["Estado", st])
        if isinstance(s.get("speed"), (int, float)):
            rows.append(["Veloc.", kmh(s["speed"])])
        rows += _fmt_rows(s, [("cog", "Rumo", "{:.0f}°"),
                              ("heading", "Proa", "{}°"), ("lat", "Lat", "{:.4f}"), ("lon", "Lon", "{:.4f}"),
                              ("distance", "Dist.", "{:.1f} nm")])
        if s.get("to_bow") is not None and s.get("to_stern") is not None:
            rows.append(["Comprimento", f"{s['to_bow'] + s['to_stern']} m"])
        rows += _fmt_rows(s, [("draught", "Calado", "{} m"), ("level", "Sinal", "{:.1f} dB")])
        rows.append(["Visto", fmt_ago(s.get("last_signal"))])
        rows.append(["Trajeto", f"{len(self.track(t['id']))} pontos", "sub"])
        return rows


# ------------------------------------------------------------------ mapa dos nós Meshtastic

class MeshMap(TargetMapProvider):
    """Mapa dos nós Meshtastic com posição (página Mapa do Meshtastic), com o mesmo mapa do ADS-B e do AIS:
    verde = ouvido por RF, lilás = por MQTT, cinza = inativo há mais de 2 h. Centro no nó local."""
    NOUN, NOUN_PL = "nó", "nós"
    UNIT_DEFAULT = ""
    FOLLOW_ZOOM, IDLE_ZOOM, ZMAX = 13, 10, 16
    LEGEND = "verde RF direto · laranja RF com saltos · lilás MQTT · cinza inativo"
    MAP_PAGE = 3
    UNIT, UNIT_PER_NM = "km", 1.852
    STATION_LABEL = "nó local"

    def __init__(self, node, app, mesh):
        super().__init__(node, app)
        self.mesh = mesh
        self.tracks = Tracker(max_age=6 * 3600)   # os nós móveis deixam rasto enquanto o dashd corre
        self._loaded = (0.0, False)

    def load(self, force: bool = False) -> bool:
        t, ok = self._loaded
        if not force and time.monotonic() - t < 2:
            return ok
        d = self.mesh.br.dash()
        if not d or not d.get("connected"):
            self.targets = []
            self._loaded = (time.monotonic(), False)
            return False
        out = []
        for n in d.get("nodes", []):
            lat, lon = n.get("latitude"), n.get("longitude")
            if lat is None or lon is None:
                continue
            nid = n["id_string"]
            self.tracks.add(nid, lat, lon)
            out.append({"id": nid, "name": n.get("short_name") or nid, "lat": lat, "lon": lon, "heading": None,
                        "label": True, "raw": n})
        self.targets = out
        self._loaded = (time.monotonic(), True)
        return True

    def station(self):
        p = self.mesh.br.position()
        return (p[0], p[1]) if p else None

    def track(self, tid):
        return self.tracks.get(tid)

    def color(self, t):
        n = t["raw"]
        ago = time.time() - n["last_heard"] if n.get("last_heard") else None
        if ago is None or ago > 7200:
            return "#8B98A5"
        if n.get("via_mqtt"):
            return "#B392F0"
        return "#F0883E" if (n.get("hops_away") or 0) > 0 else "#3FB950"

    def tag_lines(self, t):
        n = t["raw"]
        h = n.get("hops_away")
        via = "MQTT" if n.get("via_mqtt") else ("RF direto" if not h else f"RF · {h} salto{'s' if h > 1 else ''}")
        ago = fmt_ago(time.time() - n["last_heard"]) if n.get("last_heard") else ""
        return [t["name"], via, ("ouvido agora" if ago == "agora" else f"ouvido há {ago}") if ago else ""]

    def follow_rows(self, t):
        n = t["raw"]
        rows = [["Via", "MQTT" if n.get("via_mqtt") else "RF"]]
        if not n.get("via_mqtt") and n.get("hops_away") is not None:
            rows.append(["Saltos", str(n["hops_away"])])
        if n.get("last_heard"):
            rows.append(["Ouvido", fmt_ago(time.time() - n["last_heard"])])
        pos = self.station()
        if pos:
            rows.append(["Distância", f"{haversine_km(pos, (t['lat'], t['lon'])):.1f} km"])
        return rows

    def no_data(self, out: dict, plot: dict) -> dict:
        plot["msg"] = "MeshDeckWeb sem nó\nsem posições"
        return out


# ------------------------------------------------------------------ AIO v2

class AioProvider(Provider):
    """Interruptores da placa AIO v2 (GPS, LoRa, SDR, USB) pelo aiov2_ctl, a aplicação "AIO v2 Controller".

    O estado vem de `aiov2_ctl --status` (o mesmo pinctrl que a aplicação lê) numa thread, e cada toque
    corre `aiov2_ctl <RECURSO> on|off`, que no LoRa também liga/pára o meshtasticd. Desligar pede
    confirmação (cortar o LoRa pára o Meshtastic; o SDR pode estar em uso).
    """
    FEATURES = [  # (recurso, rótulo, imagem, o que desligar corta)
        ("GPS", "GPS", "emoji:🛰", "o GPS deixa de dar posição"),
        ("LORA", "LoRa", "emoji:📶", "o meshtasticd é parado"),
        ("SDR", "SDR", "emoji:📡", "ADS-B e AIS deixam de receber"),
        ("USB", "USB", "emoji:🔌", "as portas USB da placa ficam sem energia"),
    ]
    ON_BG, OFF_BG = "#163A24", "#18202A"
    # Perfis de uso: um toque põe os recursos e os serviços como ficam no perfil. O USB não entra nos
    # perfis por omissão (com ele ligado, a ligação ao DashDeck perde dados). Substituídos por
    # [[menu.profiles]] no config.toml.
    DEFAULT_PROFILES = [
        {"id": "mesh", "label": "Meshtastic", "img": "emoji:📶", "on": ["GPS", "LORA"], "off": ["SDR"],
         "stop": ["readsb", "ais-catcher"]},
        {"id": "adsb", "label": "ADS-B", "img": "emoji:✈", "on": ["GPS", "SDR"], "start": ["readsb"]},
        {"id": "ais", "label": "AIS", "img": "emoji:🚢", "on": ["GPS", "SDR"], "start": ["ais-catcher"]},
        {"id": "eco", "label": "Poupança", "img": "emoji:🔋", "off": ["GPS", "LORA", "SDR", "USB"],
         "stop": ["readsb", "ais-catcher"]},
    ]
    POWER_FILE = paths.CONFIG / "aio_power.json"
    BAT = Path("/sys/class/power_supply/axp20x-battery")
    AC = Path("/sys/class/power_supply/axp22x-ac/online")

    # ---- perfis
    def _profile(self, pid: str) -> dict | None:
        return next((p for p in self.profiles if p["id"] == pid), None)

    def _changes(self, prof: dict) -> dict[str, list[str]]:
        """O que aplicar o perfil muda agora (recursos a ligar/desligar, serviços a ligar/parar)."""
        lbl = {f[0]: f[1] for f in self.FEATURES}
        ch = {"on": [lbl.get(f, f) for f in prof.get("on", []) if not self.state.get(f)],
              "off": [lbl.get(f, f) for f in prof.get("off", []) if self.state.get(f)],
              "start": [u for u in prof.get("start", []) if not self._units.get(u)],
              "stop": [u for u in prof.get("stop", []) if self._units.get(u)]}
        return {k: v for k, v in ch.items() if v}

    def active_profile(self) -> dict | None:
        if not self.state:
            return None
        return next((p for p in self.profiles if not self._changes(p)), None)

    def _apply(self, prof: dict) -> None:
        """Numa thread: pára serviços, desliga, liga e por fim liga os serviços (o SDR precisa de energia
        antes do readsb). O LoRa pelo aiov2_ctl já liga/pára o meshtasticd."""
        groups = {u: g for g, us in self.app.service_groups().items() for u in us}
        ok = True
        try:
            for u in prof.get("stop", []):
                if unit_active(u):
                    self.app.service_action("stop", u)
            powered = False
            for want, feats in ((False, prof.get("off", [])), (True, prof.get("on", []))):
                for f in feats:
                    if self.state.get(f) == want:
                        continue
                    try:
                        r = self._run(f, "on" if want else "off", timeout=40)
                        ok &= r.returncode == 0
                    except (OSError, subprocess.TimeoutExpired) as e:
                        ok = False
                        log.warning("perfil %s: %s %s: %s", prof["id"], f, want, e)
                    powered |= want and f in ("SDR", "USB")
                    self._read()
                    self.app.events.put(("refresh", None))
            if powered and prof.get("start"):
                time.sleep(3)   # o dongle tem de aparecer no USB antes do serviço o abrir
            for u in prof.get("start", []):
                if not unit_active(u):
                    self.app.service_action("start", u, groups.get(u))
        finally:
            self.applying = None
            self._read()
            self._read_units()
        self.app.events.put(("toast", (f"Perfil {prof['label']} aplicado" if ok
                                       else f"Perfil {prof['label']}: houve falhas", "ok" if ok else "err")))
        self.app.events.put(("refresh", None))

    def _read_units(self) -> None:
        units = {u for p in self.profiles for k in ("start", "stop") for u in p.get(k, [])}
        self._units = {u: unit_active(u) for u in units}

    def _profiles_screen(self) -> dict:
        act = self.active_profile()
        items = []
        for p in self.profiles:
            ch = self._changes(p)
            parts = []
            for k, word in (("on", "liga"), ("off", "desliga"), ("start", "liga"), ("stop", "pára")):
                if ch.get(k):
                    parts.append(f"{word} {', '.join(ch[k])}")
            it = {"id": f"p:{p['id']}", "label": p["label"], "img": p.get("img", "emoji:🎛"), "icon": "power",
                  "bg": self.ON_BG if p is act else self.OFF_BG}
            if self.applying == p["id"]:
                it.update(sub="a aplicar...", sub_color="#D29922")
            elif p is act:
                it.update(sub="Ativo", sub_color="#3FB950")
            else:
                n = sum(len(v) for v in ch.values())
                ask = f"{p['label']}: " + "; ".join(parts) + "?"
                if len(ask.encode()) > 78:   # o ESP guarda até 80 bytes por confirmação
                    ask = f"Aplicar o perfil {p['label']}? ({n} mudanças)"
                it.update(sub=f"{n} mudança{'s' if n != 1 else ''}", sub_color="#8B98A5", confirm=ask)
            items.append(it)
        return {"tpl": "menu", "layout": "grid", "items": items}

    # ---- energia
    def battery(self) -> dict:
        """Bateria e potência total agora (o que se lê sem desligar nada)."""
        def rd(f):
            try:
                return (self.BAT / f).read_text().strip()
            except OSError:
                return None
        out = {"pct": rd("capacity"), "status": rd("status"), "ac": False, "w": None}
        try:
            out["ac"] = self.AC.read_text().strip() == "1"
        except OSError:
            pass
        v, i = rd("voltage_now"), rd("current_now")
        if v and i:
            out["w"] = abs(int(v) * int(i)) / 1e12
        return out

    def _measure(self, feat: str) -> None:
        """aiov2_ctl --measure: mede a bateria com o recurso ligado e desligado (uns segundos cada)."""
        label = next(f[1] for f in self.FEATURES if f[0] == feat)
        try:
            r = self._run("--measure", feat, "--seconds", "3", "--settle", "1", timeout=60)
            m = re.search(r"Δ\s*([+-]?\d+(?:\.\d+)?)\s*W", r.stdout)
        except (OSError, subprocess.TimeoutExpired) as e:
            m, r = None, None
            log.warning("aio medir %s: %s", feat, e)
        self.measuring = None
        if m:
            w = max(0.0, float(m.group(1)))
            self.measured[feat] = {"w": round(w, 2), "t": time.time()}
            try:
                self.POWER_FILE.parent.mkdir(parents=True, exist_ok=True)
                self.POWER_FILE.write_text(json.dumps(self.measured))
            except OSError:
                pass
            self.app.events.put(("toast", (f"{label}: {w:.2f} W".replace(".", ","), "ok")))
        else:
            self.app.events.put(("toast", (f"{label}: medição falhou", "err")))
        self._read()
        self.app.events.put(("refresh", None))

    def _watts(self, feat: str) -> str:
        m = self.measured.get(feat)
        return f"{m['w']:.1f} W".replace(".", ",") if m else ""

    def _info(self, feat: str) -> str:
        """Linha de informação ao vivo de cada recurso (só leituras)."""
        if feat == "GPS":
            gps = gps_provider(self.app)
            if not gps:
                return ""
            if gps.source() == "meshtastic":
                return "pelo Meshtastic" if meshbridge.shared().position() else "sem posição"
            return gps.summary()
        if feat == "LORA":
            return "meshtasticd ativo" if unit_active("meshtasticd") else "meshtasticd parado"
        if feat == "SDR":
            sdr = next((p for p in self.app.providers.values() if isinstance(p, SdrProvider)), None)
            return sdr.summary() if sdr else ""
        return ""

    def render_detail(self, kind: str) -> dict:
        if kind == "profiles":
            return self._profiles_screen()
        return self._power_screen()

    def _power_screen(self) -> dict:
        """Energia: bateria agora e o consumo de cada recurso (medido), com os botões Medir."""
        b = self.battery()
        st = {"Discharging": "a descarregar", "Charging": "a carregar", "Full": "cheia",
              "Not charging": "sem carregar"}.get(b.get("status") or "", (b.get("status") or "").lower())
        rows = [["Bateria", f"{b['pct']}%" + (f" · {st}" if st else "")]]
        if b["w"] is not None:
            rows.append(["Potência agora", f"{b['w']:.2f} W".replace(".", ","), "warn" if b["w"] > 6 else None])
        rows.append(["Fonte", "carregador" if b["ac"] else "bateria"])
        for feat, label, _, cut in self.FEATURES:
            m = self.measured.get(feat)
            when = time.strftime("%d/%m %H:%M", time.localtime(m["t"])) if m else ""
            rows.append([label, (f"{self._watts(feat)} · medido {when}" if m else "por medir")
                         + (" · a medir..." if self.measuring == feat else ""), None if m else "sub"])
        rows = [r if len(r) < 3 or r[2] else r[:2] for r in rows]
        btns = []
        if not self.measuring:
            for feat, label, _, cut in self.FEATURES:
                warn = f"Medir {label}? Fica {'desligado' if self.state.get(feat) else 'ligado'} uns 5 s"
                if feat == "LORA" and self.state.get(feat):
                    warn += " (o meshtasticd reinicia)"
                btns.append({"id": f"m:{feat}", "label": f"Medir {label}", "color": "warn", "confirm": warn + "."})
        return {"tpl": "kv", "rows": rows, "buttons": btns}

    def on_button(self, btn_id: str):
        if btn_id.startswith("m:") and not self.measuring:
            feat = btn_id[2:]
            if self.battery()["ac"]:
                return ("Desligue o carregador para medir (a medição usa a bateria)", "warn")
            self.measuring = feat
            threading.Thread(target=self._measure, args=(feat,), daemon=True).start()
            return ("A medir... (uns 10 s)", "info")
        return None

    def __init__(self, node, app):
        super().__init__(node, app)
        self.cmd = node.get("cmd", "/usr/local/bin/aiov2_ctl")
        self.state: dict[str, bool] = {}
        self.busy: dict[str, bool] = {}       # recurso a mudar (até a leitura seguinte confirmar)
        self.error = ""
        self.measured: dict[str, dict] = {}   # recurso -> {"w": Δ W, "t": hora} (medições guardadas)
        self.measuring: str | None = None
        self.profiles = [dict(p, id=str(p.get("id") or p.get("label", i))) for i, p in
                         enumerate(node.get("profiles") or self.DEFAULT_PROFILES)]
        self.applying: str | None = None
        self._units: dict[str, bool] = {}
        try:
            self.measured = json.loads(self.POWER_FILE.read_text())
        except (OSError, ValueError):
            pass
        self._wake = threading.Event()
        threading.Thread(target=self._poll, daemon=True, name="aio").start()

    def _run(self, *args, timeout=20) -> subprocess.CompletedProcess:
        return subprocess.run(["/usr/bin/python3", self.cmd, *args], capture_output=True, text=True,
                              timeout=timeout)

    def _read(self) -> None:
        try:
            out = self._run("--status", timeout=10).stdout
        except (OSError, subprocess.TimeoutExpired) as e:
            self.error = f"aiov2_ctl: {e}"
            return
        st = {}
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[1].startswith("GPIO") and parts[0] in dict((f[0], 1) for f in self.FEATURES):
                st[parts[0]] = parts[-1].upper() == "ON"
        if st:
            self.state, self.error = st, ""
        else:
            self.error = "sem estado do aiov2_ctl"

    def _poll(self) -> None:
        while True:
            self._read()
            self._read_units()
            self.app.events.put(("refresh", None))
            self._wake.wait(5)
            self._wake.clear()

    def _toggle(self, feat: str, on: bool) -> None:
        label = next(f[1] for f in self.FEATURES if f[0] == feat)
        try:
            r = self._run(feat, "on" if on else "off", timeout=40)
            ok = r.returncode == 0
        except (OSError, subprocess.TimeoutExpired) as e:
            ok, r = False, None
            log.warning("aio %s: %s", feat, e)
        self._read()
        self.busy.pop(feat, None)
        if ok and self.state.get(feat) == on:
            self.app.events.put(("toast", (f"{label} {'ligado' if on else 'desligado'}", "ok")))
        else:
            err = (r.stderr or r.stdout).strip()[:60] if r else "sem resposta"
            self.app.events.put(("toast", (f"{label}: falhou ({err or 'estado não mudou'})", "err")))
        self.app.events.put(("refresh", None))

    def summary(self) -> str:
        if not self.state:
            return self.error or "a ler..."
        on = [f[1] for f in self.FEATURES if self.state.get(f[0])]
        return " · ".join(on) if on else "Desligado"

    def tile(self) -> dict:
        """Box da tela inicial: com tudo desligado, o "Desligado" aparece a vermelho."""
        if self.state and not any(self.state.get(f[0]) for f in self.FEATURES):
            return {"sub_color": "#F85149"}
        return {}

    def render(self, page: int = 0) -> dict:
        items = []
        for feat, label, img, cut in self.FEATURES:
            on = self.state.get(feat)
            info = self._info(feat)
            it = {"id": feat, "label": f"{label}\n{info}" if info else label, "img": img, "icon": "power"}
            w = self._watts(feat)
            if feat in self.busy:
                it.update(sub="a mudar...", sub_color="#D29922", bg=self.ON_BG if on else self.OFF_BG)
            elif on is None:
                it.update(sub="?", bg=self.OFF_BG)
            elif on:
                it.update(sub="Ligado" + (f" · {w}" if w else ""), sub_color="#3FB950", bg=self.ON_BG,
                          confirm=f"Desligar {label}? ({cut})")
            else:
                it.update(sub="Desligado" + (f" · {w}" if w else ""), sub_color="#8B98A5", bg=self.OFF_BG)
                if feat == "USB":   # com o USB da AIO ligado, a ligação ao ESP perde dados (testado)
                    it["confirm"] = "Ligar o USB da AIO? A ligação ao DashDeck pode falhar com ele ligado."
            items.append(it)
        act = self.active_profile()
        items.append({"id": "profiles", "label": "Perfis\n" + (act["label"] if act else "personalizado"),
                      "img": "emoji:🎛", "icon": "list", "bg": self.OFF_BG,
                      "sub": "a aplicar..." if self.applying else f"{len(self.profiles)} perfis",
                      "sub_color": "#D29922" if self.applying else "#8B98A5"})
        b = self.battery()
        pw = f"{b['w']:.1f} W".replace(".", ",") if b["w"] is not None else "?"
        items.append({"id": "power", "label": f"Energia\n{b['pct']}% · {pw}", "img": "emoji:🔋", "icon": "charge",
                      "sub": "carregador" if b["ac"] else "bateria", "bg": self.OFF_BG,
                      "sub_color": "#D29922" if b["w"] and b["w"] > 6 else "#8B98A5"})
        scr = {"tpl": "menu", "layout": "grid", "items": items}
        if self.error and not self.state:
            scr["tpl"], scr["text"] = "text", f"AIO indisponível: {self.error}"
            scr.pop("items")
        return scr

    def on_tap(self, item_id: str):
        if item_id == "power":
            return {"id": "aio_power", "label": "Energia", "dynamic": "power", "owner": self.node["id"],
                    **self.render_detail("power")}
        if item_id == "profiles":
            return {"id": "aio_profiles", "label": "Perfis", "dynamic": "profiles", "owner": self.node["id"],
                    **self.render_detail("profiles")}
        if item_id.startswith("p:"):
            prof = self._profile(item_id[2:])
            if not prof or self.applying or self.busy:
                return ("Aguarde: há uma mudança em curso", "warn") if prof else None
            if not self._changes(prof):
                return (f"Perfil {prof['label']} já está ativo", "info")
            self.applying = prof["id"]
            threading.Thread(target=self._apply, args=(prof,), daemon=True, name="aio-perfil").start()
            return (f"A aplicar {prof['label']}...", "info")
        if item_id not in self.state or item_id in self.busy:
            return None
        on = not self.state[item_id]
        self.busy[item_id] = True
        threading.Thread(target=self._toggle, args=(item_id, on), daemon=True).start()
        return None


# ------------------------------------------------------------------ relógio

class ClockProvider(Provider):
    """Modo relógio em ecrã inteiro (tpl "clock"), com cinco mostradores (swipe lateral):
    0 paisagem (lago; com neve no inverno), 1 digital retro, 2 previsão por horas (costa), 3 cidade,
    4 temporizador e alarme.

    O ESP conta a hora sozinho (acertada com {"t":"time"}); este provider envia a previsão, o ícone e,
    nas cenas, o fundo desenhado em clockscene.py (refeito a cada 5 min ou quando o tempo muda).
    O temporizador e o alarme do DashDeck vivem aqui (tick() a cada segundo, mesmo fora do relógio): quando
    tocam, o C6 mostra o aviso animado e o uConsole toca um som até um toque no aviso (ou 60 s). O DashDeck³ tem
    os seus, independentes, no firmware do cubo (contados e tocados lá).
    O mostrador, o brilho, a cor do LCD, o temporizador e o alarme ficam em ~/.config/dashd/clock.json.
    """
    STATE = paths.CONFIG / "clock.json"
    SOUND = paths.CACHE / "alarme.wav"
    LCD = {"ambar": 0, "âmbar": 0, "verde": 1, "ciano": 2}
    FACES = {"paisagem": 0, "retro": 1, "previsao": 2, "previsão": 2, "cidade": 3, "temporizador": 4, "alarme": 4}
    NFACES = 5
    SCENES = {0: "lago", 2: "costa", 3: "cidade"}
    DECK_HZ = 168   # linha da água da paisagem no cubo (240x240), a mesma da face aurora (AB_HZ no anim.c)
    RING_S = 60

    def __init__(self, node, app):
        super().__init__(node, app)
        import clockscene
        self.cs = clockscene
        self.face = self.FACES.get(str(node.get("face", "paisagem")), 0)
        self.bl = int(node.get("brightness", 50))
        self.pal = self.LCD.get(str(node.get("lcd_color", "ambar")).lower(), 0)
        # temporizador: tset = duração escolhida; tend = fim (epoch) a contar; tleft = restante em pausa
        self.tset, self.tend, self.tleft = 300, 0.0, None
        self.alh, self.alm, self.alon = 7, 30, False
        self._al_last = ""          # "AAAA-MM-DD HH:MM" do último toque (não repete no mesmo minuto)
        try:
            st = json.loads(self.STATE.read_text())
            self.face = int(st.get("face", self.face)) % self.NFACES
            self.bl = int(st.get("bl", self.bl))
            self.pal = int(st.get("pal", self.pal)) % 3
            self.tset = int(st.get("tset", self.tset))
            self.tend = float(st.get("tend", 0) or 0)
            self.tleft = st.get("tleft")
            self.alh, self.alm = int(st.get("alh", self.alh)) % 24, int(st.get("alm", self.alm)) % 60
            self.alon = bool(st.get("alon", False))
        except (OSError, ValueError):
            pass
        self.ringing: str = ""      # "alarm" ou "timer" enquanto toca
        self._ring_stop = threading.Event()
        self._scene: tuple | None = None
        self._scene_deck: tuple | None = None   # a do DashDeck³ (240x240)
        # a posição do GPS (modo tty) só existe com o provider GPS criado
        gps = next((n for n in app.cfg.get("menu", []) if n.get("provider") == "gps"), None)
        if gps:
            try:
                app.provider(gps)
            except Exception as e:
                log.debug("relógio: GPS indisponível: %s", e)
        self.weather =clockscene.Weather(self._position, on_update=lambda: app.events.put(("refresh", None))) \
            if node.get("weather", True) else None

    def _position(self) -> tuple[float, float] | None:
        if self.node.get("lat") is not None and self.node.get("lon") is not None:
            return float(self.node["lat"]), float(self.node["lon"])
        p = gps_position(self.app)
        if p:
            return p
        p = meshbridge.shared().position()
        return (p[0], p[1]) if p else None

    def _save(self) -> None:
        try:
            self.STATE.parent.mkdir(parents=True, exist_ok=True)
            self.STATE.write_text(json.dumps({"face": self.face, "bl": self.bl, "pal": self.pal, "tset": self.tset,
                                              "tend": self.tend, "tleft": self.tleft, "alh": self.alh,
                                              "alm": self.alm, "alon": self.alon}))
        except OSError as e:
            log.debug("relógio: %s", e)

    @staticmethod
    def _local_epoch(t: float | None = None) -> float:
        """Hora local em segundos (a mesma base do {"t":"time"} que o ESP usa)."""
        t = time.time() if t is None else t
        return t + time.localtime(t).tm_gmtoff

    # ---- gestos e botões vindos do ESP
    def on_event(self, data: dict) -> None:
        """{"t":"clock", ...}: face, bl, pal (gestos); tset (duração), tact (start|pause|reset),
        alarm ("HH:MM") e aon ("0"/"1") do mostrador do temporizador."""
        if "face" in data:
            self.face = int(data["face"]) % self.NFACES
        if "bl" in data:
            self.bl = max(10, min(100, int(data["bl"])))
        if "pal" in data:
            self.pal = int(data["pal"]) % 3
        if "tset" in data and not self.tend:
            self.tset = max(0, min(99 * 60 + 59, int(data["tset"])))
            self.tleft = None
        if "tact" in data:
            act = data["tact"]
            if act == "start" and not self.tend:
                left = self.tleft if self.tleft else self.tset
                if left > 0:
                    self.tend, self.tleft = time.time() + left, None
            elif act == "pause" and self.tend:
                self.tleft, self.tend = max(1, round(self.tend - time.time())), 0.0
            elif act == "reset":
                self.tend, self.tleft = 0.0, None
        if "alarm" in data:
            try:
                h, m = (int(v) for v in str(data["alarm"]).split(":"))
                self.alh, self.alm = h % 24, m % 60
            except ValueError:
                pass
        if "aon" in data:
            self.alon = str(data["aon"]) == "1"
        self._save()

    # ---- temporizador e alarme (chamado a cada segundo pelo dashd)
    def tick(self) -> None:
        now = time.time()
        if self.tend and now >= self.tend:
            self.tend, self.tleft = 0.0, None
            self._save()
            self.ring("timer")
        if self.alon:
            lt = time.localtime(now)
            stamp = time.strftime("%Y-%m-%d %H:%M", lt)
            if lt.tm_hour == self.alh and lt.tm_min == self.alm and stamp != self._al_last:
                self._al_last = stamp
                self.ring("alarm")

    def ring(self, kind: str) -> None:
        """Aviso animado no ESP e som no uConsole até stop_ring() (toque no aviso) ou RING_S segundos."""
        self.stop_ring()
        self.ringing = kind
        hm = f"{self.alh:02d}:{self.alm:02d}"
        if kind == "alarm":
            msg = {"from": f"ALARME {hm}", "title": f"Alarme das {hm}", "text": "Toque para parar"}
        else:
            m, sec = divmod(self.tset, 60)
            msg = {"from": "TEMPO!", "title": "Temporizador terminado",
                   "text": f"{m} min" + (f" {sec} s" if sec else "") + " · toque para parar"}
        log.info("relógio: %s a tocar", kind)
        self.app.events.put(("notify", {"kind": "alarm", "dur": self.RING_S, **msg}))
        if self.node.get("alarm_sound", True):
            self._ring_stop.clear()
            threading.Thread(target=self._sound, daemon=True, name="alarme").start()
        else:
            threading.Timer(self.RING_S, self.stop_ring).start()

    def stop_ring(self) -> None:
        self.ringing = ""
        self._ring_stop.set()

    def _sound(self) -> None:
        if not self.SOUND.exists():
            self._make_sound()
        player = next((p for p in ("pw-play", "paplay", "aplay") if shutil.which(p)), None)
        t0 = time.monotonic()
        while not self._ring_stop.is_set() and time.monotonic() - t0 < self.RING_S and player:
            try:
                subprocess.run([player, str(self.SOUND)], capture_output=True, timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                break
            self._ring_stop.wait(0.4)
        self.ringing = ""

    def _make_sound(self) -> None:
        """Bip duplo de despertador (880 Hz), gerado uma vez."""
        import struct
        import wave
        rate, frames = 22050, bytearray()
        for dur, f in ((.12, 880), (.08, 0), (.12, 880), (.08, 0), (.12, 1175)):
            n = int(rate * dur)
            for i in range(n):
                env = min(1.0, i / 200, (n - i) / 200)
                v = math.sin(2 * math.pi * f * i / rate) * env * 0.6 if f else 0
                frames += struct.pack("<h", int(v * 32767))
        try:
            self.SOUND.parent.mkdir(parents=True, exist_ok=True)
            with wave.open(str(self.SOUND), "wb") as wv:
                wv.setnchannels(1)
                wv.setsampwidth(2)
                wv.setframerate(rate)
                wv.writeframes(bytes(frames))
        except OSError as e:
            log.warning("relógio: som do alarme: %s", e)

    def _wx(self) -> dict | None:
        return self.weather.current() if self.weather else None

    def summary(self) -> str:
        if self.tend:
            m, sec = divmod(max(0, round(self.tend - time.time())), 60)
            return f"temporizador {m}:{sec:02d}"
        wx = self._wx()
        base = f"{wx['t']}° · {self.cs.KINDS.get(wx['kind'], '')}" if wx else "sem previsão"
        return f"{base} · alarme {self.alh:02d}:{self.alm:02d}" if self.alon else base

    def render(self, page: int = 0) -> dict:
        now = time.localtime()
        minute = now.tm_hour * 60 + now.tm_min
        wx = self._wx()
        kind = wx["kind"] if wx else "limpo"
        sr = (wx or {}).get("sunrise") or 7 * 60
        ss = (wx or {}).get("sunset") or 18 * 60
        night = self.cs.sun_elev(minute, sr, ss) < -0.05
        clock = {"face": self.face, "pal": self.pal, "bl": self.bl, "night": night,
                 "dim": int(self.node.get("dim_after", 300)), "dim_bl": int(self.node.get("dim_brightness", 10)),
                 "anim": self.cs.ANIM.get(kind, ""),
                 "timer": {"set": self.tset, "end": round(self._local_epoch(self.tend)) if self.tend else 0,
                           "left": self.tleft or 0},
                 "alarm": {"h": self.alh, "m": self.alm, "on": self.alon}}
        if wx:
            clock["wx"] = {k: wx[k] for k in ("t", "max", "min", "rain", "wind")}
            clock["icon"] = self.cs.weather_icon(kind, night)
        clock["sky"] = self.cs.sky_state(minute, kind, sr, ss, time.time())   # céu real nas faces do cubo
        scr = {"tpl": "clock", "clock": clock}
        if self.face == 2:
            hours, icons, keys = [], [], []
            for i, (tm, hk, temp, rain, is_day) in enumerate(self.weather.next_hours(6) if self.weather else []):
                ik = (hk, not is_day)
                if ik not in keys:
                    keys.append(ik)
                    icons.append({k: v for k, v in self.cs.weather_icon(hk, not is_day).items() if k != "role"})
                hours.append([-1 if i == 0 else int(tm[11:13]), keys.index(ik), temp, rain])
            clock["hours"], clock["hicons"] = hours, icons
        # DashDeck³: o temporizador e o alarme são do próprio cubo (guardados e tocados lá); estes são os do DashDeck
        if cube_like(self.app):
            clock.pop("timer", None)
            clock.pop("alarm", None)
        # DashDeck³: as faces são do cubo; só a paisagem do lago vem daqui, a 240x240 (o cubo amplia-a 2x), com a
        # sua própria cache (a do DashDeck guarda uma cena e as duas iam-se substituindo)
        deck = cube_like(self.app)
        scene = "lago" if deck else self.SCENES.get(self.face)
        if scene:
            winter = bool(self.node.get("winter_snow", True)) and now.tm_mon in (12, 1, 2)
            w, h = (240, 240) if deck else (self.app.esp_w, self.app.esp_h)
            hz = self.DECK_HZ if deck else None   # no cubo: céu, terra e água como na face aurora
            key = f"clk{w}{scene[:2]}{'w' if winter else ''}{kind[:3]}{time.strftime('%d%H')}{minute % 60 // 5}"
            if deck:
                key += "k2"   # céu vazio (cor-chave) e lago mais alto: não confundir com uma cena antiga no cartão
            cached = self._scene_deck if deck else self._scene
            if not cached or cached[0] != key:
                t0 = time.monotonic()
                img = self.cs.render_scene(w, h, minute, kind, sr, ss, time.time(), scene=scene, winter=winter,
                                           sky=not deck, hz=hz)   # no cubo o céu e a água são animados no aparelho
                cached = self.cs.scene_bg(key, img)
                if deck:
                    self._scene_deck = cached
                else:
                    self._scene = cached
                log.debug("relógio: cena %s em %.2f s", key, time.monotonic() - t0)
            clock["bg"] = key
            if hz:
                clock["hz"] = hz
            scr["_bg"] = cached
            if scene == "lago":   # o cão junto à casa: brinca de dia com tempo seco, senão dorme
                hx, base = self.cs.house_spot(w, h, hz)
                play = not night and kind in ("limpo", "parcial", "nublado")
                clock["pet"] = [hx, base, round(self.cs.light(minute, sr, ss) * 100), int(play)]
        return scr


# ------------------------------------------------------------------ rede

def nm(*args, timeout=10) -> subprocess.CompletedProcess:
    return subprocess.run(["nmcli", *args], capture_output=True, text=True, timeout=timeout)


def nm_fields(line: str) -> list[str]:
    """Campos de uma linha do nmcli -t (':' separa, '\:' é um ':' dentro do valor)."""
    return [f.replace("\0", ":") for f in line.replace("\\:", "\0").split(":")]


class NetworkProvider(Provider):
    """Rede pelo NetworkManager (nmcli): Wi-Fi atual, redes ao alcance (as guardadas ligam-se com um toque)
    e VPN (ligações vpn/wireguard do NetworkManager e o Tailscale, se existir). Uma rede nova com
    palavra-passe tem de ser ligada no uConsole (não há teclado no DashDeck)."""
    PAGES = ["Wi-Fi", "Redes", "VPN"]
    ON_BG, OFF_BG = "#163A24", "#18202A"

    def __init__(self, node, app):
        super().__init__(node, app)
        self.info: dict = {}
        self.nets: list[dict] = []
        self.vpns: list[dict] = []
        self.busy = ""          # ação em curso (texto para o ecrã)
        self.error = ""
        self._wake = threading.Event()
        threading.Thread(target=self._poll, daemon=True, name="net").start()

    def pages(self) -> int:
        return len(self.PAGES)

    # ---- leitura
    def _read(self) -> None:
        try:
            info = {"wifi": nm("radio", "wifi").stdout.strip() == "enabled",
                    "conn": nm("networking", "connectivity").stdout.strip()}
            for line in nm("-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device").stdout.splitlines():
                dev, typ, state, con = (nm_fields(line) + ["", "", "", ""])[:4]
                if typ == "wifi" and "dev" not in info:
                    info.update(dev=dev, state=state, ssid=con if state == "connected" else "")
                elif typ == "ethernet" and state == "connected":
                    info["eth"] = con
            if info.get("dev"):
                for line in nm("-t", "-f", "IP4.ADDRESS,IP4.GATEWAY", "device", "show", info["dev"]).stdout.splitlines():
                    k, _, v = line.partition(":")
                    if k.startswith("IP4.ADDRESS") and "ip" not in info:
                        info["ip"] = v.split("/")[0]
                    elif k == "IP4.GATEWAY" and v:
                        info["gw"] = v
            saved = {}
            vpns = []
            for line in nm("-t", "-f", "NAME,UUID,TYPE,ACTIVE", "connection").stdout.splitlines():
                name, uuid, typ, active = (nm_fields(line) + ["", "", "", ""])[:4]
                if typ == "802-11-wireless":
                    saved[name] = uuid
                elif typ in ("vpn", "wireguard"):
                    vpns.append({"name": name, "uuid": uuid, "kind": "WireGuard" if typ == "wireguard" else "VPN",
                                 "on": active == "yes"})
            ts = shutil.which("tailscale")
            if ts:
                try:
                    st = json.loads(subprocess.run([ts, "status", "--json"], capture_output=True, text=True,
                                                   timeout=5).stdout or "{}")
                    vpns.append({"name": "Tailscale", "uuid": "tailscale", "kind": "Tailscale",
                                 "on": st.get("BackendState") == "Running",
                                 "ip": next(iter(st.get("TailscaleIPs") or []), "")})
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    pass
            nets: dict[str, dict] = {}
            for line in nm("-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY,CHAN", "device", "wifi", "list",
                           "--rescan", "no").stdout.splitlines():
                use, ssid, sig, sec, chan = (nm_fields(line) + ["", "", "", "", ""])[:5]
                if not ssid:
                    continue
                n = nets.get(ssid)
                sig = int(sig) if sig.isdigit() else 0
                if n is None or sig > n["signal"] or use == "*":
                    nets[ssid] = {"ssid": ssid, "signal": sig, "sec": sec.strip() or "aberta", "chan": chan,
                                  "inuse": use == "*" or (n or {}).get("inuse", False), "saved": ssid in saved}
                    if ssid == info.get("ssid"):
                        info["signal"], info["chan"], info["sec"] = sig, chan, sec
            for name in saved:   # guardadas fora de alcance (ex.: o hotspot do telemóvel desligado)
                if name not in nets:
                    nets[name] = {"ssid": name, "signal": -1, "sec": "", "chan": "", "inuse": False, "saved": True}
            self.nets = sorted(nets.values(), key=lambda n: (not n["inuse"], not n["saved"], -n["signal"]))
            self.info, self.vpns, self.error = info, vpns, ""
        except (OSError, subprocess.TimeoutExpired) as e:
            self.error = f"nmcli: {e}"

    def _poll(self) -> None:
        while True:
            self._read()
            self.app.events.put(("refresh", None))
            self._wake.wait(5)
            self._wake.clear()

    def _do(self, label: str, args: list[str], done: str, timeout=45) -> None:
        """Numa thread: corre um comando (nmcli ou tailscale) e avisa do resultado."""
        self.busy = label
        self.app.events.put(("refresh", None))
        try:
            r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
            ok, err = r.returncode == 0, (r.stderr or r.stdout).strip().splitlines()
        except (OSError, subprocess.TimeoutExpired) as e:
            ok, err = False, [str(e)]
        self.busy = ""
        self._read()
        msg = done if ok else f"Falhou: {(err[-1] if err else 'sem resposta')[:60]}"
        self.app.events.put(("toast", (msg, "ok" if ok else "err")))
        self.app.events.put(("refresh", None))

    def _bg(self, label, args, done, timeout=45):
        if self.busy:
            return ("Aguarde: " + self.busy, "warn")
        threading.Thread(target=self._do, args=(label, args, done, timeout), daemon=True, name="net-acao").start()
        return (label, "info")

    # ---- ecrã
    @staticmethod
    def _sig_color(sig: int) -> str:
        return "ok" if sig >= 60 else "warn" if sig >= 35 else "err"

    def summary(self) -> str:
        i = self.info
        if not i:
            return self.error or "a ler..."
        vpn = next((v["name"] for v in self.vpns if v["on"]), "")
        if not i.get("wifi") and not i.get("eth"):
            base = "Wi-Fi desligado"
        elif i.get("ssid"):
            base = f"{i['ssid']} · {i.get('signal', '?')}%"
        elif i.get("eth"):
            base = "cabo"
        else:
            base = "sem rede"
        return f"{base} · VPN" if vpn else base

    def badge(self) -> str:
        return ""

    def render(self, page: int = 0) -> dict:
        title = f"Rede · {self.PAGES[page]}"
        if self.error and not self.info:
            return {"title": title, "tpl": "text", "text": f"Rede indisponível: {self.error}"}
        out = [self._wifi, self._redes, self._vpn][page]()
        out["title"] = title
        return out

    def _wifi(self) -> dict:
        i = self.info
        conn = {"full": ("com Internet", "ok"), "limited": ("limitada", "warn"), "portal": ("portal", "warn"),
                "none": ("sem Internet", "err")}.get(i.get("conn", ""), (i.get("conn") or "?", "sub"))
        rows = []
        if not i.get("wifi"):
            rows.append(["Wi-Fi", "desligado", "sub"])
        elif i.get("ssid"):
            rows.append(["Rede", i["ssid"]])
            if i.get("signal") is not None:
                rows.append(["Sinal", f"{i['signal']}%" + (f" · canal {i['chan']}" if i.get("chan") else ""),
                             self._sig_color(i["signal"])])
        else:
            rows.append(["Wi-Fi", "sem ligação", "warn"])
        if i.get("eth"):
            rows.append(["Cabo", i["eth"], "ok"])
        rows.append(["Internet", *conn])
        if i.get("ip"):
            rows.append(["IP", i["ip"]])
        if i.get("gw"):
            rows.append(["Gateway", i["gw"]])
        vpn = next((v for v in self.vpns if v["on"]), None)
        if vpn:
            rows.append(["VPN", vpn["name"] + (f" · {vpn['ip']}" if vpn.get("ip") else ""), "ok"])
        if self.busy:
            rows.append(["", self.busy, "warn"])
        btns = []
        if i.get("wifi"):
            btns.append({"id": "rescan", "label": "Procurar", "color": "#2F81F7"})
            btns.append({"id": "wifi_off", "label": "Desligar Wi-Fi", "color": "err",
                         "confirm": "Desligar o Wi-Fi do uConsole? Fica sem rede até o voltar a ligar."})
        else:
            btns.append({"id": "wifi_on", "label": "Ligar Wi-Fi", "color": "ok"})
        return {"tpl": "kv", "rows": rows, "buttons": btns}

    def _redes(self) -> dict:
        if not self.info.get("wifi"):
            return {"tpl": "text", "text": "O Wi-Fi está desligado.\nLigue-o na página Wi-Fi.",
                    "buttons": [{"id": "wifi_on", "label": "Ligar Wi-Fi", "color": "ok"}]}
        items = []
        for n in self.nets[:20]:
            sub = []
            if n["signal"] >= 0:
                sub.append(f"{n['signal']}%")
                sub.append(n["sec"] if n["sec"] == "aberta" else "protegida")
            else:
                sub.append("fora de alcance")
            if n["saved"]:
                sub.append("guardada")
            it = {"id": f"w:{n['ssid']}", "label": n["ssid"], "sub": " · ".join(sub), "icon": "wifi"}
            if n["inuse"]:
                it.update(bg=self.ON_BG, right="ligada", confirm=f"Desligar de {n['ssid']}?")
            elif n["saved"] or n["sec"] == "aberta":
                it["confirm"] = f"Ligar a {n['ssid']}?" + ("" if n["saved"] else " (rede aberta)")
            if n["signal"] >= 0:
                it["color"] = {"ok": "#3FB950", "warn": "#D29922", "err": "#F85149"}[self._sig_color(n["signal"])]
            items.append(it)
        if not items:
            return {"tpl": "text", "text": "Nenhuma rede encontrada.",
                    "buttons": [{"id": "rescan", "label": "Procurar", "color": "#2F81F7"}]}
        return {"tpl": "list", "items": items}

    def _vpn(self) -> dict:
        if not self.vpns:
            return {"tpl": "text", "text": "Nenhuma VPN configurada.\nAs ligações VPN e WireGuard do NetworkManager "
                                           "(nmcli connection import ...) e o Tailscale aparecem aqui."}
        items = []
        for v in self.vpns:
            items.append({"id": f"v:{v['uuid']}", "label": v["name"], "icon": "power",
                          "sub": f"{v['kind']} · " + ("ligada" + (f" · {v['ip']}" if v.get("ip") else "")
                                                      if v["on"] else "desligada"),
                          "bg": self.ON_BG if v["on"] else self.OFF_BG,
                          "confirm": f"{'Desligar' if v['on'] else 'Ligar'} {v['name']}?"})
        return {"tpl": "list", "items": items}

    # ---- ações
    def on_button(self, btn_id: str):
        if btn_id == "rescan":
            return self._bg("A procurar redes...", ["nmcli", "device", "wifi", "rescan"], "Lista de redes atualizada")
        if btn_id in ("wifi_on", "wifi_off"):
            on = btn_id == "wifi_on"
            return self._bg("A ligar o Wi-Fi..." if on else "A desligar o Wi-Fi...",
                            ["nmcli", "radio", "wifi", "on" if on else "off"],
                            "Wi-Fi ligado" if on else "Wi-Fi desligado")
        return None

    def on_tap(self, item_id: str):
        if item_id.startswith("w:"):
            ssid = item_id[2:]
            n = next((n for n in self.nets if n["ssid"] == ssid), None)
            if not n:
                return None
            if n["inuse"]:
                return self._bg(f"A desligar de {ssid}...", ["nmcli", "device", "disconnect",
                                                             self.info.get("dev", "wlan0")], f"Desligado de {ssid}")
            if n["saved"]:
                return self._bg(f"A ligar a {ssid}...", ["nmcli", "--wait", "40", "connection", "up", "id", ssid],
                                f"Ligado a {ssid}")
            if n["sec"] == "aberta":
                return self._bg(f"A ligar a {ssid}...", ["nmcli", "--wait", "40", "device", "wifi", "connect", ssid],
                                f"Ligado a {ssid}")
            return (f"{ssid} pede palavra-passe: ligue-a uma vez no uConsole", "warn")
        if item_id.startswith("v:"):
            v = next((v for v in self.vpns if f"v:{v['uuid']}" == item_id), None)
            if not v:
                return None
            if v["uuid"] == "tailscale":
                ts = shutil.which("tailscale") or "tailscale"
                return self._bg(f"{'A desligar' if v['on'] else 'A ligar'} o Tailscale...",
                                [ts, "down" if v["on"] else "up"],
                                f"Tailscale {'desligado' if v['on'] else 'ligado'}")
            return self._bg(f"{'A desligar' if v['on'] else 'A ligar'} {v['name']}...",
                            ["nmcli", "--wait", "40", "connection", "down" if v["on"] else "up", "uuid", v["uuid"]],
                            f"{v['name']} {'desligada' if v['on'] else 'ligada'}")
        return None


# ------------------------------------------------------------------ volume e brilho do uConsole

class ConsoleProvider(Provider):
    """Volume (PipeWire, wpctl) e brilho do ecrã do uConsole (/sys/class/backlight)."""
    SINK = "@DEFAULT_AUDIO_SINK@"

    def __init__(self, node, app):
        super().__init__(node, app)
        self.step = int(node.get("volume_step", 5))
        self.max_vol = int(node.get("volume_max", 100))
        bl = sorted(Path("/sys/class/backlight").glob("*"))
        self.bl = Path(node["backlight"]) if node.get("backlight") else (bl[0] if bl else None)

    # ---- som
    def volume(self) -> tuple[int | None, bool]:
        try:
            out = subprocess.run(["wpctl", "get-volume", self.SINK], capture_output=True, text=True,
                                 timeout=3).stdout
            m = re.search(r"Volume:\s*([\d.]+)", out)
            return (round(float(m.group(1)) * 100) if m else None), "MUTED" in out
        except (OSError, subprocess.TimeoutExpired):
            return None, False

    def _wpctl(self, *args) -> bool:
        try:
            return subprocess.run(["wpctl", *args], capture_output=True, timeout=3).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    # ---- ecrã
    def brightness(self) -> tuple[int, int] | None:
        if not self.bl:
            return None
        try:
            return int((self.bl / "brightness").read_text()), int((self.bl / "max_brightness").read_text())
        except (OSError, ValueError):
            return None

    def _set_bl(self, v: int) -> bool:
        b = self.brightness()
        if not b:
            return False
        v = max(0, min(b[1], v))
        try:
            (self.bl / "brightness").write_text(str(v))
            return True
        except OSError:   # sem permissão (grupo video): tenta o brightnessctl
            try:
                return subprocess.run(["brightnessctl", "-d", self.bl.name, "set", str(v)], capture_output=True,
                                      timeout=3).returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                return False

    def summary(self) -> str:
        v, mute = self.volume()
        b = self.brightness()
        parts = ["mudo" if mute else f"som {v}%" if v is not None else ""]
        if b:
            parts.append(f"ecrã {b[0]}/{b[1]}")
        return " · ".join(p for p in parts if p)

    PAGES = ["Som", "Ecrã"]

    def pages(self) -> int:
        return len(self.PAGES)

    def render(self, page: int = 0) -> dict:
        """Duas páginas com 3 botões cada (uma linha cabe no ecrã; 6 botões passavam para fora)."""
        title = f"uConsole · {self.PAGES[page]}"
        if page == 0:
            v, mute = self.volume()
            if v is None:
                return {"title": title, "tpl": "text", "text": "Sem saída de áudio (PipeWire/wpctl)."}
            rows = [["Volume", f"{v}%" + (" · mudo" if mute else ""), "sub" if mute else "ok"],
                    ["Ecrã (swipe)", "brilho do uConsole", "sub"]]
            btns = [{"id": "vol-", "label": "-", "color": "#2F81F7"},
                    {"id": "vol+", "label": "+", "color": "#2F81F7"},
                    {"id": "mute", "label": "Som" if mute else "Mudo", "color": "ok" if mute else "warn"}]
        else:
            b = self.brightness()
            if not b:
                return {"title": title, "tpl": "text", "text": "Sem controlo do brilho do ecrã."}
            rows = [["Brilho", f"{b[0]} de {b[1]}", "ok"], ["Som (swipe)", "volume do uConsole", "sub"]]
            btns = [{"id": "bl-", "label": "-", "color": "#8957E5"},
                    {"id": "bl+", "label": "+", "color": "#8957E5"},
                    {"id": "blmax", "label": "Máx", "color": "#8957E5"}]
        return {"title": title, "tpl": "kv", "rows": rows, "buttons": btns}

    def on_button(self, btn_id: str):
        if btn_id in ("vol-", "vol+"):
            v, mute = self.volume()
            if v is None:
                return ("Sem saída de áudio", "err")
            if btn_id == "vol+" and v >= self.max_vol:
                return (f"Volume no máximo ({self.max_vol}%)", "info")
            self._wpctl("set-volume", "-l", str(self.max_vol / 100), self.SINK,
                        f"{self.step}%{'+' if btn_id == 'vol+' else '-'}")
            if mute and btn_id == "vol+":
                self._wpctl("set-mute", self.SINK, "0")
            return None
        if btn_id == "mute":
            self._wpctl("set-mute", self.SINK, "toggle")
            return None
        if btn_id in ("bl-", "bl+", "blmax"):
            b = self.brightness()
            if not b:
                return ("Sem controlo do brilho", "err")
            nv = b[1] if btn_id == "blmax" else b[0] + (1 if btn_id == "bl+" else -1)
            if not 0 <= nv <= b[1]:
                return ("Brilho no " + ("máximo" if nv > b[1] else "mínimo"), "info")
            return None if self._set_bl(nv) else ("Sem permissão para o brilho (grupo video)", "err")
        return None


# ------------------------------------------------------------------ janelas abertas no uConsole

class WindowsProvider(Provider):
    """Programas abertos no uConsole (labwc, protocolo wlr-foreign-toplevel em wltop.py), em boxes com o
    ícone de cada um. Um toque abre a janela com Mostrar (traz para a frente), Minimizar e Fechar."""
    ACTIVE_BG = "#1C2B45"

    def __init__(self, node, app):
        super().__init__(node, app)
        self._cache: tuple[float, list[dict]] = (0.0, [])
        self.error = ""
        self.sel: dict | None = None                 # janela aberta no detalhe
        self.icons = dict(node.get("icons", {}))     # app_id -> imagem, para programas sem .desktop
        self.hide = set(node.get("hide", []))        # app_id que não aparecem

    def windows(self, max_age: float = 1.0) -> list[dict]:
        t, wins = self._cache
        if time.monotonic() - t < max_age:
            return wins
        try:
            wins = [w for w in wltop.windows() if w["app_id"] not in self.hide]
            self.error = ""
        except (OSError, wltop.WaylandError) as e:
            wins, self.error = [], str(e)
        self._cache = (time.monotonic(), wins)
        return wins

    def _info(self, w: dict) -> tuple[str, str]:
        """(nome do programa, imagem) a partir do .desktop do app_id."""
        d = xdgapps.by_app_id(w["app_id"]) or {}
        name = d.get("label") or w["app_id"] or "?"
        return name, self.icons.get(w["app_id"]) or d.get("icon") or w["app_id"]

    @staticmethod
    def _state(w: dict) -> tuple[str, str]:
        if w["active"]:
            return "em uso", "#3FB950"
        if w["minimized"]:
            return "minimizada", "#8B98A5"
        return "aberta", "#58A6FF"

    def summary(self) -> str:
        wins = self.windows()
        if self.error:
            return "indisponível"
        return f"{len(wins)} aberta{'s' if len(wins) != 1 else ''}" if wins else "nenhuma aberta"

    def render(self, page: int = 0) -> dict:
        wins = self.windows()
        if self.error:
            return {"tpl": "text", "text": f"Não foi possível ler as janelas.\n{self.error}"}
        if not wins:
            return {"tpl": "text", "text": "Nenhum programa aberto no uConsole."}
        count: dict[str, int] = {}
        for w in wins:
            count[w["app_id"]] = count.get(w["app_id"], 0) + 1
        items = []
        for w in wins:
            name, img = self._info(w)
            st, col = self._state(w)
            # com duas janelas do mesmo programa, o título distingue-as
            label = (w["title"] or name) if count[w["app_id"]] > 1 else name
            it = {"id": f"w:{w['idx']}", "label": label[:32], "img": img, "icon": "list",
                  "sub": st, "sub_color": col}
            if w["active"]:
                it["bg"] = self.ACTIVE_BG
            items.append(it)
        return {"tpl": "menu", "layout": "grid", "items": items}

    def _find(self) -> dict | None:
        s = self.sel
        if not s:
            return None
        wins = self.windows()
        return next((w for w in wins if w["app_id"] == s["app_id"] and w["title"] == s["title"]), None) or \
            next((w for w in wins if w["app_id"] == s["app_id"] and w["idx"] == s["idx"]), None)

    def render_detail(self, kind: str) -> dict:
        w = self._find()
        if not w:
            return {"tpl": "text", "text": "Esta janela já foi fechada."}
        self.sel = w   # o título pode mudar (ex.: o terminal mostra a pasta)
        name, _ = self._info(w)
        st, _ = self._state(w)
        if w["maximized"] and not w["minimized"]:
            st += " · maximizada"
        if w["fullscreen"]:
            st += " · ecrã inteiro"
        rows = [["Janela", w["title"][:60] or "(sem título)"], ["Programa", name],
                ["Estado", st, "ok" if w["active"] else "sub"]]
        btns = [{"id": "front", "label": "Mostrar", "color": "#2F81F7"}]
        if not w["minimized"]:
            btns.append({"id": "min", "label": "Minimizar", "color": "#8957E5"})
        ask = f"Fechar {name}? O que não estiver gravado pode perder-se."
        if len(ask.encode()) > 78:   # o ESP guarda até 80 bytes por confirmação
            ask = f"Fechar {name[:40]}?"
        btns.append({"id": "close", "label": "Fechar", "color": "err", "confirm": ask})
        return {"tpl": "kv", "rows": rows, "buttons": btns}

    def on_tap(self, item_id: str):
        if not item_id.startswith("w:"):
            return None
        idx = int(item_id[2:])
        w = next((w for w in self.windows(max_age=0) if w["idx"] == idx), None)
        if not w:
            return ("Esta janela já foi fechada", "warn")
        self.sel = w
        return {"id": "win", "label": self._info(w)[0][:24], "dynamic": "win", "owner": self.node["id"]}

    def on_button(self, btn_id: str):
        action = {"front": "activate", "min": "minimize", "close": "close"}.get(btn_id)
        if not action:
            return None
        w = self._find()
        if not w:
            return ("back", "Esta janela já foi fechada")
        try:
            ok = wltop.act(w["idx"], w["app_id"], w["title"], action)
        except (OSError, wltop.WaylandError) as e:
            return (f"Falhou: {str(e)[:60]}", "err")
        self._cache = (0.0, [])
        name = self._info(w)[0]
        if not ok:
            return ("back", "Esta janela já foi fechada")
        if action == "close":
            self.sel = None
            return ("back", f"A fechar {name}")
        return (f"{name}: {'à frente' if action == 'activate' else 'minimizado'}", "ok")


# ------------------------------------------------------------------ câmara (CamDeck)

class CameraProvider(Provider):
    """Câmara do CamDeck (XIAO ESP32-S3 Sense, servidor camd no uConsole). Páginas: Visor (vídeo ao
    vivo, com Foto e Gravar por cima da imagem), Galeria (fotos e vídeos um a um; os vídeos tocam no
    ecrã, sem som) e Estado. As imagens correm numa thread: cada quadro é reduzido para o tamanho do
    canvas, enviado em JPEG ({"t":"jpg"}) e o seguinte só sai depois do "jpgack" do ESP."""
    VIDEO_SIZES = ["VGA", "SVGA", "XGA", "HD"]
    PHOTO_SIZES = ["HD", "UXGA", "QXGA"]
    CHUNK = 5400                 # bytes por linha (base64 ~7,2 KB; o ESP aceita linhas até 8 KB)
    JPG_MAX = 24000              # o C6 guarda JPEG até 24 KB (o DashDeck³ até 64 KB: 60 KB em _compose)
    REC = "#DA3633"
    P_VISOR, P_GALLERY, P_INFO = 0, 1, 2

    def __init__(self, node, app):
        super().__init__(node, app)
        self.cam = camclient.CamClient(node.get("url", "http://127.0.0.1:8090"))
        self.quality = int(node.get("quality", 70))
        self._st: tuple[float, dict | None, str] = (0.0, None, "")
        self._thread: threading.Thread | None = None
        self._box = (0, 0)
        self._flash: tuple[float, bytes] | None = None   # foto acabada de tirar (mostrada 1,5 s)
        self._busy = False
        self.fps = 0.0
        self.dec_ms = 0
        self._font = None
        self._frame_n = -1
        # ecrã que mostra a câmara: os providers são partilhados e app.session muda a cada evento, por isso as
        # threads usam a sessão guardada no último render (não a "atual" do motor)
        self._sess = None
        # galeria
        self._gl: tuple[float, list[dict]] = (0.0, [])
        self._gname = ""                                 # ficheiro mostrado
        self._gsent: tuple = (None, 0.0)                 # (chave, quando) da última imagem enviada
        self._thumbs: dict[str, bytes] = {}
        self._play: dict | None = None                   # vídeo a tocar
        self._del: dict | None = None

    # ---- estado do camd
    def state(self, max_age: float = 1.5) -> tuple[dict | None, str]:
        t, st, err = self._st
        if time.monotonic() - t < max_age:
            return st, err
        try:
            st, err = self.cam.state(), ""
        except camclient.CamError as e:
            st, err = None, str(e)
        self._st = (time.monotonic(), st, err)
        return st, err

    def _fresh(self) -> None:
        self._st = (0.0, None, "")

    @staticmethod
    def _mmss(sec: float) -> str:
        m, s = divmod(int(sec), 60)
        return f"{m}:{s:02d}"

    def summary(self) -> str:
        st, err = self.state()
        if err:
            return "parada"
        if st["rec"]["recording"]:
            return f"a gravar {self._mmss(st['rec']['elapsed'])}"
        return "pronta" if st["camera"].get("ready") else "desligada"

    def pages(self) -> int:
        return 3

    # ---- telas
    def _canvas(self, title: str) -> tuple[dict, dict, bool]:
        self._sess = getattr(self.app, "session", None)
        W, H = self.app.canvas_area()
        portrait = W < H
        if portrait:
            H = W * 3 // 4
        self._box = (W, H)
        plot = {"w": W, "h": H, "center": False, "cross": False, "pts": []}
        return plot, {"tpl": "plot", "title": title, "plot": plot, "buttons": []}, portrait

    @staticmethod
    def _down(out: dict, plot: dict, err: str) -> dict:
        plot["msg"] = "CamDeck parado"
        out["buttons"] = [{"id": "start", "label": "Ligar o CamDeck", "color": "ok"}]
        out["rows"] = [["Erro", err[:60], "err"]]
        return out

    def render(self, page: int = 0) -> dict:
        st, err = self.state()
        if page == self.P_INFO:
            return self._info(st, err)
        if page == self.P_GALLERY:
            return self._gallery(err)
        plot, out, portrait = self._canvas("Câmara")
        if err:
            return self._down(out, plot, err)
        cam, rec = st["camera"], st["rec"]
        if not cam.get("ready"):
            plot["msg"] = "Câmara a arrancar..." if cam.get("connected") else "Câmara desligada\nLigue-a à USB"
            return out
        self._ensure_thread()
        plot.update(live=True, msg="A ligar o vídeo...")
        plot["ctrl"] = [["snap", "bl", "Foto"],
                        ["rec", "br", "Parar", self.REC] if rec["recording"] else ["rec", "br", "Gravar"]]
        if portrait:
            out["rows"] = [["Vídeo", f"{cam.get('stream_size')} · {st['stat'].get('fps', 0):.0f} fps"],
                           ["Gravação", f"a gravar {self._mmss(rec['elapsed'])}" if rec["recording"] else "parada",
                            "err" if rec["recording"] else "sub"]]
        return out

    def _info(self, st: dict | None, err: str) -> dict:
        out = {"tpl": "kv", "title": "Câmara · Estado"}
        if err:
            out["rows"] = [["CamDeck", "parado", "err"], ["Erro", err[:60]]]
            out["buttons"] = [{"id": "start", "label": "Ligar o CamDeck", "color": "ok"}]
            return out
        cam, stat, rec, info = st["camera"], st["stat"], st["rec"], st["camera"].get("info", {})
        ready = cam.get("ready")
        rows = [["Câmara", f"{info.get('sensor', '?')} · fw {info.get('fw', '?')}" if ready else
                 ("a arrancar" if cam.get("connected") else "desligada da USB"), "ok" if ready else "warn"]]
        if ready:
            rows.append(["Vídeo", f"{cam.get('stream_size')} · {stat.get('fps', 0):.0f} fps"
                         if stat.get("streaming") else f"{cam.get('stream_size')} · parado"])
            rows.append(["Fotos", str(cam.get("snap_size") or "?")])
            if self.fps:
                rows.append(["Visor", f"{self.fps:.1f} q/s · {self.dec_ms} ms no ESP"])
            if stat.get("temp") is not None:
                rows.append(["Temperatura", f"{stat['temp']:.0f} °C"])
        rows.append(["Gravação", f"a gravar {self._mmss(rec['elapsed'])}" if rec["recording"] else
                     ("a converter" if rec.get("processing") else "parada"),
                     "err" if rec["recording"] else "sub"])
        disk = st.get("disk") or {}
        if disk.get("free"):
            rows.append(["Disco", f"{disk['free'] / 1e9:.0f} GB livres"])
        out["rows"] = rows
        btns = []
        if ready:
            btns = [{"id": "vsize", "label": f"Vídeo {cam.get('stream_size')}", "color": "#2F81F7"},
                    {"id": "psize", "label": f"Fotos {cam.get('snap_size')}", "color": "#8957E5"}]
        btns.append({"id": "open", "label": "Abrir", "color": "#238636"})
        out["buttons"] = btns
        return out

    # ---- galeria
    def _gitems(self, max_age: float = 10.0) -> list[dict]:
        t, items = self._gl
        if time.monotonic() - t > max_age:
            try:
                items = self.cam.media()
            except camclient.CamError:
                pass
            self._gl = (time.monotonic(), items)
        return items

    def _gsel(self) -> tuple[int, dict | None]:
        items = self._gitems()
        if not items:
            return -1, None
        i = next((k for k, it in enumerate(items) if it["name"] == self._gname), 0)
        self._gname = items[i]["name"]
        return i, items[i]

    @staticmethod
    def _when(it: dict) -> str:
        return time.strftime("%d/%m %H:%M", time.localtime(it.get("mtime", 0)))

    @staticmethod
    def _size(n: int) -> str:
        return f"{n / 1048576:.1f} MB".replace(".", ",") if n >= 1048576 else f"{n // 1024} KB"

    def _gallery(self, err: str) -> dict:
        plot, out, portrait = self._canvas("Câmara · Galeria")
        if err:
            return self._down(out, plot, err)
        i, it = self._gsel()
        if not it:
            plot["msg"] = "Sem fotos nem vídeos"
            return out
        self._ensure_thread()
        plot.update(live=True, msg="A carregar...")
        ctrl = [["prev", "l", ""], ["next", "r", ""], ["del", "br", "Apagar"]]
        if it["kind"] == "videos":
            playing = bool(self._play and self._play["name"] == it["name"])
            ctrl.append(["play", "bl", "Parar", self.REC] if playing else ["play", "bl", "Ver"])
        plot["ctrl"] = ctrl
        if portrait:
            kind = f"vídeo {self._mmss(it.get('duration', 0))}" if it["kind"] == "videos" else "foto"
            out["rows"] = [["Ficheiro", it["name"]], [kind.capitalize(), f"{self._when(it)} · {self._size(it['bytes'])}"]]
        return out

    def _thumb(self, it: dict) -> bytes:
        key = f"{it['kind']}/{it['name']}"
        if key not in self._thumbs:
            if len(self._thumbs) > 30:
                self._thumbs.clear()
            self._thumbs[key] = self.cam.thumb(it["kind"], it["name"])
        return self._thumbs[key]

    def _gallery_jpeg(self) -> bytes | None:
        """Imagem seguinte da galeria, ou None se não houver nada novo para mostrar."""
        play = self._play
        if play:
            if play.get("done"):
                self._stop_play()
                self.app.events.put(("refresh", None))   # o botão volta a "Ver"
                return None
            n, src = play["frame"]
            if n == play["sent"]:
                return None
            play["sent"] = n
            pos = time.monotonic() - play["t0"]
            return self._compose(src, lambda d, w, h: self._label(
                d, w, f"▶ {self._mmss(pos)} / {self._mmss(play['dur'])}", (255, 255, 255)))
        i, it = self._gsel()
        if not it:
            return None
        key = (it["name"], self._box, len(self._gl[1]))
        if key == self._gsent[0] and time.monotonic() - self._gsent[1] < 3.0:
            return None   # (reenviada a cada 3 s: uma tela refeita apaga o canvas)
        n = len(self._gl[1])
        video = it["kind"] == "videos"
        text = f"{i + 1}/{n} · {self._when(it)}" + (f" · {self._mmss(it.get('duration', 0))}" if video else "")

        def deco(d, w, h):
            self._label(d, w, text, (255, 255, 255))
            if video:   # símbolo de "tocar" ao centro
                cx, cy, r = w // 2, h // 2, 16
                d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(0, 0, 0), outline=(255, 255, 255), width=2)
                d.polygon([(cx - 5, cy - 8), (cx - 5, cy + 8), (cx + 9, cy)], fill=(255, 255, 255))

        data = self._compose(self._thumb(it), deco)
        self._gsent = (key, time.monotonic())
        return data

    def _start_play(self, it: dict) -> None:
        self._stop_play()
        W, H = self._box
        play = {"name": it["name"], "frame": (0, b""), "sent": 0, "t0": time.monotonic(),
                "dur": it.get("duration", 0), "proc": None, "file": None}
        self._play = play

        def run():
            import tempfile
            try:
                data = self.cam.download("videos", it["name"])
                d = "/dev/shm" if os.path.isdir("/dev/shm") else None
                fd, path = tempfile.mkstemp(suffix=".mp4", prefix="dashd-cam-", dir=d)
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                play["file"] = path
                if self._play is not play:
                    return
                proc = subprocess.Popen(
                    ["ffmpeg", "-hide_banner", "-loglevel", "error", "-re", "-i", path, "-an",
                     "-vf", f"scale={W}:{H}:force_original_aspect_ratio=decrease",
                     "-c:v", "mjpeg", "-q:v", "5", "-f", "image2pipe", "-"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                play["proc"] = proc
                play["t0"] = time.monotonic()
                buf, n = b"", 0
                while True:
                    chunk = proc.stdout.read(16384)
                    if not chunk:
                        break
                    buf += chunk
                    while True:   # cada quadro MJPEG acaba em FFD9 (não aparece dentro dos dados)
                        end = buf.find(b"\xff\xd9")
                        if end < 0:
                            break
                        n += 1
                        play["frame"] = (n, buf[:end + 2])
                        buf = buf[end + 2:]
            except (camclient.CamError, OSError) as e:
                self._toast(f"Vídeo falhou: {str(e)[:50]}", "err")
            finally:
                play["done"] = True

        threading.Thread(target=run, daemon=True, name="video").start()

    def _stop_play(self) -> None:
        play, self._play = self._play, None
        if not play:
            return
        play["done"] = True
        p = play.get("proc")
        if p and p.poll() is None:
            p.kill()
        if play.get("file"):
            try:
                os.remove(play["file"])
            except OSError:
                pass
        self._gsent = (None, 0.0)

    def render_detail(self, kind: str) -> dict:
        it = self._del
        if kind != "del" or not it:
            return {"tpl": "text", "text": "Nada para apagar."}
        video = it["kind"] == "videos"
        rows = [["Ficheiro", it["name"]],
                ["Tipo", f"vídeo · {self._mmss(it.get('duration', 0))}" if video else "foto"],
                ["Data", self._when(it)], ["Tamanho", self._size(it["bytes"])]]
        return {"tpl": "kv", "rows": rows,
                "buttons": [{"id": "delok", "label": "Apagar", "color": "err",
                             "confirm": f"Apagar {'este vídeo' if video else 'esta foto'}? Não se pode desfazer."}]}

    # ---- envio das imagens
    def _page_shown(self) -> int | None:
        a = self._sess or self.app
        if not a.esp_ready or not a.stack or a.stack[-1].get("id") != self.node["id"]:
            return None
        pg = a.page.get(self.node["id"], 0)
        return pg if pg in (self.P_VISOR, self.P_GALLERY) else None

    def _ensure_thread(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._stream, daemon=True, name="camara")
        self._thread.start()

    def on_leave(self) -> None:
        self.fps = 0.0   # a thread vê que a tela saiu e acaba sozinha
        self._stop_play()

    def _stream(self) -> None:
        away, n, t0 = 0, 0, time.monotonic()
        while True:
            pg = self._page_shown()
            if pg is None:
                away += 1
                if away > 15:      # 3 s fora: acaba (o render volta a ligá-la)
                    self._stop_play()
                    return
                time.sleep(0.2)
                continue
            away = 0
            if pg != self.P_GALLERY and self._play:
                self._stop_play()
            try:
                data = self._next_jpeg() if pg == self.P_VISOR else self._gallery_jpeg()
            except camclient.CamError as e:
                log.info("câmara: %s", e)
                self._fresh()
                self.app.events.put(("refresh", None))
                time.sleep(2)
                continue
            except Exception:
                log.exception("câmara: quadro")
                time.sleep(1)
                continue
            if data is None:
                time.sleep(0.04)
                continue
            if data and self._send(data) and pg == self.P_VISOR:
                n += 1
            if self._relay() and pg == self.P_VISOR:
                time.sleep(0.4)   # pelo relay, no máximo ~2 quadros por segundo
            dt = time.monotonic() - t0
            if dt >= 3:
                self.fps, n, t0 = n / dt, 0, time.monotonic()

    def _compose(self, src: bytes, deco=None) -> bytes:
        """JPEG reduzido ao canvas (sem deformar), com `deco(draw, w, h)` por cima."""
        from PIL import Image, ImageDraw
        W, H = self._box
        img = Image.open(io.BytesIO(src))
        img.draft("RGB", (W, H))   # o JPEG já é descodificado reduzido (muito mais rápido)
        img = img.convert("RGB")
        k = min(W / img.width, H / img.height)
        if abs(k - 1) > 0.01:
            img = img.resize((max(16, round(img.width * k)), max(16, round(img.height * k))), Image.BILINEAR)
        if deco:
            deco(ImageDraw.Draw(img), img.width, img.height)
        jmax = 60000 if getattr(self._sess, "kind", "") == "deck3" else self.JPG_MAX
        quals = (self.quality, 50, 35)
        if self._relay():   # pela Internet (relay): quadros leves (a quota do broker é pouca)
            jmax, quals = 14000, (40, 30, 20)
        for q in quals:
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=q)
            if buf.tell() <= jmax:
                return buf.getvalue()
        return b""

    def _next_jpeg(self) -> bytes:
        flash = self._flash
        if flash and time.monotonic() < flash[0]:
            def deco(d, w, h):
                d.rectangle((0, 0, w - 1, h - 1), outline=(255, 255, 255), width=2)
                self._label(d, w, "FOTO", (255, 255, 255))
            return self._compose(flash[1], deco)
        self._frame_n, src = self.cam.frame(self._frame_n)   # espera por um quadro novo
        st, _ = self.state(max_age=1.0)
        if st and st["rec"]["recording"]:
            text = "REC " + self._mmss(st["rec"]["elapsed"])
            return self._compose(src, lambda d, w, h: self._label(d, w, text, (255, 80, 70), dot=True))
        return self._compose(src)

    def _label(self, d, w: int, text: str, col, dot: bool = False) -> None:
        from PIL import ImageFont
        if self._font is None:
            try:
                self._font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 11)
            except OSError:
                self._font = ImageFont.load_default()
        tw = d.textlength(text, font=self._font) + (12 if dot else 0)
        x, y = (w - tw) / 2, 4
        d.rounded_rectangle((x - 5, y - 2, x + tw + 5, y + 14), 5, fill=(0, 0, 0))
        if dot:
            d.ellipse((x, y + 2, x + 8, y + 10), fill=col)
            x += 12
        d.text((x, y), text, font=self._font, fill=col)

    def _send(self, data: bytes) -> bool:
        link, nid = (self._sess or self.app).link, self.node["id"]
        q = link.jpg_acks
        while not q.empty():
            q.get_nowait()
        for off in range(0, len(data), self.CHUNK):
            msg = {"t": "jpg", "id": nid, "off": off, "d": base64.b64encode(data[off:off + self.CHUNK]).decode()}
            if off == 0:
                msg["size"] = len(data)
            if off + self.CHUNK >= len(data):
                msg["last"] = True
            link.send(msg, raw=True)
        try:
            ack = q.get(timeout=2)
        except queue.Empty:
            return False
        self.dec_ms = int(ack.get("ms", 0))
        return bool(ack.get("ok"))

    def _relay(self) -> bool:
        """O ecrã que mostra a câmara está ligado pelo relay (fora de casa)."""
        dev = getattr(self._sess, "dev", None)
        return bool(getattr(dev, "hello", {}).get("relay")) if dev else False

    def _toast(self, text: str, level: str) -> None:
        """Aviso a partir de uma thread: vai pela fila do motor, para o ecrã que mostra a câmara."""
        ev = getattr(getattr(self._sess, "link", None), "events", None)
        if ev is not None:
            ev.put(("toast", (text, level)))
        else:
            self.app.events.put(("toast", (text, level)))

    # ---- botões
    def _snap(self) -> None:
        try:
            r = self.cam.snap()
            self._gl = (0.0, self._gl[1])   # a galeria volta a ler a lista
            try:
                self._flash = (time.monotonic() + 1.5, self.cam.thumb("photos", r["name"]))
            except camclient.CamError:
                pass
            self._toast(f"Foto guardada ({r.get('bytes', 0) // 1024} KB)", "ok")
        except camclient.CamError as e:
            self._toast(f"Foto falhou: {str(e)[:50]}", "err")
        finally:
            self._busy = False

    def _gallery_button(self, btn_id: str):
        if btn_id == "delok":
            it, self._del = self._del, None
            if not it:
                return ("back", "Nada para apagar")
            if self._play and self._play["name"] == it["name"]:
                self._stop_play()
            items = self._gitems()
            i = next((k for k, x in enumerate(items) if x["name"] == it["name"]), 0)
            self.cam.delete(it["kind"], it["name"])
            rest = [x for x in items if x["name"] != it["name"]]
            self._gname = rest[min(i, len(rest) - 1)]["name"] if rest else ""
            self._gl = (0.0, rest)
            self._thumbs.pop(f"{it['kind']}/{it['name']}", None)
            return ("back", "Vídeo apagado" if it["kind"] == "videos" else "Foto apagada")
        i, it = self._gsel()
        if not it:
            return ("Sem fotos nem vídeos", "info")
        items = self._gl[1]
        if btn_id in ("prev", "next"):
            self._stop_play()
            self._gname = items[(i + (1 if btn_id == "next" else -1)) % len(items)]["name"]
            self._gsent = (None, 0.0)
            return None
        if btn_id == "play":
            if self._play and self._play["name"] == it["name"]:
                self._stop_play()
            else:
                self._start_play(it)
            return None
        if btn_id == "del":
            self._stop_play()
            self._del = it
            return {"id": "camdel", "label": "Apagar", "dynamic": "del", "owner": self.node["id"]}
        return None

    def on_button(self, btn_id: str):
        if btn_id == "start":
            r = subprocess.run(["systemctl", "--user", "start", "camd"], capture_output=True, text=True, timeout=15)
            self._fresh()
            return ("CamDeck a arrancar", "ok") if r.returncode == 0 else \
                (f"Falhou: {(r.stderr or '?').strip()[:60]}", "err")
        if btn_id == "open":
            env = dict(os.environ, XDG_RUNTIME_DIR=os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"),
                       WAYLAND_DISPLAY=os.environ.get("WAYLAND_DISPLAY", "wayland-0"))
            spawn_detached(["xdg-open", self.cam.url + "/"], env=env)
            return ("CamDeck aberto no uConsole", "ok")
        try:
            if btn_id in ("prev", "next", "play", "del", "delok"):
                return self._gallery_button(btn_id)
        except camclient.CamError as e:
            return (str(e)[:60], "err")
        st, err = self.state(max_age=0)
        if err:
            return (err[:60], "err")
        try:
            if btn_id == "snap":
                if self._busy:
                    return ("Ainda a tirar a foto", "info")
                self._busy = True
                threading.Thread(target=self._snap, daemon=True, name="foto").start()
                return None
            if btn_id == "rec":
                on = not st["rec"]["recording"]
                self.cam.record(on)
                self._fresh()
                if not on:
                    self._gl = (0.0, self._gl[1])
                return ("A gravar", "ok") if on else ("Gravação parada: a converter para MP4", "ok")
            if btn_id in ("vsize", "psize"):
                cam = st["camera"]
                avail = {s["name"] for s in cam.get("info", {}).get("sizes", [])}
                opts = [s for s in (self.VIDEO_SIZES if btn_id == "vsize" else self.PHOTO_SIZES) if s in avail]
                cur = cam.get("stream_size" if btn_id == "vsize" else "snap_size")
                nxt = opts[(opts.index(cur) + 1) % len(opts)] if cur in opts else opts[-1]
                if btn_id == "vsize":
                    self.cam.set("framesize", nxt)
                else:
                    self.cam.prefs(snap_size=nxt)
                self._fresh()
                return (f"{'Vídeo' if btn_id == 'vsize' else 'Fotos'}: {nxt}", "ok")
        except camclient.CamError as e:
            self._fresh()
            return (str(e)[:60], "err")
        return None


# ------------------------------------------------------------------ ações (Stocks)

class StocksProvider(Provider):
    """Cotações (Yahoo Finance) em boxes: logotipo, nome e cotação, e a variação do dia (verde a subir,
    vermelho a descer). Um toque abre o gráfico do dia; com swipe, as informações."""
    UP, DOWN, FLAT = "#3FB950", "#F85149", "#8B98A5"
    CUR = {"USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥"}

    def __init__(self, node, app):
        super().__init__(node, app)
        self.items = [dict(s) for s in node.get("symbols", [])]
        self.quotes = stocks.Quotes([s["sym"] for s in self.items], fast=float(node.get("refresh", 60)),
                                    crops={s["sym"]: s["logo_crop"] for s in self.items if "logo_crop" in s})
        self.sel = ""

    # ---- formatação
    def _money(self, v, cur: str) -> str:
        if v is None:
            return "?"
        txt = f"{v:,.2f}".replace(",", " ").replace(".", ",")
        sym = self.CUR.get(cur, "")
        return f"{sym}{txt}" if sym else f"{txt} {cur}"   # símbolo à frente, como $350,77 e €265,40

    @staticmethod
    def _change(q: dict) -> tuple[float, float] | None:
        if not q or q.get("price") is None or not q.get("prev"):
            return None
        d = q["price"] - q["prev"]
        return d, d / q["prev"] * 100

    def _color(self, ch) -> str:
        if not ch or abs(ch[1]) < 0.005:
            return self.FLAT
        return self.UP if ch[1] > 0 else self.DOWN

    @staticmethod
    def _pct(ch) -> str:
        return f"{ch[1]:+.2f}%".replace(".", ",") if ch else ""

    @staticmethod
    def _open(q: dict) -> bool:
        now = time.time()
        return bool(q.get("start")) and q["start"] <= now <= q.get("end", 0)

    def summary(self) -> str:
        self.quotes.touch()
        qs = [self.quotes.data.get(s["sym"]) for s in self.items]
        chs = [self._change(q) for q in qs if q]
        if not chs:
            return "a carregar..." if not self.quotes.errors else "sem ligação"
        up = sum(1 for c in chs if c and c[1] > 0)
        return f"{up} a subir · {len(chs) - up} a descer"

    def render(self, page: int = 0) -> dict:
        self.quotes.touch(screen=True)
        items = []
        for s in self.items:
            q = self.quotes.data.get(s["sym"])
            name = s.get("name") or s["sym"]
            it = {"id": f"q:{s['sym']}", "icon": "bars"}
            logo = self.quotes.logos.get(s["sym"])
            if logo:
                it["img"] = logo
            if q:
                ch = self._change(q)
                up = ch and ch[1] >= 0.005
                down = ch and ch[1] <= -0.005
                it.update(label=name, value=self._money(q["price"], q["cur"]),   # cotação em letra maior
                          sub=self._pct(ch), sub_color=self._color(ch),
                          mark="up" if up else "down" if down else "",           # seta no canto sup. esq.
                          mark_color=self._color(ch),
                          dot=self.UP if self._open(q) else self.DOWN)          # bolsa aberta / fechada
            else:   # campos sempre presentes: a box é criada já com a cotação e os cantos
                err = self.quotes.errors.get(s["sym"])
                it.update(label=name, value="—", value_color=self.FLAT, mark="", dot="",
                          sub="sem dados" if err else "a carregar...", sub_color=self.FLAT)
            items.append(it)
        return {"tpl": "menu", "layout": "grid", "items": items, "icon_size": 60}   # logotipos mais pequenos (cubo)

    def on_tap(self, item_id: str):
        if not item_id.startswith("q:"):
            return None
        self.sel = item_id[2:]
        name = next((s.get("name") for s in self.items if s["sym"] == self.sel), self.sel)
        return {"id": "stock", "label": name or self.sel, "dynamic": "q", "owner": self.node["id"]}

    def detail_pages(self, kind: str) -> int:
        return 2    # 1.ª gráfico do dia, 2.ª informações (swipe)

    def on_button(self, btn_id: str):
        if btn_id == "info":   # toque na cotação por cima do gráfico: vai às informações
            self.app.page["stock"] = 1
            self.app.show()
        return None

    def render_detail(self, kind: str, page: int = 0) -> dict:
        self.quotes.touch(screen=True)
        q = self.quotes.data.get(self.sel)
        if not q:
            return {"tpl": "text", "text": f"Sem dados de {self.sel}.\n{self.quotes.errors.get(self.sel, '')}"}
        ch = self._change(q)
        col = self._color(ch)
        return self._info(q, ch, col) if page == 1 else self._chart(q, ch, col)

    @staticmethod
    def _session(q: dict) -> tuple[float, float]:
        """Início e fim da sessão dos dados. Antes da abertura o Yahoo dá a sessão de hoje mas os
        valores da anterior (ex.: Siemens de madrugada): recua a sessão os dias que for preciso
        (fim de semana incluído) para os pontos não ficarem todos espremidos no início."""
        ts = q["times"]
        t0, t1 = q.get("start") or ts[0], q.get("end") or ts[-1]
        if ts and ts[0] < t0:
            k = math.ceil((t0 - ts[0]) / 86400 - 0.05)
            t0, t1 = t0 - k * 86400, t1 - k * 86400
        return min(t0, ts[0]), max(t1, ts[-1])

    def _chart(self, q: dict, ch, col: str) -> dict:
        """Gráfico do dia na tela toda: cotação e variação no canto superior esquerdo, dia da sessão
        no direito, valores (máx., meio, mín.) à direita e as horas por baixo."""
        pw, ph = self.app.canvas_area()
        plot = {"w": pw, "h": ph, "center": False, "cross": False, "pts": [],
                "ctrl": [["info", "tl", f"{self._money(q['price'], q['cur'])}  {self._pct(ch)}".strip(), col]]}
        ys, ts = q["closes"], q["times"]
        if len(ys) < 2:
            plot["msg"] = "Sem gráfico do dia"
            return {"tpl": "plot", "plot": plot}
        t0, t1 = self._session(q)
        prev = q["prev"]
        lo, hi = min(ys + [prev or ys[0]]), max(ys + [prev or ys[0]])
        pad = (hi - lo) * 0.06 or hi * 0.01 or 1
        vlo, vhi = lo - pad, hi + pad
        top, bot = 34, ph - 16             # espaço para a cotação em cima e para as horas em baixo
        x0, x1 = 4, pw - 56                # à direita ficam os valores
        grid, sub = "#21262D", "#6E7681"

        def px(t, v):
            x = x0 + (min(max(t, t0), t1) - t0) / max(1, t1 - t0) * (x1 - x0)
            return x, bot - (v - vlo) / (vhi - vlo) * (bot - top)

        tracks, texts = [], []
        # valores: máximo, meio e mínimo do dia, com linha de grelha
        for v in (hi, (hi + lo) / 2, lo):
            y = px(t0, v)[1]
            tracks.append([grid, 1, enc_px(x0, y) + enc_px(x1, y)])
            texts.append([pw - 2, round(y), sub, self._money(v, q["cur"]), "r"])
        # horas: de hora a hora, ou de 2 em 2 se não couberem
        hours = (t1 - t0) / 3600
        step = 3600 if (x1 - x0) / max(hours, 1) >= 26 else 7200
        lt = time.localtime(t0)
        h = t0 - lt.tm_min * 60 - lt.tm_sec + (3600 if lt.tm_min or lt.tm_sec else 0)
        while h <= t1:
            if step == 3600 or time.localtime(h).tm_hour % 2 == 0:
                x = px(h, vlo)[0]
                tracks.append([grid, 1, enc_px(x, top) + enc_px(x, bot)])
                texts.append([max(round(x), 9), ph - 7, sub, f"{time.localtime(h).tm_hour}h", "c"])
            h += 3600
        if prev:   # fecho anterior: linha cinzenta mais clara que a grelha
            y = px(t0, prev)[1]
            tracks.append(["#484F58", 1, enc_px(x0, y) + enc_px(x1, y)])
        tracks.append([col, 2, "".join(enc_px(*px(t, v)) for t, v in zip(ts, ys))])
        lx, ly = px(ts[-1], ys[-1])
        plot["pts"] = [[round(lx), round(ly), col, "", None, 1]]
        day = time.localtime(ts[-1])
        wd = ("seg", "ter", "qua", "qui", "sex", "sáb", "dom")[day.tm_wday]
        texts.append([pw - 2, 9, sub, f"{wd} {day.tm_mday:02d}/{day.tm_mon:02d}", "r"])
        plot.update(tracks=tracks, texts=texts)
        return {"tpl": "plot", "plot": plot}

    def _info(self, q: dict, ch, col: str) -> dict:
        when = time.strftime("%d/%m %H:%M", time.localtime(q["t"])) if q.get("t") else "?"
        rows = [["Cotação", self._money(q["price"], q["cur"]), col],
                ["Variação", (f"{self._money(ch[0], q['cur'])} · {self._pct(ch)}" if ch else "?"), col],
                ["Fecho ant.", self._money(q["prev"], q["cur"])],
                ["Máx./mín.", f"{self._money(q.get('high'), q['cur'])} / {self._money(q.get('low'), q['cur'])}"],
                ["Bolsa", f"{q['exch']} · {'aberta' if self._open(q) else 'fechada'}", "ok" if self._open(q) else "sub"],
                ["Hora", when, "sub"]]
        return {"tpl": "kv", "rows": rows}


# ------------------------------------------------------------------ Sondas (radiossondas RS41)

SONDE_DIR = paths.CACHE / "sonde"
SONDE_ENV = paths.CONFIG / "sonde.env"


def user_unit(pid: int) -> str:
    """Serviço systemd --user do processo (ex.: dashd-sonde.service), ou "".

    Os filhos do próprio dashd (o rtl_tcp do Rádio, o satrxd do Tracker...) dão "": quem os quer parar mata o
    processo. Antes davam "dashd.service" e ligar outro receptor parava o dashd inteiro (que já não voltava,
    porque o systemd não reinicia um serviço parado de propósito)."""
    try:
        cg = Path(f"/proc/{pid}/cgroup").read_text()
    except OSError:
        return ""
    if "user@" not in cg:
        return ""
    parts = [p for p in cg.strip().split("/") if p.endswith(".service") and not p.startswith("user@")]
    unit = parts[-1] if parts else ""
    return "" if unit in OWN_UNITS else unit


OWN_UNITS = ("dashd.service",)


def bearing_deg(a: tuple, b: tuple) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    y = math.sin(lo2 - lo1) * math.cos(la2)
    x = math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(lo2 - lo1)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


class SondeFlight:
    """Pacotes de uma sonda, lidos aos poucos do .jsonl que o sonderx escreve, e o rebentamento.

    Rebentamento: como no SondeDeck, só se confirma com BURST_N pacotes seguidos a descer (um pacote
    com ruído não chega); com velocidade vertical abaixo de BURST_VV e acima de BURST_ALT (no chão a
    sonda oscila à volta de 0 m/s). O ponto marcado é o mais alto do voo (o momento real do rebentamento)."""
    BURST_N, BURST_VV, BURST_ALT = 8, -2.0, 1000

    def __init__(self, path: Path):
        self.path = path
        self.id = path.stem
        self.pos = 0
        self.frames: list[dict] = []
        self.burst: dict | None = None
        self.top: dict | None = None
        self._neg = 0

    def update(self) -> bool:
        """Lê os pacotes novos; True se o rebentamento foi confirmado agora."""
        try:
            size = self.path.stat().st_size
        except OSError:
            return False
        if size < self.pos:   # ficheiro recomeçado
            self.__init__(self.path)
        if size == self.pos:
            return False
        with open(self.path, "rb") as f:
            f.seek(self.pos)
            data = f.read(size - self.pos)
        end = data.rfind(b"\n") + 1      # só linhas completas
        self.pos += end
        new_burst = False
        for line in data[:end].splitlines():
            try:
                fr = json.loads(line)
            except ValueError:
                continue
            self.frames.append(fr)
            if self.top is None or fr["alt"] > self.top["alt"]:
                self.top = fr
            if self.burst is None:
                vv = fr.get("vel_v")
                if isinstance(vv, (int, float)) and vv < self.BURST_VV and fr["alt"] > self.BURST_ALT:
                    self._neg += 1
                    if self._neg >= self.BURST_N:
                        self.burst = self.top
                        new_burst = True
                else:
                    self._neg = 0
        return new_burst

    @property
    def last(self) -> dict | None:
        return self.frames[-1] if self.frames else None

    @property
    def first(self) -> dict | None:
        return self.frames[0] if self.frames else None

    def age(self) -> float:
        """Segundos desde o último pacote recebido."""
        lf = self.last
        return time.time() - lf.get("rx", lf["t"]) if lf else 1e9


class SondeProvider(TargetMapProvider):
    """Radiossondas RS41 (balões meteorológicos), com o receptor sem janela do SondeDeck (sonderx.py,
    serviço --user dashd-sonde). Páginas: Controlo (frequências, Lisboa no topo) · Mapa (trajeto,
    lançamento, rebentamento, aterragem prevista) · Dados · Altitude · Estatísticas."""
    NOUN, NOUN_PL = "sonda", "sondas"
    UNIT_DEFAULT = "dashd-sonde"
    UNIT, UNIT_PER_NM = "km", 1.852
    NICE = [0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500]
    FOLLOW_ZOOM, IDLE_ZOOM, ZMAX = 10, 8, 15
    CTRL_PAGE, MAP_PAGE, DATA_PAGE, ALT_PAGE, STATS_PAGE = 0, 1, 2, 3, 4
    LIST_PAGE = DATA_PAGE
    STATION_LABEL = "GPS"
    ASC, DESC, BURST, LAUNCH = "#58A6FF", "#F78166", "#F85149", "#8B98A5"
    LIVE = 120          # s: sonda "no ar" (a receber) se o último pacote é mais novo do que isto
    GRID, SUB = "#21262D", "#6E7681"

    def __init__(self, node, app):
        super().__init__(node, app)
        self.freqs = [dict(f) for f in node.get("freqs", [{"mhz": 403.4, "name": "Lisboa"}])]
        self.flights: dict[str, SondeFlight] = {}
        self.flight: SondeFlight | None = None
        self._scan = 0.0
        self._unfollowed = False

    # ---- receptor (serviço do utilizador)
    def active(self) -> bool:
        t, v = self._active
        if time.monotonic() - t > 3:
            try:
                v = subprocess.run(["systemctl", "--user", "is-active", "--quiet", self.unit],
                                   timeout=3).returncode == 0
            except subprocess.TimeoutExpired:
                v = False
            self._active = (time.monotonic(), v)
        return self._active[1]

    def status(self) -> dict:
        try:
            return json.loads((SONDE_DIR / "status.json").read_text())
        except (OSError, ValueError):
            return {}

    def freq(self) -> float:
        """Frequência escolhida (a do sonde.env; a primeira da lista se ainda não houver)."""
        try:
            for line in SONDE_ENV.read_text().splitlines():
                if line.startswith("SONDE_FREQ="):
                    return float(line.split("=", 1)[1])
        except (OSError, ValueError):
            pass
        return float(self.freqs[0]["mhz"])

    def freq_name(self, mhz: float) -> str:
        return next((f["name"] for f in self.freqs if abs(f["mhz"] - mhz) < 0.0005), "")

    def _foreign_users(self) -> dict[int, str]:
        """Quem tem o SDR além do próprio receptor (esse é reiniciado, não morto)."""
        return {p: n for p, n in super()._foreign_users().items() if user_unit(p) != f"{self.unit}.service"}

    def _start_confirm_now(self) -> str:
        users = self._foreign_users()
        busy = [u for u in self.app.service_groups().get(self.group, []) if unit_active(u)]
        names = sorted(set(users.values()) | set(busy))
        return f"O SDR está em uso por {', '.join(names)[:40]}. Fechar e ouvir as sondas?" if names else ""

    def _start(self, mhz: float | None = None) -> None:
        mhz = self.freq() if mhz is None else mhz
        SONDE_ENV.parent.mkdir(parents=True, exist_ok=True)
        env = {"SONDE_FREQ": f"{mhz:.3f}", "SONDE_GAIN": self.node.get("gain", 40),
               "SONDE_PPM": self.node.get("ppm", 0), "SONDE_IDLE_STOP": self.node.get("idle_stop", 1800)}
        if self.node.get("decoder"):
            env["SONDE_DECODER"] = os.path.expanduser(self.node["decoder"])
        SONDE_ENV.write_text("".join(f"{k}={v}\n" for k, v in env.items()))
        subprocess.run(["systemctl", "--user", "stop", self.unit], capture_output=True, timeout=15)
        for other in self.app.service_groups().get(self.group, []):
            if unit_active(other):
                self.app.events.put(("toast", (f"Parando {other}", "warn")))
                subprocess.run(["sudo", "-n", "systemctl", "stop", other], capture_output=True, timeout=30)
        users = self._foreign_users()
        for pid, name in users.items():
            self.app.events.put(("toast", (f"Fechando {name}", "warn")))
            subprocess.run(["sudo", "-n", "kill", str(pid)], capture_output=True, timeout=5)
        if users:
            time.sleep(1.5)
        r = subprocess.run(["systemctl", "--user", "start", self.unit], capture_output=True, text=True, timeout=15)
        self._active = (0.0, False)
        self.started_here = r.returncode == 0
        name = self.freq_name(mhz)
        self.app.events.put(("toast", (f"A ouvir {mhz:.2f} MHz".replace(".", ",") + (f" · {name}" if name else "")
                                       if r.returncode == 0 else f"Falhou: {r.stderr.strip()[:60]}",
                                       "ok" if r.returncode == 0 else "err")))
        self.app.events.put(("refresh", None))

    def _stop(self) -> None:
        subprocess.run(["systemctl", "--user", "stop", self.unit], capture_output=True, timeout=15)
        self._active = (0.0, False)
        self.started_here = False
        self.app.events.put(("toast", ("Sondas: receptor desligado, SDR livre", "ok")))
        self.app.events.put(("refresh", None))

    def on_leave(self) -> None:
        """Ao sair da tela o receptor desliga-se (SDR livre), a não ser que haja um voo a ser recebido:
        aí continua até o sonderx sair sozinho depois da aterragem (idle_stop)."""
        if not self.started_here or self.node.get("keep_running", False):
            return
        if self._varanda_holds():
            return
        if self.flight and self.flight.age() < 600:
            self.app.events.put(("toast", (f"Sondas: continua a receber {self.flight.id}", "info")))
            return
        self.started_here = False
        self.app.run_bg(self._stop)

    # ---- dados
    def load(self) -> bool:
        if time.monotonic() - self._scan > 5:     # procura voos novos (a sonda mais recente é a mostrada)
            self._scan = time.monotonic()
            try:
                files = sorted(SONDE_DIR.glob("*.jsonl"), key=lambda p: p.stat().st_mtime)
            except OSError:
                files = []
            if files:
                p = files[-1]
                if p.stem not in self.flights:
                    self.flights = {p.stem: SondeFlight(p)}   # só o voo mostrado fica em memória
                self.flight = self.flights[p.stem]
        fl = self.flight
        if not fl:
            self.targets = []
            return False
        if fl.update() and fl.age() < self.LIVE:
            b = fl.burst
            self.app.events.put(("toast", (f"💥 {fl.id} rebentou a {b['alt']:,.0f} m".replace(",", " "), "warn")))
        lf = fl.last
        if not lf:
            self.targets = []
            return False
        self.targets = [{"id": fl.id, "name": fl.id, "lat": lf["lat"], "lon": lf["lon"],
                         "heading": lf.get("heading"), "label": True, "raw": lf}]
        if self.follow is None and not self._unfollowed:
            self.follow = fl.id
        return True

    def station(self):
        return None     # centro do mapa: o GPS (base), senão a sonda

    def gps(self) -> tuple[float, float] | None:
        return gps_position(self.app)

    def color(self, t: dict) -> str:
        return self.DESC if self.flight and self.flight.burst else self.ASC

    def shape(self, t: dict) -> str:
        return "balloon"

    def tag_lines(self, t: dict) -> list[str]:
        f = t["raw"]
        vv = f.get("vel_v")
        alt = self._n(f["alt"], 0, "m") if isinstance(f.get("alt"), (int, float)) else ""
        v = f"{vv:+.1f} m/s".replace(".", ",") if isinstance(vv, (int, float)) else ""
        return [t["name"], " · ".join(x for x in (alt, v) if x), self.phase()[0]]

    def track(self, tid: str) -> list:
        return []       # o trajeto é desenhado em render_map (subida e descida com cores diferentes)

    def phase(self) -> tuple[str, str]:
        fl = self.flight
        if not fl or not fl.last:
            return "", "sub"
        if fl.age() > self.LIVE:
            return "sem sinal" if fl.age() < 1800 else "voo terminado", "sub"
        vv = fl.last.get("vel_v") or 0
        if fl.burst:
            return "a descer", "warn"
        if fl.last["alt"] - fl.first["alt"] < 50 and abs(vv) < 1:
            return "no chão", "sub"
        return "a subir", "ok"

    # ---- formatação
    @staticmethod
    def _n(v, nd=0, unit=""):
        if not isinstance(v, (int, float)):
            return "—"
        s = f"{v:,.{nd}f}".replace(",", " ").replace(".", ",")
        return f"{s} {unit}".strip()

    @staticmethod
    def _hm(t: float, sec: bool = False) -> str:
        return time.strftime("%H:%M:%S" if sec else "%H:%M", time.localtime(t))

    @staticmethod
    def _dur(s: float) -> str:
        s = int(max(0, s))
        return f"{s // 3600} h {s % 3600 // 60:02d} min" if s >= 3600 else f"{s // 60} min {s % 60:02d} s"

    def summary(self) -> str:
        has = self.load()
        on = self.active()
        f = f"{self.freq():.2f}".replace(".", ",")
        if has and self.flight.age() < self.LIVE:
            lf = self.flight.last
            return f"{lf['id']} · {lf['alt'] / 1000:.1f} km · {self.phase()[0]}".replace(".", ",")
        return f"a ouvir {f} MHz" if on else "parado"

    def pages(self) -> int:
        return 5

    def render(self, page: int = 0) -> dict:
        label = self.node.get("label", "Sondas")
        if page == self.MAP_PAGE:
            return {"title": f"{label} · Mapa", **self.render_map()}
        if page == self.DATA_PAGE:
            return {"title": f"{label} · Dados", **self.render_data()}
        if page == self.ALT_PAGE:
            return {"title": f"{label} · Altitude", **self.render_alt()}
        if page == self.STATS_PAGE:
            return {"title": f"{label} · Estatísticas", **self.render_stats()}
        return {"title": label, **self.render_ctrl()}

    # ---- página Controlo
    def render_ctrl(self) -> dict:
        has = self.load()
        on = self.active()
        cur = self.freq()
        st = self.status()
        items = []
        if on:
            name = self.freq_name(cur)
            items.append({"id": "svc", "label": f"A ouvir {cur:.2f} MHz".replace(".", ","),
                          "sub": (f"{name} · " if name else "") + "toque para desligar e libertar o SDR",
                          "right": "Desligar", "color": "#3FB950", "bg": "#16271F",
                          "confirm": "Desligar o receptor? O SDR fica livre."})
        else:
            sub = "Escolha uma frequência para ligar (usa o SDR)"
            if st.get("state") == "erro" and st.get("error"):
                sub = st["error"]
            items.append({"id": "wait", "label": "Receptor desligado", "sub": sub, "color": "#8B98A5",
                          "bg": "#2A1F16" if st.get("state") != "erro" else "#3D0808"})
        if has:
            fl = self.flight
            lf = fl.last
            ph, _ = self.phase()
            items.append({"id": "go_map", "label": f"{fl.id} · {self._n(lf['alt'], 0, 'm')}",
                          "sub": f"{ph} · último pacote às {self._hm(lf.get('rx', lf['t']))}"
                                 + (f" · rebentou a {fl.burst['alt'] / 1000:.1f} km".replace(".", ",") if fl.burst else ""),
                          "right": "Mapa", "color": self.color({})})
        conf = self._start_confirm() if not on else ""
        for f in self.freqs:
            mhz = float(f["mhz"])
            sel = on and abs(mhz - cur) < 0.0005
            it = {"id": f"f:{mhz:.3f}", "label": f"{mhz:.2f} MHz".replace(".", ","), "sub": f["name"],
                  "right": "A ouvir" if sel else "Ouvir", "color": "#3FB950" if sel else "#E6EDF3"}
            if sel:
                it["bg"] = "#16271F"
                it["confirm"] = "Desligar o receptor? O SDR fica livre."
            elif conf:
                it["confirm"] = conf
            items.append(it)
        return {"tpl": "list", "items": items}

    # ---- página Mapa
    def build_map(self) -> dict:
        out = super().build_map()
        fl = self.flight
        if not fl or not fl.frames or not self._last_center or out.get("tpl") != "plot":
            return out
        plot = out["plot"]
        lat0, lon0, z, W, H = self._last_center
        cx, cy = maptiles.world_px(lat0, lon0, z)

        def to_px(la, lo):
            x, y = maptiles.world_px(la, lo, z)
            return x - cx + W / 2, y - cy + H / 2

        # trajeto: subida a azul, descida a laranja; um ponto a cada 3 px
        bi = fl.frames.index(fl.burst) if fl.burst else len(fl.frames) - 1
        tracks = []
        for seg, col in ((fl.frames[:bi + 1], self.ASC), (fl.frames[bi:] if fl.burst else [], self.DESC)):
            keep, lx, ly = [], None, None
            for fr in seg:
                x, y = to_px(fr["lat"], fr["lon"])
                if lx is None or abs(x - lx) + abs(y - ly) >= 3:
                    keep.append(enc_px(x, y))
                    lx, ly = x, y
            if len(keep) > 340:
                keep = keep[::math.ceil(len(keep) / 340)] + [keep[-1]]
            if len(keep) >= 2:
                tracks.append([col, 2, "".join(keep)])
        plot["tracks"] = tracks
        extra = []
        x, y = to_px(fl.first["lat"], fl.first["lon"])
        extra.append([round(x), round(y), self.LAUNCH, "início", None, 0])
        if fl.burst:
            x, y = to_px(fl.burst["lat"], fl.burst["lon"])
            extra.append([round(x), round(y), self.BURST, f"burst {fl.burst['alt'] / 1000:.1f}km".replace(".", ","),
                          None, 1])
        land = self.landing()
        if land:
            x, y = to_px(land[0], land[1])
            extra.append([round(x), round(y), "#D29922", "pouso?", None, 0])
        plot["pts"] = extra + plot["pts"]
        rows = out.get("rows", [])
        if fl.burst:
            rows.insert(1, ["Rebentamento", f"{self._n(fl.burst['alt'], 0, 'm')} às {self._hm(fl.burst['t'])}",
                            "err"])
        if land:
            rows.insert(2, ["Pouso previsto", f"{self._hm(land[2])} · {land[0]:.4f}, {land[1]:.4f}", "warn"])
        rows.append(["Cores", "azul subida · laranja descida · início, burst, pouso?", "sub"])
        out["rows"] = rows
        return out

    def follow_rows(self, t: dict) -> list:
        lf = t["raw"]
        ph, lvl = self.phase()
        rows = [["Altitude", self._n(lf["alt"], 0, "m")],
                ["Vertical", self._n(lf.get("vel_v"), 1, "m/s") + f" · {ph}", lvl]]
        g = self.gps()
        if g:
            rows.append(["Distância", f"{haversine_km(g, (lf['lat'], lf['lon'])):.1f} km".replace(".", ",")])
        return rows

    def landing(self) -> tuple[float, float, float] | None:
        """Pouso previsto (só a descer): tempo = altura acima do lançamento / velocidade de descida;
        posição = a última deslocada com o vento atual (velocidade e rumo). Estimativa simples."""
        fl = self.flight
        if not fl or not fl.burst or fl.age() > self.LIVE:
            return None
        lf = fl.last
        vv, vh, hd = lf.get("vel_v"), lf.get("vel_h"), lf.get("heading")
        if not isinstance(vv, (int, float)) or vv > -1:
            return None
        secs = max(0.0, (lf["alt"] - fl.first["alt"]) / -vv)
        lat, lon = lf["lat"], lf["lon"]
        if isinstance(vh, (int, float)) and isinstance(hd, (int, float)):
            d = vh * secs * 0.6 / 1000      # o vento enfraquece a descer: 60% do atual (aproximação)
            lat += d / 111.32 * math.cos(math.radians(hd))
            lon += d / (111.32 * math.cos(math.radians(lat))) * math.sin(math.radians(hd))
        return lat, lon, lf["t"] + secs

    # ---- página Dados
    def render_data(self) -> dict:
        if not self.load():
            return {"tpl": "text", "text": "Ainda sem sondas recebidas.\nLigue o receptor numa frequência "
                                           "(primeira página)."}
        fl = self.flight
        lf = fl.last
        ph, lvl = self.phase()
        rx = lf.get("rx", lf["t"])
        rows = [["Sonda", f"{fl.id} · {lf.get('subtype', 'RS41')}"],
                ["Estado", ph, lvl],
                ["Hora", f"{self._hm(lf['t'], True)} · há {self._dur(time.time() - rx)}", "sub"],
                ["Posição", f"{lf['lat']:.5f}, {lf['lon']:.5f}"],
                ["Altitude", self._n(lf["alt"], 0, "m")],
                ["Vertical", self._n(lf.get("vel_v"), 1, "m/s"), "ok" if (lf.get("vel_v") or 0) > 0 else "warn"],
                ["Horizontal", self._n((lf.get("vel_h") or 0) * 3.6, 0, "km/h")
                 + (f" · rumo {lf['heading']:.0f}°" if isinstance(lf.get("heading"), (int, float)) else "")]]
        if lf.get("temp") is not None:
            rows.append(["Temperatura", self._n(lf["temp"], 1, "°C")])
        if lf.get("humidity") is not None:
            rows.append(["Humidade", self._n(lf["humidity"], 0, "%")])
        if lf.get("pressure") is not None:
            rows.append(["Pressão", self._n(lf["pressure"], 1, "hPa")])
        rows.append(["Satélites", str(lf.get("sats", "—"))])
        if lf.get("batt") is not None:
            rows.append(["Bateria", self._n(lf["batt"], 1, "V")])
        bt = lf.get("bt")
        if isinstance(bt, (int, float)) and 0 < bt < 65535:
            rows.append(["Corte (burst timer)", f"daqui a {self._dur(bt)}", "warn"])
        f = lf.get("tx_frequency") or lf.get("freq")
        if isinstance(f, (int, float)) and f > 0:
            rows.append(["Frequência", f"{f / 1000:.3f} MHz".replace(".", ",")])
        g = self.gps()
        if g:
            p = (lf["lat"], lf["lon"])
            d = haversine_km(g, p)
            el = math.degrees(math.atan2(lf["alt"] / 1000 - d * d / (2 * 6371), max(d, 0.001)))
            rows.append(["Do receptor", f"{self._n(d, 1, 'km')} · azimute {bearing_deg(g, p):.0f}° · "
                                        f"elevação {el:.0f}°".replace(".", ",")])
        rows.append(["Pacotes", str(len(fl.frames)), "sub"])
        return {"tpl": "kv", "rows": rows}

    # ---- página Altitude
    def render_alt(self) -> dict:
        pw, ph = self.app.canvas_area()
        plot = {"w": pw, "h": ph, "center": False, "cross": False, "pts": []}
        if not self.load() or len(self.flight.frames) < 2:
            plot["msg"] = "Sem dados de altitude"
            return {"tpl": "plot", "plot": plot}
        fl = self.flight
        fr = fl.frames
        lf = fl.last
        col = self.color({})
        plot["ctrl"] = [["alt", "tl", f"{self._n(lf['alt'], 0, 'm')}  {self._n(lf.get('vel_v'), 1, 'm/s')}", col]]
        t0, t1 = fr[0]["t"], max(fr[-1]["t"], fr[0]["t"] + 600)
        amax = max(f["alt"] for f in fr)
        top_km = max(1, math.ceil(amax / 1000 / 5) * 5) if amax > 5000 else max(1, math.ceil(amax / 1000))
        top, bot, x0, x1 = 34, ph - 16, 4, pw - 52

        def px(t, a):
            return x0 + (t - t0) / (t1 - t0) * (x1 - x0), bot - a / (top_km * 1000) * (bot - top)

        tracks, texts = [], []
        for k in (0, top_km / 2, top_km):
            y = px(t0, k * 1000)[1]
            tracks.append([self.GRID, 1, enc_px(x0, y) + enc_px(x1, y)])
            texts.append([pw - 2, round(y), self.SUB, f"{k:g} km".replace(".", ","), "r"])
        span = t1 - t0
        step = next(s for s in (600, 900, 1800, 3600, 7200, 14400) if (x1 - x0) / (span / s) >= 34)
        h = math.ceil(t0 / step) * step
        while h <= t1:
            x = px(h, 0)[0]
            tracks.append([self.GRID, 1, enc_px(x, top) + enc_px(x, bot)])
            texts.append([max(round(x), 14), ph - 7, self.SUB, self._hm(h), "c"])
            h += step
        bi = fr.index(fl.burst) if fl.burst else len(fr) - 1
        n = max(1, len(fr) // 300)
        for seg, c in ((fr[:bi + 1], self.ASC), (fr[bi:] if fl.burst else [], self.DESC)):
            pts = seg[::n] + [seg[-1]] if seg else []
            if len(pts) >= 2:
                tracks.append([c, 2, "".join(enc_px(*px(f["t"], f["alt"])) for f in pts)])
        if fl.burst:
            bx, by = px(fl.burst["t"], fl.burst["alt"])
            plot["pts"].append([round(bx), round(by), self.BURST, f"{fl.burst['alt'] / 1000:.1f} km".replace(".", ","),
                                None, 1])
        lx, ly = px(lf["t"], lf["alt"])
        plot["pts"].append([round(lx), round(ly), col, "", None, 1])
        plot.update(tracks=tracks, texts=texts)
        return {"tpl": "plot", "plot": plot}

    # ---- página Estatísticas
    def render_stats(self) -> dict:
        if not self.load():
            return {"tpl": "text", "text": "Ainda sem sondas recebidas."}
        fl = self.flight
        fr, f0, lf, b = fl.frames, fl.first, fl.last, fl.burst
        rows = [["Lançamento", f"{self._hm(f0['t'])} · {f0['lat']:.3f}, {f0['lon']:.3f}"],
                ["Duração", self._dur(lf["t"] - f0["t"])]]
        top = fl.top
        rows.append(["Altitude máxima", f"{self._n(top['alt'], 0, 'm')} às {self._hm(top['t'])}"])
        if b:
            rows.append(["Rebentamento", f"{self._n(b['alt'], 0, 'm')} · {self._dur(b['t'] - f0['t'])} após o "
                                         "lançamento", "err"])
        tb = (b or lf)
        if tb["t"] > f0["t"]:
            rows.append(["Subida média", self._n((tb["alt"] - f0["alt"]) / (tb["t"] - f0["t"]), 1, "m/s")])
        if b and lf["t"] > b["t"]:
            rows.append(["Descida média", self._n((b["alt"] - lf["alt"]) / (lf["t"] - b["t"]), 1, "m/s")])
        path = sum(haversine_km((a["lat"], a["lon"]), (c["lat"], c["lon"])) for a, c in zip(fr, fr[1:]))
        dur = max(1, lf["t"] - f0["t"])
        rows.append(["Percurso", f"{self._n(path, 1, 'km')} · em linha reta "
                                 f"{self._n(haversine_km((f0['lat'], f0['lon']), (lf['lat'], lf['lon'])), 1, 'km')}"])
        vhs = [f["vel_h"] for f in fr if isinstance(f.get("vel_h"), (int, float))]
        if vhs:
            mx = max(fr, key=lambda f: f.get("vel_h") or 0)
            rows.append(["Vel. horizontal", f"média {self._n(path / dur * 3600, 0, 'km/h')} · máx. "
                                            f"{self._n(mx['vel_h'] * 3.6, 0, 'km/h')} a {self._n(mx['alt'] / 1000, 1, 'km')}"])
        temps = [f for f in fr if isinstance(f.get("temp"), (int, float))]
        if temps:
            tm = min(temps, key=lambda f: f["temp"])
            rows.append(["Temp. mínima", f"{self._n(tm['temp'], 1, '°C')} a {self._n(tm['alt'] / 1000, 1, 'km')}"])
        g = self.gps()
        if g:
            dmax = max(haversine_km(g, (f["lat"], f["lon"])) for f in fr[::5] + [lf])
            rows.append(["Distância máx.", self._n(dmax, 1, "km") + " do receptor"])
        if isinstance(f0.get("frame"), int) and isinstance(lf.get("frame"), int) and lf["frame"] > f0["frame"]:
            exp = lf["frame"] - f0["frame"] + 1
            rows.append(["Receção", f"{len(fr)} de {exp} pacotes ({len(fr) / exp * 100:.0f}%)", "sub"])
        land = self.landing()
        if land:
            rows.append(["Pouso previsto", f"{self._hm(land[2])} · {land[0]:.4f}, {land[1]:.4f}", "warn"])
        return {"tpl": "kv", "rows": rows}

    # ---- toques
    def on_tap(self, item_id: str):
        if item_id.startswith("f:"):
            mhz = float(item_id[2:])
            if self.active() and abs(mhz - self.freq()) < 0.0005:
                self.app.run_bg(self._stop)
                return ("A desligar o receptor...", "info")
            self.app.run_bg(lambda: self._start(mhz))
            return (f"A ligar em {mhz:.2f}".replace(".", ",") + " MHz...", "info")
        if item_id == "svc":
            self.app.run_bg(self._stop)
            return ("A desligar o receptor...", "info")
        return super().on_tap(item_id)

    def on_button(self, btn_id: str):
        if btn_id == "start":
            self.app.run_bg(self._start)
            return ("A ligar o receptor...", "info")
        if btn_id == "alt":
            return None
        if btn_id == "unfollow":
            self._unfollowed = True
        elif btn_id.startswith("follow:"):
            self._unfollowed = False
        return super().on_button(btn_id)


# ------------------------------------------------------------------ partilhas de rede (Samba)

class SharesProvider(Provider):
    """Liga e desliga as pastas partilhadas pela rede (Samba + wsdd), sem mostrar que pastas são.
    Ligar = arranca e fica a arrancar no boot; Desligar = pára e deixa de arrancar no boot."""

    def __init__(self, node, app):
        super().__init__(node, app)
        self.units = list(node.get("units", ["smbd", "wsdd"]))
        self.on = False
        self.clients = 0
        self.busy = False
        threading.Thread(target=self._poll, daemon=True, name="shares").start()

    def _state(self) -> tuple[bool, int]:
        r = subprocess.run(["systemctl", "is-active", self.units[0]], capture_output=True, text=True)
        on = r.stdout.strip() == "active"
        n = 0
        if on:
            try:
                r = subprocess.run(["sudo", "-n", "smbstatus", "-b", "--json"], capture_output=True, text=True,
                                   timeout=10)
                sess = json.loads(r.stdout or "{}").get("sessions", {})
                n = len({v.get("remote_machine") or v.get("hostname") for v in sess.values()})
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
        return on, n

    def _poll(self) -> None:
        while True:
            try:
                st = self._state()
                if st != (self.on, self.clients):
                    self.on, self.clients = st
                    self.app.events.put(("refresh", None))
            except Exception as e:
                log.debug("partilhas: %s", e)
            time.sleep(5)

    def summary(self) -> str:
        if not self.on:
            return "desligadas"
        return "ligadas" + (f" · {self.clients} aparelho{'s' if self.clients != 1 else ''}" if self.clients else "")

    def tile(self) -> dict:
        return {"dot": "#3FB950" if self.on else "#F85149", "sub_color": "#3FB950" if self.on else "#8B98A5"}

    @staticmethod
    def _ip() -> str:
        try:
            r = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=3)
            return next((a for a in r.stdout.split() if "." in a), "")
        except (OSError, subprocess.SubprocessError):
            return ""

    def render(self, page: int = 0) -> dict:
        rows = [["Estado", "ligadas" if self.on else "desligadas", "ok" if self.on else "err"]]
        if self.on:
            ip = self._ip()
            rows.append(["Endereço", f"\\\\{self.node.get('host', 'UCONSOLE')}" + (f" · {ip}" if ip else "")])
            rows.append(["Aparelhos ligados", str(self.clients), "ok" if self.clients else "sub"])
            rows.append(["Acesso", "rede de casa · palavra-passe", "sub"])
        else:
            rows.append(["Acesso", "ninguém entra", "sub"])
        if self.busy:
            btns = []
        elif self.on:
            btns = [{"id": "off", "label": "Desligar", "color": "err",
                     "confirm": (f"{self.clients} aparelho(s) ligado(s) perdem o acesso. Desligar?" if self.clients
                                 else "Desligar as pastas partilhadas?")}]
        else:
            btns = [{"id": "on", "label": "Ligar", "color": "ok"}]
        return {"tpl": "kv", "rows": rows, "buttons": btns}

    def _switch(self, on: bool) -> None:
        cmd = ["sudo", "-n", "systemctl", "enable" if on else "disable", "--now"] + self.units
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        self.busy = False
        self.on, self.clients = self._state()
        ok = r.returncode == 0 and self.on == on
        msg = ("Pastas partilhadas ligadas" if on else "Pastas partilhadas desligadas") if ok else \
            f"Falhou: {(r.stderr.strip().splitlines() or ['?'])[-1][:60]}"
        self.app.events.put(("toast", (msg, "ok" if ok else "err")))
        self.app.events.put(("refresh", None))

    def on_button(self, btn_id: str):
        if btn_id in ("on", "off") and not self.busy:
            self.busy = True
            threading.Thread(target=self._switch, args=(btn_id == "on",), daemon=True).start()
            return ("A ligar..." if btn_id == "on" else "A desligar...", "info")
        return None


# ------------------------------------------------------------------ notificações

class NotificationsProvider(Provider):
    """Box Notificações: todas as mensagens que o sistema emite (avisos, mensagens diretas do MeshDeck, squawks,
    alarmes, bateria do cubo), da mais recente para a mais antiga; um toque mostra os detalhes. O selo vermelho conta as
    não lidas desde a última vez que a box foi aberta."""
    LEVEL = {"ok": "#4BE38A", "warn": "#FFB23E", "err": "#FF5470", "info": "#E6EDF3"}
    KIND = {"aviso": "Aviso", "mensagem": "Mensagem direta", "squawk": "Emergência (squawk)", "alarme": "Alarme",
            "bateria": "Bateria", "fora": "Fora de casa"}
    SHOW = 80

    def __init__(self, node, app):
        super().__init__(node, app)
        self._sel: dict | None = None

    @staticmethod
    def _when(ts: float) -> str:
        t = time.localtime(ts)
        return time.strftime("%H:%M" if time.strftime("%Y%m%d", t) == time.strftime("%Y%m%d") else "%d/%m %H:%M", t)

    def summary(self) -> str:
        n = notifications.unread()
        if n:
            return f"{n} nova{'s' if n > 1 else ''}"
        items = notifications.all_items()
        return items[-1]["text"][:40] if items else "sem mensagens"

    def badge(self) -> str:
        n = notifications.unread()
        return str(n) if n else ""

    def render(self, page: int = 0) -> dict:
        notifications.mark_seen()   # aberta: as que estão à vista contam como lidas
        items = []
        for it in reversed(notifications.all_items()[-self.SHOW:]):
            kind = self.KIND.get(it.get("kind", ""), it.get("kind", ""))
            title = it.get("title") or kind or "Aviso"
            col = "#58A6FF" if it.get("kind") == "mensagem" else self.LEVEL.get(it.get("level"), "#E6EDF3")
            items.append({"id": f"n:{it['ts']}", "label": f"{title}: {it['text']}" if it.get("title") else it["text"],
                          "sub": f"{self._when(it['ts'])} · {it.get('source', '')}", "color": col})
        out = {"tpl": "list", "items": items, "empty": "Sem notificações"}
        if items:
            out["buttons"] = [{"id": "clear", "label": "Apagar todas", "color": "err",
                               "confirm": "Apagar todas as notificações?"}]
        return out

    def on_tap(self, item_id: str):
        if not item_id.startswith("n:"):
            return None
        it = next((i for i in notifications.all_items() if f"n:{i['ts']}" == item_id), None)
        if not it:
            return ("Esta notificação já não existe", "warn")
        lvl = {"ok": "ok", "warn": "aviso", "err": "erro", "info": "informação"}.get(it.get("level"), it.get("level"))
        rows = [["Quando", time.strftime("%d/%m/%Y %H:%M:%S", time.localtime(it["ts"]))],
                ["Origem", it.get("source", "?")],
                ["Tipo", self.KIND.get(it.get("kind", ""), it.get("kind", "?"))],
                ["Nível", lvl, {"aviso": "warn", "erro": "err", "ok": "ok"}.get(lvl, "sub")]]
        if it.get("title"):
            rows.append(["De", it["title"]])
        rows.append(["Mensagem", it["text"]])
        return {"id": "notif", "label": "Notificação", "tpl": "kv", "rows": rows, "owner": self.node["id"]}

    def on_button(self, btn_id: str):
        if btn_id == "clear":
            notifications.clear()
            return ("Notificações apagadas", "ok")
        return None


REGISTRY = {"system": SystemProvider, "gps": GpsProvider, "adsb": AdsbProvider, "ais": AisProvider,
            "mesh": MeshtasticProvider, "clock": ClockProvider, "aio": AioProvider, "sdr": SdrProvider,
            "net": NetworkProvider, "console": ConsoleProvider, "windows": WindowsProvider,
            "camera": CameraProvider, "stocks": StocksProvider, "sonde": SondeProvider,
            "shares": SharesProvider, "notifications": NotificationsProvider}


def create(name: str, node: dict, app) -> Provider:
    cls = REGISTRY.get(name)
    if not cls:
        raise ValueError(f"provider desconhecido: {name}")
    return cls(node, app)
