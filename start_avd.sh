#!/usr/bin/env zsh
set -euo pipefail

ROOT="${0:A:h}"
AVD_NAME="${1:-zjcs-720p-api35}"
PORT="${2:-5554}"
EMU_BIN="/opt/homebrew/share/android-commandlinetools/emulator/emulator"

mkdir -p "${ROOT}/logs"

if adb devices | grep -q "^emulator-${PORT}[[:space:]]"; then
  echo "emulator-${PORT} is already running."
  exit 0
fi

echo "Starting AVD ${AVD_NAME} on port ${PORT}..."
nohup "${EMU_BIN}" -avd "${AVD_NAME}" -gpu host -no-audio -no-boot-anim -port "${PORT}" \
  >"${ROOT}/logs/emulator.log" 2>&1 &

adb -s "emulator-${PORT}" wait-for-device
for i in {1..45}; do
  boot=$(adb -s "emulator-${PORT}" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')
  if [[ "${boot}" == "1" ]]; then
    echo "emulator-${PORT} booted. wm size: $(adb -s "emulator-${PORT}" shell wm size | tr -d '\r')"
    exit 0
  fi
  sleep 2
done

echo "Timed out waiting for emulator-${PORT} to boot." >&2
exit 1
