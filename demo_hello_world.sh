#!/usr/bin/env bash
# The controller owns isolation, node provisioning, observer lifecycle and cleanup.
# Standalone invocation fails closed; no environment variable grants authority.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
python3 -u - "$@" <<'PYTHON'
import sys
from protocol.examples import demo_main
raise SystemExit(demo_main(sys.argv[1:]))
PYTHON
