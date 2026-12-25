#!/usr/bin/env bash
# Moves the live elves from the cloud VM to this laptop. The VM takes them back after the laptop sleeps.
#   BUCKET=gs://... VM=... PROJECT=... ZONE=... ./to_laptop.sh
: "${BUCKET:?}" "${VM:?}" "${PROJECT:?}" "${ZONE:?}"
cd "$(dirname "$(readlink -f "$0")")" || exit 1
PY="${PYTHON:-$(dirname "$PWD")/.venv/bin/python}"
vm() { gcloud compute ssh "$VM" --project="$PROJECT" --zone="$ZONE" --quiet --command="$1"; }

if systemctl --user is-active --quiet elf-laptop; then echo "Already on the laptop."; exit; fi
vm "sudo systemctl stop elf-supervisor" || { echo "Couldn't reach the VM; nothing changed."; exit 1; }
systemd-run --user --quiet --collect --unit=elf-laptop -p KillMode=mixed -p WorkingDirectory="$PWD" \
  --setenv=PATH="$PATH" "$PY" -u supervisor.py laptop --store "$BUCKET" --agent all --live --ttl 30
sleep 9
vm "sudo systemctl start elf-supervisor" || echo "WARNING: the VM isn't standing by, so the elves will stop if the laptop sleeps."
"$PY" where.py "$BUCKET"
