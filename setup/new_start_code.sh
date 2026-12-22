#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$root"
if [ ! -x .venv/bin/python ]; then
    echo 'Run setup/setup.sh first to create the Python environment.' >&2
    exit 1
fi
exec .venv/bin/python -m dodo.start_code
