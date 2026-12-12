"""Model routing and user overrides, without AWS calls."""

import pytest

from goe.config import GoEConfig


def test_model_defaults_and_example_agree(tmp_path, monkeypatch):
    import tomllib
    from pathlib import Path

    roles = [
        "planner", "architect", "developer", "developer_review", "attacker",
        "attacker_review", "diagnostician", "chain_attacker", "os_planner", "eval_judge",
    ]
    monkeypatch.delenv("GOE_DEFAULT_MODEL", raising=False)
    for role in roles:
        monkeypatch.delenv(f"GOE_MODEL_{role.upper()}", raising=False)
    config = GoEConfig(config_path=tmp_path / "missing.toml")
    example = tomllib.loads((Path(__file__).parents[1] / "goe.toml.example").read_text())

    assert config.default_model == example["models"]["default"] == "us.anthropic.claude-sonnet-5-5"
    for role in roles:
        expected = ("us.anthropic.claude-haiku-5-5" if role in {"os_planner", "eval_judge"}
                    else config.default_model)
        assert config.model_for(role) == expected


def test_model_configuration_and_environment_precedence(tmp_path, monkeypatch):
    roles = ["architect", "developer", "os_planner", "eval_judge"]
    monkeypatch.delenv("GOE_DEFAULT_MODEL", raising=False)
    for role in roles:
        monkeypatch.delenv(f"GOE_MODEL_{role.upper()}", raising=False)
    path = tmp_path / "goe.toml"
    path.write_text(
        '[models]\ndefault = "us.anthropic.claude-sonnet-4-6"\n'
        '[models.v2_overrides]\narchitect = "us.anthropic.claude-opus-5-5"\n'
        'os_planner = "eu.anthropic.claude-haiku-5-5"\n'
        'eval_judge = "global.anthropic.claude-haiku-5-5"\n'
    )
    config = GoEConfig(config_path=path)
    assert config.model_for("architect") == "us.anthropic.claude-opus-5-5"
    assert config.model_for("os_planner") == "eu.anthropic.claude-haiku-5-5"
    assert config.model_for("eval_judge") == "global.anthropic.claude-haiku-5-5"
    assert config.model_for("developer") == "us.anthropic.claude-sonnet-4-6"

    monkeypatch.setenv("GOE_DEFAULT_MODEL", "global.anthropic.claude-sonnet-5-5")
    assert config.model_for("developer") == "global.anthropic.claude-sonnet-5-5"
    for role in roles:
        monkeypatch.setenv(f"GOE_MODEL_{role.upper()}", "us.anthropic.claude-opus-5-5")
        assert config.model_for(role) == "us.anthropic.claude-opus-5-5"


@pytest.mark.parametrize("explicit_model", [None, "us.anthropic.claude-opus-5-5"])
def test_eval_judge_respects_configured_and_explicit_model(tmp_path, monkeypatch, explicit_model):
    from pathlib import Path
    from unittest.mock import patch

    from goe.eval.llm_judge import judge_graph_quality
    from goe.graph.models import EntityGraph

    monkeypatch.setenv("GOE_MODEL_EVAL_JUDGE", "eu.anthropic.claude-haiku-5-5")
    config = GoEConfig(config_path=tmp_path / "missing.toml")
    graph = EntityGraph.from_yaml(Path(__file__).parent / "fixtures/graphs/valid_2entity_chain.yaml")
    with patch.object(GoEConfig, "get", return_value=config), patch(
        "goe.bedrock.call", return_value='{"overall_quality": "good"}'
    ) as call:
        result = judge_graph_quality(graph, "SQL injection to SSH", model=explicit_model)

    assert result == {"overall_quality": "good"}
    assert call.call_args.kwargs["model_id"] == (explicit_model or "eu.anthropic.claude-haiku-5-5")
