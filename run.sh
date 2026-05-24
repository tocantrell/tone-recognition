#!/usr/bin/env bash
cd "$(dirname "${BASH_SOURCE[0]}")"
if [ ! -d "venv" ]; then
    echo "Run ./setup.sh first to create the environment."
    exit 1
fi
source venv/bin/activate
exec python main.py "$@"
