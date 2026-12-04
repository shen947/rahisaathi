"""Model + region selection with fallback.

Model availability differs by project and region and changes over time, so we try a short list in
order, remember the first one that works, and report it in /api/health.
"""
from __future__ import annotations

import os
from typing import Any, Callable

_clients: dict[str, Any] = {}
_chosen: dict[str, tuple[str, str]] = {}


def _env_list(name: str, default: str) -> list[str]:
    return [x.strip() for x in os.getenv(name, default).split(",") if x.strip()]


def live_candidates() -> list[tuple[str, str]]:
    region = os.getenv("GOOGLE_CLOUD_LOCATION", "us-central1")
    models = _env_list("LIVE_MODEL", "gemini-3.8-live,gemini-live-2.5-flash-native-audio")
    return [(m, loc) for m in models for loc in dict.fromkeys([region, "us", "global"] if m.startswith("gemini-3") else [region])]


def text_candidates() -> list[tuple[str, str]]:
    region = os.getenv("GOOGLE_CLOUD_LOCATION", "us-central1")
    models = _env_list("TEXT_MODEL", "gemini-3.8-flash,gemini-3.5-flash,gemini-2.5-flash")
    return [(m, loc) for m in models for loc in dict.fromkeys([region, "global"])]


def client(location: str | None = None):
    """Shared client per location (a throwaway client can be garbage-collected mid-request)."""
    from google import genai

    vertex = os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "").lower() in ("1", "true") or bool(os.getenv("GOOGLE_CLOUD_PROJECT"))
    key = location if vertex else "apikey"
    if key not in _clients:
        if vertex:
            _clients[key] = genai.Client(vertexai=True, project=os.getenv("GOOGLE_CLOUD_PROJECT"),
                                         location=location or os.getenv("GOOGLE_CLOUD_LOCATION", "us-central1"))
        else:
            _clients[key] = genai.Client(api_key=os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"))
    return _clients[key]


def chosen(kind: str) -> tuple[str, str] | None:
    return _chosen.get(kind)


def remember(kind: str, model: str, location: str) -> None:
    _chosen[kind] = (model, location)


def ordered(kind: str) -> list[tuple[str, str]]:
    cands = live_candidates() if kind == "live" else text_candidates()
    if kind in _chosen:
        cands = [_chosen[kind]] + [c for c in cands if c != _chosen[kind]]
    return cands


def is_model_missing(e: Exception) -> bool:
    s = str(e)
    return any(k in s for k in ("NOT_FOUND", "404", "not found", "does not have access", "not supported", "1008", "Unsupported", "INVALID_ARGUMENT"))


def generate(contents: Any, config: Any) -> Any:
    """generate_content with model/region fallback; remembers the first that works."""
    last: Exception | None = None
    for model, loc in ordered("text"):
        try:
            resp = client(loc).models.generate_content(model=model, contents=contents, config=config)
            remember("text", model, loc)
            resp._rs_model = model  # type: ignore[attr-defined]
            return resp
        except Exception as e:  # try the next candidate only for "model not available" errors
            last = e
            if not is_model_missing(e):
                raise
    raise last or RuntimeError("no text model available")
