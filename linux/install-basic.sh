#!/bin/bash
# Installs the basic machine telemetry (Telegraf: CPU, memory, disks, network,
# swap, uptime, kernel and processes) on a Linux machine that has no Telegraf
# yet. It sends every 10 seconds to the relay on linux0, which stores the
# values in the main VictoriaMetrics and InfluxDB; the machine then appears in
# the Grafana dashboard Computer/basic.
#
# Usage: install-basic.sh [-n name] [-w url] [[user@]host]
#   -n name  telemetry name of the machine (default: the hostname in lower
#            case without "laserlab", e.g. LaserLabLinux2 -> linux2)
#   -w url   relay URL (default http://192.168.1.5:8080/telegraf)
#   [user@]host  install there over ssh (default: this machine)
#
# It uses the official Telegraf RPM given in config/telegraf-linux-release.json,
# downloaded once into ~/.cache/machine-telemetry and checked against its
# SHA-256. The RPM, the installer and the configuration template are sent to
# the target; nothing has to be there beforehand. The installer
# (scripts/install_linux_collector.py) refuses a Telegraf it did not install,
# validates all nine inputs as the telegraf account before switching, and
# restores the earlier state if the service does not start.
set -euo pipefail

kRoot="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
kCache="${HOME}/.cache/machine-telemetry"
name=""
url="http://192.168.1.5:8080/telegraf"
while getopts "n:w:h" option; do
  case "${option}" in
    n) name="${OPTARG}" ;;
    w) url="${OPTARG}" ;;
    *) sed -n '2,/^set /p' "$0" | sed '$d; s/^# \{0,1\}//'; exit 2 ;;
  esac
done
shift $((OPTIND - 1))
target="${1:-}"

release="${kRoot}/config/telegraf-linux-release.json"
read -r rpm rpm_url rpm_sha < <(python3 -I -c '
import json, sys
r = json.load(open(sys.argv[1]))
print(r["filename"], r["url"], r["sha256"])' "${release}")
mkdir -p "${kCache}"
if ! echo "${rpm_sha}  ${kCache}/${rpm}" | sha256sum -c --status 2>/dev/null; then
  echo "Downloading ${rpm_url}"
  curl -sSfL -o "${kCache}/${rpm}.part" "${rpm_url}"
  mv "${kCache}/${rpm}.part" "${kCache}/${rpm}"
  echo "${rpm_sha}  ${kCache}/${rpm}" | sha256sum -c --status ||
    { echo "SHA-256 mismatch: ${kCache}/${rpm}" >&2; exit 1; }
fi

# The files the installer reads, under the names it expects.
bundle() {
  tar -czf - \
    --transform 's|.*/install_linux_collector.py$|install_linux_collector.py|' \
    --transform 's|.*/telegraf-linux-release.json$|release.json|' \
    --transform 's|.*/telegraf-linux.conf.in$|telegraf-linux.conf.in|' \
    --transform 's|.*/telegraf-[^/]*\.rpm$|'"${rpm}"'|' \
    --absolute-names \
    "${kRoot}/scripts/install_linux_collector.py" "${release}" \
    "${kRoot}/config/telegraf-linux.conf.in" "${kCache}/${rpm}"
}

# Stages the files on the target, installs them with sudo and removes them.
stage_and_install() {
  # "$@": how to run a shell command on the target (bash -c, or ssh -T ...).
  # The install step swaps ssh's -T for -t, so that sudo can ask for a password.
  local run=("$@")
  local stage
  stage="$("${run[@]}" 'd=$(mktemp -d /var/tmp/machine-telemetry.XXXXXX) && chmod 755 "$d" && tar -xzf - -C "$d" && echo "$d"' < <(bundle))"
  case "${stage}" in /var/tmp/machine-telemetry.*) ;; *) echo "Staging failed" >&2; exit 1 ;; esac
  echo "Staged on the target in ${stage}"
  local install
  install="host=\$(hostname); n='${name}'; [ -n \"\$n\" ] || n=\$(echo \"\${host%%.*}\" | tr A-Z a-z | sed 's/^laserlab//');"
  install+=" echo \"Installing on \$host as \$n, sending to ${url}\";"
  install+=" sudo python3 -I ${stage}/install_linux_collector.py --source ${stage} --machine-name \"\$n\" --expected-hostname \"\$host\" --relay-url '${url}'; rc=\$?;"
  install+=" rm -r -- ${stage}; exit \$rc"
  "${run[@]/#-T/-t}" "${install}"
}

if [[ -n "${name}" ]] && ! [[ "${name}" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$ ]]; then
  echo "Invalid name: ${name}" >&2; exit 2
fi
if ! [[ "${url}" =~ ^https?://[A-Za-z0-9.:/_-]+$ ]]; then
  echo "Invalid URL: ${url}" >&2; exit 2
fi

if [[ -z "${target}" ]]; then
  stage_and_install bash -c
else
  stage_and_install ssh -T -o ConnectTimeout=10 "${target}"
fi
