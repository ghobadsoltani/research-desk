"""Free LLM client: local Ollama by default, any OpenAI-compatible endpoint optionally.

The model only reads a compact evidence digest and returns JSON text. It never
touches scores, vetoes, rules or the strategy hash. Responses are cached by
content hash, sent at temperature 0, and every failure is returned as a value
(never raised), so a missing model can never break a research run.

Secrets stay in environment variables. Only the variable name is configured;
the key itself is never logged or written to a cache file.
"""

from __future__ import annotations

import hashlib
import json
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from phase1.util import now_iso


@dataclass
class LLMResult:
    ok: bool
    text: str | None = None
    provider: str | None = None
    model: str | None = None
    error: str | None = None
    detail: str | None = None
    observed_ts: str | None = None
    raw_hash: str | None = None
    cached: bool = False


def _urllib_post(url: str, headers: Mapping[str, str], payload: Mapping[str, Any], timeout: float) -> Any:
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **dict(headers)}, method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


class LLMClient:
    def __init__(self, config: Any, transport: Callable[..., Any] | None = None):
        self.config = config
        self.settings: dict[str, Any] = config.get("llm", {}) or {}
        self.transport = transport or _urllib_post

    @property
    def provider(self) -> str:
        return str(self.settings.get("provider", "none") or "none").strip().lower()

    @property
    def enabled(self) -> bool:
        return bool(self.settings.get("enabled", False)) and self.provider not in {"", "none"}

    def _target(self) -> tuple[str, str, str, str, str | None]:
        """Return (provider, url, model, api_key_env, mode)."""
        provider = self.provider
        timeout_base = str(self.settings.get("base_url") or "").rstrip("/")
        if provider == "ollama":
            model = str(self.settings.get("model") or "")
            return provider, f"{timeout_base}/api/chat", model, "", "ollama"
        if provider == "openai_compatible":
            block = self.settings.get("openai_compatible", {}) or {}
            base = str(block.get("base_url") or "").rstrip("/")
            model = str(block.get("model") or "")
            return provider, f"{base}/chat/completions", model, str(block.get("api_key_env") or ""), "openai"
        return provider, "", "", "", ""

    def _cache_path(self, key: str) -> Any:
        raw = str(self.settings.get("cache_dir") or "state/llm_cache").replace("\\", "/").lstrip("/")
        if raw.startswith("data/"):
            raw = raw[len("data/"):]
        directory = self.config.path("storage.root") / raw
        return directory / f"{key[:32]}.json"

    def generate(self, system: str, prompt: str) -> LLMResult:
        if not self.enabled:
            return LLMResult(ok=False, error="llm_disabled", detail="llm.enabled is false or provider is none")
        provider, url, model, key_env, mode = self._target()
        if not url or not model or not mode:
            return LLMResult(ok=False, provider=provider, model=model or None, error="llm_misconfigured",
                             detail="base_url or model is missing for the selected provider")
        key = hashlib.sha256(
            "\x00".join([provider, model, system, prompt]).encode("utf-8")
        ).hexdigest()
        cache = self._cache_path(key)
        if cache.is_file():
            try:
                saved = json.loads(cache.read_text(encoding="utf-8"))
                if isinstance(saved, dict) and isinstance(saved.get("text"), str):
                    return LLMResult(
                        ok=True, text=saved["text"], provider=provider, model=model,
                        observed_ts=saved.get("created_ts"), raw_hash=f"sha256:{key}", cached=True,
                    )
            except (OSError, json.JSONDecodeError):
                pass

        temperature = self.settings.get("temperature", 0)
        timeout = float(self.settings.get("timeout_s", 60) or 60)
        messages = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
        headers: dict[str, str] = {"User-Agent": "crypto-manager/phase6"}
        if mode == "ollama":
            payload: dict[str, Any] = {
                "model": model, "messages": messages, "stream": False, "format": "json",
                "options": {"temperature": temperature, "num_predict": int(self.settings.get("num_predict", 700))},
            }
        else:
            payload = {
                "model": model, "messages": messages, "temperature": temperature,
                "max_tokens": int(self.settings.get("num_predict", 700)),
                "response_format": {"type": "json_object"},
            }
            if key_env:
                secret = self.config.env(key_env)
                if secret:
                    headers["Authorization"] = f"Bearer {secret}"
        try:
            body = self.transport(url, headers, payload, timeout)
        except Exception as exc:  # missing server, timeout, DNS, HTTP error: never fatal
            return LLMResult(ok=False, provider=provider, model=model, error="unavailable",
                             detail=str(exc)[:200], observed_ts=now_iso())
        text: str | None = None
        try:
            if mode == "ollama":
                message = body.get("message") if isinstance(body, dict) else None
                if isinstance(message, dict) and isinstance(message.get("content"), str):
                    text = message["content"]
            else:
                choices = body.get("choices") if isinstance(body, dict) else None
                if isinstance(choices, list) and choices:
                    message = (choices[0] or {}).get("message") or {}
                    if isinstance(message.get("content"), str):
                        text = message["content"]
        except (AttributeError, TypeError, IndexError):
            text = None
        if not text or not text.strip():
            return LLMResult(ok=False, provider=provider, model=model, error="bad_response",
                             detail="no message content in the model response", observed_ts=now_iso())
        observed = now_iso()
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(
                {"text": text, "provider": provider, "model": model, "created_ts": observed},
                ensure_ascii=False, sort_keys=True,
            ), encoding="utf-8")
        except OSError:
            pass
        return LLMResult(ok=True, text=text, provider=provider, model=model,
                         observed_ts=observed, raw_hash=f"sha256:{key}")
