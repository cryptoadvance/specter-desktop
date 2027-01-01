#!/bin/bash
# Host only. Build the local `specter-sequoia` template from a pinned base image.
#
#   IMAGE=ghcr.io/cirruslabs/macos-sequoia-base@sha256:... ./make-template.sh
#
# Replaces the default `admin` password with a random one kept in the host
# login keychain (service `tart-specter-sequoia`), keeps auto-login working
# with it (the Tart guest agent is a LaunchAgent and needs the session),
# disables SSH and screen sharing, and installs the toolchain the release
# job expects. No accounts, secrets or runner registration are added.
# Single-quoted scripts expand inside the guest, not here.
# shellcheck disable=SC2016
set -euo pipefail
[[ $(uname -sm) == 'Darwin arm64' && $EUID != 0 ]] || { echo "Run as non-root on Apple Silicon" >&2; exit 1; }
[[ ${IMAGE:-} == *@sha256:* ]] || { echo "Set IMAGE to a reviewed image reference pinned by digest" >&2; exit 1; }

NAME=specter-sequoia
SERVICE=tart-specter-sequoia
if tart list --quiet | grep -qx "$NAME"; then
  echo "$NAME already exists; delete it first with: tart delete $NAME" >&2
  exit 1
fi

tart clone "$IMAGE" "$NAME"
tart run "$NAME" --no-graphics --no-clipboard --net-softnet &
vm_pid=$!
cleanup() {
  if kill -0 "$vm_pid" 2>/dev/null; then
    tart stop "$NAME" --timeout 30 || true
  fi
}
trap cleanup EXIT

for _ in $(seq 1 36); do
  if timeout 8 tart exec "$NAME" /usr/bin/true 2>/dev/null; then ready=1; break; fi
  sleep 5
done
[[ ${ready:-} ]] || { echo "Guest agent not ready after 3 minutes" >&2; exit 1; }

guest() { tart exec "$NAME" /bin/bash -c "$1"; }

# SSH and screen sharing off. `systemsetup -setremotelogin` needs Full Disk
# Access, launchctl does not.
guest 'set -e
  for svc in com.openssh.sshd com.apple.screensharing; do
    sudo launchctl disable system/$svc
    sudo launchctl bootout system/$svc 2>/dev/null || true
  done'

guest 'set -e
  export HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_ANALYTICS=1
  brew install libusb python@3.10 node@22
  export PATH="/opt/homebrew/opt/node@22/bin:/opt/homebrew/bin:$PATH"
  python3.10 --version
  node -e "if (process.versions.node.split(\".\")[0] !== \"22\") process.exit(1)"
  xcrun --find lipo'

# Random password: old one is `admin` in the base image. Auto-login must be
# updated too, or the next boot has no session and no guest agent.
password=$(openssl rand -base64 24 | tr -d '/+=')
security add-generic-password -U -a admin -s "$SERVICE" \
  -l "Tart $NAME guest admin" -w "$password"
printf '%s\n' "$password" | tart exec -i "$NAME" /bin/bash -c 'set -e
  IFS= read -r pw
  dscl . -passwd /Users/admin admin "$pw"
  sudo sysadminctl -autologin set -userName admin -password "$pw" 2>&1 | grep -v "^$" || true
  if dscl . -authonly admin admin >/dev/null 2>&1; then echo "default password still valid" >&2; exit 1; fi'
unset password

guest 'sudo lsof -nP -iTCP -sTCP:LISTEN | awk "NR>1{print \"listening:\", \$1, \$9}" | sort -u'
guest 'sudo /sbin/shutdown -h now' >/dev/null 2>&1 || true
wait "$vm_pid" || true
trap - EXIT

# The next boot must reach the guest agent with the new auto-login.
tart run "$NAME" --no-graphics --no-clipboard --net-softnet &
vm_pid=$!
trap cleanup EXIT
ready=
for _ in $(seq 1 36); do
  if timeout 8 tart exec "$NAME" /usr/bin/true 2>/dev/null; then ready=1; break; fi
  sleep 5
done
[[ $ready ]] || { echo "Guest agent did not come back after reboot; auto-login broken?" >&2; exit 1; }
guest 'sudo /sbin/shutdown -h now' >/dev/null 2>&1 || true
wait "$vm_pid" || true
trap - EXIT
echo "$NAME ready. Password in host keychain: security find-generic-password -s $SERVICE -w"
