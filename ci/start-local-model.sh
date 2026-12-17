#!/usr/bin/env bash
# Start a small open model on the runner, keyless, on 127.0.0.1:8080 (OpenAI-compatible API).
# The server binary and the weights are both checked against sha256 values taken from
# their publishers (GitHub release asset digest; Hugging Face LFS object id).
# Usage: bash ci/start-local-model.sh <model-id>
set -euo pipefail

LLAMA_TAG="b12470"
LLAMA_FILE="llama-${LLAMA_TAG}-bin-ubuntu-x64.tar.gz"
LLAMA_SHA256="84a3de67737ca598ebda239d475d21518e794db9dcf327f418b18487bd8b0261"

case "${1:-qwen3-1.7b}" in
  qwen3-1.7b)
    MODEL_URL="https://huggingface.co/Qwen/Qwen3-1.7B-GGUF/resolve/90862c4b9d2787eaed51d12237eafdfe7c5f6077/Qwen3-1.7B-Q8_0.gguf"
    MODEL_SHA256="061b54daade076b5d3362dac252678d17da8c68f07560be70818cace6590cb1a"
    ;;
  qwen3-4b)
    MODEL_URL="https://huggingface.co/Qwen/Qwen3-4B-GGUF/resolve/bc640142c66e1fdd12af0bd68f40445458f3869b/Qwen3-4B-Q4_K_M.gguf"
    MODEL_SHA256="7485fe6f11af29433bc51cab58009521f205840f5b4ae3a32fa7f92e8534fdf5"
    ;;
  granite-4.0-h-tiny)
    # 7B mixture of experts with about 1B active: much faster on a CPU than a dense 4B model.
    MODEL_URL="https://huggingface.co/ibm-granite/granite-4.0-h-tiny-GGUF/resolve/240a43d5efe7bdcfa4205b0019bb95e4cc6e5315/granite-4.0-h-tiny-Q4_K_M.gguf"
    MODEL_SHA256="5a38b08c441ae1adbafb1d2b8a7167e0d48734d83af68b268cefea1eec553dcd"
    ;;
  *) echo "unknown local model $1"; exit 2 ;;
esac

dir="${RUNNER_TEMP:-/tmp}/local-model"
mkdir -p "$dir"
cd "$dir"
curl -fsSL --retry 3 -o "$LLAMA_FILE" "https://github.com/ggml-org/llama.cpp/releases/download/${LLAMA_TAG}/${LLAMA_FILE}"
echo "${LLAMA_SHA256}  ${LLAMA_FILE}" | sha256sum -c -
mkdir -p llama && tar -xzf "$LLAMA_FILE" -C llama
server=$(find llama -type f -name llama-server | head -n 1)
test -n "$server"
curl -fsSL --retry 3 -o model.gguf "$MODEL_URL"
echo "${MODEL_SHA256}  model.gguf" | sha256sum -c -

libdir=$(dirname "$server")
LD_LIBRARY_PATH="$libdir:${LD_LIBRARY_PATH:-}" nohup "$server" \
  -m model.gguf --host 127.0.0.1 --port 8080 --alias local-model \
  --ctx-size 20480 --parallel 1 --threads "$(nproc)" --jinja \
  --chat-template-kwargs '{"enable_thinking":false}' \
  > server.log 2>&1 &
echo $! > server.pid

for _ in $(seq 1 120); do
  if curl -fs http://127.0.0.1:8080/health >/dev/null 2>&1; then
    echo "local model server ready"
    exit 0
  fi
  sleep 2
done
echo "local model server did not start"; tail -n 50 server.log; exit 1
