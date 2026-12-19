#!/usr/bin/env bash
# Runs the zecd testnet wallet on Linux or WSL, using the RPC settings from .env.
#   bash scripts/wallet.sh init   create the wallet (once)
#   bash scripts/wallet.sh        start it
set -euo pipefail
cd "$(dirname "$0")/.."

WALLET_HOME="${ZECPAY_WALLET_HOME:-$HOME/zecpay-wallet}"   # holds the zecd binary, keys and seed backup
SERVER="${ZECD_SERVER:-https://testnet.zec.rocks:443}"
setting() { grep "^$1=" .env | cut -d= -f2- | tr -d '\r'; }

if [ "${1:-start}" = init ]; then
    cd "$WALLET_HOME"
    [ ! -e wallet ] || { echo "A wallet already exists in $WALLET_HOME"; exit 1; }
    umask 077
    ./zecd --datadir wallet --testnet --server "$SERVER" init --wallet default > seed-backup.txt
    echo "Wallet created. The seed phrase is in $WALLET_HOME/seed-backup.txt: keep it private."
    exit
fi

# Passed through the environment so it does not show up in the process list.
ZECD_RPC_PASSWORD="$(setting ZECD_RPC_PASSWORD)"
[ -n "$ZECD_RPC_PASSWORD" ] || { echo "Set ZECD_RPC_PASSWORD in .env first"; exit 1; }
export ZECD_RPC_PASSWORD
RPC_USER="$(setting ZECD_RPC_USER)"
cd "$WALLET_HOME"
exec ./zecd --datadir wallet --testnet --server "$SERVER" \
    --rpcuser "$RPC_USER" --rpcbind 127.0.0.1 --rpcport 18232
