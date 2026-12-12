"""Direct AWS Bedrock API client — no crewAI, no LiteLLM."""

from __future__ import annotations

import boto3
from botocore.config import Config

# Connect/read timeouts (seconds) and retry policy for every Bedrock call.
# Without an explicit read timeout, botocore blocks indefinitely when Bedrock
# stalls or throttles — that is what made the grader call hang forever. A
# bounded read timeout plus adaptive retries turns a stall into a raised
# BedrockError instead of a permanent hang.
_BEDROCK_CONFIG = Config(
    connect_timeout=10,
    read_timeout=120,
    retries={"max_attempts": 3, "mode": "adaptive"},
)

# Process-wide cache of bedrock-runtime clients, keyed by
# (region, access_key_id, secret_access_key, client_factory). boto3 clients are thread-safe
# for API calls, so reusing one across calls avoids re-resolving the botocore
# session and reloading service models on every LLM call. Distinct
# credentials/regions still get distinct clients.
_CLIENT_CACHE: dict[tuple, object] = {}

# Claude 5.5 rejects sampling parameters and uses adaptive thinking by default.
_CLAUDE_55_MODELS = (
    "anthropic.claude-sonnet-5-5",
    "anthropic.claude-opus-5-5",
    "anthropic.claude-haiku-5-5",
)


class BedrockError(Exception):
    pass


class ContentFilteredError(BedrockError):
    """The provider declined the request (``stopReason: content_filtered``).

    Not a transient failure: retrying the same request is not expected to help.
    """

    def __init__(self, model_id: str, caller: str | None, request_id: str | None):
        self.model_id = model_id
        self.caller = caller
        self.request_id = request_id
        super().__init__(
            f"Bedrock declined the {caller or 'model'} request to {model_id}: "
            f"stopReason=content_filtered (request id {request_id or 'unknown'}). "
            "No content was returned."
        )


def _get_client(region, akid, secret):
    """Return a cached bedrock-runtime client for the given credentials/region.

    Calls ``boto3.client`` exactly once per unique key; subsequent calls with
    the same key reuse the cached client.
    """
    # Include the boto3.client factory itself in the key. In normal
    # operation this is stable, so the client is created once and reused. Under
    # tests that patch ``boto3.client`` per-call, each patch installs a fresh
    # factory object, so the key differs and the (new) mock is still invoked —
    # the cache stays correct. Retaining the factory also prevents a later
    # factory from reusing its object ID and receiving a stale cached client.
    key = (region, akid, secret, boto3.client)
    client = _CLIENT_CACHE.get(key)
    if client is None:
        client = boto3.client(
            "bedrock-runtime",
            region_name=region,
            aws_access_key_id=akid,
            aws_secret_access_key=secret,
            config=_BEDROCK_CONFIG,
        )
        _CLIENT_CACHE[key] = client
    return client


def _ensure_region_prefix(model_id: str) -> str:
    """Prepend 'us.' inference profile prefix if the model ID lacks one."""
    if model_id.startswith(("us.", "eu.", "ap.", "apac.", "au.", "jp.", "ca.", "global.", "arn:")):
        return model_id
    return f"us.{model_id}"


def call(
    model_id: str,
    system: str,
    messages: list[dict],
    max_tokens: int | None = None,
    temperature: float = 1.0,
    caller: str = "",
) -> str:
    """Call a Bedrock model via the Converse API and return the assistant text.

    Args:
        model_id: Bedrock model ID (region prefix added automatically if missing).
        system: System prompt text.
        messages: List of {"role": "user"|"assistant", "content": str} dicts.
        max_tokens: Maximum output tokens, including reasoning. Defaults to
            16384 for Claude 5.5 and 4096 for other models.
        temperature: Sampling temperature; omitted for Claude 5.5, which rejects it.
        caller: Optional identifier for metrics (e.g., "architect", "planner.design_systems").

    Returns:
        The assistant's response text.

    Raises:
        BedrockError: On API error or unexpected response shape.
    """
    import time
    import uuid
    from goe.config import GoEConfig
    from goe.metrics import get_session, LLMCallRecord

    cfg = GoEConfig.get()
    model_id = _ensure_region_prefix(model_id)

    client = _get_client(
        cfg.aws_region,
        cfg.aws_access_key_id or None,
        cfg.aws_secret_access_key or None,
    )

    converse_messages = [
        {"role": m["role"], "content": [{"text": m["content"]}]}
        for m in messages
    ]

    claude_55 = any(model in model_id for model in _CLAUDE_55_MODELS)
    inference_config = {
        "maxTokens": max_tokens if max_tokens is not None else (16384 if claude_55 else 4096),
    }
    if not claude_55:
        inference_config["temperature"] = temperature

    t0 = time.time()
    try:
        response = client.converse(
            modelId=model_id,
            system=[{"text": system}],
            messages=converse_messages,
            inferenceConfig=inference_config,
        )
    except Exception as e:
        raise BedrockError(f"Bedrock converse call failed: {e}") from e
    latency_ms = (time.time() - t0) * 1000

    # Extract token usage
    usage = response.get("usage", {})
    input_tokens = usage.get("inputTokens", 0)
    output_tokens = usage.get("outputTokens", 0)

    if response.get("stopReason") == "content_filtered":
        raise ContentFilteredError(model_id, caller,
                                   response.get("ResponseMetadata", {}).get("RequestId"))

    # Extract response text first so it's available for transcript capture below
    try:
        text_blocks = [
            block["text"] for block in response["output"]["message"]["content"]
            if "text" in block
        ]
        if not text_blocks:
            raise KeyError("no text content")
        response_text = "".join(text_blocks)
    except (KeyError, IndexError, TypeError) as e:
        raise BedrockError(f"Unexpected Bedrock response shape: {response}") from e

    # Record metrics (and optionally full conversation) if a session is active
    session = get_session()
    if session:
        record = LLMCallRecord(
            call_id=str(uuid.uuid4()),
            timestamp=t0,
            caller=caller,
            model_id=model_id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            latency_ms=latency_ms,
        )
        session.record(record)
        # Capture full conversation when artifact collection is active
        if getattr(session, "transcripts", None) is not None:
            session.record_transcript(
                call_id=record.call_id,
                timestamp=t0,
                caller=caller,
                model_id=model_id,
                system=system,
                messages=messages,
                response=response_text,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            )

    return response_text
