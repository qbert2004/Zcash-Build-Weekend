#!/usr/bin/env bash
# ThirdKey against real Zafe members and a real local Zcash chain.
set -euo pipefail
. "$(dirname "$0")/lib.sh"
start_vault
key add "$GOOD" "Print shop"; key add "$LIVE_FEE" "ThirdKey fee"; m director sync

step "1. The key is not paid for: it refuses 0.6 ZEC and signs only its own fee, 0.05 ZEC"
P=$(propose accountant "$GOOD" 60000000 "Invoice 100"); m accountant approve "$P" >/dev/null; key tick; stopped "$P"
m director reject "$P" >/dev/null
P=$(propose accountant "$LIVE_FEE" 5000000 "ThirdKey, 30 days"); m accountant approve "$P" >/dev/null; key tick
sends "$P"; tail -1 "$LIVE_WORK/out"
# Zafe already calls it Broadcast, but a thief could report that without sending anything.
m director proposals | grep "^$P" | grep Broadcast; key tick
key report | grep "days: -" || { echo "FAIL: the fee counted before it was in a block"; exit 1; }
mine; key tick; key report | grep "days: 30"

step "2. Normal payment, 0.6 ZEC: accountant + ThirdKey"
P=$(propose accountant "$GOOD" 60000000 "Invoice 101"); m accountant approve "$P" >/dev/null
echo "with one signature:"; stopped "$P"
key tick; sends "$P"; tail -1 "$LIVE_WORK/out"; mine
m director proposals | grep "^$P" | grep Broadcast

step "3. Stolen accountant, 0.01 ZEC to a new address"
P=$(propose accountant "$EVIL" 1000000 "urgent"); m accountant approve "$P" >/dev/null; key tick; stopped "$P"; THEFT=$P
m director reject "$P" >/dev/null; m director proposals | grep "^$P" | grep Rejected

step "4. Stolen accountant, 5 x 0.4 ZEC to an approved address"
OUT=0
for i in 1 2 3 4 5; do
  P=$(propose accountant "$GOOD" 40000000 "part $i"); m accountant approve "$P" >/dev/null; key tick
  if sends "$P"; then OUT=$((OUT+1)); mine; else m accountant cancel "$P" >/dev/null; fi
done
echo "sent $OUT of 5"; [[ $OUT -eq 2 ]]

step "5. Accountant freezes the key, then tries 0.01 ZEC to an approved address"
key freeze accountant
P=$(propose accountant "$GOOD" 1000000 "after freeze"); m accountant approve "$P" >/dev/null; key tick; stopped "$P"; m accountant cancel "$P" >/dev/null

step "6. Key still frozen: director + accountant pay 2 ZEC themselves"
P=$(propose director "$GOOD" 200000000 "Equipment"); key tick; m director approve "$P" >/dev/null; m accountant approve "$P" >/dev/null
sends "$P"; tail -1 "$LIVE_WORK/out"; mine; m director proposals | grep "^$P" | grep Broadcast
stopped "$THEFT"

step "Result"; key report; m director sync
echo LIVE_TEST_OK
