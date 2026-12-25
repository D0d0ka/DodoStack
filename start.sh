#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
# Resolve an explicit interpreter before changing the working directory.
if [ ! -x "$root/.venv/bin/python" ] && [ -n "${DODO_PYTHON:-}" ]; then
    python_cmd=$(command -v "$DODO_PYTHON") || { echo 'DODO_PYTHON is not executable.' >&2; exit 1; }
    case "$python_cmd" in /*) ;; *) python_cmd="$PWD/$python_cmd" ;; esac
else
    python_cmd=
fi
cd "$root"
if [ ! -x .venv/bin/python ]; then
    if [ -z "$python_cmd" ]; then
        if [ -x python/bin/python3 ]; then
            python_cmd="$root/python/bin/python3"
        else
            for candidate in python3 python python3.14 python3.13 python3.12 python3.11; do
                if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys, venv, ssl, sqlite3; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
                    python_cmd=$candidate
                    break
                fi
            done
        fi
    fi
    if [ -z "$python_cmd" ]; then
        echo 'Install Python 3.11+ or set DODO_PYTHON to an interpreter path.' >&2
        exit 1
    fi
    "$python_cmd" -c 'import sys, venv, ssl, sqlite3; sys.exit(sys.version_info < (3, 11))'
    "$python_cmd" -m venv .venv
fi
if [ ! -f .env ]; then
    cp .env.example .env
fi
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
exec .venv/bin/python server.py
