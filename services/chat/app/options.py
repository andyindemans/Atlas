"""Generation options: the environment defaults plus the browser's overrides.

The values in :mod:`config` are what every chat starts with. The Settings tab
of the model picker can override any of them per request, so this module owns
both the defaults and the clamping -- a hand-edited localStorage value can
never send Ollama something it will reject.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

from . import config

# field -> (minimum, maximum). Shipped to the browser by GET /api/config so the
# inputs advertise exactly the range the server enforces.
LIMITS: dict[str, tuple[float, float]] = {
    "num_ctx": (0, 262144),      # 0 = leave the window to Ollama
    "num_gpu": (-1, 256),        # -1 = let Ollama decide, 0 = CPU only
    "num_predict": (0, 32768),   # 0 = no limit
    "temperature": (0.0, 2.0),
}

# Accepted keep_alive values; anything else falls back to the configured one.
KEEP_ALIVE_CHOICES = ["0", "5m", "30m", "1h", "-1"]

# Window assumed when num_ctx is 0, for trimming the history. Matches Ollama's
# own default so the prompt still fits what the server will actually allocate.
FALLBACK_CTX = 4096


@dataclass(frozen=True)
class GenOptions:
    num_ctx: int
    num_gpu: int
    num_predict: int
    temperature: float
    keep_alive: str

    @property
    def context_length(self) -> int:
        return self.num_ctx if self.num_ctx > 0 else FALLBACK_CTX

    def ollama_options(self) -> dict:
        """The ``options`` block for /api/chat. Sentinel values are dropped so
        Ollama keeps its own behaviour instead of being pinned to a number."""
        opts: dict = {"temperature": self.temperature}
        if self.num_ctx > 0:
            opts["num_ctx"] = self.num_ctx
        if self.num_gpu >= 0:
            opts["num_gpu"] = self.num_gpu
        if self.num_predict > 0:
            opts["num_predict"] = self.num_predict
        return opts

    def public(self) -> dict:
        return asdict(self)


def defaults() -> GenOptions:
    return GenOptions(
        num_ctx=config.NUM_CTX,
        num_gpu=config.NUM_GPU,
        num_predict=config.NUM_PREDICT,
        temperature=config.TEMPERATURE,
        keep_alive=config.KEEP_ALIVE,
    )


def _number(name: str, raw, fallback):
    """Clamp one numeric override; unusable input keeps the default."""
    lo, hi = LIMITS[name]
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return fallback
    if value != value:  # NaN
        return fallback
    value = min(max(value, lo), hi)
    return value if isinstance(fallback, float) else int(round(value))


def resolve(overrides: dict | None) -> GenOptions:
    """Merge the browser's settings over the environment defaults."""
    base = defaults()
    if not overrides:
        return base
    keep_alive = str(overrides.get("keep_alive", "")).strip()
    return GenOptions(
        num_ctx=_number("num_ctx", overrides.get("num_ctx"), base.num_ctx),
        num_gpu=_number("num_gpu", overrides.get("num_gpu"), base.num_gpu),
        num_predict=_number("num_predict", overrides.get("num_predict"), base.num_predict),
        temperature=_number("temperature", overrides.get("temperature"), base.temperature),
        keep_alive=keep_alive if keep_alive in KEEP_ALIVE_CHOICES else base.keep_alive,
    )
