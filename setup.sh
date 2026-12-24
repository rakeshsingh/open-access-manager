#!/bin/sh
# Creates .env with random secrets. Safe to run again: it never overwrites.
set -eu
cd "$(dirname "$0")"
if [ -e .env ]; then
  echo ".env already exists"
  exit 0
fi
secret() { od -An -tx1 -N32 /dev/urandom | tr -d ' \n'; }
umask 077
{
  echo "POSTGRES_PASSWORD=$(secret)"
  echo "OAM_SECRET_KEY=$(secret)"
  echo "OAM_SERVICE_TOKEN=$(secret)"
} > .env
echo "Created .env"
