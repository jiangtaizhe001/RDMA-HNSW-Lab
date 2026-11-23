#!/usr/bin/env bash
# peer_preflight.sh - collect the facts and gate results needed to run or debug a
# cross-host RDMA experiment, from either side of the link.
#
# Plan: docs/cross-host-rdma-plan.md (section 4 "G0" gates, section 13 "peer prep").
#
# Usage:
#   ./scripts/peer_preflight.sh                      # human readable report
#   ./scripts/peer_preflight.sh --json                # flat JSON for the manifest
#   ./scripts/peer_preflight.sh --peer 192.168.6.133 --port 18515
#   ./scripts/peer_preflight.sh --index /data/index.bin   # also hash the index
#   ./scripts/peer_preflight.sh --snapshot            # IB port counters only
#
# Exit code: 0 = no FAIL, 1 = at least one FAIL (WARN does not fail the script).
#
# --snapshot exists because "the query returned results" does not prove the data
# crossed the IB link.  Run it before and after a smoke query on both hosts and
# diff port_xmit_data/port_rcv_data: a real RDMA READ must move the peer's
# counters, a socket fallback must not.
set -uo pipefail

DEVICE=${DEVICE:-mlx5_0}
PORT=${RDMA_PORT:-1}
TCP_PORT=18515
PEER=""
INDEX=""
MIN_MEMLOCK_GB=1.2
JSON=0
SNAPSHOT=0

usage() { sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --device) DEVICE=$2; shift 2 ;;
    --port) TCP_PORT=$2; shift 2 ;;
    --peer) PEER=$2; shift 2 ;;
    --index) INDEX=$2; shift 2 ;;
    --min-memlock-gb) MIN_MEMLOCK_GB=$2; shift 2 ;;
    --json) JSON=1; shift ;;
    --snapshot) SNAPSHOT=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

FACTS=()
GATES=()
FAILED=0
WARNED=0

fact() { FACTS+=("$1=$2"); }
gate() { # gate <PASS|WARN|FAIL> <name> <detail>
  GATES+=("$1|$2|$3")
  case "$1" in
    FAIL) FAILED=$((FAILED + 1)) ;;
    WARN) WARNED=$((WARNED + 1)) ;;
  esac
}

have() { command -v "$1" >/dev/null 2>&1; }

# ---------------------------------------------------------------- IB counters
ib_counter() { cat "/sys/class/infiniband/$DEVICE/ports/$PORT/counters/$1" 2>/dev/null; }

print_snapshot() {
  printf 'device=%s port=%s\n' "$DEVICE" "$PORT"
  for name in port_xmit_data port_rcv_data port_xmit_packets port_rcv_packets; do
    printf '%s=%s\n' "$name" "$(ib_counter "$name")"
  done
}

if [ "$SNAPSHOT" = 1 ]; then
  print_snapshot
  exit 0
fi

# ---------------------------------------------------------------------- host
fact hostname "$(uname -n)"
fact kernel "$(uname -r)"
fact date_epoch "$(date +%s)"
fact cpu_count "$(nproc 2>/dev/null || echo '?')"
fact mem_total_mb "$(awk '/MemTotal/ {printf "%d", $2/1024}' /proc/meminfo 2>/dev/null)"

if [ -r /etc/os-release ]; then
  fact os "$(. /etc/os-release; echo "${PRETTY_NAME:-$NAME}")"
fi

# ---------------------------------------------------------------- RDMA device
if ! have ibv_devinfo; then
  gate FAIL ibv_devinfo "missing (install libibverbs-utils / rdma-core)"
else
  if ibv_devices 2>/dev/null | awk 'NR>2 && $1 != "" {print $1}' | grep -qx "$DEVICE"; then
    gate PASS device "$DEVICE present"
  else
    gate FAIL device "$DEVICE not listed by ibv_devices; available: $(ibv_devices 2>/dev/null | awk 'NR>2 && $1 != "" {printf "%s ", $1}')"
  fi
fi

