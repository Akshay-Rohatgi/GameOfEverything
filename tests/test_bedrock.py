"""Unit tests for goe/bedrock.py — all mocked, no real API calls."""

from unittest.mock import MagicMock, patch
import pytest


def _make_response(text: str) -> dict:
    return {"output": {"message": {"content": [{"text": text}]}}}


class TestRegionPrefix:
    def test_no_prefix_gets_us(self):
        from goe.bedrock import _ensure_region_prefix
        assert _ensure_region_prefix("anthropic.claude-sonnet-4-6") == "us.anthropic.claude-sonnet-4-6"

    def test_us_prefix_unchanged(self):
        from goe.bedrock import _ensure_region_prefix
        assert _ensure_region_prefix("us.anthropic.claude-sonnet-4-6") == "us.anthropic.claude-sonnet-4-6"

    def test_eu_prefix_unchanged(self):
        from goe.bedrock import _ensure_region_prefix
        assert _ensure_region_prefix("eu.anthropic.claude-opus-4") == "eu.anthropic.claude-opus-4"

    @pytest.mark.parametrize("prefix", ["global", "apac", "au", "jp", "ca"])
    def test_other_inference_profiles_unchanged(self, prefix):
        from goe.bedrock import _ensure_region_prefix
        model = f"{prefix}.anthropic.claude-sonnet-5-5"
        assert _ensure_region_prefix(model) == model

    def test_inference_profile_arn_unchanged(self):
        from goe.bedrock import _ensure_region_prefix
        model = "arn:aws:bedrock:us-east-1:123456789012:inference-profile/us.anthropic.claude-sonnet-5-5"
        assert _ensure_region_prefix(model) == model


