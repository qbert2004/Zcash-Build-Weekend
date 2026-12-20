#!/usr/bin/env bash
# The same 2-of-3 vault on the public Zcash testnet. No attack lab here: coins come from a faucet or a test wallet.
# Usage: testnet.sh            create a vault, print its address and keep its relay running
#        testnet.sh <folder>   start the relay of an earlier vault again
# Needs ZAFE_DIR (Zafe with zafe-proposals-json.patch, built).
set -euo pipefail
: "${ZAFE_DIR:?}"
PORT=${TESTNET_RELAY_PORT:-48990}
export ZAFE_NETWORK=test ZAFE_RELAY=http://127.0.0.1:$PORT ZAFE_LIGHTWALLETD=${ZAFE_LIGHTWALLETD:-https://testnet.zec.rocks:443}
ZAFE="$ZAFE_DIR/target/debug/zafe"
W=${1:-$(mktemp -d "${LIVE_TMP:-$HOME}/thirdkey-testnet.XXXXXX")}
m() { local who=$1; shift; "$ZAFE" --home "$W/$who" "$@"; }
all() { pids=(); for w in director accountant bot; do "$@" "$w" & pids+=($!); done; for p in "${pids[@]}"; do wait "$p"; done; }
ZAFE_RELAY_LISTEN=127.0.0.1:$PORT ZAFE_RELAY_DB="$W/relay.sqlite" "$ZAFE_DIR/target/debug/zafe-relay" > "$W/relay.log" 2>&1 &
trap 'kill $! 2>/dev/null || true' EXIT
up() { (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null; }
for _ in $(seq 300); do up && break; sleep 0.2; done
up || { echo "The relay did not start on port $PORT:"; cat "$W/relay.log"; exit 1; }
if [[ ! -f "$W/vault.env" ]]; then
  : "${BIRTHDAY:?Set BIRTHDAY to the current height of the testnet}"
  for w in director accountant bot; do m $w init > "$W/i-$w"; done
  INV=$(m director vault create --name Treasury --threshold 2 --members 3)
  m accountant vault join "$INV" > /dev/null; m bot vault join "$INV" > /dev/null; m director vault seal > /dev/null
  words() { m "$1" vault members --wait > "$W/w-$1"; }; all words
  WORDS=$(sed -n 's/^safety words: //p' "$W/w-director")
  for w in accountant bot; do [[ -n "$WORDS" && "$(sed -n 's/^safety words: //p' "$W/w-$w")" == "$WORDS" ]]; done
  keygen() { if [[ $1 == director ]]; then set -- "$1" --birthday "$BIRTHDAY"; fi; m "$1" vault keygen --safety-number "$WORDS" "${@:2}" > "$W/k-$1"; }; all keygen
  export LIVE_ZAFE=$ZAFE LIVE_WORK=$W
  for v in ZAFE_DIR ZAFE_NETWORK ZAFE_RELAY ZAFE_LIGHTWALLETD LIVE_ZAFE LIVE_WORK PATH; do printf 'export %s=%q\n' "$v" "${!v}"; done > "$W/vault.env"
fi
# Settings for the website. The panel may run on Windows while this script runs in WSL.
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd); DATA="$HERE/../../demo-data"; mkdir -p "$DATA"
BRIDGE=${WSL_DISTRO_NAME:+wsl -d $WSL_DISTRO_NAME -- }
code() { od -An -N9 -tx1 /dev/urandom | tr -d ' \n'; }
member() { sed -n 's/^identity //p' "$W/i-$1"; }
cat > "$DATA/testnet.env" <<ENV
THIRDKEY_ZAFE="${BRIDGE}env ZAFE_NETWORK=test ZAFE_RELAY=$ZAFE_RELAY ZAFE_LIGHTWALLETD=$ZAFE_LIGHTWALLETD $ZAFE --home $W/bot"
THIRDKEY_DIRECTOR_CODE=$(code)
THIRDKEY_ACCOUNTANT_CODE=$(code)
THIRDKEY_DB=demo-data/$(basename "$W").sqlite
THIRDKEY_FEE_ADDRESS=
THIRDKEY_AI=${DEMO_AI:-reports}
THIRDKEY_DEMO="${BRIDGE}bash $HERE/scenario.sh $W"
THIRDKEY_DEMO_NETWORK=test
THIRDKEY_PORT=${TESTNET_PORT:-8020}
THIRDKEY_DEMO_MEMBERS=director=$(member director),accountant=$(member accountant)
THIRDKEY_PER_PAYMENT=0.02
THIRDKEY_PAYEE_DAILY=0.03
THIRDKEY_DAILY=0.03
THIRDKEY_WEEKLY=0.1
THIRDKEY_COOLDOWN_HOURS=0
THIRDKEY_POLL_SECONDS=5
ENV
echo "VAULT $W"
echo "Website: python -m thirdkey demo-data/testnet.env"
echo "ADDRESS $(m director vault show | sed -n 's/^address //p')"
wait
