"""Thin wrapper around the Anthropic SDK for structured (JSON-schema) calls."""
from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path

try:  # only needed when LLM_PROVIDER=claude
    import anthropic
except ImportError:  # pragma: no cover
    anthropic = None
from django.conf import settings
from django.utils.module_loading import import_string

log = logging.getLogger("appraisal.llm")
_lock = threading.Lock()
_client = None
_fallback_unavailable = False
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class LLMError(Exception):
    """A model call failed; ``str(exc)`` is safe to show to the user."""


def credentials_configured() -> bool:
    """Best-effort check used only to show a setup hint in the UI."""
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    if os.environ.get("ANTHROPIC_FEDERATION_RULE_ID"):
        return True
    return any((Path.home() / p).exists() for p in (".config/anthropic", "AppData/Roaming/anthropic"))


def setup_problem() -> str:
    """Why the configured model cannot be used right now ('' when ready). Shown as a banner."""
    provider = settings.APPRAISAL.get("PROVIDER")
    if provider == "ollama":
        from . import llm_ollama
        return llm_ollama.setup_problem()
    if provider == "openai":
        from . import llm_openai
        return llm_openai.setup_problem()
    if credentials_configured():
        return ""
    return ("No Claude API credentials were detected, so publications cannot be analysed yet. Add ANTHROPIC_API_KEY "
            "to the .env file in the project folder (or run `ant auth login`) and restart the server.")


def _get_client():
    global _client
    with _lock:
        if _client is None:
            _client = anthropic.Anthropic()  # resolves ANTHROPIC_API_KEY / `ant auth login` profile
        return _client


def _stream(kwargs: dict, use_fallback: bool):
    client = _get_client()
    if use_fallback:
        manager = client.beta.messages.stream(betas=[FALLBACK_BETA], fallbacks="default", **kwargs)
    else:
        manager = client.messages.stream(**kwargs)
    with manager as stream:
        return stream.get_final_message()


def call_json(*, task: str, system: str, content: list, schema: dict, effort: str | None = None,
              max_tokens: int = 32000) -> tuple[dict, dict]:
    """Run one request constrained to ``schema``. Returns (parsed JSON, usage dict)."""
    global _fallback_unavailable
    if anthropic is None:
        raise LLMError("The Claude provider needs the 'anthropic' package. Run `pip install anthropic`, "
                       "or set LLM_PROVIDER=ollama in the .env file.")
    cfg = settings.APPRAISAL
    kwargs = dict(
        model=cfg["MODEL"],
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": content}],
        thinking={"type": "adaptive"},
        output_config={"effort": effort or cfg["EFFORT"], "format": {"type": "json_schema", "schema": schema}},
    )
    use_fallback = cfg["REFUSAL_FALLBACK"] != "off" and not _fallback_unavailable
    try:
        try:
            message = _stream(kwargs, use_fallback)
        except anthropic.BadRequestError as exc:
            text = str(exc).lower()
            if use_fallback and ("fallback" in text or "beta" in text):
                log.warning("Refusal fallback rejected by the API (%s); continuing without it.", exc)
                _fallback_unavailable = True
                message = _stream(kwargs, False)
            else:
                raise
    except anthropic.AuthenticationError as exc:
        raise LLMError("Claude API authentication failed. Check ANTHROPIC_API_KEY in the .env file "
                       "(or sign in with `ant auth login`) and restart the server.") from exc
    except anthropic.PermissionDeniedError as exc:
        raise LLMError(f"The Claude API key is not permitted to use model '{cfg['MODEL']}': {exc.message}") from exc
    except anthropic.NotFoundError as exc:
        raise LLMError(f"Model '{cfg['MODEL']}' was not found. Check APPRAISAL_MODEL.") from exc
    except anthropic.RateLimitError as exc:
        raise LLMError("The Claude API rate limit was reached. Wait a moment and retry.") from exc
    except anthropic.BadRequestError as exc:
        raise LLMError(f"The Claude API rejected the request ({task}): {exc.message}") from exc
    except anthropic.APIStatusError as exc:
        raise LLMError(f"Claude API error {exc.status_code} during {task}: {exc.message}") from exc
    except anthropic.APIConnectionError as exc:
        raise LLMError("Could not reach the Claude API. Check the network connection and retry.") from exc
    except Exception as exc:
        if "auth" in str(exc).lower() or "api_key" in str(exc).lower() or "credential" in str(exc).lower():
            raise LLMError("Claude API credentials are not configured. Add ANTHROPIC_API_KEY to the .env file "
                           "(or sign in with `ant auth login`) and restart the server.") from exc
        raise

    if message.stop_reason == "refusal":
        raise LLMError(f"The model declined to process this publication during {task}. "
                       "No assessment was generated for this step.")
    if message.stop_reason == "max_tokens":
        raise LLMError(f"The model's answer for {task} was cut off before completion. Retry this step.")
    text = next((b.text for b in message.content if b.type == "text"), "")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LLMError(f"The model returned malformed output for {task}. Retry this step.") from exc
    u = message.usage
    usage = {
        "calls": 1,
        "input_tokens": getattr(u, "input_tokens", 0) or 0,
        "output_tokens": getattr(u, "output_tokens", 0) or 0,
        "cache_read_input_tokens": getattr(u, "cache_read_input_tokens", 0) or 0,
        "cache_creation_input_tokens": getattr(u, "cache_creation_input_tokens", 0) or 0,
    }
    log.info("LLM %s: %s", task, usage)
    return data, usage


def backend():
    """The configured structured-call function (swappable for tests)."""
    return import_string(settings.APPRAISAL["LLM_BACKEND"])
