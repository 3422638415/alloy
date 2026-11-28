#!/bin/zsh
# Alloy 本地控制台一键启动脚本（仅绑定 127.0.0.1，适配 macOS 双击与终端运行）

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

HOST="127.0.0.1"
PORT="${ALLOY_PORT:-8788}"
if [[ ! "$PORT" =~ ^[0-9]+$ ]] || (( PORT < 1 || PORT > 65535 )); then
  echo "错误：ALLOY_PORT 必须是 1 到 65535 之间的十进制端口号（当前值：${PORT}）。" >&2
  exit 1
fi
URL="http://${HOST}:${PORT}"

# 优先选用 Homebrew Python 3.11+（兼容 Finder 双击时默认 PATH 缺少 /opt/homebrew/bin）
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
PYTHON_BIN=""
for candidate in "/opt/homebrew/bin/python3" "/usr/local/bin/python3" "$(command -v python3 || true)"; do
  if [[ -n "$candidate" && -x "$candidate" ]]; then
    if "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
      PYTHON_BIN="$candidate"
      break
    fi
  fi
done

if [[ -z "$PYTHON_BIN" ]]; then
  echo "错误：未找到 Python 3.11+，请确认已安装 Homebrew python3。" >&2
  exit 1
fi

check_port_busy() {
  "$PYTHON_BIN" - "$HOST" "$PORT" <<'PY'
import socket, sys
host, port = sys.argv[1], int(sys.argv[2])
with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
    s.settimeout(0.4)
    raise SystemExit(0 if s.connect_ex((host, port)) == 0 else 1)
PY
}

check_alloy_health() {
  "$PYTHON_BIN" - "$URL" <<'PY'
import json, sys, urllib.request
url = sys.argv[1] + "/api/health"
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    with opener.open(url, timeout=1.0) as resp:
        data = json.loads(resp.read(65536).decode("utf-8"))
        ok = resp.status == 200 and isinstance(data, dict) and data.get("status") == "ok"
        raise SystemExit(0 if ok else 1)
except Exception:
    raise SystemExit(1)
PY
}

if check_port_busy; then
  if check_alloy_health; then
    echo "Alloy 本地控制台已在 ${URL} 运行，正在浏览器中打开..."
    open "$URL"
    exit 0
  else
    echo "错误：端口 ${HOST}:${PORT} 已被其他进程占用。可通过 ALLOY_PORT=8789 ./start.command 指定其他回环端口。" >&2
    exit 1
  fi
fi

echo "正在启动 Alloy 本地控制台（${URL}，使用 ${PYTHON_BIN}）..."
echo "提示：按 Ctrl+C 可优雅停止服务。"

# 后台短暂等待服务就绪后自动在默认浏览器打开控制台
(
  for _ in {1..30}; do
    if check_alloy_health; then
      open "$URL"
      exit 0
    fi
    sleep 0.2
  done
) &

exec "$PYTHON_BIN" "$SCRIPT_DIR/alloy_cli.py" serve --host "$HOST" --port "$PORT"
