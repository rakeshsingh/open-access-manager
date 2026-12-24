#!/bin/sh
# Runs each time the development environment starts.
set -eu
. ~/.oam/env
oam migrate
oam import examples/company.json
oam bootstrap --admin emp-00001
# setsid keeps these running after this script ends.
setsid nohup oam serve > ~/.oam/api.log 2>&1 < /dev/null &
setsid nohup oam worker > ~/.oam/worker.log 2>&1 < /dev/null &
echo "Access Manager is starting on port 8000. Logs are in ~/.oam"
