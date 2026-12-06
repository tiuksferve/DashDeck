#!/bin/sh
# Compila as cenas em pixel art do cubo (anim.c, radio.c) para a página web: host/web/deck.wasm.
# Precisa de: clang, lld, wasi-libc e libclang-rt-dev-wasm32 (Debian/Pi OS: apt install), e do ESP-IDF para o cJSON.
# O deck.wasm gerado fica no repositório: só é preciso compilar depois de mudar o anim.c, o radio.c ou o web.c.
set -e
cd "$(dirname "$0")"
IDF="${IDF_PATH:-$HOME/esp/esp-idf}"
CJSON="$IDF/components/json/cJSON"
# Debian/Pi OS põe a wasi-libc em /usr/include/wasm32-wasi e /usr/lib/wasm32-wasi (sysroot /usr);
# o wasi-sdk usa /usr/share/wasi-sysroot ou $WASI_SDK/share/wasi-sysroot.
if [ -z "$WASI_SYSROOT" ]; then
    if [ -d /usr/share/wasi-sysroot ]; then WASI_SYSROOT=/usr/share/wasi-sysroot; else WASI_SYSROOT=/usr; fi
fi
SYSROOT="$WASI_SYSROOT"
OUT=../../../host/web/deck.wasm
[ -f "$CJSON/cJSON.c" ] || { echo "cJSON não encontrado em $CJSON (defina IDF_PATH)"; exit 1; }
clang --target=wasm32-wasi --sysroot="$SYSROOT" -mexec-model=reactor -O2 -flto \
    -Wall -Wno-unused-function -Wno-unused-variable -Wno-unused-but-set-variable \
    -D_WASI_EMULATED_SIGNAL -DWEB_WASM \
    -Istubs -I../main -I"$CJSON" \
    web.c ../main/anim.c ../main/radio.c "$CJSON/cJSON.c" \
    -Wl,--strip-all -Wl,--initial-memory=33554432 -Wl,--max-memory=134217728 \
    -o "$OUT"
ls -l "$OUT"
