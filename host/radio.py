"""Box Rádio do DashDeck³: FM pelo RTL-SDR do uConsole, ouvido na coluna do cubo.

Ao abrir a box no cubo ({"t":"radio","open":"1"}), arranca o radiod.py (que arranca o rtl_tcp, o servidor SDR) e
encaminha: o áudio em quadros binários b"A" + PCM (16 kHz mono) e o estado ({"t":"radio",...}, ~4 vezes por segundo).
Se o SDR estiver em uso (ADS-B, AIS, Sondas, outro programa), diz quem o tem; "free" pára-o e, ao fechar o Rádio,
volta a ligar o receptor que estava. A última frequência e o último varrimento da banda ficam em
~/.config/dashd/radio.json; o varrimento faz-se na primeira abertura e depois a cada 7 dias.
"""
from __future__ import annotations

import base64
import json
import logging
import struct
import subprocess
import threading
import time
from pathlib import Path

import paths

log = logging.getLogger("dashd.radio")
STATE = paths.CONFIG / "radio.json"
RADIOD = Path(__file__).with_name("radiod.py")
RESCAN_S = 7 * 86400
RTL_PORT = 12346      # a do radiod (RADIOD_PORT)

# Rádios de Lisboa (FM): MHz, nome, estilo, cor. O varrimento diz quais se ouvem onde o uConsole está.
LISBOA = [
    (89.5, "TSF", "Notícias", "#58A6FF"),
    (90.4, "SBSR.FM", "Alternativa", "#D2A8FF"),
    (91.6, "Cidade FM", "Êxitos", "#FF7AB6"),
    (92.0, "Rádio Amália", "Fado", "#FFB000"),
    (92.4, "Mega Hits", "Êxitos", "#FF7AB6"),
    (93.2, "RFM", "Pop", "#FF9A5A"),
    (94.4, "Antena 2", "Clássica", "#8B7CFF"),
    (95.7, "Antena 1", "Generalista", "#5EF2FF"),
    (96.6, "Smooth FM", "Jazz e soul", "#D2A8FF"),
    (97.4, "Comercial", "Pop e rock", "#FF5470"),
    (98.1, "Marginal", "Clássicos", "#FFD64D"),
    (98.7, "Observador", "Notícias", "#58A6FF"),
    (100.3, "Antena 3", "Alternativa", "#4BE38A"),
    (101.9, "Orbital", "Rock", "#FF9A5A"),
    (102.6, "Oxigénio", "Eletrónica", "#5EF2FF"),
    (103.4, "Renascença", "Generalista", "#FFB000"),
    (104.3, "M80", "Anos 70 a 90", "#FF7AB6"),
]


def kill_rtl_tcp() -> None:
    """Mata o rtl_tcp do radiod (só o da porta dele) se ficou a correr."""
    r = subprocess.run(["pgrep", "-x", "rtl_tcp"], capture_output=True, text=True)
    for pid in r.stdout.split():
        try:
            cmd = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if str(RTL_PORT).encode() in cmd:
            subprocess.run(["kill", pid], capture_output=True)


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def save_state(st: dict) -> None:
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(st))
    except OSError:
        pass


def summary(playing: bool = False) -> str:
    """Linha da box na tela inicial: a última estação ("97,4 · Comercial"); a tocar, com "a tocar"."""
    f10 = int(load_state().get("f", 0))
    if not f10:
        return ""
    name = next((n for f, n, _g, _c in LISBOA if round(f * 10) == f10), "")
    txt = f"{f10 // 10},{f10 % 10}" + (f" · {name}" if name else "")
    return ("a tocar " + txt) if playing else txt


