#!/usr/bin/env bash
# Temporary DHCP server on a USB ethernet interface (dnsmasq).
# Usage: sudo ./dhcp-enx.sh {start|stop|status}
# Interface defaults to enxc84d4421a12e; override with DECKVIEW_IFACE,
# e.g. DECKVIEW_IFACE=enx123abc sudo ./dhcp-enx.sh start
set -euo pipefail

IFACE="${DECKVIEW_IFACE:-enxc84d4421a12e}"
SERVER_IP="10.0.0.1"
PREFIX="24"
DHCP_RANGE="10.0.0.100,10.0.0.200,255.255.255.0,12h"
# dnsmasq drops privileges to its own user before opening the pid/log files,
# so they must live in a directory writable by that user.
RUN_DIR="/run/dnsmasq-enx"
PID_FILE="${RUN_DIR}/dnsmasq.pid"
LOG_FILE="${RUN_DIR}/dnsmasq.log"

if [ "$(id -u)" -ne 0 ]; then
  echo "This script needs root (interface config + DHCP port 67). Re-running with sudo..."
  exec sudo "$0" "$@"
fi

start() {
  if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
    echo "DHCP server already running (PID $(cat "$PID_FILE"))"
    return 0
  fi

  if ! ip link show "$IFACE" &>/dev/null; then
    echo "ERROR: interface $IFACE not found" >&2
    exit 1
  fi

  # Prepare a writable dir for dnsmasq's pid/log (it runs as user "dnsmasq")
  mkdir -p "$RUN_DIR"
  chown dnsmasq:dnsmasq "$RUN_DIR" 2>/dev/null || chown nobody:nogroup "$RUN_DIR"

  # Assign server address (ignore error if already set) and bring link up
  ip addr add "${SERVER_IP}/${PREFIX}" dev "$IFACE" 2>/dev/null || true
  ip link set "$IFACE" up

  dnsmasq \
    --interface="$IFACE" \
    --bind-interfaces \
    --dhcp-range="$DHCP_RANGE" \
    --dhcp-option=option:router,"$SERVER_IP" \
    --port=0 \
    --no-resolv \
    --pid-file="$PID_FILE" \
    --log-facility="$LOG_FILE"

  echo "DHCP server started on $IFACE ($SERVER_IP/$PREFIX), range $DHCP_RANGE"
  echo "Log: $LOG_FILE  PID: $(cat "$PID_FILE")"
}

stop() {
  if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
    kill "$(cat "$PID_FILE")"
    rm -f "$PID_FILE"
    echo "DHCP server stopped"
  else
    echo "DHCP server not running"
    rm -f "$PID_FILE"
  fi
  # Remove the address we added (ignore errors if already gone)
  ip addr del "${SERVER_IP}/${PREFIX}" dev "$IFACE" 2>/dev/null || true
}

status() {
  if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
    echo "Running (PID $(cat "$PID_FILE")) on $IFACE"
    ip -4 addr show "$IFACE" | grep inet || true
  else
    echo "Not running"
  fi
}

case "${1:-start}" in
  start) start ;;
  stop)  stop ;;
  status) status ;;
  *) echo "Usage: $0 {start|stop|status}" >&2; exit 2 ;;
esac
