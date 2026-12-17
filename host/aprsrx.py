#!/usr/bin/python3
"""Receptor APRS por rádio sem janela, para a box APRS do DashDeck (serviço --user dashd-aprs).

rtl_fm (FM estreita, 24 kHz) -> direwolf (modem AFSK 1200, só receção: sem saída de áudio nem PTT, sem portas
KISS/AGW). Cada pacote descodificado vai, uma linha JSON por pacote ({"t", "raw"}), para
~/.cache/dashd/aprs/rf.jsonl; o estado fica em ~/.cache/dashd/aprs/rf-status.json. O dashd lê estes ficheiros.

Configuração por variáveis de ambiente (o dashd escreve ~/.config/dashd/aprs.env antes de ligar):
  APRS_FREQ (MHz, 144.800), APRS_GAIN (dB, 40; 0 = automático), APRS_PPM (0), APRS_DEVICE (0).

Teste sem rádio: aprsrx.py --wav pacotes.wav (WAV mono 24 kHz, ex.: do gen_packets -r 24000).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import paths

DIR = paths.CACHE / "aprs"
OUT = DIR / "rf.jsonl"
STATUS = DIR / "rf-status.json"
RATE = 24000
MAX_BYTES = 2_000_000          # o rf.jsonl recomeça (metade mais nova) quando passa disto
LINE = re.compile(r"^\[\d+(?:\.\d+)?[^\]]*\]\s+(\S+>\S+?:.*)$")
DW_CONF = "ADEVICE stdin null\nCHANNEL 0\nMYCALL N0CALL\nMODEM 1200\nAGWPORT 0\nKISSPORT 0\n"

state = {"state": "a arrancar", "freq": 0.0, "packets": 0, "last": 0.0, "started": time.time()}


def write_status(**kw) -> None:
    state.update(kw)
    tmp = STATUS.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(STATUS)


def trim() -> None:
    try:
        if OUT.stat().st_size > MAX_BYTES:
            lines = OUT.read_text(errors="replace").splitlines()[-2000:]
            OUT.write_text("".join(x + "\n" for x in lines))
    except OSError:
        pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--wav", help="ler um WAV (24 kHz mono) em vez do SDR")
    a = ap.parse_args()
    DIR.mkdir(parents=True, exist_ok=True)
    trim()
    freq = float(os.environ.get("APRS_FREQ", "144.800"))
    gain = os.environ.get("APRS_GAIN", "40")
    conf = DIR / "direwolf.conf"
    conf.write_text(DW_CONF)

    if a.wav:
        src = subprocess.Popen(["sox", a.wav, "-t", "raw", "-r", str(RATE), "-e", "signed", "-b", "16", "-c", "1", "-"],
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    else:
        cmd = ["rtl_fm", "-d", os.environ.get("APRS_DEVICE", "0"), "-f", f"{freq:.4f}M", "-M", "fm", "-s", str(RATE),
               "-p", os.environ.get("APRS_PPM", "0"), "-E", "dc", "-"]
        if gain not in ("0", "", "auto"):
            cmd[1:1] = ["-g", gain]
        src = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    dw = subprocess.Popen(["direwolf", "-c", str(conf), "-r", str(RATE), "-t", "0", "-q", "hd", "-"],
                          stdin=src.stdout, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          errors="replace")
    src.stdout.close()

    def stop(*_):
        for p in (dw, src):
            try:
                p.terminate()
            except OSError:
                pass
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    write_status(state="a ouvir", freq=freq, error="")
    with OUT.open("a") as out:
        for line in dw.stdout:
            m = LINE.match(line.strip())
            if not m:
                continue
            t = time.time()
            out.write(json.dumps({"t": round(t, 1), "raw": m.group(1)}, ensure_ascii=False) + "\n")
            out.flush()
            write_status(packets=state["packets"] + 1, last=t)
    dw.wait()
    rc = src.wait()
    err = ""
    if not a.wav and rc not in (0, -15):
        err = (src.stderr.read() or b"").decode(errors="replace").strip().splitlines()
        err = next((x for x in reversed(err) if "usb_claim_interface" in x or "No supported" in x or "Failed" in x),
                   err[-1] if err else f"rtl_fm saiu ({rc})")
    write_status(state="erro" if err else "parado", error=err[:80])
    return 1 if err else 0


if __name__ == "__main__":
    sys.exit(main())
