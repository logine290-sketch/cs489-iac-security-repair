"""Amazon Bedrock access. Both approaches use this module, so the model, the
temperature and the token limit are identical for the baseline and the agent."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from functools import lru_cache

import boto3
from botocore.config import Config

from . import config


@dataclass
class Usage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0


@lru_cache(maxsize=1)
def _client():
    return boto3.client(
        "bedrock-runtime",
        region_name=config.REGION,
        config=Config(retries={"max_attempts": 12, "mode": "adaptive"}, read_timeout=120),
    )


def converse(system: str, messages: list[dict], usage: Usage, tools: list[dict] | None = None) -> dict:
    """One model call. Returns the assistant message and adds to `usage`."""
    request = {
        "modelId": config.MODEL_ID,
        "system": [{"text": system}],
        "messages": messages,
        "inferenceConfig": {"maxTokens": config.MAX_TOKENS, "temperature": config.TEMPERATURE},
    }
    if tools:
        request["toolConfig"] = {"tools": tools}
    started = time.monotonic()
    response = _client().converse(**request)
    usage.seconds += time.monotonic() - started
    usage.calls += 1
    usage.input_tokens += response["usage"]["inputTokens"]
    usage.output_tokens += response["usage"]["outputTokens"]
    return response["output"]["message"]


def text_of(message: dict) -> str:
    return "\n".join(part["text"] for part in message.get("content", []) if "text" in part)


_FENCE = re.compile(r"```[a-zA-Z]*[ \t]*\r?\n(.*?)```", re.S)


def extract_code(answer: str) -> str:
    """Take the Terraform code out of an answer, with or without a code fence."""
    fenced = _FENCE.findall(answer)
    return (max(fenced, key=len) if fenced else answer).strip()
