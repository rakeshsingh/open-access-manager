#!/bin/sh
# Runs once, when the development environment is created.
set -eu
python -m venv ~/oam-venv
~/oam-venv/bin/pip install --quiet --editable ".[dev]"
mkdir -p ~/.oam
umask 077
{
  echo "export OAM_SECRET_KEY=$(openssl rand -hex 32)"
  echo "export OAM_SERVICE_TOKEN=$(openssl rand -hex 32)"
  echo "export PATH=$HOME/oam-venv/bin:\$PATH"
} > ~/.oam/env
echo ". ~/.oam/env" | tee -a ~/.bashrc >> ~/.zshrc
~/oam-venv/bin/python - <<'P'
import os
import psycopg

with psycopg.connect(os.environ["OAM_DATABASE_URL"], autocommit=True) as conn:
    if not conn.execute("SELECT 1 FROM pg_database WHERE datname = 'oam_test'").fetchone():
        conn.execute("CREATE DATABASE oam_test")
P
