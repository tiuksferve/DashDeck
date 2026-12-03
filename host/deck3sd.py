#!/usr/bin/python3
"""deck3sd — cópia e reposição da pasta do DashDeck³ no cartão SD (deck3/), pelo Wi-Fi, através do dashd.

  deck3sd.py backup <pasta>      copia deck3/ do cartão para <pasta> (ficheiros e subpastas tal e qual)
  deck3sd.py restore <pasta>     envia <pasta> de volta para deck3/ no cartão (sobrepõe os ficheiros com o mesmo nome)
  deck3sd.py ls [caminho]        lista uma pasta do cartão (relativa a deck3/)

Precisa do nosso firmware a correr no cubo e do dashd ligado a ele (o cartão lê-se pelo protocolo: "ls", "get" em
pedaços de 4 KB, "file" para escrever). Cada pedido espera pela resposta do cubo antes do seguinte. Só a pasta deck3/
(ícones, imagens da varanda, pesos da SNN...) entra: o resto do cartão não é do DashDeck³.
"""
import base64
import hashlib
import json
import sys
import time
import tomllib
from pathlib import Path

from deckctl import ctl

HERE = Path(__file__).resolve().parent
CHUNK_GET = 4096
CHUNK_PUT = 3072


def port() -> int:
    try:
        return tomllib.load(open(HERE / "config.toml", "rb")).get("deckd", {}).get("port", 8765)
    except OSError:
        return 8765


P = port()


def last(t: str) -> dict:
    r = ctl({"cmd": "last", "t": t}, P)
    v = list((r.get("last") or {}).values())
    return (v[0] if v else None) or {}


def request(msg: dict, rtype: str, match, timeout: float = 5.0, tries: int = 6) -> dict:
    """Envia msg e espera pela resposta rtype nova (o dashd numera as mensagens em _n) que satisfaça match. O dashd
    também pede "ls" ao cubo (ícones, varanda, logo depois de ligar): uma resposta dessas por cima da nossa faz tentar
    outra vez."""
    for attempt in range(tries):
        n0 = last(rtype).get("_n", 0)
        r = ctl({"cmd": "send", "msg": msg}, P)
        if not r.get("ok"):
            raise RuntimeError(r.get("err", "o dashd recusou"))
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            d = last(rtype)
            if d.get("_n", 0) > n0 and match(d):
                return d
            time.sleep(0.01)
    raise TimeoutError(f"sem resposta do cubo a {msg.get('t')} {msg.get('path', '')}")


def ls(path: str) -> list:
    d = request({"t": "ls", "path": path}, "ls", lambda d: d.get("path", "") == path)
    if not d.get("ok"):
        raise RuntimeError(d.get("err", f"não consegui listar {path!r}"))
    return d.get("items", [])


def walk(path: str = ""):
    """(caminho relativo, bytes) de todos os ficheiros abaixo de path."""
    for name, size, is_dir in ls(path):
        if name in (".", ".."):
            continue
        rel = f"{path}/{name}" if path else name
        if is_dir:
            yield from walk(rel)
        else:
            yield rel, int(size)


def get_file(rel: str) -> bytes:
    out, off = bytearray(), 0
    while True:
        d = request({"t": "get", "path": rel, "off": off, "len": CHUNK_GET}, "get",
                    lambda d, off=off: d.get("path") == rel and int(d.get("off", -1)) == off)
        if not d.get("ok"):
            raise RuntimeError(f"{rel}: {d.get('err', 'erro')}")
        chunk = base64.b64decode(d.get("data", ""))
        out += chunk
        off += len(chunk)
        if d.get("eof") or not chunk:
            return bytes(out)


def put_file(rel: str, data: bytes) -> None:
    chunks = [data[i:i + CHUNK_PUT] for i in range(0, len(data), CHUNK_PUT)] or [b""]
    done = 0
    for i, ch in enumerate(chunks):
        done += len(ch)
        d = request({"t": "file", "path": rel, "data": base64.b64encode(ch).decode(), "append": i > 0}, "file",
                    lambda d, done=done: d.get("path") == rel and int(d.get("size", -1)) == done)
        if not d.get("ok"):
            raise RuntimeError(f"{rel}: {d.get('err', 'erro')}")


def backup(dst: Path) -> int:
    dst.mkdir(parents=True, exist_ok=True)
    files = list(walk(""))
    total = sum(s for _, s in files)
    print(f"{len(files)} ficheiros, {total / 1e6:.1f} MB no cartão (deck3/)", flush=True)
    manifest, got, t0 = {}, 0, time.monotonic()
    for rel, size in files:
        data = get_file(rel)
        if len(data) != size:
            raise RuntimeError(f"{rel}: li {len(data)} bytes, o cartão diz {size}")
        p = dst / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        manifest[rel] = {"bytes": size, "sha256": hashlib.sha256(data).hexdigest()}
        got += size
        rate = got / max(0.1, time.monotonic() - t0)
        print(f"\r{got / 1e6:6.1f} / {total / 1e6:.1f} MB  ({rate / 1e3:.0f} kB/s)  {rel[:40]:40s}", end="", flush=True)
    print()
    (dst / ".manifesto.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False))
    print(f"Copiado para {dst}")
    return 0


def restore(src: Path) -> int:
    files = sorted(p for p in src.rglob("*") if p.is_file() and p.name != ".manifesto.json")
    total = sum(p.stat().st_size for p in files)
    print(f"{len(files)} ficheiros, {total / 1e6:.1f} MB para deck3/ no cartão", flush=True)
    sent, t0 = 0, time.monotonic()
    for p in files:
        rel = p.relative_to(src).as_posix()
        data = p.read_bytes()
        put_file(rel, data)
        sent += len(data)
        rate = sent / max(0.1, time.monotonic() - t0)
        print(f"\r{sent / 1e6:6.1f} / {total / 1e6:.1f} MB  ({rate / 1e3:.0f} kB/s)  {rel[:40]:40s}", end="", flush=True)
    print()
    print("Reposto em deck3/ no cartão")
    return 0


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] not in ("backup", "restore", "ls"):
        print(__doc__)
        return 2
    st = ctl({"cmd": "status"}, P)
    if not st.get("devices"):
        print("O DashDeck³ não está ligado ao dashd (é preciso o nosso firmware a correr e o Wi-Fi).", file=sys.stderr)
        return 1
    try:
        if sys.argv[1] == "ls":
            for name, size, is_dir in ls(sys.argv[2] if len(sys.argv) > 2 else ""):
                print(f"{'<pasta>' if is_dir else size:>10}  {name}")
            return 0
        if len(sys.argv) < 3:
            print(__doc__)
            return 2
        return backup(Path(sys.argv[2])) if sys.argv[1] == "backup" else restore(Path(sys.argv[2]))
    except (RuntimeError, TimeoutError, OSError) as e:
        print(f"\nErro: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
