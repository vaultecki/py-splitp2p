#!/bin/sh
# The log file is written to the current folder
mkdir -p "$HOME/.local/share/SplitP2P"
cd "$HOME/.local/share/SplitP2P" || exit 1
exec python3 /app/share/splitp2p/main.py "$@"
