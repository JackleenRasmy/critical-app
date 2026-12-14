"""Structured (JSON-schema) calls to a local Ollama server.

Same contract as ``llm.call_json``. The publication never leaves the machine
that runs Ollama. Ollama cannot read PDF attachments, so only the extracted
page text is sent.
"""
from __future__ import annotations

import json
import logging
import socket
import time
import urllib.error
import urllib.request

from django.conf import settings

from .llm import LLMError

log = logging.getLogger("appraisal.llm")
_status_cache = {"at": 0.0, "key": None, "problem": ""}
# Room kept free in the context window for the model's answer.
ANSWER_RESERVE = 1500


def _cfg() -> dict:
    return settings.APPRAISAL


def _url(path: str) -> str:
    return _cfg()["OLLAMA_URL"].rstrip("/") + path


def estimate_tokens(text: str) -> int:
    """Deliberately generous estimate; scientific text runs near 3.5 characters per token."""
    return int(len(text) / 3.5) + 1


def _same_model(installed: str, wanted: str) -> bool:
    return installed == wanted or installed == f"{wanted}:latest" or f"{installed}:latest" == wanted


def setup_problem() -> str:
    """Why the model cannot be used right now ('' when ready). Cached for a few seconds."""
    cfg = _cfg()
    key = (cfg["OLLAMA_URL"], cfg["MODEL"])
    now = time.monotonic()
    if _status_cache["key"] == key and now - _status_cache["at"] < 20:
        return _status_cache["problem"]
    try:
        with urllib.request.urlopen(_url("/api/tags"), timeout=2) as resp:
            names = [m.get("name", "") for m in json.load(resp).get("models", [])]
        if any(_same_model(n, cfg["MODEL"]) for n in names):
            problem = ""
        else:
            problem = (f"The Ollama model '{cfg['MODEL']}' is not installed, so publications cannot be analysed yet. "
                       f"Run `ollama pull {cfg['MODEL']}`, or set OLLAMA_MODEL in the .env file to an installed model"
                       + (f" ({', '.join(names)})." if names else "."))
    except (OSError, ValueError):
        problem = (f"The Ollama server at {cfg['OLLAMA_URL']} is not reachable, so publications cannot be analysed "
                   "yet. Start Ollama (or run `ollama serve`) and reload this page.")
    _status_cache.update(at=now, key=key, problem=problem)
    return problem


def _flatten(content: list) -> str:
    return "\n\n".join(b["text"] for b in content if b.get("type") == "text")


def call_json(*, task: str, system: str, content: list, schema: dict, effort: str | None = None,
              max_tokens: int = 32000) -> tuple[dict, dict]:
    """Run one request constrained to ``schema``. Returns (parsed JSON, usage dict)."""
    cfg = _cfg()
    model, num_ctx = cfg["MODEL"], cfg["OLLAMA_NUM_CTX"]
    user = _flatten(content) + "\n\nAnswer with one JSON object that follows the required schema and nothing else."
    needed = estimate_tokens(system) + estimate_tokens(user) + ANSWER_RESERVE
    if needed > num_ctx:
        raise LLMError(
            f"This publication is too long for the configured model context: about {needed:,} tokens are needed "
            f"and OLLAMA_NUM_CTX is {num_ctx:,}. Nothing was analysed, because the model would otherwise read only "
            f"part of the paper. Set OLLAMA_NUM_CTX to at least {needed:,} in the .env file (this needs more memory "
            "and a model that supports that context length), restart the server and retry.")
    body = {
        "model": model,
        "stream": True,
        "format": schema,
        "keep_alive": cfg["OLLAMA_KEEP_ALIVE"],
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "options": {"temperature": 0, "num_ctx": num_ctx,
                    "num_predict": min(max_tokens, cfg["OLLAMA_NUM_PREDICT"], max(256, num_ctx - needed + ANSWER_RESERVE))},
    }
    request = urllib.request.Request(_url("/api/chat"), data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")
    parts, final = [], {}
    try:
        with urllib.request.urlopen(request, timeout=cfg["OLLAMA_TIMEOUT"]) as resp:
            for line in resp:
                if not line.strip():
                    continue
                chunk = json.loads(line)
                if chunk.get("error"):
                    raise LLMError(f"Ollama reported an error during {task}: {chunk['error']}")
                parts.append((chunk.get("message") or {}).get("content", ""))
                if chunk.get("done"):
                    final = chunk
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = json.loads(exc.read().decode("utf-8", "replace")).get("error", "")
        except Exception:  # noqa: BLE001 - the body is only used for the message
            pass
        if exc.code == 404:
            raise LLMError(f"The Ollama model '{model}' is not installed. Run `ollama pull {model}` "
                           "or set OLLAMA_MODEL in the .env file, then retry.") from exc
        raise LLMError(f"Ollama error {exc.code} during {task}: {detail or exc.reason}") from exc
    except (socket.timeout, TimeoutError) as exc:
        raise LLMError(f"Ollama did not answer within {cfg['OLLAMA_TIMEOUT']} seconds during {task}. "
                       "The model may be too slow for this machine; retry, or raise OLLAMA_TIMEOUT.") from exc
    except urllib.error.URLError as exc:
        raise LLMError(f"Could not reach the Ollama server at {cfg['OLLAMA_URL']}. "
                       "Start Ollama and retry.") from exc
    except (ConnectionError, json.JSONDecodeError) as exc:
        raise LLMError(f"The connection to Ollama was interrupted during {task}. Retry this step.") from exc

    if not final:
        raise LLMError(f"Ollama ended the answer for {task} unexpectedly. Retry this step.")
    prompt_tokens = final.get("prompt_eval_count") or 0
    if prompt_tokens >= num_ctx - 4:
        raise LLMError(
            f"The publication did not fit in the model context (OLLAMA_NUM_CTX={num_ctx:,}) during {task}, so the "
            "model read only part of it and its answer was discarded. Increase OLLAMA_NUM_CTX in the .env file, "
            "restart the server and retry.")
    if final.get("done_reason") == "length":
        raise LLMError(f"The model's answer for {task} was cut off before completion. Retry this step, "
                       "or raise OLLAMA_NUM_PREDICT / OLLAMA_NUM_CTX.")
    try:
        data = json.loads("".join(parts))
    except json.JSONDecodeError as exc:
        raise LLMError(f"The model returned malformed output for {task}. Retry this step.") from exc
    if not isinstance(data, dict):
        raise LLMError(f"The model returned malformed output for {task}. Retry this step.")
    usage = {"calls": 1, "input_tokens": prompt_tokens, "output_tokens": final.get("eval_count") or 0,
             "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    log.info("Ollama %s (%s): %s in %.0fs", task, model, usage, (final.get("total_duration") or 0) / 1e9)
    return data, usage
