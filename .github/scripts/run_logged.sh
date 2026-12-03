#!/usr/bin/env bash
# run_logged.sh TITLE COMMAND...
#
# Runs COMMAND with its output shown and kept. If it fails, the last lines go
# into an error annotation titled TITLE, which can be read from the run's
# check-run annotations without logging in - the full job log cannot be.
title="$1"
shift
log="$(mktemp)"
"$@" 2>&1 | tee "$log"
status=${PIPESTATUS[0]}
if [ "$status" -ne 0 ]; then
  tail_text=$(tail -n 40 "$log" | sed -e 's/%/%25/g' -e 's/\r/%0D/g' | awk 'BEGIN { ORS = "%0A" } { print }')
  echo "::error title=${title} failed (exit ${status})::${tail_text}"
fi
exit "$status"
