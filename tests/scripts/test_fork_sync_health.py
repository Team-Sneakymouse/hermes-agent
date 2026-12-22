"""Fork CI's sync-aware health and ty gate (.github/scripts/fork_sync_health.py): which findings
block a change that brings in an upstream release, and which tags count as that release."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_PATH = _REPO / ".github" / "scripts" / "fork_sync_health.py"
_spec = importlib.util.spec_from_file_location("fork_sync_health", _PATH)
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)


def _finding(path, rule="BLE001", scope="f", *, line=1, blocking=True, allowed_reason=None):
    return {"path": path, "rule": rule, "scope": scope, "line": line, "detail": "d",
            "blocking": blocking, "allowed_reason": allowed_reason}


def test_only_findings_new_against_both_sides_block():
    upstream_import = _finding("plugins/platforms/telegram/standalone.py")  # new vs fork main only
    fork_debt = _finding("plugins/platforms/discord/adapter.py", "CC", "_handle_message")  # vs release only
    regression = _finding("gateway/session.py", scope="resolve", line=10)  # both

    ours = gate.blocking_in_both(
        [upstream_import, regression],
        [fork_debt, _finding("gateway/session.py", scope="resolve", line=12)],
    )

    assert ours == [regression]


def test_allowed_or_advisory_findings_never_block():
    allowed = _finding("a.py", allowed_reason="reviewed")
    advisory = _finding("b.py", blocking=False)

    assert gate.blocking_in_both([allowed, advisory], [_finding("a.py"), _finding("b.py")]) == []


def test_only_plain_version_tags_are_releases_at_their_peeled_commit():
    listing = "\n".join([
        "aaa\trefs/tags/v0.23.1",
        "bbb\trefs/tags/v0.23.10",
        "ccc\trefs/tags/v0.23.10^{}",
        "ddd\trefs/tags/v0.23.3+canary.20261120T064609Z",
        "eee\trefs/tags/rc.4-v0.23.3",
        "fff\trefs/tags/abandoned-rc.1-v0.23.2",
        "ggg\trefs/tags/v0.9.1.1",
        "hhh\trefs/tags/v2026.9.24",
    ])

    assert gate.stable_releases(listing) == {"v0.23.1": "aaa", "v0.23.10": "ccc", "v2026.9.24": "hhh"}


def _ty_report(tmp_path, errors):
    """The stderr of upstream's real gate for *errors* (path, line, message) new against its base."""
    (tmp_path / "none.json").write_text("[]", encoding="utf-8")
    (tmp_path / "head.json").write_text(json.dumps([
        {"check_name": "invalid-assignment", "severity": "major", "description": message,
         "location": {"path": path, "positions": {"begin": {"line": line}}}}
        for path, line, message in errors]), encoding="utf-8")
    none, head = str(tmp_path / "none.json"), str(tmp_path / "head.json")
    run = subprocess.run(
        [sys.executable, str(_REPO / "scripts" / "lint_diff.py"), "--base-ruff", none, "--head-ruff", none,
         "--base-ty", none, "--head-ty", head, "--fail-on-new-ty", "--output", str(tmp_path / "summary.md")],
        capture_output=True, text=True, encoding="utf-8", check=False, timeout=60)
    assert run.returncode == (1 if errors else 0), run.stderr
    return run.stderr


def test_a_sync_blocks_only_on_type_errors_new_against_both_sides(tmp_path, monkeypatch, capsys):
    upstream = ("agent/theirs.py", 3, "arrived with the release")
    fork_debt = ("plugins/ours.py", 7, "already on fork main")
    ours = ("gateway/session.py", 9, "Object of type `dict[str, Any]` is not: [assignable]")
    reports = {"main": _ty_report(tmp_path, [upstream, ours]), "release": _ty_report(tmp_path, [fork_debt, ours])}
    monkeypatch.setattr(gate, "incoming_release", lambda base: ("v9.9.9", "release"))
    monkeypatch.setattr(gate, "_run", lambda command, *args: reports[args[-1]])

    assert gate.main(["--base", "main", "--check", "ty"]) == 1
    out = capsys.readouterr().out
    assert "gateway/session.py:9: [invalid-assignment]" in out
    assert "theirs.py" not in out and "plugins/ours.py" not in out

    reports["release"] = _ty_report(tmp_path, [fork_debt])
    assert gate.main(["--base", "main", "--check", "ty"]) == 0


def test_a_second_error_on_a_line_with_an_inherited_one_still_blocks():
    line = "a.py:1: [invalid-assignment] same text"

    assert gate.ty_errors_in_both([line, line], [line]) == [line]


def test_an_unreadable_ty_report_does_not_pass(tmp_path):
    report = _ty_report(tmp_path, [("a.py", 1, "m")])

    with pytest.raises(SystemExit):
        gate.ty_errors(report.replace("a.py:1:", "a.py line 1"))
    with pytest.raises(SystemExit):
        gate.ty_errors("something else went wrong")
