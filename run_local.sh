#!/usr/bin/env bash
# 本机直跑（无 Docker 时使用）：./run_local.sh
# 若 Flask 安装在自定义目录，用 FLASK_LIBS 指定，默认 /tmp/pylibs
set -euo pipefail
cd "$(dirname "$0")"
export PORT="${PORT:-5000}"
export FLASK_LIBS="${FLASK_LIBS:-/tmp/pylibs}"
exec python3 -I - <<'PY'
import os
import sys

libs = os.environ.get("FLASK_LIBS")
if libs and libs not in sys.path:
    sys.path.insert(0, libs)
sys.path.insert(0, os.path.join(os.getcwd(), "app"))

from app import app  # noqa: E402

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")))
PY
