"""goe scenario CLI: atom listing and Bedrock failures. No Docker, no models."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

FIXTURE = Path(__file__).parent / "fixtures/scenarios/atom_sqli_ssh_sudo.yaml"


def run_cli(monkeypatch, *args):
    from goe.flow.__main__ import main

    monkeypatch.setattr(sys, "argv", ["goe", "scenario", *args])
    main()


def test_atoms_lists_converted_atoms_and_what_they_yield(monkeypatch, capsys):
    run_cli(monkeypatch, "atoms")
    out = capsys.readouterr().out
    assert out.startswith("Atoms with a loot contract (17):")
    sudo = next(line for line in out.splitlines() if line.strip().startswith("sudoers_no_passwd"))
    assert "root_via_sudo: capability/root_execution as root" in sudo
    assert "needs: ssh_access as <username>" in sudo
    assert "when: allowed_command in ['ALL']" in sudo
    sqli = next(line for line in out.splitlines() if line.strip().startswith("sqli_union"))
    assert " web " in sqli and "needs: network reach" in sqli
    total = len(list((Path(__file__).parent.parent / "atoms").rglob("*.md")))
    assert f"Without a contract ({total - 17}):" in out and "xss_stored" in out


def test_content_filtered_build_exits_cleanly_without_a_traceback(monkeypatch, capsys, tmp_path):
    import goe.scenario.package as package
    from goe.bedrock import ContentFilteredError

    def refuse(*args, **kwargs):
        raise ContentFilteredError("us.anthropic.claude-sonnet-5-5", "architect", "req-1")

    monkeypatch.setattr(package, "run_scenario", refuse)
    with pytest.raises(SystemExit) as raised:
        run_cli(monkeypatch, "run", str(FIXTURE), "--output", str(tmp_path / "out"))
    assert raised.value.code == 2
    err = capsys.readouterr().err
    assert err.startswith("scenario error: building an atom component failed: ")
    assert "content_filtered" in err and "req-1" in err
    assert "Traceback" not in err