class Radio:
    def __init__(self, app):
        self.app = app
        self.sess = None
        self.proc: subprocess.Popen | None = None
        self.lock = threading.Lock()
        self.st = load_state()
        self.freed: list = []          # receptores que o Rádio parou (para voltar a ligar ao fechar)
        self.open_ = False
        self.f10 = int(self.st.get("f", 974))
        self.scanning = False

    # ---- para o cubo
    def send(self, msg: dict) -> None:
        if self.sess and self.sess.link:
            self.sess.link.send({"t": "radio", **msg}, raw=True)

    def station_list(self) -> list:
        """[[f10, nome, estilo, cor, dB]] (dB -1 = não se ouve no varrimento), mais as achadas que não estão na lista."""
        peaks = self.st.get("scan")
        out = []
        for f, name, genre, col in LISBOA:
            db = -1
            if peaks is not None:
                near = [p[1] for p in peaks if abs(p[0] - f) <= 0.11]
                db = int(max(near)) if near else -1
            out.append([round(f * 10), name, genre, col, db])
        for f, db in peaks or []:
            if db >= 20 and all(abs(f - s[0]) > 0.15 for s in LISBOA):   # só as fortes (o resto é ruído ou imagens)
                out.append([round(f * 10), f"FM {f:.1f}".replace(".", ","), "Desconhecida", "#8B98A5", int(db)])
        out.sort(key=lambda s: s[0])
        return out

    def send_list(self) -> None:
        msg = {"list": self.station_list(), "scanned": self.st.get("scan") is not None}
        band = self.st.get("band")
        if band:
            msg["band"] = base64.b64encode(bytes(min(255, int(v * 4)) for v in band)).decode()
        self.send(msg)

    # ---- SDR ocupado
    def _users(self) -> tuple[str, object]:
        """Quem tem o SDR: (nome, provider do receptor ou None). ("", None) se está livre."""
        kind = self.app._rx_current()
        if kind:
            return self.app.VAR_RX.get(kind, kind), self.app._rx_provider(kind)
        try:
            import providers
            users = providers.sdr_users()
        except Exception:
            users = {}
        users = {p: n for p, n in users.items() if n not in ("rtl_tcp", "radiod.py", "python3")}
        if users:
            return ", ".join(sorted(set(users.values())))[:20], None
        return "", None

    def free(self) -> None:
        """Pára quem tem o SDR (o receptor volta a ligar-se quando o Rádio fechar) e começa a tocar."""
        def run():
            import providers
            name, prov = self._users()
            if prov is not None:
                try:
                    prov._stop()
                    self.freed.append(prov)
                except Exception as e:
                    log.warning("rádio: não parou %s: %s", name, e)
            else:
                for pid, pname in providers.sdr_users().items():
                    uu = providers.user_unit(pid)
                    if uu:
                        subprocess.run(["systemctl", "--user", "stop", uu], capture_output=True, timeout=15)
                    else:
                        subprocess.run(["sudo", "-n", "kill", str(pid)], capture_output=True, timeout=5)
            time.sleep(1.5)
            self._start()
        self.app.run_bg(run)

    # ---- abrir e fechar
    def open(self, sess) -> None:
        self.sess = sess
        self.open_ = True
        self.st = load_state()
        self.send_list()
        self.send({"f": self.f10, "set": True, "state": "conn"})
        self.app.run_bg(self._start)

    def close(self) -> None:
        self.open_ = False
        self._stop()
        freed, self.freed = self.freed, []
        for prov in freed:   # volta a ligar o que o Rádio tinha parado
            try:
                prov._start()
            except Exception as e:
                log.warning("rádio: não religou %s: %s", getattr(prov, "unit", prov), e)

    def _start(self) -> None:
        with self.lock:
            if self.proc or not self.open_:
                return
            name, _ = self._users()
            if name:
                self.send({"state": "busy", "who": name})
                return
            try:
                self.proc = subprocess.Popen(["/usr/bin/python3", str(RADIOD)], stdin=subprocess.PIPE,
                                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            except OSError as e:
                self.send({"state": "err", "msg": str(e)[:40]})
                return
            proc = self.proc
        log.info("rádio: radiod a correr (%.1f MHz)", self.f10 / 10)
        self._cmd({"tune": self.f10 / 10})
        if time.time() - self.st.get("scan_t", 0) > RESCAN_S or self.st.get("scan") is None:
            self.scanning = True
            self._cmd({"scan": True})
        threading.Thread(target=self._read, args=(proc,), daemon=True, name="radio").start()

    def _stop(self) -> None:
        with self.lock:
            proc, self.proc = self.proc, None
        if not proc:
            return
        try:
            proc.stdin.write(b'{"quit": true}\n')
            proc.stdin.flush()
            proc.wait(6)
        except Exception:
            proc.kill()
        kill_rtl_tcp()   # o rtl_tcp não pode ficar a segurar o SDR (se o radiod morreu sem o fechar)
        log.info("rádio: radiod parado")

    def _cmd(self, c: dict) -> None:
        proc = self.proc
        if not proc:
            return
        try:
            proc.stdin.write((json.dumps(c) + "\n").encode())
            proc.stdin.flush()
        except (OSError, ValueError):
            pass

    def tune(self, f10: int) -> None:
        self.f10 = max(875, min(1080, int(f10)))
        self.st["f"] = self.f10
        save_state(self.st)
        self._cmd({"tune": self.f10 / 10})

    def _read(self, proc: subprocess.Popen) -> None:
        out = proc.stdout
        last_sock = time.monotonic()
        while True:
            h = out.read(5)
            if len(h) < 5:
                break
            kind, n = h[:1], struct.unpack(">I", h[1:])[0]
            data = out.read(n)
            if kind == b"A":
                if self.sess and self.sess.link.send_bin(b"A" + data):
                    last_sock = time.monotonic()
                elif time.monotonic() - last_sock > 15:   # o cubo foi-se (sem rede de casa): pára
                    log.info("rádio: cubo sem ligação, a parar")
                    self.open_ = False
                    break
                continue
            try:
                m = json.loads(data)
            except ValueError:
                continue
            if kind == b"S":
                if m.get("err"):
                    self.send({"state": "err", "msg": str(m["err"])[:40]})
                    continue
                if self.scanning:
                    continue
                m["f"] = round(m.get("f", self.f10 / 10) * 10)
                m.pop("pilot", None)
                self.send({"state": "play", **m})
            elif kind == b"P":
                self.send({"state": "scan", "p": m.get("p", 0)})
            elif kind == b"L":
                self.scanning = False
                self.st.update(scan=m.get("scan", []), band=m.get("band", []), scan_t=time.time())
                save_state(self.st)
                log.info("rádio: varrimento: %d estações", len(self.st["scan"]))
                self.send_list()
        with self.lock:
            if self.proc is proc:
                self.proc = None
        try:
            proc.kill()
        except Exception:
            pass
        if self.open_:
            self.send({"state": "err", "msg": "o radiod parou"})
