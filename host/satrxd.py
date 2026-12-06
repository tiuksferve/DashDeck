#!/usr/bin/env python3
"""satrxd — receptor de satélites pelo RTL-SDR para o Tracker do DashDeck³ (independente do radiod da box Rádio).

Corre o rtl_sdr (IQ em u8 pelo stdout) numa frequência fixa e segue o satélite em software: o efeito Doppler é
corrigido por um oscilador numérico (sem voltar a sintonizar o SDR, por isso sem cortes no som). O dashd corre-o
como processo filho:
  argumentos  --f <Hz nominal> --mode nfm|usb|lsb|cw --span <Hz da cascata> --gain <dB, 0 = automático>
              --ppm <erro do oscilador do RTL-SDR, em ppm, com decimais: corrigido no oscilador numérico>
              --cal <Hz,Hz,...>  calibração: mede o erro do oscilador em estações FM conhecidas e sai
  stdin       uma linha JSON por comando:
                {"dop": [[unix_t, Hz], ...]}   curva do Doppler (interpolada pelo relógio; fora dela, a ponta)
                {"off": Hz}                     desvio manual (transponders: ouvir outro ponto da banda)
                {"mode": "usb"}                 muda o modo
                {"quit": true}
  stdout      quadros  tipo (1 byte) + tamanho (4 bytes, big-endian) + dados:
                b"A"  áudio PCM 16 bits mono a 16 kHz (100 ms por quadro)
                b"W"  linha da cascata: float32 LE (Hz por coluna) + bytes 0..255, centrada na nominal (já com o --ppm)
                b"S"  estado em JSON: lvl (dB no canal), nf (ruído, dB), dop (Hz), cpu (% de um núcleo);
                      na calibração {"cal": [[Hz, dB do canal, desvio medido em Hz], ...]}
Cadeia: 1,024 MS/s com a frequência nominal a +256 kHz do centro do SDR (fora do pico DC) -> oscilador (nominal +
Doppler + desvio) -> passa-baixo -> 64 kHz -> NFM (discriminador, 3,4 kHz) ou SSB/CW (Weaver, CAG) -> 16 kHz.
"""
from __future__ import annotations

import argparse
import json
import os
import select
import struct
import subprocess
import sys
import threading
import time

import numpy as np
from scipy import signal

FS = 1_024_000
OFF = 256_000            # a nominal fica a +256 kHz do centro do SDR
BLOCK = FS // 10         # 100 ms
D1 = 16                  # 1,024 MS/s -> 64 kHz
F1 = FS // D1
D2 = 4                   # 64 kHz -> 16 kHz
FA = F1 // D2
NFFT = 8192              # cascata: 125 Hz por coluna


def frame(kind: bytes, data: bytes) -> None:
    sys.stdout.buffer.write(kind + struct.pack(">I", len(data)) + data)
    sys.stdout.buffer.flush()