rate=$(cat "/sys/class/infiniband/$DEVICE/ports/$PORT/rate" 2>/dev/null || true)
state=$(cat "/sys/class/infiniband/$DEVICE/ports/$PORT/state" 2>/dev/null || true)
lid=$(cat "/sys/class/infiniband/$DEVICE/ports/$PORT/lid" 2>/dev/null || true)
link_layer=$(cat "/sys/class/infiniband/$DEVICE/ports/$PORT/link_layer" 2>/dev/null || true)
# MTU is not exposed in port sysfs on every kernel; take it from ibv_devinfo
# (-i selects the port, -p does not exist).
mtu=$(ibv_devinfo -d "$DEVICE" -i "$PORT" 2>/dev/null | awk '/active_mtu:/ {print $2; exit}')
fact ib_rate "$rate"
fact ib_state "$state"
fact ib_lid "$lid"
fact ib_link_layer "$link_layer"
fact ib_mtu "${mtu:-?}"

case "$state" in
  *ACTIVE*) gate PASS ib_port "$DEVICE/$PORT $state $rate" ;;
  "") gate FAIL ib_port "cannot read /sys/class/infiniband/$DEVICE/ports/$PORT/state" ;;
  *) gate FAIL ib_port "$DEVICE/$PORT $state (needs PORT_ACTIVE)" ;;
esac

fact ib_firmware "$(cat "/sys/class/infiniband/$DEVICE/fw_ver" 2>/dev/null || echo '?')"

# Both hosts must see the same subnet: compare LID / SM LID / PKey on each side.
sm_lid=$(ibstat "$DEVICE" 2>/dev/null | awk '/SM lid/ {print $3; exit}')
fact ib_sm_lid "${sm_lid:-?}"
if have ibnetdiscover; then
  gate PASS ib_tools "ibnetdiscover/ibhosts available (use them to confirm one subnet)"
else
  gate WARN ib_tools "ibnetdiscover missing; cannot enumerate fabric from here"
fi

# IPoIB decides whether rdma_cm / rping can work at all on this link.  An
# interface merely existing is not enough: it must be up and carry an IPv4 that
# the peer can resolve a route to.
ipoib_all=""
ipoib_usable=""
for i in $(ls /sys/class/net 2>/dev/null); do
  [ "${i#ib}" = "$i" ] && continue
  ipoib_all="$ipoib_all $i"
  oper=$(cat "/sys/class/net/$i/operstate" 2>/dev/null || echo '?')
  addr=$(ip -4 -brief address show dev "$i" 2>/dev/null | awk '{print $3}' | head -1)
  if [ "$oper" = up ] && [ -n "$addr" ]; then
    ipoib_usable="$ipoib_usable $i($addr)"
  else
    ipoib_all="$ipoib_all[oper=$oper,ip=${addr:-none}]"
  fi
done
fact ipoib_interfaces "${ipoib_all:-none}"
if [ -n "$ipoib_usable" ]; then
  gate PASS ipoib "$ipoib_usable"
else
  gate WARN ipoib "no up IPoIB interface with an IPv4: --rdma-connection cm and rping are unusable here; use --rdma-connection ib (TCP control on the management NIC + verbs on $DEVICE)"
fi

# ------------------------------------------------------------------- network
if [ -n "$PEER" ]; then
  if ping -c 3 -W 2 "$PEER" >/dev/null 2>&1; then
    rtt=$(ping -c 3 -W 2 "$PEER" 2>/dev/null | awk -F'/' '/rtt|round-trip/ {print $5}')
    fact peer "$PEER"
    fact peer_tcp_rtt_ms "${rtt:-?}"
    gate PASS control_plane "TCP reachable, rtt ${rtt:-?} ms (control path only, NOT the RDMA RTT)"
  else
    gate FAIL control_plane "peer $PEER not reachable over TCP"
  fi
fi

if have ss; then
  listeners=$(ss -ltnH "sport = :$TCP_PORT" 2>/dev/null | wc -l)
  fact tcp_port_listeners "$listeners"
  if [ "$listeners" -gt 0 ]; then
    gate WARN tcp_port "$TCP_PORT already listening (a previous storage_server still running?)"
  else
    gate PASS tcp_port "$TCP_PORT free"
  fi
else
  gate WARN tcp_port "ss missing; cannot check port $TCP_PORT"
fi

# A 1 GbE management NIC is enough for the control socket, but it is not the data
# path.  Record its speed so nobody reports it as the RDMA bandwidth.
for i in $(ls /sys/class/net 2>/dev/null); do
  [ "$i" = lo ] && continue
  ip4=$(ip -4 -brief address show dev "$i" 2>/dev/null | awk '{print $3}')
  [ -z "$ip4" ] && continue
  speed=$(cat "/sys/class/net/$i/speed" 2>/dev/null || echo '?')
  fact "iface_${i}" "ip=$ip4 speed=${speed}Mb/s"
