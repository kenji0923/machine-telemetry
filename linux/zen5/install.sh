#!/usr/bin/env bash
# Installs the Zen 5 hardware counter collector (collect_hardware.py and
# zen5-counters.service) on this machine, or on a remote host over ssh. Nothing has to exist on the target besides python3 and systemd:
# the files are sent with the command. sudo prompts for a password there.
#
# It first reads the counters once under the same restrictions as the
# service (--probe). Only if every CPU, L3 and memory-controller counter
# works does it install and start the service; otherwise it changes
# nothing. Files it replaces are kept in
# /var/lib/zen5-counters-install/before-<time>.
#
# Usage: install.sh [-n name] [-w url] [-a] [-p] [[user@]host]
#   -n name  host label of the series (default: the name the target's Telegraf
#            uses, else its short hostname in lower case without "laserlab")
#   -w url   where the collector sends to (default:
#            http://192.168.1.5:8080/telegraf, the Telegraf relay on linux0,
#            which stores the counters in the main VictoriaMetrics and
#            InfluxDB with the other machine metrics). A VictoriaMetrics or
#            InfluxDB /write URL works as well.
#   -a       allow a Zen 5 model that has not been verified (see
#            kVerifiedModels in collect_hardware.py); check -p output first
#   -p       probe only: print one interval of counters, install nothing
#
# Examples:
#   ./install.sh -p                 # try the counters on this machine
#   ./install.sh -n linux0          # install on this machine
#   ./install.sh kshu@linux2        # install on linux2, label linux2

set -euo pipefail

usage() {
  sed -n '/^# Usage:/,/^$/s/^# \{0,1\}//p' "$0" >&2
  exit 1
}

name=""
url="http://192.168.1.5:8080/telegraf"
allow=0
probe=0
while getopts "n:w:ap" option; do
  case "${option}" in
    n) name="${OPTARG}" ;;
    w) url="${OPTARG}" ;;
    a) allow=1 ;;
    p) probe=1 ;;
    *) usage ;;
  esac
