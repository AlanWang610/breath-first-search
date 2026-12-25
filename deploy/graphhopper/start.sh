#!/bin/bash
# Start any region router that is not answering, as a user service that outlives every session.
#
#   bash data/routers/start.sh                    all six, those already answering left alone
#   bash data/routers/start.sh restart kcmetro    one again: after its graph was replaced
#
# Kept in deploy/graphhopper/ and run from a copy under data/, so that no router reads a file a
# branch can change. In a fresh checkout, and again when the script or a config changes:
#
#   mkdir -p data/routers && cp deploy/graphhopper/start.sh deploy/graphhopper/config-*-lts.yml data/routers/
#
# The configs are read from beside this script, the server's jar and the graphs from
# data/graphhopper. A service started this way does not come back after a reboot: run this again.
#
# "up" is said of a router that answered /health, and the exit is 0 only when every one asked for
# did. LONGRUN_ROUTER_WAIT is how many seconds one may take to load its graph (120).
set -u
here="$(dirname "$(readlink -f "$0")")"
cd "$here/../.." || exit 2

names=() ports=() heaps=()
while read -r name port heap; do
  names+=("$name") ports+=("$port") heaps+=("$heap")
done <<L
bayarea 8989 6g
phoenix 8991 4g
kcmetro 8993 2g
boston 8995 2g
ozarks 8997 1g
pdxvan 8999 2g
L

usage() { echo "$1; usage: start.sh [restart REGION], one of: ${names[*]}" >&2; exit 2; }
again=""
if [ $# -gt 0 ]; then
  [ "$1" = restart ] || usage "no such command: $1"
  [ $# -eq 2 ] || usage "restart takes one region"
  again="$2"
  known=""
  for name in "${names[@]}"; do [ "$name" = "$again" ] && known=yes; done
  [ -n "$known" ] || usage "no such region: $again"
fi
JAVA="${JAVA_HOME:-$HOME/.local/opt/jdk-21.0.13.1+2}/bin/java"
[ -x "$JAVA" ] || { echo "no Java at $JAVA: set JAVA_HOME" >&2; exit 2; }

# A router says OK. A 500 from it, or a page from another server on its port, is not up.
healthy() { [ "$(curl -sf -m3 "localhost:$1/health" 2>/dev/null)" = OK ]; }
# Whether anything at all speaks HTTP there.
taken() { curl -s -m3 -o /dev/null "localhost:$1/" 2>/dev/null; }
running() { systemctl --user is-active --quiet "longrun-router-$1" 2>/dev/null; }

bad=0
fail() { echo "$1 NOT up: $2" >&2; bad=1; }

waiting=()
for i in "${!names[@]}"; do
  name="${names[i]}" port="${ports[i]}" unit="longrun-router-${names[i]}"
  [ -n "$again" ] && [ "$again" != "$name" ] && continue
  if [ -n "$again" ]; then
    systemctl --user stop "$unit" 2>/dev/null
    running "$name" && { fail "$name $port" "$unit did not stop"; continue; }
  elif healthy "$port"; then
    echo "$name $port already up"
    continue
  elif running "$name"; then
    # Loading its graph, or hung. It is left to finish, and what follows says which it was.
    waiting+=("$i")
    continue
  fi
  if taken "$port"; then
    fail "$name $port" "something that is not $unit holds the port"
    continue
  fi
  systemctl --user reset-failed "$unit" 2>/dev/null
  if systemd-run --user --quiet --unit="$unit" --working-directory="$PWD" \
    --property=Nice=5 --property=Restart=on-failure \
    "$JAVA" "-Xmx${heaps[i]}" -Xms256m -jar data/graphhopper/graphhopper-web-11.0.jar \
    server "$here/config-$name-lts.yml"; then
    waiting+=("$i")
  else
    fail "$name $port" "systemd refused $unit"
  fi
done

# All are started before any is waited for: they load side by side.
until=$((SECONDS + ${LONGRUN_ROUTER_WAIT:-120}))
while [ ${#waiting[@]} -gt 0 ]; do
  still=()
  for i in "${waiting[@]}"; do
    if healthy "${ports[i]}"; then
      echo "${names[i]} ${ports[i]} up"
    else
      still+=("$i")
    fi
  done
  waiting=("${still[@]}")
  if [ ${#waiting[@]} -eq 0 ] || [ "$SECONDS" -ge "$until" ]; then break; fi
  sleep 1
done
for i in "${waiting[@]}"; do
  name="${names[i]}"
  if running "$name"; then
    why="it runs and does not answer; try: start.sh restart $name"
  else
    why="it started and stopped"
  fi
  fail "$name ${ports[i]}" "$why (journalctl --user -u longrun-router-$name)"
done
exit $bad
