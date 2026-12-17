#!/usr/bin/env bash
# Install pinned OpenMinion 0.1.22 with the blockchain extra into ./.venv
# (another lock file can be given as the first argument; the repro workflow does).
# Every file is checked against the sha256 in ci/openminion.lock.txt, only wheels
# are accepted (no sdist build code runs), and no dependency is resolved.
set -euo pipefail
python3 - <<'PY'
import sys
assert sys.version_info[:2] == (3, 12), f"lock is for CPython 3.12, runner has {sys.version}"
PY
python3 -m venv .venv
.venv/bin/python -m pip install --disable-pip-version-check --no-input --quiet \
  --require-hashes --no-deps --only-binary=:all: -r "${1:-ci/openminion.lock.txt}"
.venv/bin/python -m pip check || true
.venv/bin/python -c "import openminion, web3; print('openminion', openminion.__version__, 'web3', web3.__version__)"
