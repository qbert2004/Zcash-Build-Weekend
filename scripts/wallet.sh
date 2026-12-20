#!/usr/bin/env bash
# Runs the zecd testnet wallets on Linux or WSL, using the RPC settings from .env.
#
# The website only talks to watch-only wallets made from viewing keys, so it cannot move money,
# even if the server or its RPC password leaks. The spending keys live in separate wallets that
# are started only when someone needs to send.
#
#   bash scripts/wallet.sh init NAME        create a spending wallet: merchant, zecpay or customer
#   bash scripts/wallet.sh watch NAME...    add watch-only copies of these wallets for the website
#   bash scripts/wallet.sh                  start the watch-only wallets for the website (port 18232)
#   bash scripts/wallet.sh spend NAME       start a spending wallet, to send from it (ports below)
#
# merchant: the shop's own wallet, receives sales.  zecpay: the service's wallet, receives
# payments for AI invoice packs.  customer: a separate wallet for test payments.
set -euo pipefail
cd "$(dirname "$0")/.."

WALLET_HOME="${ZECPAY_WALLET_HOME:-$HOME/zecpay-wallet}"   # zecd binary, wallets, seed backups
SERVER="${ZECD_SERVER:-https://testnet.zec.rocks:443}"
setting() { grep "^$1=" .env | cut -d= -f2- | tr -d '\r'; }

# The merchant wallet keeps the folder name it had before the other wallets existed.
datadir() { if [ "$1" = merchant ]; then echo wallet; else echo "keys-$1"; fi; }
seedfile() { if [ "$1" = merchant ]; then echo seed-backup.txt; else echo "seed-backup-$1.txt"; fi; }
port() { case "$1" in merchant) echo 18233;; zecpay) echo 18234;; customer) echo 18235;; esac; }
check_name() {
    case "${1:-}" in merchant|zecpay|customer) ;; *) echo "Wallet name must be merchant, zecpay or customer"; exit 1;; esac
}

start() {   # start DATADIR PORT
    # Passed through the environment so it does not show up in the process list.
    ZECD_RPC_PASSWORD="$(setting ZECD_RPC_PASSWORD)"
    [ -n "$ZECD_RPC_PASSWORD" ] || { echo "Set ZECD_RPC_PASSWORD in .env first"; exit 1; }
    export ZECD_RPC_PASSWORD
    local user; user="$(setting ZECD_RPC_USER)"
    cd "$WALLET_HOME"
    exec ./zecd --datadir "$1" --testnet --server "$SERVER" \
        --rpcuser "$user" --rpcbind 127.0.0.1 --rpcport "$2"
}

case "${1:-start}" in
init)
    check_name "${2:-}"
    cd "$WALLET_HOME"
    dir="$(datadir "$2")"
    [ ! -e "$dir" ] || { echo "The $2 wallet already exists in $WALLET_HOME/$dir"; exit 1; }
    umask 077
    ./zecd --datadir "$dir" --testnet --server "$SERVER" init --wallet default > "$(seedfile "$2")"
    echo "Wallet created. The seed phrase is in $WALLET_HOME/$(seedfile "$2"): keep it private."
    ;;
watch)
    shift
    [ $# -gt 0 ] || { echo "Name the wallets to watch, e.g. merchant zecpay"; exit 1; }
    cd "$WALLET_HOME"
    umask 077
    for name in "$@"; do
        check_name "$name"
        dir="$(datadir "$name")"
        [ ! -e "watch/$name" ] || { echo "watch/$name already exists, skipping"; continue; }
        birthday="$(grep '^birthday' "$dir/default/keys.toml" | tr -dc 0-9)"
        # The viewing key goes from one command to the other and is never printed or saved.
        ufvk="$(./zecd --datadir "$dir" --testnet export-ufvk --wallet default)"
        ./zecd --datadir watch --testnet --server "$SERVER" init --wallet "$name" --birthday "$birthday" \
            --ufvk "$ufvk"
    done
    {
        echo 'network = "test"'
        echo 'default_wallet = "merchant"'
        for keys in watch/*/keys.toml; do
            name="$(basename "$(dirname "$keys")")"
            printf '\n[wallets.%s]\ndir = "%s"\n' "$name" "$WALLET_HOME/watch/$name"
        done
    } > watch/zecd.toml
    echo "Watch-only wallets ready: $(ls -d watch/*/ | xargs -n1 basename | tr '\n' ' ')"
    ;;
spend)
    check_name "${2:-}"
    start "$(datadir "$2")" "$(port "$2")"
    ;;
start)
    [ -e "$WALLET_HOME/watch/zecd.toml" ] || { echo "Run: bash scripts/wallet.sh watch merchant zecpay"; exit 1; }
    start watch 18232
    ;;
*)
    echo "Unknown command: $1"; exit 1
    ;;
esac
