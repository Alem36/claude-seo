"""Gate contract of the JSON-LD hook, exercised in its production shape (innova-fork).

Every test runs ``node run-python-hook.js validate-schema.py`` with the
PostToolUse event JSON on stdin, exactly as a user ``settings.json`` wires it.
Calling validate-schema.py directly would not have caught the defects below:
each one lived in the hand-off between Claude Code, the launcher and Python.

1. The blocking reason must be on STDERR. On exit 2 Claude Code feeds stderr,
   not stdout, back to the model; the reason used to be printed on stdout, so
   the model was blocked without being told why.
2. Warnings must reach the model: exit 0 + additionalContext JSON, not exit 1
   with plain stdout that nobody reads.
3. A hook that cannot run (no script, no path, unsubstituted template, missing
   file) must say so with exit 1, never pass in silence with exit 0.
4. ``@type`` lists, IRI forms and nested nodes must not hide a retired type,
   and must not crash the validator into a non-blocking exit.
5. JSON that does not parse blocks, unless it carries template syntax.
6. Files the validator ignores must not start Python at all.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "hooks" / "run-python-hook.js"
HOOK = ROOT / "hooks" / "validate-schema.py"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(not NODE, reason="node is not available in this test environment")

CTX = '"@context":"https://schema.org"'


def _page(tmp_path: Path, body: str, name: str = "page.html") -> Path:
    target = tmp_path / name
    target.write_text(
        f'<html><head><script type="application/ld+json">{body}</script></head></html>',
        encoding="utf-8",
    )
    return target


def _event(target: Path | str) -> str:
    return json.dumps({"tool_name": "Write", "tool_input": {"file_path": str(target)}})


def _launch(stdin: str = "", argv: tuple[str, ...] = (str(HOOK),), env_overrides=None):
    env = os.environ.copy()
    env["CLAUDE_SEO_PYTHON"] = sys.executable
    env.update(env_overrides or {})
    return subprocess.run(
        [NODE, str(LAUNCHER), *argv],
        input=stdin,
        env=env,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )


# --- 1. the blocking reason reaches the model --------------------------------


def test_blocking_reason_is_on_stderr_not_stdout(tmp_path: Path) -> None:
    result = _launch(_event(_page(tmp_path, f'{{{CTX},"@type":"HowTo","name":"x"}}')))
    assert result.returncode == 2
    assert "HowTo" in result.stderr
    assert str(tmp_path) in result.stderr  # the model is told WHICH file
    assert result.stdout == ""


# --- 2. warnings reach the model without blocking -----------------------------


def test_warnings_exit_zero_with_additional_context(tmp_path: Path) -> None:
    result = _launch(_event(_page(tmp_path, '{"@type":"Organization","name":"x"}')))
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    assert "Missing @context" in payload["hookSpecificOutput"]["additionalContext"]


def test_clean_schema_is_silent(tmp_path: Path) -> None:
    result = _launch(_event(_page(tmp_path, f'{{{CTX},"@type":"Organization","name":"x"}}')))
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


# --- 3. a hook that cannot run says so ----------------------------------------


def test_missing_hook_script_argument_is_loud() -> None:
    result = _launch(argv=())
    assert result.returncode == 1
    assert "miswired" in result.stderr


@pytest.mark.parametrize("stdin", ["", "{}", '{"tool_input":{}}', "not json"])
def test_missing_file_path_is_loud(stdin: str) -> None:
    result = _launch(stdin)
    assert result.returncode == 1
    assert "no file path" in result.stderr


def test_unsubstituted_template_falls_back_to_stdin(tmp_path: Path) -> None:
    page = _page(tmp_path, f'{{{CTX},"@type":"HowTo","name":"x"}}')
    result = _launch(_event(page), argv=(str(HOOK), "${tool_input.file_path}"))
    assert result.returncode == 2
    assert "HowTo" in result.stderr


def test_unsubstituted_template_without_stdin_is_loud() -> None:
    result = _launch("", argv=(str(HOOK), "${tool_input.file_path}"))
    assert result.returncode == 1
    assert result.stderr


def test_missing_html_file_is_loud(tmp_path: Path) -> None:
    result = _launch(_event(tmp_path / "gone.html"))
    assert result.returncode == 1
    assert "file not found" in result.stderr


def test_python_direct_call_without_path_is_loud() -> None:
    result = subprocess.run(
        [sys.executable, str(HOOK)], input="", capture_output=True, encoding="utf-8", timeout=30
    )
    assert result.returncode == 1
    assert "no file path" in result.stderr


# --- 4. @type shapes cannot hide a retired type ------------------------------


@pytest.mark.parametrize(
    "type_value",
    ['["Article","HowTo"]', '"https://schema.org/HowTo"', '"schema:HowTo"', '"http://schema.org/ClaimReview"'],
)
def test_retired_type_in_any_type_form_blocks(tmp_path: Path, type_value: str) -> None:
    result = _launch(_event(_page(tmp_path, f'{{{CTX},"@type":{type_value},"name":"x"}}')))
    assert result.returncode == 2, result.stderr
    assert "Traceback" not in result.stderr


def test_type_list_of_valid_types_passes(tmp_path: Path) -> None:
    result = _launch(_event(_page(tmp_path, f'{{{CTX},"@type":["Organization","Brand"],"name":"x"}}')))
    assert (result.returncode, result.stderr) == (0, "")


def test_retired_type_nested_as_property_blocks(tmp_path: Path) -> None:
    body = f'{{{CTX},"@type":"WebPage","mainEntity":{{"@type":"HowTo","name":"x"}}}}'
    result = _launch(_event(_page(tmp_path, body)))
    assert result.returncode == 2
    assert "@type 'HowTo' is deprecated" in result.stderr


def test_retired_type_inside_graph_blocks(tmp_path: Path) -> None:
    body = f'{{{CTX},"@graph":[{{"@type":"Organization","name":"x"}},{{"@type":"ClaimReview"}}]}}'
    result = _launch(_event(_page(tmp_path, body)))
    assert result.returncode == 2
    assert "ClaimReview" in result.stderr


def test_word_replacement_is_not_a_placeholder(tmp_path: Path) -> None:
    body = f'{{{CTX},"@type":"Product","name":"Replacement blade","description":"replacement part"}}'
    result = _launch(_event(_page(tmp_path, body)))
    assert (result.returncode, result.stderr) == (0, "")


# --- 5. JSON that does not parse ----------------------------------------------


def test_invalid_json_in_html_blocks(tmp_path: Path) -> None:
    result = _launch(_event(_page(tmp_path, f'{{{CTX},"@type":"Organization","name":"x",}}')))
    assert result.returncode == 2
    assert "Invalid JSON" in result.stderr


def test_interpolated_template_value_warns_instead_of_blocking(tmp_path: Path) -> None:
    body = f'{{{CTX},"@type":"Product","price":<?php echo $price; ?>}}'
    result = _launch(_event(_page(tmp_path, body, name="product.php")))
    assert result.returncode == 0
    assert "not literal JSON" in json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]


def test_pathologically_nested_json_blocks_instead_of_crashing(tmp_path: Path) -> None:
    result = _launch(_event(_page(tmp_path, "[" * 100_000)))
    assert result.returncode == 2
    assert "Traceback" not in result.stderr


# --- 6. files the validator ignores never start Python -----------------------


def test_ignored_extension_exits_before_python(tmp_path: Path) -> None:
    # Python is made unreachable: a file that needs validation fails with
    # "could not find Python" (positive control), a Markdown file exits 0,
    # which proves the launcher never tried to start Python for it.
    no_python = {"CLAUDE_SEO_PYTHON": str(tmp_path / "no-python.exe"), "PATH": str(Path(NODE).parent)}
    page = _page(tmp_path, f'{{{CTX},"@type":"HowTo"}}')
    notes = tmp_path / "notes.md"
    notes.write_text("# notes", encoding="utf-8")

    control = _launch(_event(page), env_overrides=no_python)
    assert control.returncode == 1
    assert "could not find Python" in control.stderr

    skipped = _launch(_event(notes), env_overrides=no_python)
    assert (skipped.returncode, skipped.stderr) == (0, "")


def test_launcher_extension_list_matches_validator() -> None:
    spec = importlib.util.spec_from_file_location("validate_schema", HOOK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    launcher = LAUNCHER.read_text(encoding="utf-8")
    match = re.search(r'"validate-schema\.py":\s*\[([^\]]*)\]', launcher)
    assert match, "HOOK_EXTENSIONS entry for validate-schema.py not found"
    js_extensions = tuple(re.findall(r'"([^"]+)"', match.group(1)))
    assert js_extensions == module.VALID_EXTENSIONS
