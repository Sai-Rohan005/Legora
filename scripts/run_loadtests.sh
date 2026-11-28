#!/bin/sh
# Reproducible local benchmark; the Python controller always writes a status report.
set -eu
cd "$(dirname "$0")/.."
if [ -n "${PYTHON:-}" ]; then
    LOADTEST_PYTHON=$PYTHON
elif [ -x .venv-loadtest/bin/python ]; then
    LOADTEST_PYTHON=.venv-loadtest/bin/python
elif [ -x venv/bin/python ]; then
    LOADTEST_PYTHON=venv/bin/python
else
    LOADTEST_PYTHON=python3
fi
exec "$LOADTEST_PYTHON" -m loadtests.run "$@"
