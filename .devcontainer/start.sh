#!/bin/sh
# Starts the app and worker if they are not already running. Safe to run again.
# Runs when the environment starts, and again whenever an editor connects.
set -eu
cd "$(dirname "$0")/.."
. ~/.oam/env

healthy() { curl -fsS http://localhost:8000/healthz > /dev/null 2>&1; }
working() { pgrep -f "bin/oam worker" > /dev/null; }

# Start and connect can overlap, so let only one run at a time.
exec 9> ~/.oam/start.lock
flock 9

if healthy && working; then
  echo "Access Manager is already running on port 8000"
  exit 0
fi

oam migrate
oam import examples/company.json
oam bootstrap --admin emp-00001
# Listen on all of the container's addresses: Codespaces forwards the port from
# outside the container. Who can reach it is set by the port's visibility.
healthy || setsid nohup oam serve --host 0.0.0.0 >> ~/.oam/api.log 2>&1 < /dev/null 9>&- &
working || setsid nohup oam worker >> ~/.oam/worker.log 2>&1 < /dev/null 9>&- &

# Wait until both are up. Codespaces can stop processes that have not finished
# detaching when this script ends.
for _ in $(seq 30); do
  sleep 1
  if healthy && working; then
    echo "Access Manager is running on port 8000. Logs are in ~/.oam"
    exit 0
  fi
done
echo "Access Manager did not start. Last log lines:" >&2
tail -n 20 ~/.oam/api.log ~/.oam/worker.log >&2
exit 1
