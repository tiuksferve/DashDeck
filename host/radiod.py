#!/usr/bin/env python3
"""radiod — rádio FM pelo RTL-SDR para a box Rádio do DashDeck³.

Arranca o rtl_tcp (o servidor SDR, só em 127.0.0.1) e liga-se a ele; desmodula a FM larga em numpy/scipy e lê o RDS
(nome da estação e texto). O dashd corre-o como processo filho:
  stdin   uma linha JSON por comando: {"tune": 97.4} {"scan": true} {"gain": -1 | dB} {"quit": true}
  stdout  quadros  tipo (1 byte) + tamanho (4 bytes, big-endian) + dados:
            b"A"  áudio PCM 16 bits mono a 16 kHz (100 ms por quadro)
            b"S"  estado em JSON: f, sig (0..1), snr (dB), st (piloto estéreo), ps, rt, pi, spec (bytes 0..255 em
                  base64, ±512 kHz à volta da estação), cpu (% de um núcleo)
            b"L"  resultado do varrimento: {"scan": [[MHz, dB acima do ruído], ...] (as que se ouvem), "band": [...]}
            b"P"  progresso do varrimento: {"p": 0..1}
Cadeia: 1,024 MS/s com a estação desviada fs/4 (fora do pico DC) -> passa-baixo 100 kHz -> 256 kHz -> discriminador ->
de-ênfase 50 µs -> passa-baixo 7 kHz -> 16 kHz. RDS: 57 kHz para banda base (coerente com 3x o piloto de 19 kHz), passa-baixo
2,4 kHz, 16 kHz, relógio de bits a 1187,5 Hz por correlação bifásica, descodificação diferencial e sincronismo dos blocos
pela síndrome (como o gr-rds).
"""
from __future__ import annotations

import base64
import json
import os
import select
import socket
import struct
import subprocess
import sys
import threading
import time

import numpy as np
from scipy import signal

FS = 1_024_000          # amostras IQ por segundo
OFF = FS // 4           # a estação fica a -fs/4 (o SDR sintoniza f + 256 kHz): misturar é multiplicar por j^n
D1 = 4                  # 1,024 MS/s -> 256 kHz (composto FM)
FC = FS // D1
D2 = 16                 # 256 kHz -> 16 kHz (áudio e RDS)
FA = FC // D2
BLOCK = FS // 10        # 100 ms
PORT = int(os.environ.get("RADIOD_PORT", "12346"))


def frame(kind: bytes, data: bytes) -> None:
    sys.stdout.buffer.write(kind + struct.pack(">I", len(data)) + data)
    sys.stdout.buffer.flush()


def status(kind: bytes, obj: dict) -> None:
    frame(kind, json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode())


