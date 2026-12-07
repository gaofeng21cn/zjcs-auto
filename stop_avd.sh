#!/usr/bin/env zsh
set -euo pipefail

PORT="${1:-5554}"
TIMEOUT_SEC="${2:-25}"
SERIAL="emulator-${PORT}"

find_qemu_pids() {
  pgrep -f "qemu-system.*-port[= ]${PORT}" 2>/dev/null || true
}

is_adb_online() {
  adb devices 2>/dev/null | grep -q "^${SERIAL}[[:space:]]"
}

if ! is_adb_online && [[ -z "$(find_qemu_pids)" ]]; then
  echo "${SERIAL} is already stopped."
  exit 0
fi

echo "Stopping ${SERIAL} gracefully (saving Quick Boot snapshot)..."
if is_adb_online; then
  adb -s "${SERIAL}" emu kill >/dev/null 2>&1 || true
fi

elapsed=0
while (( elapsed < TIMEOUT_SEC )); do
  if ! is_adb_online && [[ -z "$(find_qemu_pids)" ]]; then
    echo "${SERIAL} stopped cleanly."
    exit 0
  fi
  sleep 1
  elapsed=$((elapsed + 1))
done

pids="$(find_qemu_pids)"
if [[ -n "${pids}" ]]; then
  echo "Graceful shutdown timed out after ${TIMEOUT_SEC}s; sending SIGTERM to qemu PID(s): ${pids}" >&2
  for pid in ${=pids}; do
    kill -TERM "${pid}" 2>/dev/null || true
  done
  term_elapsed=0
  while (( term_elapsed < 6 )); do
    if [[ -z "$(find_qemu_pids)" ]]; then
      echo "${SERIAL} exited after SIGTERM."
      exit 0
    fi
    sleep 1
    term_elapsed=$((term_elapsed + 1))
  done
fi

if ! is_adb_online && [[ -z "$(find_qemu_pids)" ]]; then
  echo "${SERIAL} stopped."
  exit 0
fi

echo "Failed to stop ${SERIAL} cleanly (remaining PIDs: $(find_qemu_pids))." >&2
exit 1
