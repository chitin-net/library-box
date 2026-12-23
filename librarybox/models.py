"""Local-model pins, from the measured Pi 5 8GB run in pi5-local-ai-server.md.

Throughput on a Pi is CPU-bound. Extra RAM does not make tokens faster; it
lets a *larger* model load. So:

  8GB single-box  — gemma4:e2b  (measured 6.53 tok/s; E4B refused at ~9.9GB)
  16GB single-box — gemma4:e4b  (the quality step their writeup reserved for
                    more unified RAM). Still pin num_ctx=1024 or the KV cache
                    eats the headroom next to Qdrant+Kiwix.
  heartbeat       — qwen3:0.6b  (measured 24.8 tok/s). NEVER for medical.

Always send num_ctx; Ollama's Gemma 4 default window is huge and OOMs silently.
"""
from __future__ import annotations

# Constrained context used in the Pi benchmark protocol.
DEFAULT_NUM_CTX = 1024

PINNED_8GB = "gemma4:e2b"
PINNED_16GB = "gemma4:e4b"
HEARTBEAT_MODEL = "qwen3:0.6b"
# If even e2b is too slow/cold for the box: measured 11.2 tok/s on the same Pi.
TIGHT_FAST = "qwen2.5:1.5b"


# NOTE (I14): there is deliberately no recommend_local_model(ram_gb) any more.
# Selecting a model by reading a RAM number is exactly the assumption I14
# removes — the tag now comes from `hardware.postures.<tier>.model_tag` in
# policies.yaml, where an unmeasured tier is `null` so the operator must choose
# and measure rather than inherit another tier's figure.
#
# The constants above are kept as RECORDED MEASUREMENTS (see
# pi5-local-ai-server.md), not as selection logic.
