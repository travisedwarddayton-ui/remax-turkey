#!/usr/bin/env bash
# Serve Qwen2.5-VL-32B-AWQ TEXT-ONLY on :8001 for shortlist re-verification.
# No images => no vision-encoder activation spike, so the 20.7 GB weights + a
# small KV cache fit the 24 GB 4090 (the multimodal path does NOT fit).
set -euo pipefail
export HF_HOME=/mnt/projects/cache/huggingface
# Reclaim reserved-but-unallocated fragmentation (~0.6 GiB) — the exact margin
# the 32B needs to profile + hold a small KV on a 24 GB card.
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
exec /mnt/projects/dev/local-llm-server/.venv/bin/vllm serve \
  /mnt/projects/models/Qwen2.5-VL-32B-Instruct-AWQ \
  --host 0.0.0.0 --port 8001 \
  --quantization awq_marlin --dtype auto \
  --gpu-memory-utilization 0.95 \
  --max-model-len 3072 --max-num-seqs 1 \
  --served-model-name qwen2.5-vl-32b \
  --enforce-eager --trust-remote-code
