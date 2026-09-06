"""Environment-driven settings for the chat service.

Everything is read once at import time. See the "Chat configuration" block in
the repository .env for what each variable means.
"""
from __future__ import annotations

import os


def _base_path(raw: str) -> str:
    """Normalise a path prefix to '' or '/prefix' (no trailing slash)."""
    raw = raw.strip().rstrip("/")
    if not raw:
        return ""
    return raw if raw.startswith("/") else f"/{raw}"


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


BASE_PATH = _base_path(os.environ.get("CHAT_BASE_PATH", ""))
DB_PATH = os.environ.get("CHAT_DB_PATH", "./data/chat.db")

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://ollama:11434").rstrip("/")

# Model preselected for new chats. The user can pick any other pulled model.
DEFAULT_MODEL = os.environ.get("CHAT_MODEL", "").strip() or "qwen3.5:4b"
# Model used for the background "give this chat a title" call. Defaults to the
# chat model so nothing extra has to be pulled.
TITLE_MODEL = os.environ.get("CHAT_TITLE_MODEL", "").strip() or DEFAULT_MODEL

SYSTEM_PROMPT = os.environ.get("CHAT_SYSTEM_PROMPT", "").strip()

# Context window requested from Ollama (options.num_ctx). Ollama's own default
# is small (4096), so this is passed explicitly and the history is trimmed to
# fit it. 0 disables both: Ollama decides, and the history is trimmed to 4096.
NUM_CTX = _int("CHAT_NUM_CTX", 8192)
TEMPERATURE = _float("CHAT_TEMPERATURE", 0.7)
# Layers pushed onto the GPU (options.num_gpu). -1 leaves the split to Ollama,
# 0 forces CPU-only inference, higher values offload that many layers.
NUM_GPU = _int("CHAT_NUM_GPU", -1)
# Hard cap on the length of a reply (options.num_predict). 0 means no limit.
NUM_PREDICT = _int("CHAT_NUM_PREDICT", 0)
# Tokens kept free for the reply when trimming the conversation history.
RESERVE_TOKENS = _int("CHAT_RESERVE_TOKENS", 1024)

# How long a model stays loaded after a request; forwarded as keep_alive.
KEEP_ALIVE = os.environ.get("OLLAMA_KEEP_ALIVE", "").strip()

# Seconds to wait for Ollama to start answering (model load can be slow).
CONNECT_TIMEOUT_S = _float("CHAT_CONNECT_TIMEOUT", 10.0)
READ_TIMEOUT_S = _float("CHAT_READ_TIMEOUT", 300.0)
