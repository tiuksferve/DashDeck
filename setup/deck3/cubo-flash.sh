#!/usr/bin/env bash
# Cópia completa do DashDeck³ e reposição exata: a flash (16 MB: bootloader, partições, firmware, NVS e SPIFFS, pela
# USB) e a pasta deck3/ do cartão SD (ícones, imagens da varanda, pesos da SNN..., pelo Wi-Fi com host/deck3sd.py).
# Serve para gravar outro firmware no cubo e depois voltar ao estado de hoje (com o Wi-Fi, o token, o relay, as
# definições, os recordes e o cartão).
#
#   setup/deck3/cubo-flash.sh backup              cópia nova em ~/backups/deck3/ (cartão, depois a flash, confirmada)
#   setup/deck3/cubo-flash.sh restore [ficheiro]  grava a flash (sem ficheiro: a cópia mais recente), confirma-a e,
#                                                 quando o cubo voltar a ligar-se ao dashd, repõe o cartão
#   setup/deck3/cubo-flash.sh verify [ficheiro]   compara a cópia da flash com o que está no cubo (sem gravar)
#   setup/deck3/cubo-flash.sh list                cópias guardadas
#
# O cartão lê-se e escreve-se pelo nosso firmware (o cubo tem de estar ligado ao dashd por Wi-Fi). SKIP_SD=1 salta-o.
#
# Porta: /dev/deck3 (regra udev) ou DECK3_PORT=/dev/ttyACMx. Se o cubo não responder (outro firmware sem USB),
# segure o botão BOOT enquanto o liga ou reinicia: entra no modo de gravação da ROM, que nenhum firmware apaga.
#
# ATENÇÃO: a cópia tem as palavras-passe do Wi-Fi e do relay (NVS). Fica com permissões 600 em ~/backups/deck3,
# fora do repositório; não a partilhe.
set -euo pipefail
cd "$(dirname "$0")"
. ./idf-env.sh >/dev/null 2>&1

PORT=${DECK3_PORT:-/dev/deck3}
DIR=${DECK3_BACKUPS:-$HOME/backups/deck3}
BAUD=${DECK3_BAUD:-921600}
ESPT=(esptool.py --chip esp32s3 -p "$PORT" -b "$BAUD")

die() { echo "Erro: $*" >&2; exit 1; }

port_check() {
    [ -e "$PORT" ] || die "não encontro $PORT. Ligue o cubo pela USB (ou DECK3_PORT=/dev/ttyACMx)."
    local real; real=$(readlink -f "$PORT")
    if command -v fuser >/dev/null && fuser "$real" 2>/dev/null | grep -q '[0-9]'; then
        die "$real está aberta por outro programa (fuser -v $real)."
    fi
}

chip_mac() {   # MAC do cubo ligado (esptool), em minúsculas sem separadores
    "${ESPT[@]}" --after no_reset read_mac 2>/dev/null | awk '/^MAC:/ {print $2; exit}' | tr -d ':' | tr 'A-F' 'a-f'
}

latest() {
    ls -1t "$DIR"/deck3-*.bin 2>/dev/null | head -1
}

sd_dir() { echo "${1%.bin}-sd"; }

deck_online() { /usr/bin/python3 ../../host/deckctl.py status 2>/dev/null | grep -q '"fw"'; }

cmd_backup() {
    port_check
    mkdir -p "$DIR"
    chmod 700 "$DIR"
    local mac fw stamp out sdd
    fw=$(/usr/bin/python3 ../../host/deckctl.py status 2>/dev/null | sed -n 's/.*"fw": "\([^"]*\)".*/\1/p' | head -1 || true)
    echo "A ler o cubo em $PORT..."
    mac=$(chip_mac) || true
    [ -n "$mac" ] || die "o cubo não respondeu. Segure BOOT ao ligá-lo (modo de gravação) e tente outra vez."
    stamp=$(date +%Y%m%d-%H%M%S)
    out="$DIR/deck3-$mac-$stamp.bin"
    # o read_mac deixa o cubo no modo de gravação: reinicia-o e espera que volte ao dashd para copiar o cartão
    "${ESPT[@]}" --after hard_reset read_mac >/dev/null 2>&1 || true
    sdd=$(sd_dir "$out")
    if [ "${SKIP_SD:-0}" != "1" ]; then
        echo "A esperar que o cubo volte ao dashd para copiar o cartão..."
        for _ in $(seq 1 60); do deck_online && break; sleep 2; done
        if deck_online; then
            sleep 25   # o dashd sincroniza ícones e imagens logo depois de o cubo ligar: deixa-o acabar
            /usr/bin/python3 ../../host/deck3sd.py backup "$sdd" && chmod -R go-rwx "$sdd" \
                || echo "Aviso: a cópia do cartão falhou; continua só com a flash."
        else
            echo "Aviso: o cubo não está ligado ao dashd: o cartão não foi copiado (só a flash)."
        fi
    fi
    echo "A copiar os 16 MB da flash para $out (uns minutos)..."
    "${ESPT[@]}" read_flash 0 ALL "$out.part"
    mv "$out.part" "$out"
    chmod 600 "$out"
    sha256sum "$out" | awk '{print $1}' > "$out.sha256"
    {
        echo "data: $(date -Iseconds)"
        echo "mac: $mac"
        echo "firmware: ${fw:-desconhecido (o dashd não respondeu)}"
        echo "bytes: $(stat -c %s "$out")"
        echo "sha256: $(cat "$out.sha256")"
    } > "$out.txt"
    chmod 600 "$out.sha256" "$out.txt"
    echo "A confirmar a cópia contra o cubo..."
    "${ESPT[@]}" verify_flash 0 "$out"
    echo
    echo "Cópia feita: $out"
    cat "$out.txt"
}

