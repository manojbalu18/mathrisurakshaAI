"""
Official Gemini Conversational API Client for Maatri Suraksha AI.

Reads GEMINI_API_KEY and GEMINI_CHAT_MODEL strictly from environment variables.
Never logs patient text or exposes API keys in error messages.
Includes request timeouts, transient retry handling, and rate-limit cooldowns.
"""

import os
import threading
import time
from typing import Any, Dict, List, Optional

import requests

import config


DEFAULT_GEMINI_CHAT_MODEL = "gemini-3.8-flash"


class GeminiError(Exception):
    """Base exception for Gemini chat client errors."""


class GeminiAuthError(GeminiError):
    """Raised when GEMINI_API_KEY is missing or rejected."""


class GeminiRateLimitError(GeminiError):
    """Raised when Gemini API returns HTTP 429 or cooldown is active."""


class GeminiTimeoutError(GeminiError):
    """Raised when Gemini API request times out."""


class GeminiAPIError(GeminiError):
    """Raised when Gemini API returns a non-200 error response."""


class GeminiChatClient:
    """Server-side REST client for multi-turn Gemini conversations."""

    _rate_lock = threading.Lock()
    _cooldown_until: float = 0.0
    _last_request_ts: float = 0.0

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        timeout: Optional[int] = None,
        min_interval_sec: float = 0.4,
    ):
        self._explicit_api_key = api_key
        self._explicit_model = model
        self.timeout = int(timeout or getattr(config, "GEMINI_CHAT_TIMEOUT", 25))
        self.min_interval_sec = float(min_interval_sec)

    def _resolve_api_key(self) -> str:
        if self._explicit_api_key is not None:
            return self._explicit_api_key.strip()
        config.load_project_env()
        return (os.environ.get("GEMINI_API_KEY") or "").strip()

    def _resolve_model(self) -> str:
        if self._explicit_model is not None and self._explicit_model.strip():
            return self._explicit_model.strip()
        config.load_project_env()
        env_model = (os.environ.get("GEMINI_CHAT_MODEL") or "").strip()
        return env_model or DEFAULT_GEMINI_CHAT_MODEL

    def get_model_name(self) -> str:
        """Return currently configured chat model name without revealing credentials."""
        return self._resolve_model()

    def check_connection(self) -> Dict[str, Any]:
        """Check readiness of Gemini configuration safely without printing secrets."""
        key = self._resolve_api_key()
        model = self._resolve_model()
        now = time.time()
        with self._rate_lock:
            cooling = now < self._cooldown_until
        if not key:
            return {
                "online": False,
                "model": model,
                "message": "GEMINI_API_KEY is not configured in environment variables.",
            }
        if cooling:
            return {
                "online": False,
                "model": model,
                "message": "Gemini API rate-limit cooldown is active. Please wait a moment.",
            }
        return {
            "online": True,
            "model": model,
            "message": f"Gemini API configured ({model}).",
        }

    def create_chat_completion(
        self,
        messages: List[Dict[str, str]],
        system_instruction: str = "",
        model: Optional[str] = None,
        temperature: float = 0.5,
        max_output_tokens: int = 1024,
    ) -> str:
        """
        Send a multi-turn conversation to the official Gemini generateContent API.

        Args:
            messages: Ordered turns [{"role": "user"|"assistant", "content": "..."}]
            system_instruction: System safety & maternal guidance prompt
            model: Optional override model name (otherwise reads GEMINI_CHAT_MODEL)
            temperature: Sampling temperature
            max_output_tokens: Maximum response length
        """
        api_key = self._resolve_api_key()
        if not api_key:
            raise GeminiAuthError("GEMINI_API_KEY is missing from environment variables.")

        target_model = (model or "").strip() or self._resolve_model()
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{target_model}:generateContent"

        # Convert chat turns to Gemini Content format (user / model alternating turns)
        contents: List[Dict[str, Any]] = []
        for msg in messages:
            role_raw = (msg.get("role") or "").strip().lower()
            text = (msg.get("content") or "").strip()
            if not text or role_raw not in {"user", "assistant", "model"}:
                continue
            gemini_role = "model" if role_raw in {"assistant", "model"} else "user"
            # Coalesce consecutive turns from same role to satisfy strict alternation
            if contents and contents[-1]["role"] == gemini_role:
                contents[-1]["parts"].append({"text": text})
            else:
                contents.append({"role": gemini_role, "parts": [{"text": text}]})

        if not contents:
            raise GeminiAPIError("Cannot send an empty conversation to Gemini.")

        payload: Dict[str, Any] = {
            "contents": contents,
            "generationConfig": {
                "temperature": float(temperature),
                "maxOutputTokens": int(max_output_tokens),
            },
        }
        if system_instruction and system_instruction.strip():
            payload["systemInstruction"] = {"parts": [{"text": system_instruction.strip()}]}

        with self._rate_lock:
            now = time.time()
            if now < self._cooldown_until:
                raise GeminiRateLimitError("Gemini API rate limit cooldown active. Please retry shortly.")
            elapsed = now - self._last_request_ts
            if elapsed < self.min_interval_sec:
                time.sleep(self.min_interval_sec - elapsed)
            self._last_request_ts = time.time()

        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        }

        last_err: Optional[Exception] = None
        for attempt in range(2):
            try:
                resp = requests.post(endpoint, headers=headers, json=payload, timeout=self.timeout)
                if resp.status_code == 200:
                    data = resp.json()
                    candidates = data.get("candidates") or []
                    if not candidates:
                        block_reason = (data.get("promptFeedback") or {}).get("blockReason")
                        if block_reason:
                            raise GeminiAPIError(f"Response blocked by safety filter ({block_reason}).")
                        raise GeminiAPIError("Gemini API returned no response candidates.")
                    parts = (candidates[0].get("content") or {}).get("parts") or []
                    text_out = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
                    if not text_out:
                        raise GeminiAPIError("Gemini API returned empty text content.")
                    return text_out

                if resp.status_code in (401, 403):
                    raise GeminiAuthError("Gemini API key is invalid or lacks permission.")
                if resp.status_code == 429:
                    with self._rate_lock:
                        self._cooldown_until = time.time() + 15.0
                    raise GeminiRateLimitError("Gemini API rate limit reached (HTTP 429).")
                if resp.status_code in (500, 502, 503, 504) and attempt == 0:
                    last_err = GeminiAPIError(f"Gemini service temporarily unavailable (HTTP {resp.status_code}).")
                    time.sleep(0.8)
                    continue
                raise GeminiAPIError(f"Gemini API request failed (HTTP {resp.status_code}).")
            except requests.Timeout as exc:
                last_err = GeminiTimeoutError("Gemini API request timed out.")
                if attempt == 0:
                    continue
                raise last_err from exc
            except requests.RequestException as exc:
                raise GeminiAPIError("Network error while contacting Gemini API.") from exc

        if last_err:
            raise last_err
        raise GeminiAPIError("Gemini API failed unexpectedly.")