done
shift $((OPTIND - 1))
[[ $# -le 1 ]] || usage
host="${1:-}"

if [[ -n "${name}" && ! "${name}" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$ ]]; then
  echo "Invalid name: ${name}" >&2
  exit 1
fi
if [[ ! "${url}" =~ ^https?://[^[:space:]\'\"]+$ ]]; then
  echo "Invalid URL: ${url}" >&2
  exit 1
fi

readonly kDir="$(cd "$(dirname "$0")" && pwd)"

# The script that runs as root on the target. Its arguments come from the
# variables set in front of it below.
read -r -d '' kRemote <<'REMOTE' || true
set -euo pipefail
readonly kCollector=/opt/zen5-counters/collect_hardware.py
readonly kUnit=/etc/systemd/system/zen5-counters.service
readonly kDefaults=/etc/default/zen5-counters
readonly kState=/var/lib/zen5-counters-install

# Default: the name the machine's Telegraf already uses (linux0 keeps it in
# /etc/default/telegraf, install-basic.sh in its installation record), else
# the short hostname in lower case without "laserlab".
if [[ -z "${NAME}" && -r /etc/default/telegraf ]]; then
  NAME="$(sed -n 's/^MACHINE_TELEMETRY_NAME=//p' /etc/default/telegraf | tr -d '"' | tail -1)"
fi
if [[ -z "${NAME}" && -r /var/lib/machine-telemetry/installation.json ]]; then
  NAME="$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["machine_name"])' \
    /var/lib/machine-telemetry/installation.json 2>/dev/null || true)"
fi
[[ -n "${NAME}" ]] || NAME="$(hostname -s | tr '[:upper:]' '[:lower:]' | sed 's/^laserlab//')"
[[ "${NAME}" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$ ]] || { echo "Invalid name: ${NAME}" >&2; exit 1; }
args=()
[[ "${ALLOW}" == 1 ]] && args+=(--allow-unverified-model)

# A running collector would share the counters with the probe and make it
# fail (each core has only six), so stop it for the probe. Unless the new
# service is installed, it is started again on exit.
paused=()
installed=0
finished=0
for unit in zen5-counters.service machine-telemetry-hardware.service; do
  if systemctl is-active --quiet "${unit}"; then
    systemctl stop "${unit}"
    paused+=("${unit}")
  fi
done
cleanup() {
  rm -rf -- "${work}"
  if [[ "${finished}" != 1 ]]; then
    if [[ "${installed}" == 1 && " ${paused[*]} " != *" zen5-counters.service "* ]]; then
      systemctl disable --now zen5-counters.service || true
    fi
    for unit in "${paused[@]}"; do
      systemctl start "${unit}" || true
    done
  fi
}
work="$(mktemp -d /run/zen5-counters.XXXXXX)"
trap cleanup EXIT
chmod 755 "${work}"
base64 -d <<<"${COLLECTOR_B64}" > "${work}/collect_hardware.py"
base64 -d <<<"${UNIT_B64}" > "${work}/unit"
chmod 644 "${work}/collect_hardware.py" "${work}/unit"

echo "Reading the counters once on $(hostname) as ${NAME}..."
systemd-run --quiet --wait --pipe --collect -p DynamicUser=yes \
  -p AmbientCapabilities=CAP_PERFMON -p CapabilityBoundingSet=CAP_PERFMON \
  -p NoNewPrivileges=true -p ProtectSystem=strict -p ProtectHome=true \
  -p PrivateDevices=true -p ProtectKernelTunables=true \
  /usr/bin/python3 "${work}/collect_hardware.py" --probe --interval 3 \
  --host "${NAME}" "${args[@]}" > "${work}/probe.json"
python3 - "${work}/probe.json" <<'PY'
import json, sys
probe = json.load(open(sys.argv[1]))
health = probe['health']
print(f"{probe['cpu']}: {health['groups']} counter groups, {health['events']} events, "
      f"CPU {health['core_complete']}, L3 {health['l3_complete']}, DRAM {health['dram_complete']}")
for name, tags, fields in probe['metrics']:
    if tags.get('cpu') == 'total' or tags.get('controller') == 'total':
        print(' ', name, {k: round(v, 3) for k, v in fields.items()})
PY
if [[ "${PROBE}" == 1 ]]; then
  echo "Probe only; nothing installed."
  exit 0
fi

backup="${kState}/before-$(date +%Y%m%d-%H%M%S)"
mkdir -p "${backup}"
for file in "${kCollector}" "${kUnit}" "${kDefaults}"; do
  [[ -e "${file}" ]] && cp -a "${file}" "${backup}/"
done


install -D -m 644 "${work}/collect_hardware.py" "${kCollector}"
install -D -m 644 "${work}/unit" "${kUnit}"
mkdir -p "$(dirname "${kDefaults}")"
{
  echo "MACHINE_TELEMETRY_NAME=${NAME}"
  echo "ZEN5_COUNTERS_WRITE_URL=${URL}"
  [[ "${ALLOW}" == 1 ]] && echo "# Unverified Zen 5 model allowed by install.sh -a"
} > "${kDefaults}"
if [[ "${ALLOW}" == 1 ]]; then
  sed -i 's|--state-directory|--allow-unverified-model --state-directory|' "${kUnit}"
fi
chmod 644 "${kDefaults}"
command -v restorecon >/dev/null && restorecon "${kCollector}" "${kUnit}" "${kDefaults}"

systemctl daemon-reload
installed=1
systemctl enable zen5-counters.service
systemctl restart zen5-counters.service
echo "Started; checking that it keeps running for 25 seconds..."
sleep 25
if ! systemctl is-active --quiet zen5-counters.service; then
  journalctl -u zen5-counters.service -n 20 --no-pager
  echo "The service is not running. Earlier files: ${backup}" >&2
  exit 1
fi
journalctl -u zen5-counters.service --since -1min --no-pager -o cat | tail -5
# The first version on linux0 ran as machine-telemetry-hardware.service.
# Now that zen5-counters runs, disable it and move its unit and collector
# into the backup; its local copies in /var/lib/machine-telemetry-hardware
# stay.
readonly kLegacyUnit=/etc/systemd/system/machine-telemetry-hardware.service
readonly kLegacyCollector=/opt/machine-telemetry/collect_hardware.py
if [[ -e "${kLegacyUnit}" ]]; then
  echo "Replacing machine-telemetry-hardware.service (kept in ${backup})"
  systemctl disable --now machine-telemetry-hardware.service || true
  mv "${kLegacyUnit}" "${backup}/"
  if [[ -e "${kLegacyCollector}" ]]; then
    mv "${kLegacyCollector}" "${backup}/legacy-collect_hardware.py"
  fi
  systemctl daemon-reload
  systemctl reset-failed machine-telemetry-hardware.service 2>/dev/null || true
fi
finished=1
echo "Installed on $(hostname) as ${NAME}, sending to ${URL}."
echo "Earlier files, if any: ${backup}"
REMOTE

payload="NAME=$(printf '%q' "${name}") URL=$(printf '%q' "${url}")"
payload+=" ALLOW=${allow} PROBE=${probe}"
payload+=" COLLECTOR_B64=$(base64 -w0 < "${kDir}/collect_hardware.py")"
payload+=" UNIT_B64=$(base64 -w0 < "${kDir}/zen5-counters.service")"
payload+=$'\n'"${kRemote}"
encoded="$(base64 -w0 <<<"${payload}")"

if [[ -z "${host}" ]]; then
  sudo bash -c "$(base64 -d <<<"${encoded}")"
else
  ssh -t -o ConnectTimeout=10 "${host}" \
    "sudo bash -c \"\$(echo ${encoded} | base64 -d)\""
fi