class Rx:
    def __init__(self, a):
        self.f0 = int(a.f)
        # erro do oscilador: um sinal real em f aparece desviado f*ppm/1e6 (medido pela calibração)
        self.corr = (int(a.f) - OFF) * float(a.ppm) / 1e6
        self.mode = a.mode
        self.span = int(a.span)
        self.dop: list[tuple[float, float]] = []
        self.off = 0.0
        self.ph = 0.0
        self.quit = False
        self.lock = threading.Lock()
        # filtros (estado guardado entre blocos)
        self.sos1 = signal.butter(8, 30_000, fs=FS, output="sos")
        self.z1 = signal.sosfilt_zi(self.sos1) * 0
        self.sos_nfm = signal.butter(6, 8_000, fs=F1, output="sos")
        self.z_nfm = signal.sosfilt_zi(self.sos_nfm) * 0
        self.sos_a = signal.butter(6, 3_400, fs=F1, output="sos")
        self.z_a = signal.sosfilt_zi(self.sos_a) * 0
        self.sos_ssb = signal.butter(6, 1_400, fs=F1, output="sos")   # Weaver: ±1,4 kHz à volta de 1,5 kHz
        self.z_ssb = signal.sosfilt_zi(self.sos_ssb) * 0
        self.sos_cw = signal.butter(4, 250, fs=F1, output="sos")
        self.z_cw = signal.sosfilt_zi(self.sos_cw) * 0
        self.prev = 0j
        self.n1 = 0              # amostras a 64 kHz já passadas (fase do Weaver)
        self.agc = 1e-3
        self.dc = 0.0
        self.wf_acc = None
        self.wf_n = 0

    # ---- Doppler
    def doppler(self, t: float) -> float:
        d = self.dop
        if not d:
            return 0.0
        if t <= d[0][0]:
            return d[0][1]
        if t >= d[-1][0]:
            return d[-1][1]
        lo, hi = 0, len(d) - 1
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if d[mid][0] <= t:
                lo = mid
            else:
                hi = mid
        (t0, f0), (t1, f1) = d[lo], d[hi]
        return f0 + (f1 - f0) * (t - t0) / (t1 - t0)

    # ---- comandos
    def commands(self) -> None:
        for line in sys.stdin:
            try:
                c = json.loads(line)
            except ValueError:
                continue
            with self.lock:
                if "dop" in c:
                    self.dop = [(float(a), float(b)) for a, b in c["dop"]]
                if "off" in c:
                    self.off = float(c["off"])
                if c.get("mode") in ("nfm", "usb", "lsb", "cw"):
                    self.mode = c["mode"]
                    self.agc = 1e-3
            if c.get("quit"):
                self.quit = True
                return
        self.quit = True

    # ---- um bloco de 100 ms
    def block(self, raw: bytes, t: float) -> None:
        iq = np.frombuffer(raw, dtype=np.uint8).astype(np.float32)
        x = ((iq[0::2] - 127.4) + 1j * (iq[1::2] - 127.4)) / 128.0
        x = x.astype(np.complex64)
        self.waterfall(x)
        with self.lock:
            fa = OFF + self.doppler(t) + self.off + self.corr
            fb = OFF + self.doppler(t + BLOCK / FS) + self.off + self.corr
            mode = self.mode
        # oscilador com a frequência a variar ao longo do bloco (fase contínua)
        fr = np.linspace(fa, fb, len(x), endpoint=False)
        ph = self.ph + np.cumsum(fr) * (2 * np.pi / FS)
        self.ph = float(ph[-1] % (2 * np.pi))
        x = x * np.exp(-1j * ph).astype(np.complex64)
        y, self.z1 = signal.sosfilt(self.sos1, x, zi=self.z1)
        y = y[::D1]                                    # 64 kHz, o sinal no centro
        p = float(np.mean(np.abs(y) ** 2)) + 1e-12
        self.lvl = 10 * np.log10(p)
        if mode == "nfm":
            y, self.z_nfm = signal.sosfilt(self.sos_nfm, y, zi=self.z_nfm)
            prev = np.concatenate(([self.prev], y[:-1]))
            self.prev = y[-1]
            d = np.angle(y * np.conj(prev)) * (F1 / (2 * np.pi * 5000))   # desvio de 5 kHz = 1
            a, self.z_a = signal.sosfilt(self.sos_a, d, zi=self.z_a)
            a = a[::D2]
            self.dc = 0.995 * self.dc + 0.005 * float(np.mean(a))
            out = (a - self.dc) * 0.5
        else:
            n = np.arange(len(y)) + self.n1
            self.n1 += len(y)
            if mode == "cw":
                b, self.z_cw = signal.sosfilt(self.sos_cw, y, zi=self.z_cw)
                tone = np.exp(2j * np.pi * 700 * n / F1)          # portadora em 0 Hz -> tom de 700 Hz
                a = np.real(b * tone)
            else:
                sgn = 1 if mode == "usb" else -1
                w = np.exp(-2j * np.pi * sgn * 1500 * n / F1)
                b, self.z_ssb = signal.sosfilt(self.sos_ssb, y * w, zi=self.z_ssb)
                a = np.real(b * np.conj(w))
            self.n1 %= F1 * 1000
            a = a[::D2]
            pk = float(np.percentile(np.abs(a), 99)) + 1e-9   # CAG: sobe devagar, desce depressa
            self.agc = pk if pk > self.agc else 0.97 * self.agc + 0.03 * pk
            out = a * (0.35 / max(self.agc, 1e-5))
        pcm = (np.clip(out, -1, 1) * 32000).astype("<i2").tobytes()
        frame(b"A", pcm)

    def waterfall(self, x: np.ndarray) -> None:
        """Média de potência à volta da nominal; uma linha a cada 200 ms."""
        segs = len(x) // NFFT
        win = np.hanning(NFFT).astype(np.float32)
        acc = np.zeros(NFFT, dtype=np.float32)
        for i in range(segs):
            s = np.fft.fft(x[i * NFFT:(i + 1) * NFFT] * win)
            acc += (s.real ** 2 + s.imag ** 2).astype(np.float32)
        acc = np.fft.fftshift(acc / max(1, segs))
        self.wf_acc = acc if self.wf_acc is None else self.wf_acc + acc
        self.wf_n += 1
        if self.wf_n < 2:
            return
        acc, self.wf_acc, self.wf_n = self.wf_acc / self.wf_n, None, 0
        hz = FS / NFFT
        c = NFFT // 2 + int(round((OFF + self.corr) / hz))   # centrada na nominal verdadeira (com o erro do SDR)
        half = int(min(self.span, 200_000) / 2 / hz)
        row = acc[c - half:c + half]
        db = 10 * np.log10(row + 1e-12)
        self.nf = float(np.median(db))
        q = np.clip((db - self.nf) * 7 + 60, 0, 255).astype(np.uint8)   # ruído ~60, +28 dB satura
        frame(b"W", struct.pack("<f", hz) + q.tobytes())


