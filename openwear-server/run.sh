#!/usr/bin/env bash
cd "$(dirname "$0")"
source .venv/bin/activate
while true; do
    python main.py
    echo "Server crashed — restarting in 2s..."
    sleep 2
done