pick() {   # $1 = ficheiro ou vazio (o mais recente)
    local f=${1:-$(latest)}
    [ -n "$f" ] && [ -f "$f" ] || die "não há cópia (setup/deck3/cubo-flash.sh backup) ou o ficheiro não existe."
    if [ -f "$f.sha256" ]; then
        [ "$(sha256sum "$f" | awk '{print $1}')" = "$(cat "$f.sha256")" ] || die "a cópia $f está corrompida (sha256)."
    fi
    echo "$f"
}

cmd_verify() {
    port_check
    local f; f=$(pick "${1:-}")
    echo "A comparar $f com o cubo..."
    "${ESPT[@]}" verify_flash 0 "$f"
}

cmd_restore() {
    port_check
    local f mac want
    f=$(pick "${1:-}")
    want=$(basename "$f" | sed -n 's/^deck3-\([0-9a-f]\{12\}\)-.*/\1/p')
    mac=$(chip_mac) || true
    [ -n "$mac" ] || die "o cubo não respondeu. Segure BOOT ao ligá-lo (modo de gravação) e tente outra vez."
    if [ -n "$want" ] && [ "$mac" != "$want" ] && [ "${FORCE:-0}" != "1" ]; then
        die "a cópia é do cubo $want e o ligado é $mac. Para gravar mesmo assim: FORCE=1 $0 restore $f"
    fi
    [ -f "$f.txt" ] && cat "$f.txt"
    echo
    echo "Vai gravar a flash inteira do cubo com $f (apaga o que lá estiver)."
    if [ "${YES:-0}" != "1" ]; then
        read -r -p "Continuar? [s/N] " ok
        [ "$ok" = "s" ] || [ "$ok" = "S" ] || die "cancelado."
    fi
    # keep: grava os bytes tal e qual (sem o esptool mexer no cabeçalho do bootloader)
    "${ESPT[@]}" write_flash --flash_mode keep --flash_freq keep --flash_size keep 0 "$f"
    "${ESPT[@]}" verify_flash 0 "$f"
    echo
    echo "Flash reposta. O cubo reinicia com o firmware e as definições da cópia."
    local sdd; sdd=$(sd_dir "$f")
    if [ -d "$sdd" ] && [ "${SKIP_SD:-0}" != "1" ]; then
        echo "A esperar que o cubo volte ao dashd para repor o cartão..."
        for _ in $(seq 1 60); do deck_online && break; sleep 2; done
        if deck_online; then
            sleep 25
            /usr/bin/python3 ../../host/deck3sd.py restore "$sdd" || echo "Aviso: a reposição do cartão falhou."
        else
            echo "Aviso: o cubo não voltou ao dashd; reponha o cartão depois com:"
            echo "  host/deck3sd.py restore $sdd"
        fi
    fi
}

case "${1:-}" in
    backup) cmd_backup ;;
    restore) shift; cmd_restore "${1:-}" ;;
    verify) shift; cmd_verify "${1:-}" ;;
    list) for f in "$DIR"/deck3-*.bin; do
              [ -e "$f" ] || { echo "Sem cópias em $DIR"; break; }
              sd=$(sd_dir "$f")
              echo "$(ls -lh "$f" | awk '{print $5}')  $f  $( [ -d "$sd" ] && echo "+ cartão ($(du -sh "$sd" | cut -f1))" || echo "(sem cartão)")"
          done ;;
    *) sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; exit 1 ;;
esac