def calibrate(freqs: list[float], gain: float, secs: float = 3.0, ppm: float = 0.0) -> None:
    """Para cada estação FM: 2,5 s de IQ, canal de ±100 kHz a 256 kHz, discriminador; a média da frequência
    instantânea é o desvio do oscilador (a modulação não tem componente contínua)."""
    out = []
    sos = signal.butter(6, 100_000, fs=FS, output="sos")
    for f in freqs:
        center = int(f) - OFF
        proc = subprocess.Popen(["rtl_sdr", "-f", str(center), "-s", str(FS), "-g", f"{gain:g}",
                                 "-n", str(int(FS * (secs + 0.5))), "-"],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        raw = proc.stdout.read()
        proc.wait()
        iq = np.frombuffer(raw, dtype=np.uint8).astype(np.float32)
        n = len(iq) // 2
        if n < FS:
            out.append([f, -100.0, 0.0])
            continue
        x = ((iq[0:2 * n:2] - 127.4) + 1j * (iq[1:2 * n:2] - 127.4)) / 128.0
        x = x[FS // 2:]                                      # o primeiro meio segundo é do arranque do SDR
        k = np.arange(len(x))
        x = x * np.exp(-2j * np.pi * (OFF + center * ppm / 1e6) * k / FS)   # com --ppm: verifica a correção
        y = signal.sosfilt(sos, x)[::4]
        p = 10 * np.log10(float(np.mean(np.abs(y) ** 2)) + 1e-12)
        d = np.angle(y[1:] * np.conj(y[:-1])) * (FS / 4) / (2 * np.pi)
        out.append([f, round(p, 1), round(float(np.mean(d)), 1)])
    frame(b"S", json.dumps({"cal": out}).encode())


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--f", type=float, required=True)
    ap.add_argument("--mode", default="nfm")
    ap.add_argument("--span", type=float, default=60_000)
    ap.add_argument("--gain", type=float, default=40)
    ap.add_argument("--ppm", type=float, default=0.0)
    ap.add_argument("--cal", default="")
    a = ap.parse_args()
    if a.cal:
        calibrate([float(v) for v in a.cal.split(",") if v], a.gain, ppm=a.ppm)
        return
    rx = Rx(a)
    center = int(a.f) - OFF
    cmd = ["rtl_sdr", "-f", str(center), "-s", str(FS), "-g", f"{a.gain:g}", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    threading.Thread(target=rx.commands, daemon=True).start()
    rx.lvl, rx.nf = -100.0, -100.0
    t_st, cpu0, w0 = 0.0, time.process_time(), time.monotonic()
    need = BLOCK * 2
    buf = b""
    try:
        while not rx.quit:
            r, _, _ = select.select([proc.stdout], [], [], 1.0)
            if not r:
                if proc.poll() is not None:
                    frame(b"S", json.dumps({"err": "o rtl_sdr parou (SDR ocupado?)"}).encode())
                    break
                continue
            chunk = os.read(proc.stdout.fileno(), need - len(buf))
            if not chunk:
                frame(b"S", json.dumps({"err": "o rtl_sdr parou (SDR ocupado?)"}).encode())
                break
            buf += chunk
            if len(buf) < need:
                continue
            rx.block(buf, time.time())
            buf = b""
            now = time.monotonic()
            if now - t_st > 0.5:
                cpu = 100 * (time.process_time() - cpu0) / max(1e-3, now - w0)
                cpu0, w0, t_st = time.process_time(), now, now
                frame(b"S", json.dumps({"lvl": round(rx.lvl, 1), "nf": round(rx.nf, 1),
                                        "dop": round(rx.doppler(time.time())), "cpu": round(cpu)}).encode())
    except (BrokenPipeError, KeyboardInterrupt):
        pass
    finally:
        proc.terminate()
        try:
            proc.wait(3)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    main()
