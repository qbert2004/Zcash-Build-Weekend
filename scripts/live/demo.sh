#!/usr/bin/env bash
# Starts a funded demo vault and keeps it running. Everything else happens in the browser.
set -euo pipefail
. "$(dirname "$0")/lib.sh"
start_vault
# The panel may run on Windows while this script runs in WSL.
BRIDGE=${WSL_DISTRO_NAME:+wsl -d $WSL_DISTRO_NAME -- }
code() { od -An -N9 -tx1 /dev/urandom | tr -d ' \n'; }
DATA="$HERE/../../demo-data"; mkdir -p "$DATA"
cat > "$DATA/demo.env" <<ENV
THIRDKEY_ZAFE="${BRIDGE}env ZAFE_RELAY=$ZAFE_RELAY ZAFE_LIGHTWALLETD=$ZAFE_LIGHTWALLETD $LIVE_ZAFE --home $LIVE_WORK/bot"
THIRDKEY_DIRECTOR_CODE=$(code)
THIRDKEY_ACCOUNTANT_CODE=$(code)
THIRDKEY_DB=demo-data/$(basename "$LIVE_WORK").sqlite
THIRDKEY_FEE_ADDRESS=$LIVE_FEE
THIRDKEY_FEE=0.05
THIRDKEY_AI=${DEMO_AI:-reports}
THIRDKEY_DEMO="${BRIDGE}bash $HERE/scenario.sh $LIVE_WORK"
THIRDKEY_DEMO_SHOP=$GOOD
THIRDKEY_DEMO_STRANGER=$EVIL
THIRDKEY_DEMO_MEMBERS=director=$(sed -n 's/^identity //p' "$LIVE_WORK/i-director"),accountant=$(sed -n 's/^identity //p' "$LIVE_WORK/i-accountant")
THIRDKEY_COOLDOWN_HOURS=24
THIRDKEY_POLL_SECONDS=2
ENV
echo "DEMO_READY: now run  python -m thirdkey demo-data/demo.env  and open http://127.0.0.1:8010"
echo "Press Ctrl+C here to stop the vault."
echo $$ > "$LIVE_WORK/demo.pid"
trap 'exit 0' INT TERM
sleep infinity & wait $!
