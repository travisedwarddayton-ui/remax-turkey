#!/usr/bin/env bash
# Serve Qwen2.5-VL-32B-Instruct-AWQ on :8001 (served-model-name qwen2.5-vl-32b).
# 20.7 GB weights on the 24 GB 4090 — conservative: eager (no CUDA graphs),
# max-num-seqs 2, 2 images/prompt, ~0.4 MP frames, 8k context.
set -euo pipefail
export HF_HOME=/mnt/projects/cache/huggingface
exec /mnt/projects/dev/local-llm-server/.venv/bin/vllm serve \
  /mnt/projects/models/Qwen2.5-VL-32B-Instruct-AWQ \
  --host 0.0.0.0 --port 8001 \
  --quantization awq_marlin --dtype auto \
  --gpu-memory-utilization 0.94 \
  --max-model-len 5120 --max-num-seqs 1 \
  --limit-mm-per-prompt '{"image":2}' \
  --mm-processor-kwargs '{"max_pixels": 200704}' \
  --served-model-name qwen2.5-vl-32b \
  --enforce-eager --trust-remote-code