done

# -------------------------------------------------------------------- limits
locked=$(awk '/^Max locked memory/ {print $4}' /proc/self/limits 2>/dev/null)
fact max_locked_memory_bytes "$locked"
if [ "$locked" = unlimited ]; then
  gate PASS memlock "unlimited"
elif [ -n "$locked" ] && [ "$locked" -ge 1024 ] 2>/dev/null; then
  gb=$((locked / 1024 / 1024 / 1024))
  if [ "$gb" -ge "${MIN_MEMLOCK_GB%.*}" ]; then
    gate PASS memlock "$locked bytes (${gb} GiB)"
  else
    gate FAIL memlock "$locked bytes < ${MIN_MEMLOCK_GB} GiB needed by the 1M index MR"
  fi
else
  gate FAIL memlock "cannot read Max locked memory"
fi

# ------------------------------------------------------------- host policies
gov=$(cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor 2>/dev/null)
fact cpu_governor "${gov:-unknown}"
if [ -z "$gov" ] || [ "$gov" = powersave ]; then
  gate WARN governor "${gov:-unknown}: the 1M cells showed 12-19 % bimodal latency under powersave (needs root to change)"
else
  gate PASS governor "$gov"
fi
fact thp "$(cat /sys/kernel/mm/transparent_hugepage/enabled 2>/dev/null)"

if have timedatectl; then
  fact clock_synchronized "$(timedatectl show -p NTPSynchronized --value 2>/dev/null || echo '?')"
fi
fact clock_utc "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
fact clock_epoch_ns "$(date +%s%N)"

# ---------------------------------------------------------------- artefacts
here=$(cd "$(dirname "$0")/.." && pwd)
for binary in storage_server compute_client baseline1_experiment hnsw_build; do
  path="$here/build/$binary"
  if [ -x "$path" ]; then
    fact "binary_$binary" "sha256=$(sha256sum "$path" | cut -c1-16)"
  else
    fact "binary_$binary" missing
  fi
done
if [ -x "$here/build/storage_server" ]; then
  gate PASS storage_server "$here/build/storage_server"
else
  gate FAIL storage_server "missing; build with -DENABLE_RDMA=ON on this host"
fi

if [ -n "$INDEX" ]; then
  if [ -f "$INDEX" ]; then
    size=$(stat -c %s "$INDEX" 2>/dev/null || echo '?')
    fact index "$INDEX"
    fact index_bytes "$size"
    fact index_sha256 "$(sha256sum "$INDEX" | cut -d' ' -f1)"
    gate PASS index "$INDEX ($size bytes)"
  else
    gate FAIL index "$INDEX not found"
  fi
fi

# ------------------------------------------------------------------- output
if [ "$JSON" = 1 ]; then
  printf '{'
  first=1
  for item in "${FACTS[@]}"; do
    key=${item%%=*}
    value=${item#*=}
    [ $first = 1 ] || printf ','
    first=0
    printf '"%s":"%s"' "$key" "$(printf '%s' "$value" | sed 's/\\/\\\\/g; s/"/\\"/g')"
  done
  printf ',"gates":['
  first=1
  for item in "${GATES[@]}"; do
    status=${item%%|*}; rest=${item#*|}; name=${rest%%|*}; detail=${rest#*|}
    [ $first = 1 ] || printf ','
    first=0
    printf '{"status":"%s","name":"%s","detail":"%s"}' "$status" "$name" \
      "$(printf '%s' "$detail" | sed 's/\\/\\\\/g; s/"/\\"/g')"
  done
  printf '],"failed":%d,"warned":%d}\n' "$FAILED" "$WARNED"
else
  echo "== facts =="
  for item in "${FACTS[@]}"; do printf '  %-26s %s\n' "${item%%=*}" "${item#*=}"; done
  echo "== gates =="
  for item in "${GATES[@]}"; do
    status=${item%%|*}; rest=${item#*|}; name=${rest%%|*}; detail=${rest#*|}
    printf '  [%-4s] %-16s %s\n' "$status" "$name" "$detail"
  done
  echo "== summary =="
  printf '  %d gate(s), %d failed, %d warning(s)\n' "${#GATES[@]}" "$FAILED" "$WARNED"
fi

[ "$FAILED" -eq 0 ] || exit 1
exit 0
