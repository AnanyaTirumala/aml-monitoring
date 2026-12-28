"""Connection to the model server.

Uses the OpenAI-compatible chat API, which vLLM, Ollama and most hosted
services provide, so switching models is a settings change, not a code change.
There is no fallback: if the server cannot be reached, the case goes to a
person with a warning.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass

from . import config


class LLMError(Exception):
    """Base class for model problems."""


class LLMUnavailable(LLMError):
    """Server unreachable, timed out or returned an error."""


class LLMBadOutput(LLMError):
    """The model answered, but not with valid JSON. Keeps the answer so it can be saved."""

    def __init__(self, message: str, raw: str | None = None, seconds: float | None = None,
                 prompt_tokens: int | None = None, completion_tokens: int | None = None):
        super().__init__(message)
        self.raw, self.seconds = raw, seconds
        self.prompt_tokens, self.completion_tokens = prompt_tokens, completion_tokens


@dataclass
class LLMResult:
    data: dict
    model: str
    seconds: float
    prompt_tokens: int | None
    completion_tokens: int | None
    raw: str


def _extract_json(text: str) -> dict:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.S)
    if fenced:
        text = fenced.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise LLMBadOutput("No JSON object in the model's answer")
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError as e:
        raise LLMBadOutput(f"Invalid JSON from the model: {e}") from e


def chat_json(system: str, user: str, model: str, base_url: str) -> LLMResult:
    from openai import OpenAI, APIConnectionError, APIStatusError, APITimeoutError

    client = OpenAI(base_url=base_url, api_key=config.LLM_API_KEY,
                    timeout=config.LLM_TIMEOUT, max_retries=1)
    extra = {"chat_template_kwargs": {"enable_thinking": False}} if config.LLM_DISABLE_THINKING else None
    started = time.time()
    try:
        resp = client.chat.completions.create(
            model=model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=0,
            max_tokens=config.LLM_MAX_TOKENS,
            response_format={"type": "json_object"},
            extra_body=extra,
        )
    except (APIConnectionError, APITimeoutError) as e:
        raise LLMUnavailable(f"Cannot reach the model server at {base_url}: {e}") from e
    except APIStatusError as e:
        raise LLMUnavailable(f"Model server error {e.status_code}: {e.message}") from e
    text = resp.choices[0].message.content or ""
    usage = getattr(resp, "usage", None)
    seconds = time.time() - started
    tokens = getattr(usage, "prompt_tokens", None), getattr(usage, "completion_tokens", None)
    try:
        if resp.choices[0].finish_reason == "length":
            raise LLMBadOutput(f"The answer was cut off at {config.LLM_MAX_TOKENS} tokens. "
                               "Write fewer, shorter claims and cite fewer IDs")
        data = _extract_json(text)
    except LLMBadOutput as e:
        raise LLMBadOutput(str(e), text, seconds, *tokens) from e
    return LLMResult(data, model, seconds, *tokens, text)