class TestCall:
    def test_returns_text(self):
        from goe.bedrock import call
        mock_client = MagicMock()
        mock_client.converse.return_value = _make_response("hello world")

        with patch("boto3.client", return_value=mock_client):
            result = call(
                model_id="anthropic.claude-sonnet-4-6",
                system="You are helpful.",
                messages=[{"role": "user", "content": "hi"}],
            )

        assert result == "hello world"

    def test_message_format(self):
        """Messages are converted to Bedrock converse format."""
        from goe.bedrock import call
        mock_client = MagicMock()
        mock_client.converse.return_value = _make_response("ok")

        with patch("boto3.client", return_value=mock_client):
            call(
                model_id="anthropic.claude-sonnet-4-6",
                system="sys",
                messages=[
                    {"role": "user", "content": "question"},
                    {"role": "assistant", "content": "answer"},
                ],
            )

        _, kwargs = mock_client.converse.call_args
        assert kwargs["messages"] == [
            {"role": "user", "content": [{"text": "question"}]},
            {"role": "assistant", "content": [{"text": "answer"}]},
        ]
        assert kwargs["system"] == [{"text": "sys"}]

    def test_region_prefix_applied(self):
        from goe.bedrock import call
        mock_client = MagicMock()
        mock_client.converse.return_value = _make_response("ok")

        with patch("boto3.client", return_value=mock_client):
            call(
                model_id="anthropic.claude-sonnet-4-6",
                system="s",
                messages=[{"role": "user", "content": "x"}],
            )

        _, kwargs = mock_client.converse.call_args
        assert kwargs["modelId"].startswith("us.")

    def test_inference_config(self):
        from goe.bedrock import call
        mock_client = MagicMock()
        mock_client.converse.return_value = _make_response("ok")

        with patch("boto3.client", return_value=mock_client):
            call(
                model_id="anthropic.claude-sonnet-4-6",
                system="s",
                messages=[{"role": "user", "content": "x"}],
                max_tokens=1024,
                temperature=0.5,
            )

        _, kwargs = mock_client.converse.call_args
        assert kwargs["inferenceConfig"]["maxTokens"] == 1024
        assert kwargs["inferenceConfig"]["temperature"] == 0.5

    def test_api_error_raises_bedrock_error(self):
        from goe.bedrock import call, BedrockError
        mock_client = MagicMock()
        mock_client.converse.side_effect = RuntimeError("connection refused")

        with patch("boto3.client", return_value=mock_client):
            with pytest.raises(BedrockError, match="connection refused"):
                call("model", "sys", [{"role": "user", "content": "x"}])

    def test_bad_response_shape_raises_bedrock_error(self):
        from goe.bedrock import call, BedrockError
        mock_client = MagicMock()
        mock_client.converse.return_value = {"unexpected": "shape"}

        with patch("boto3.client", return_value=mock_client):
            with pytest.raises(BedrockError, match="Unexpected Bedrock response shape"):
                call("model", "sys", [{"role": "user", "content": "x"}])

    def test_content_filtered_response_raises_a_clear_error(self):
        from goe.bedrock import BedrockError, ContentFilteredError, call
        mock_client = MagicMock()
        mock_client.converse.return_value = {
            "ResponseMetadata": {"RequestId": "req-123"},
            "output": {"message": {"role": "assistant", "content": []}},
            "stopReason": "content_filtered",
            "usage": {"inputTokens": 0, "outputTokens": 0},
        }

        with patch("boto3.client", return_value=mock_client):
            with pytest.raises(ContentFilteredError) as raised:
                call("us.anthropic.claude-sonnet-5-5", "sys",
                     [{"role": "user", "content": "x"}], caller="architect")
        error = raised.value
        assert isinstance(error, BedrockError)  # existing handlers still catch it
        assert (error.caller, error.request_id) == ("architect", "req-123")
        assert "declined the architect request" in str(error)
        assert "content_filtered" in str(error) and "req-123" in str(error)
        assert "Unexpected Bedrock response shape" not in str(error)

    @pytest.mark.parametrize("family", ["sonnet", "opus", "haiku"])
    @pytest.mark.parametrize("prefix", ["", "us.", "global."])
    def test_claude_55_request_omits_temperature_and_budgets_reasoning(self, family, prefix):
        from goe.bedrock import call
        model = f"anthropic.claude-{family}-5-5"
        mock_client = MagicMock()
        mock_client.converse.return_value = _make_response("ok")

        with patch("boto3.client", return_value=mock_client):
            assert call(prefix + model, "sys", [{"role": "user", "content": "hi"}]) == "ok"

        kwargs = mock_client.converse.call_args.kwargs
        assert kwargs["modelId"] == (prefix or "us.") + model
        assert kwargs["inferenceConfig"] == {"maxTokens": 16384}

    def test_claude_55_respects_explicit_output_limit(self):
        from goe.bedrock import call
        mock_client = MagicMock()
        mock_client.converse.return_value = _make_response("ok")

        with patch("boto3.client", return_value=mock_client):
            call("us.anthropic.claude-sonnet-5-5", "sys",
                 [{"role": "user", "content": "hi"}], max_tokens=1024, temperature=0.5)

        assert mock_client.converse.call_args.kwargs["inferenceConfig"] == {"maxTokens": 1024}

    def test_legacy_default_output_limit_is_preserved(self):
        from goe.bedrock import call
        mock_client = MagicMock()
        mock_client.converse.return_value = _make_response("ok")

        with patch("boto3.client", return_value=mock_client):
            call("us.anthropic.claude-sonnet-4-6", "sys",
                 [{"role": "user", "content": "hi"}])

        assert mock_client.converse.call_args.kwargs["inferenceConfig"] == {
            "maxTokens": 4096, "temperature": 1.0,
        }

    def test_reasoning_blocks_are_skipped_and_all_answer_text_is_returned(self):
        from goe.bedrock import call
        mock_client = MagicMock()
        mock_client.converse.return_value = {
            "output": {"message": {"content": [
                {"reasoningContent": {"reasoningText": {"text": "private reasoning", "signature": "sig"}}},
                {"text": '{"result":'},
                {"text": '"ok"}'},
            ]}},
        }

        with patch("boto3.client", return_value=mock_client):
            result = call("us.anthropic.claude-sonnet-5-5", "sys",
                          [{"role": "user", "content": "hi"}])

        assert result == '{"result":"ok"}'

    @pytest.mark.parametrize("content", [
        [],
        [{"reasoningContent": {"redactedContent": b"reasoning"}}],
    ])
    def test_response_without_answer_text_raises_bedrock_error(self, content):
        from goe.bedrock import call, BedrockError
        mock_client = MagicMock()
        mock_client.converse.return_value = {"output": {"message": {"content": content}}}

        with patch("boto3.client", return_value=mock_client):
            with pytest.raises(BedrockError, match="Unexpected Bedrock response shape"):
                call("us.anthropic.claude-sonnet-5-5", "sys",
                     [{"role": "user", "content": "hi"}])


def test_client_cache_reuses_one_factory_and_keeps_factories_distinct():
    from goe.bedrock import _get_client

    first, second = MagicMock(), MagicMock()
    with patch("boto3.client", return_value=first) as factory:
        assert _get_client("us-east-1", None, None) is first
        assert _get_client("us-east-1", None, None) is first
        factory.assert_called_once()

    with patch("boto3.client", return_value=second) as factory:
        assert _get_client("us-east-1", None, None) is second
        factory.assert_called_once()
