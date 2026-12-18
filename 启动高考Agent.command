#!/bin/bash
set -eu

root="${GAOKAO_AGENT_ROOT:-$(cd -- "$(dirname -- "$0")" && pwd -P)}"
python="$root/.venv/bin/python"
url="http://127.0.0.1:8000"
model_root="$root/.venv/gaokao-model"
backend_pid=
model_pid=

stop_started_services() {
  local pid
  for pid in "$backend_pid" "$model_pid"; do
    if [[ -n "$pid" ]]; then
      kill "$pid" 2>/dev/null || true
      wait "$pid" 2>/dev/null || true
    fi
  done
}
trap stop_started_services EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

fail() {
  printf '%s\n' "$*" >&2
  exit 1
}

backend_ready() {
  curl --noproxy '*' -fsS --max-time 1 "$url/api/health" 2>/dev/null |
    "$python" -c 'import json, sys; data = json.load(sys.stdin); sys.exit(data.get("status") != "ok" or data.get("service") != "gaokao-ai")' 2>/dev/null
}

wait_ready() {
  local check="$1" pid="$2" service="$3" attempt
  for ((attempt = 0; attempt < 60; attempt++)); do
    kill -0 "$pid" 2>/dev/null || fail "$service 启动失败，请查看上方日志。"
    if "$check"; then return 0; fi
    sleep 0.5
  done
  fail "$service 等待就绪超时，请查看上方日志。"
}

[[ -f "$root/backend/main.py" && -f "$root/frontend/index.html" ]] ||
  fail "找不到高考 Agent 项目：$root。若已移动项目，请从新目录双击项目内的启动脚本。"
if [[ ! -x "$python" ]]; then
  for candidate in python3.12 /opt/homebrew/bin/python3.12 /usr/local/bin/python3.12 \
                   /Library/Frameworks/Python.framework/Versions/3.12/bin/python3.12 \
                   "$HOME/miniconda3/bin/python3.12" python3; do
    if command -v "$candidate" >/dev/null && "$candidate" -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))' 2>/dev/null; then
      "$candidate" -m venv "$root/.venv"
      break
    fi
  done
  [[ -x "$python" ]] || fail '未找到 Python 3.12，请先安装，再双击启动。'
fi
"$python" "$root/devtools/bootstrap.py" || fail '依赖安装失败，请检查网络后重试。'
cd "$root/backend"
settings="$("$python" - <<'PY'
from dotenv import load_dotenv
from providers.client import ModelSettings

load_dotenv(".env")
settings = ModelSettings.from_env()
print(settings.provider)
print(settings.base_url)
print(settings.model)
PY
)" || fail '无法读取后端配置。请查看上方日志，检查 backend/.env 和 Python 依赖。'
{
  IFS= read -r provider
  IFS= read -r model_url
  IFS= read -r model_name
} <<< "$settings"

if [[ "$provider" == ollama ]]; then
  case "${model_url%/}" in
    http://127.0.0.1:11434/v1|http://localhost:11434/v1)
      ollama_ready() {
        curl --noproxy '*' -fsS --max-time 1 http://127.0.0.1:11434/api/version >/dev/null 2>&1
      }
      if ! ollama_ready; then
        ollama_bin=
        for candidate in "$model_root"/runtime/ollama/*/bin/ollama; do
          if [[ -x "$candidate" ]]; then ollama_bin="$candidate"; fi
        done
        if [[ -z "$ollama_bin" ]]; then
          ollama_bin="$(command -v ollama || true)"
        fi
        if [[ -z "$ollama_bin" && -x /Applications/Ollama.app/Contents/Resources/ollama ]]; then
          ollama_bin=/Applications/Ollama.app/Contents/Resources/ollama
        fi
        [[ -n "$ollama_bin" ]] || fail '当前配置使用本机 Ollama，请先安装或启动 Ollama。'
        if [[ -d "$model_root/models" ]]; then
          export OLLAMA_MODELS="$model_root/models"
        fi
        printf '正在启动本机 Ollama…\n'
        OLLAMA_HOST=127.0.0.1:11434 OLLAMA_NO_CLOUD=1 OLLAMA_NUM_PARALLEL=1 \
          OLLAMA_CONTEXT_LENGTH=8192 "$ollama_bin" serve &
        model_pid=$!
        wait_ready ollama_ready "$model_pid" Ollama
      fi
      if ! curl --noproxy '*' -fsS --max-time 3 http://127.0.0.1:11434/api/tags |
          "$python" -c 'import json, sys; names = [item["name"] for item in json.load(sys.stdin)["models"]]; name = sys.argv[1]; sys.exit(name not in names and name + ":latest" not in names)' "$model_name"; then
        printf '提示：本机 Ollama 尚未找到配置的模型 %s，历史录取查询可先使用。\n' "$model_name" >&2
      fi
      ;;
  esac
fi

if backend_ready; then
  printf '高考 Agent 已在运行。\n'
else
  printf '正在启动高考 Agent…\n'
  "$python" -m database.import_data --if-needed
  "$python" -m uvicorn main:app --host 127.0.0.1 --port 8000 --no-proxy-headers &
  backend_pid=$!
  wait_ready backend_ready "$backend_pid" '高考 Agent'
fi

printf '工作台已就绪：%s/\n' "$url"
if [[ "${1:-}" != --no-browser ]]; then
  /usr/bin/open "$url/" || printf '请在浏览器中打开 %s/\n' "$url"
fi
if [[ -n "$backend_pid" || -n "$model_pid" ]]; then
  printf '保持此窗口打开。按 Ctrl+C 停止由本窗口启动的服务。\n'
  wait "${backend_pid:-$model_pid}"
fi
