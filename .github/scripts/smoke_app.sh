#!/usr/bin/env bash
# smoke_app.sh PATH/TO/Sitekeeper.app
#
# Starts the built app the way Finder would, with an empty home folder so it
# comes up at "create a master password", and checks it is still running 25
# seconds later. A missing library, a bad signature or a crash during start
# ends it sooner; whatever it printed is shown either way.
app="$1"
binary="$app/Contents/MacOS/Sitekeeper"
log="$(mktemp)"
HOME="$(mktemp -d)" "$binary" >"$log" 2>&1 &
pid=$!
sleep 25
if kill -0 "$pid" 2>/dev/null; then
  echo "Sitekeeper is still running after 25 s - good."
  kill "$pid" 2>/dev/null
  echo "--- what it printed ---"
  cat "$log"
  exit 0
fi
wait "$pid"
status=$?
echo "Sitekeeper exited by itself within 25 s (status $status). What it printed:"
cat "$log"
exit 1
