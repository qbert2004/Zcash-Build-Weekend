#!/usr/bin/env bash
# Interactive demo: the accountant's side in this terminal, ThirdKey in the browser panel.
set -euo pipefail
. "$(dirname "$0")/lib.sh"
wait_key() {
  for _ in $(seq 120); do
    m director proposals | grep "^$1" | grep -qE 'approvals 2/2|rejections 1' && return 0
    sleep 1
  done
  echo "ThirdKey did not answer. Is the panel running?"; return 1
}
attempt() {
  local p
  p=$(propose accountant "$1" "$2" "$3") || { echo "Zafe could not create the payment"; return 0; }
  m accountant approve "$p" >/dev/null || { echo "Zafe could not sign for the accountant"; return 0; }
  echo "Accountant signed. Waiting for ThirdKey..."
  wait_key "$p" || return 0
  if sends "$p"; then echo "PAID     $(tail -1 "$LIVE_WORK/out")"; mine; return 0; fi
  echo "BLOCKED  ThirdKey refused, no money moved"
  # The director's refusal closes the payment and frees the notes it was holding.
  m director reject "$p" >/dev/null && echo "         Director refused too, the payment is closed"
}
together() {
  local p
  p=$(propose director "$GOOD" 200000000 "Equipment") || { echo "Zafe could not create the payment"; return 0; }
  m director approve "$p" >/dev/null && m accountant approve "$p" >/dev/null || { echo "Zafe could not sign"; return 0; }
  if sends "$p"; then echo "PAID     $(tail -1 "$LIVE_WORK/out")"; mine; else tail -1 "$LIVE_WORK/out"; fi
}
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
THIRDKEY_AI=${DEMO_AI:-on}
THIRDKEY_COOLDOWN_HOURS=0
THIRDKEY_POLL_SECONDS=2
ENV
echo "DEMO_READY: start the panel with: python -m thirdkey demo-data/demo.env"
echo "Sign-in codes are in demo-data/demo.env"
echo; echo "Vault is funded: $(m director sync)"
echo "In the panel, approve two recipients: the key's fee (there is a button) and Print shop:"; echo "$GOOD"
while true; do
  printf '\n1) Pay the fee of the key, 0.05 ZEC\n2) Pay Print shop 0.6 ZEC\n3) Stolen accountant: 0.01 ZEC to a new address\n4) Stolen accountant: 5 x 0.4 ZEC to Print shop\n5) Director + accountant pay 2 ZEC themselves\nq) Quit\n> '
  read -r choice || break
  case $choice in
    1) attempt "$LIVE_FEE" 5000000 "ThirdKey, 30 days" ;;
    2) attempt "$GOOD" 60000000 "Invoice 101, flyers" ;;
    3) attempt "$EVIL" 1000000 "urgent, new bank details" ;;
    4) for i in 1 2 3 4 5; do echo "-- part $i"; attempt "$GOOD" 40000000 "part $i"; done ;;
    5) together ;;
    q) break ;;
  esac
done