# ------------------------------------------------------------------------------------------ rtl_tcp
class RtlTcp:
    def __init__(self):
        self.proc = subprocess.Popen(["rtl_tcp", "-a", "127.0.0.1", "-p", str(PORT), "-s", str(FS), "-b", "32"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.sock = None
        for _ in range(50):
            try:
                self.sock = socket.create_connection(("127.0.0.1", PORT), timeout=2)
                break
            except OSError:
                if self.proc.poll() is not None:
                    raise RuntimeError("rtl_tcp não arrancou (SDR ocupado ou desligado?)")
                time.sleep(0.1)
        if not self.sock:
            raise RuntimeError("rtl_tcp não responde")
        self.sock.settimeout(3)
        hdr = self._read(12)
        if hdr[:4] != b"RTL0":
            raise RuntimeError("rtl_tcp: resposta estranha")
        self.cmd(0x02, FS)
        self.gain(-1)

    def cmd(self, c: int, v: int) -> None:
        self.sock.sendall(struct.pack(">BI", c, v & 0xFFFFFFFF))

    def tune(self, hz: int) -> None:
        self.cmd(0x01, hz)

    def gain(self, db: float) -> None:
        if db < 0:                       # automático
            self.cmd(0x03, 0)
            self.cmd(0x08, 1)
        else:
            self.cmd(0x03, 1)
            self.cmd(0x08, 0)
            self.cmd(0x04, int(db * 10))

    def _read(self, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise RuntimeError("rtl_tcp fechou")
            buf += chunk
        return bytes(buf)

    def read_iq(self, n: int) -> np.ndarray:
        raw = np.frombuffer(self._read(n * 2), dtype=np.uint8).astype(np.float32)
        raw = (raw - 127.4) * (1 / 128)
        return raw[0::2] + 1j * raw[1::2]

    def close(self) -> None:
        try:
            self.sock.close()
        except Exception:
            pass
        self.proc.terminate()
        try:
            self.proc.wait(1)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(2)


# ------------------------------------------------------------------------------------------ RDS
POLY, PLEN = 0x5B9, 10
OFFSET = {"A": 0x0FC, "B": 0x198, "C": 0x168, "Cp": 0x350, "D": 0x1B4}
NEXT = {"A": "B", "B": "C", "C": "D", "Cp": "D", "D": "A"}


def syndrome(block: int) -> int:
    reg = 0
    for i in range(26, 0, -1):
        reg = (reg << 1) | ((block >> (i - 1)) & 1)
        if reg & (1 << PLEN):
            reg ^= POLY
    for _ in range(PLEN):
        reg <<= 1
        if reg & (1 << PLEN):
            reg ^= POLY
    return reg & ((1 << PLEN) - 1)


SYN = {syndrome(o): k for k, o in OFFSET.items()}   # um bloco certo tem a síndrome do seu offset


class Rds:
    """Bits já diferencialmente descodificados -> grupos -> PI, PS (8 car.) e RadioText (64 car.)."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.reg = 0
        self.nbits = 0
        self.synced = False
        self.expect = "A"
        self.bitcount = 0
        self.group: list[int | None] = [None] * 4
        self.bad = 0
        self.pi = None
        self.ps = [" "] * 8
        self.ps_seen = [False] * 4
        self.ps_done = ""
        self.rt = [" "] * 64
        self.rt_ab = None
        self.rt_done = ""
        self.ok_blocks = 0

    @staticmethod
    def _chr(c: int) -> str:
        if 32 <= c < 127:
            return chr(c)
        return {0x91: "ä", 0x82: "é", 0x8D: "ß", 0x8E: "à", 0x90: "â", 0x81: "à", 0x83: "è", 0x80: "á", 0x84: "í",
                0x85: "ó", 0x86: "ú", 0x89: "ç", 0x8A: "ê", 0x8B: "ô", 0x8C: "ã", 0x99: "õ", 0x9B: "ñ"}.get(c, " ")

    def feed(self, bits: np.ndarray) -> None:
        for b in bits.tolist():
            self.reg = ((self.reg << 1) | b) & 0x3FFFFFF
            self.nbits += 1
            if not self.synced:
                if self.nbits >= 26:
                    s = syndrome(self.reg)
                    if s in SYN:
                        self.synced = True
                        self.expect = NEXT[SYN[s]]
                        self.bitcount = 0
                        self.bad = 0
                        self._block(SYN[s], self.reg)
                continue
            self.bitcount += 1
            if self.bitcount < 26:
                continue
            self.bitcount = 0
            s = syndrome(self.reg)
            kind = SYN.get(s)
            ok = kind == self.expect or (self.expect == "C" and kind == "Cp")
            if ok:
                self.bad = max(0, self.bad - 1)
                self._block(kind, self.reg)
            else:
                self.bad += 1
                if self.expect == "A":
                    self.group = [None] * 4
                if self.bad > 10:      # perdeu o sincronismo
                    self.synced = False
                    self.nbits = 0
            self.expect = NEXT["C" if self.expect == "Cp" else self.expect]

    def _block(self, kind: str, reg: int) -> None:
        data = reg >> 10
        idx = {"A": 0, "B": 1, "C": 2, "Cp": 2, "D": 3}[kind]
        if idx == 0:
            self.group = [None] * 4
        self.group[idx] = data
        self.ok_blocks += 1
        if idx == 3:
            self._group()

    def _group(self) -> None:
        a, b, c, d = self.group
        if a is not None:
            if self.pi not in (None, a):    # outra estação: limpa o que tinha
                self.ps = [" "] * 8
                self.ps_seen = [False] * 4
                self.ps_done = ""
                self.rt = [" "] * 64
                self.rt_done = ""
            self.pi = a
        if b is None:
            return
        gtype, ver = b >> 12, (b >> 11) & 1
        if gtype == 0 and d is not None:
            seg = b & 3
            self.ps[seg * 2] = self._chr(d >> 8)
            self.ps[seg * 2 + 1] = self._chr(d & 0xFF)
            self.ps_seen[seg] = True
            if all(self.ps_seen):
                self.ps_done = "".join(self.ps).strip()
        elif gtype == 2:
            ab = (b >> 4) & 1
            if self.rt_ab is not None and ab != self.rt_ab:   # texto novo
                self.rt = [" "] * 64
            self.rt_ab = ab
            seg = b & 15
            if ver == 0 and c is not None and d is not None:
                chars = [c >> 8, c & 0xFF, d >> 8, d & 0xFF]
                pos = seg * 4
            elif ver == 1 and d is not None:
                chars = [d >> 8, d & 0xFF]
                pos = seg * 2
            else:
                return
            for i, ch in enumerate(chars):
                if pos + i < 64:
                    self.rt[pos + i] = "\n" if ch == 0x0D else self._chr(ch)
            txt = "".join(self.rt)
            if "\n" in txt:
                txt = txt[:txt.index("\n")]
            if txt.strip() and " " * 6 not in txt.strip():
                self.rt_done = " ".join(txt.split())


# ------------------------------------------------------------------------------------------ DSP
class Demod:
    def __init__(self):
        self.sos_ch = signal.butter(8, 100e3, fs=FS, output="sos")
        self.zi_ch = np.zeros((self.sos_ch.shape[0], 2), complex)
        self.mix = np.tile(np.array([1, 1j, -1, -1j], np.complex64), BLOCK // 4)
        self.last = 0j
        tau = 50e-6                                   # de-ênfase (Europa)
        a = np.exp(-1 / (FC * tau))
        self.de_b, self.de_a = [1 - a], [1, -a]
        self.zi_de = np.zeros(1)
        self.sos_au = signal.butter(6, 7000, fs=FC, output="sos")
        self.zi_au = np.zeros((self.sos_au.shape[0], 2))
        n = np.arange(FC // 10)
        self.osc19 = np.exp(-2j * np.pi * 19000 * n / FC).astype(np.complex64)
        self.osc57 = np.exp(-2j * np.pi * 57000 * n / FC).astype(np.complex64)
        self.sos_pl = signal.butter(4, 1500, fs=FC, output="sos")
        self.zi_pl = np.zeros((self.sos_pl.shape[0], 2), complex)
        self.sos_pl2 = signal.butter(2, 30, fs=FA, output="sos")
        self.zi_pl2 = np.zeros((self.sos_pl2.shape[0], 2), complex)
        self.sos_rds = signal.butter(6, 2400, fs=FC, output="sos")
        self.zi_rds = np.zeros((self.sos_rds.shape[0], 2), complex)
        self.sps = FA / 1187.5
        self.tpl = np.concatenate([np.ones(int(self.sps / 2)), -np.ones(int(self.sps / 2))]).astype(np.float32)
        self.rb = np.zeros(0, np.float32)            # banda base RDS por consumir
        self.rb_pos = 0.0                             # próximo instante de bit (índice em rb, fracionário)
        self.last_bit = 0
        self.iq_use = 1.0                             # I ou Q (o RDS pode vir em fase ou em quadratura)
        self.rds = Rds()
        self.spec = np.zeros(96)
        self.vol = 1.0

    def reset(self):
        self.zi_ch[:] = 0
        self.zi_de[:] = 0
        self.zi_au[:] = 0
        self.zi_pl[:] = 0
        self.zi_pl2[:] = 0
        self.zi_rds[:] = 0
        self.rb = np.zeros(0, np.float32)
        self.rb_pos = 0.0
        self.rds.reset()

    def process(self, iq: np.ndarray) -> tuple[bytes, dict]:
        x = iq * self.mix
        # espectro (±512 kHz) antes do filtro
        w = np.abs(np.fft.fftshift(np.fft.fft(x[:4096] * np.hanning(4096)))) + 1e-9
        db = 20 * np.log10(w)
        sp = db.reshape(96, -1).mean(axis=1) if 4096 % 96 == 0 else np.interp(np.linspace(0, 4095, 96), np.arange(4096), db)
        self.spec = self.spec * 0.5 + sp * 0.5
        y, self.zi_ch = signal.sosfilt(self.sos_ch, x, zi=self.zi_ch)
        z = y[::D1]
        prev = np.concatenate([[self.last], z[:-1]])
        self.last = z[-1]
        fm = np.angle(z * np.conj(prev)).astype(np.float32)          # composto, ±pi = ±128 kHz de desvio
        # áudio
        de, self.zi_de = signal.lfilter(self.de_b, self.de_a, fm, zi=self.zi_de)
        au, self.zi_au = signal.sosfilt(self.sos_au, de, zi=self.zi_au)
        au = au[::D2] * (32767 / (2 * np.pi * 75e3 / FC) * 0.8 * self.vol)
        pcm = np.clip(au, -32767, 32767).astype("<i2").tobytes()
        # piloto 19 kHz e RDS 57 kHz
        pl, self.zi_pl = signal.sosfilt(self.sos_pl, fm * self.osc19, zi=self.zi_pl)
        pl = pl[::D2]
        pl, self.zi_pl2 = signal.sosfilt(self.sos_pl2, pl, zi=self.zi_pl2)
        pilot = float(np.mean(np.abs(pl)))
        rb, self.zi_rds = signal.sosfilt(self.sos_rds, fm * self.osc57, zi=self.zi_rds)
        rb = rb[::D2] * np.exp(-3j * np.angle(pl))
        ei, eq = float(np.mean(rb.real ** 2)), float(np.mean(rb.imag ** 2))
        self.iq_use = self.iq_use * 0.9 + (1.0 if ei >= eq else 0.0) * 0.1
        self._rds_bits(rb.real if self.iq_use >= 0.5 else rb.imag)
        # sinal: canal (±80 kHz) contra o ruído (percentil baixo do espectro)
        sp_lin = self.spec
        mid = len(sp_lin) // 2
        ch = float(np.mean(sp_lin[mid - 7:mid + 8]))
        floor = float(np.percentile(sp_lin, 15))
        snr = max(0.0, ch - floor)
        st = {"snr": round(snr, 1), "sig": round(min(1.0, snr / 35), 2), "st": pilot > 0.012,
              "pilot": round(pilot, 4)}
        return pcm, st

    def _rds_bits(self, r: np.ndarray) -> None:
        buf = np.concatenate([self.rb, r.astype(np.float32)])
        m = np.convolve(buf, self.tpl[::-1], mode="same")              # correlação bifásica
        sps = self.sps
        # relógio: entre 12 fases, a que dá mais energia neste troço (sempre ao pé da anterior)
        lim = len(m) - sps                                              # só bits com a janela inteira cá dentro
        n_bits = int((lim - self.rb_pos) // sps)
        if n_bits <= 4:
            self.rb = buf
            return
        best, bestp = -1.0, 0.0
        for k in range(-6, 7):
            p = self.rb_pos + k * sps / 12
            if p < 0:
                continue
            idx = p + np.arange(n_bits) * sps
            idx = idx[idx < lim]
            e = float(np.mean(np.abs(np.interp(idx, np.arange(len(m)), m))))
            if e > best:
                best, bestp = e, p
        idx = bestp + np.arange(n_bits) * sps
        idx = idx[idx < lim]
        v = np.interp(idx, np.arange(len(m)), m)
        raw = (v > 0).astype(np.int8)
        bits = np.empty_like(raw)
        bits[0] = raw[0] ^ self.last_bit
        bits[1:] = raw[1:] ^ raw[:-1]
        self.last_bit = int(raw[-1])
        self.rds.feed(bits)
        nxt = idx[-1] + sps
        keep = int(nxt) - 16                                            # guarda margem para a convolução
        keep = max(0, keep)
        self.rb = buf[keep:]
        self.rb_pos = nxt - keep


def scan(rtl: RtlTcp) -> dict:
    """Varre 87,5–108 MHz: em cada passo de 800 kHz, potência por canal de 100 kHz. Devolve {"scan": as que se
    destacam [[MHz, dB acima do ruído]], "band": dB acima do ruído de cada canal (206, de 87,5 a 108,0)}."""
    grid = np.round(np.arange(87.5, 108.01, 0.1), 1)
    pw = np.full(len(grid), -200.0)
    centers = np.arange(87.9, 108.0, 0.8)
    for i, c in enumerate(centers):
        rtl.tune(int(c * 1e6))
        rtl.read_iq(FS // 20)            # deixa assentar
        x = rtl.read_iq(FS // 10)
        spec = np.zeros(4096)
        for k in range(0, len(x) - 4096, 4096):
            spec += np.abs(np.fft.fftshift(np.fft.fft(x[k:k + 4096] * np.hanning(4096)))) ** 2
        db = 10 * np.log10(spec + 1e-12)
        f = c + (np.arange(4096) - 2048) * (FS / 4096) / 1e6
        for j, g in enumerate(grid):
            if abs(g - c) <= 0.41 and abs(g - c) > 0.02:   # longe do pico DC
                sel = np.abs(f - g) < 0.05
                pw[j] = max(pw[j], float(np.mean(db[sel])))
        status(b"P", {"p": round((i + 1) / len(centers), 2)})
    floor = float(np.percentile(pw[pw > -199], 30))
    out = []
    for j, g in enumerate(grid):
        rel = pw[j] - floor
        if rel > 8 and pw[j] >= max(pw[max(0, j - 2):j + 3]):   # máximo local
            out.append([float(g), round(rel, 1)])
    band = [round(max(0.0, float(p - floor)), 1) if p > -199 else 0.0 for p in pw]
    return {"scan": out, "band": band}


# ------------------------------------------------------------------------------------------ principal
def main() -> int:
    try:
        rtl = RtlTcp()
    except Exception as e:
        status(b"S", {"err": str(e)})
        return 1
    dem = Demod()
    cmds: list[dict] = []
    lock = threading.Lock()

    def reader():
        for line in sys.stdin:
            try:
                c = json.loads(line)
            except ValueError:
                continue
            with lock:
                cmds.append(c)
        with lock:
            cmds.append({"quit": True})
    threading.Thread(target=reader, daemon=True).start()

    freq = 97.4
    rtl.tune(int(freq * 1e6) + OFF)
    t_cpu, cpu, last_st = time.process_time(), 0.0, 0.0
    t_wall = time.monotonic()
    try:
        while True:
            with lock:
                todo, cmds[:] = cmds[:], []
            for c in todo:
                if c.get("quit"):
                    return 0
                if c.get("scan"):
                    status(b"L", scan(rtl))
                    rtl.tune(int(freq * 1e6) + OFF)
                    dem.reset()
                if "tune" in c:
                    freq = round(min(108.0, max(87.5, float(c["tune"]))), 2)
                    rtl.tune(int(freq * 1e6) + OFF)
                    dem.reset()
                if "gain" in c:
                    rtl.gain(float(c["gain"]))
                if "vol" in c:
                    dem.vol = max(0.0, min(2.0, float(c["vol"])))
            iq = rtl.read_iq(BLOCK)
            pcm, st = dem.process(iq)
            frame(b"A", pcm)
            now = time.monotonic()
            if now - last_st >= 0.25:
                pt = time.process_time()
                cpu = (pt - t_cpu) / max(1e-3, now - t_wall) * 100
                t_cpu, t_wall, last_st = pt, now, now
                spec = dem.spec
                lo, hi = float(np.percentile(spec, 5)), float(spec.max())
                sb = np.clip((spec - lo) / max(1.0, hi - lo) * 255, 0, 255).astype(np.uint8).tobytes()
                r = dem.rds
                st.update(f=freq, ps=r.ps_done, rt=r.rt_done, pi=f"{r.pi:04X}" if r.pi is not None else "",
                          rds=r.synced, spec=base64.b64encode(sb).decode(), cpu=round(cpu))
                status(b"S", st)
    except (RuntimeError, OSError, BrokenPipeError) as e:
        try:
            status(b"S", {"err": str(e)})
        except Exception:
            pass
        return 1
    finally:
        rtl.close()


if __name__ == "__main__":
    sys.exit(main())
