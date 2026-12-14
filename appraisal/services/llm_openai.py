"""Structured (JSON-schema) calls to the OpenAI Responses API.

Same contract as ``llm.call_json``. The publication text (and, when
APPRAISAL_ATTACH_PDF is on, the PDF itself) is sent to OpenAI. The shared
document prefix comes first in every request so OpenAI's automatic prompt
caching can reuse it across the calls of one appraisal.
"""
from __future__ import annotations

import json
import logging
import os
import threading

from django.conf import settings

from .llm import LLMError

try:
    import openai
except ImportError:  # pragma: no cover - reported by setup_problem()
    openai = None

log = logging.getLogger("appraisal.llm")
_lock = threading.Lock()
_client = None
_no_reasoning = set()   # models that rejected the reasoning parameter


def setup_problem() -> str:
    """Why the model cannot be used right now ('' when ready). Shown as a banner."""
    if openai is None:
        return ("The OpenAI provider needs the 'openai' package. Run `pip install -r requirements.txt` "
                "and restart the server.")
    if not os.environ.get("OPENAI_API_KEY"):
        return ("No OpenAI API key was found, so publications cannot be analysed yet. Add OPENAI_API_KEY=… to the "
                ".env file in the project folder and restart the server.")
    return ""


def _get_client():
    global _client
    with _lock:
        if _client is None:
            cfg = settings.APPRAISAL
            _client = openai.OpenAI(base_url=cfg["OPENAI_BASE_URL"] or None, timeout=cfg["OPENAI_TIMEOUT"],
                                    max_retries=3)  # reads OPENAI_API_KEY from the environment
        return _client


def _input(content: list) -> list:
    parts = []
    for block in content:
        if block.get("type") == "document":
            parts.append({"type": "input_file", "filename": "publication.pdf",
                          "file_data": "data:application/pdf;base64," + block["source"]["data"]})
        elif block.get("type") == "text":
            parts.append({"type": "input_text", "text": block["text"]})
    return [{"role": "user", "content": parts}]


def _effort(effort: str) -> str:
    # The application's levels match OpenAI's names; a model that does not offer
    # a level returns an error, which is reported to the user.
    return effort if effort in ("minimal", "low", "medium", "high", "xhigh", "max") else "high"


def call_json(*, task: str, system: str, content: list, schema: dict, effort: str | None = None,
              max_tokens: int = 32000) -> tuple[dict, dict]:
    """Run one request constrained to ``schema``. Returns (parsed JSON, usage dict)."""
    if openai is None:
        raise LLMError(setup_problem())
    cfg = settings.APPRAISAL
    model = cfg["MODEL"]
    kwargs = dict(
        model=model,
        instructions=system,
        input=_input(content),
        text={"format": {"type": "json_schema", "name": "appraisal_result", "schema": schema, "strict": True}},
        max_output_tokens=max_tokens,
        store=False,
    )
    if model not in _no_reasoning:
        kwargs["reasoning"] = {"effort": _effort(effort or cfg["EFFORT"])}
    try:
        while True:
            try:
                response = _get_client().responses.create(**kwargs)
                break
            except openai.BadRequestError as exc:
                if "reasoning" not in kwargs or "reasoning" not in str(exc).lower():
                    raise
                # The model rejects this effort level, or reasoning settings altogether:
                # step down to 'high', then drop the setting.
                if kwargs["reasoning"]["effort"] != "high":
                    log.warning("Model %s rejected reasoning effort %s; using 'high'.",
                                model, kwargs["reasoning"]["effort"])
                    kwargs["reasoning"] = {"effort": "high"}
                else:
                    log.warning("Model %s does not accept reasoning settings; continuing without them.", model)
                    _no_reasoning.add(model)
                    kwargs.pop("reasoning")
    except openai.AuthenticationError as exc:
        raise LLMError("OpenAI rejected the API key. Check OPENAI_API_KEY in the .env file and restart "
                       "the server.") from exc
    except openai.PermissionDeniedError as exc:
        raise LLMError(f"The OpenAI API key is not permitted to use model '{model}': {exc.message}") from exc
    except openai.NotFoundError as exc:
        raise LLMError(f"OpenAI model '{model}' was not found or is not available to this account. "
                       "Check OPENAI_MODEL in the .env file.") from exc
    except openai.RateLimitError as exc:
        if "quota" in str(exc).lower() or "billing" in str(exc).lower():
            raise LLMError("The OpenAI account has no remaining credit or has reached its spending limit. "
                           "Check billing in the OpenAI dashboard, then retry.") from exc
        raise LLMError("The OpenAI rate limit was reached. Wait a minute and retry.") from exc
    except openai.BadRequestError as exc:
        raise LLMError(f"OpenAI rejected the request ({task}): {exc.message}") from exc
    except openai.APITimeoutError as exc:
        raise LLMError(f"OpenAI did not answer within {cfg['OPENAI_TIMEOUT']} seconds during {task}. "
                       "Retry this step.") from exc
    except openai.APIConnectionError as exc:
        raise LLMError("Could not reach the OpenAI API. Check the network connection and retry.") from exc
    except openai.APIStatusError as exc:
        raise LLMError(f"OpenAI error {exc.status_code} during {task}: {exc.message}") from exc

    for item in response.output or []:
        for part in getattr(item, "content", None) or []:
            if getattr(part, "type", "") == "refusal":
                raise LLMError(f"The model declined to process this publication during {task}. "
                               "No assessment was generated for this step.")
    if response.status == "incomplete":
        reason = getattr(response.incomplete_details, "reason", "") or "unknown"
        if reason == "max_output_tokens":
            raise LLMError(f"The model's answer for {task} was cut off before completion. Retry this step.")
        raise LLMError(f"OpenAI stopped the answer for {task} before completion ({reason}). Retry this step.")
    if response.status == "failed":
        message = getattr(response.error, "message", "") if response.error else ""
        raise LLMError(f"OpenAI could not complete {task}. {message}".strip())
    try:
        data = json.loads(response.output_text)
    except (json.JSONDecodeError, TypeError) as exc:
        raise LLMError(f"The model returned malformed output for {task}. Retry this step.") from exc
    if not isinstance(data, dict):
        raise LLMError(f"The model returned malformed output for {task}. Retry this step.")

    u = response.usage
    cached = getattr(getattr(u, "input_tokens_details", None), "cached_tokens", 0) or 0 if u else 0
    total_in = (getattr(u, "input_tokens", 0) or 0) if u else 0
    usage = {"calls": 1, "input_tokens": total_in - cached, "output_tokens": (getattr(u, "output_tokens", 0) or 0) if u else 0,
             "cache_read_input_tokens": cached, "cache_creation_input_tokens": 0}
    log.info("OpenAI %s (%s): %s", task, model, usage)
    return data, usage
