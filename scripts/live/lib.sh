# Shared by live_test.sh, demo.sh and scenario.sh: a funded 2-of-3 vault on a local Zcash chain.
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
cleanup() {
  [[ -n "${RELAY_PID:-}" ]] && kill "$RELAY_PID" 2>/dev/null || true
  "$ZAFE_DIR/infra/regtest/down.sh" || true
  echo "work folder: $LIVE_WORK"
}
step() { printf '\n== %s\n' "$*"; }
m() { local who=$1; shift; "$LIVE_ZAFE" --home "$LIVE_WORK/$who" "$@"; }
key() { python3 "$HERE/run_key.py" "$@"; }
tip() { curl -sf -H 'content-type: application/json' -d '{"jsonrpc":"2.0","id":1,"method":"getblockcount","params":[]}' http://127.0.0.1:$((49432 + OFFSET)) | sed 's/.*"result":\([0-9]*\).*/\1/'; }
settle() {
  local want h=0; want=$(tip)
  for _ in $(seq 240); do
    h=$(m director sync 2>/dev/null | awk '{print $2}') || true
    [[ "${h:-0}" -ge "$want" ]] && break
    sleep 0.5
  done
  [[ "${h:-0}" -ge "$want" ]] || { echo "wallet did not reach $want"; exit 1; }
  m accountant sync >/dev/null
  # When the panel runs, it syncs the bot itself.
  [[ -n "${PANEL_RUNS:-}" ]] || m bot sync >/dev/null
}
# Zafe reuses notes of a closed payment 10 blocks after they move, 30 under NU7 as on this chain.
mine() {
  if [[ "${ZAFE_NETWORK:-regtest}" == test ]]; then in_block "$P"; return; fi
  "$THS" --name "$ZAFE_REGTEST_NAME" mine 32 >/dev/null; settle
}
# On the public testnet nobody mines for us, a block comes about every 25 seconds.
in_block() {
  for _ in $(seq 60); do
    m director sync >/dev/null 2>&1 || true
    m director proposals --json 2>/dev/null | python3 -c 'import json,sys; sys.exit(not any(p["id"] == sys.argv[1] and p["mined_height"] for p in json.load(sys.stdin)))' "$1" && { m accountant sync >/dev/null; return 0; }
    sleep 5
  done
  return 1
}
# Every proposal uses up nonces that each member prepared in advance. The Zafe app refills them, here we ask.
refill() { m director pool >/dev/null & local d=$!; m accountant pool >/dev/null & wait $d $!; }
propose() { refill; m "$1" propose --to "$2" --amount "$3" --memo "$4" | awk '{print $2}'; }
sends() { m accountant send "$1" > "$LIVE_WORK/out" 2>&1; }
stopped() { if sends "$1"; then cat "$LIVE_WORK/out"; echo "FAIL: money left"; exit 1; fi; echo "not sent: $(tail -1 "$LIVE_WORK/out")"; }

wait_key() {
  for _ in $(seq 120); do
    m director proposals | grep "^$1" | grep -qE 'approvals 2/2|rejections 1' && return 0
    sleep 1
  done
  return 1
}
# Needs ZAFE_DIR (Zafe with zafe-proposals-json.patch, built) and THS (ths 0.5.1).
start_vault() {
  : "${ZAFE_DIR:?}" "${THS:?}"
  export THS LIVE_ZAFE="$ZAFE_DIR/target/debug/zafe"
  EX="$ZAFE_DIR/target/debug/examples"
  export LIVE_WORK; LIVE_WORK=$(mktemp -d "${LIVE_TMP:-/tmp}/thirdkey-live.XXXXXX")
  # LIVE_OFFSET lets two runs share one machine.
  OFFSET=${LIVE_OFFSET:-0}
  export ZAFE_REGTEST_NAME=thirdkey-live-$OFFSET ZAFE_REGTEST_PORT_OFFSET=$((31200 + OFFSET))
  export ZAFE_RELAY=http://127.0.0.1:$((48797 + OFFSET)) ZAFE_LIGHTWALLETD=http://127.0.0.1:$((40267 + OFFSET))
  trap cleanup EXIT
  step "Vault 2 of 3: director, accountant, ThirdKey"
  ZAFE_RELAY_LISTEN=127.0.0.1:$((48797 + OFFSET)) ZAFE_RELAY_DB="$LIVE_WORK/relay.sqlite" "$ZAFE_DIR/target/debug/zafe-relay" > "$LIVE_WORK/relay.log" 2>&1 &
  RELAY_PID=$!
  for _ in $(seq 50); do (exec 3<>/dev/tcp/127.0.0.1/$((48797 + OFFSET))) 2>/dev/null && break; sleep 0.2; done
  for w in director accountant bot; do m $w init > "$LIVE_WORK/i-$w"; done
  INV=$(m director vault create --name Treasury --threshold 2 --members 3)
  m accountant vault join "$INV" >/dev/null; m bot vault join "$INV" >/dev/null; m director vault seal >/dev/null
  pids=(); for w in director accountant bot; do m $w vault members --wait > "$LIVE_WORK/w-$w" & pids+=($!); done
  for p in "${pids[@]}"; do wait "$p"; done
  WORDS=$(sed -n 's/^safety words: //p' "$LIVE_WORK/w-director")
  for w in accountant bot; do [[ -n "$WORDS" && "$(sed -n 's/^safety words: //p' "$LIVE_WORK/w-$w")" == "$WORDS" ]]; done
  pids=(); for w in director accountant bot; do
    if [[ $w == director ]]; then m $w vault keygen --safety-number "$WORDS" --birthday 2 > "$LIVE_WORK/k-$w" & else m $w vault keygen --safety-number "$WORDS" > "$LIVE_WORK/k-$w" & fi
    pids+=($!)
  done; for p in "${pids[@]}"; do wait "$p"; done
  ADDR=$(m director vault show | sed -n 's/^address //p')
  "$ZAFE_DIR/infra/regtest/up.sh" >/dev/null; "$ZAFE_DIR/infra/regtest/fund.sh" "$ADDR" 4 >/dev/null; settle
  GOOD=$("$EX/vault_address" | sed -n 's/^ua=//p'); EVIL=$("$EX/attacker_address" 42 | sed -n 's/^ua=//p')
  export LIVE_FEE; LIVE_FEE=$("$EX/attacker_address" 43 | sed -n 's/^ua=//p')
  [[ -n "$GOOD" && -n "$EVIL" && -n "$LIVE_FEE" && "$GOOD" != "$EVIL" && "$LIVE_FEE" != "$EVIL" ]]
  # scenario.sh reads this to join the vault.
  for v in ${!ZAFE_@} ${!THS@} ${!LIVE_@} OFFSET GOOD EVIL PATH; do printf 'export %s=%q\n' "$v" "${!v}"; done > "$LIVE_WORK/vault.env"
}
