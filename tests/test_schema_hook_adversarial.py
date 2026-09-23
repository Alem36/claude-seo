"""Regressions from the adversarial review of the JSON-LD gate (innova-fork).

Three independent hunters and a completeness critic attacked the gate through
the production launcher. Each case below reproduced against the regex-based
version; the markup is now read by the stdlib HTML tokenizer and the content
checks walk the whole document. Every relaxation (fewer false positives) is
paired with a positive control, so tightening a rule cannot silently turn the
gate off.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from html.parser import HTMLParser
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "hooks" / "run-python-hook.js"
HOOK = ROOT / "hooks" / "validate-schema.py"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(not NODE, reason="node is not available in this test environment")

HOWTO = '{"@context":"https://schema.org","@type":"HowTo","name":"x"}'
LD = '<script type="application/ld+json">'


def _file(tmp_path: Path, content: str | bytes, name: str = "page.html") -> Path:
    target = tmp_path / name
    if isinstance(content, bytes):
        target.write_bytes(content)
    else:
        target.write_text(content, encoding="utf-8")
    return target


def _launch(target: Path | str, argv_extra: tuple[str, ...] = (), env_overrides=None, hook=HOOK):
    env = os.environ.copy()
    env["CLAUDE_SEO_PYTHON"] = sys.executable
    env.update(env_overrides or {})
    event = json.dumps({"tool_name": "Write", "tool_input": {"file_path": str(target)}})
    return subprocess.run(
        [NODE, str(LAUNCHER), str(hook), *argv_extra],
        input=event,
        env=env,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


def _code(tmp_path: Path, content: str | bytes, name: str = "page.html") -> int:
    return _launch(_file(tmp_path, content, name)).returncode


# --- markup that hid a real block -------------------------------------------

HIDDEN_BLOCK_PAGES = {
    "comment": f"<!-- SEO: the <script> below is generated -->{LD}{HOWTO}</script>",
    "commented_unclosed_tag": f'<!-- <script src="old.js"> -->{LD}{HOWTO}</script>',
    "attribute": f'<meta name="description" content="Come aggiungere un <script> al sito">{LD}{HOWTO}</script>',
    "style": f"<style>/* no <script> here */</style>{LD}{HOWTO}</script>",
    "custom_element": f"<script-loader></script-loader>{LD}{HOWTO}</script>",
    "entity_plus": f'<script type="application/ld&#43;json">{HOWTO}</script>',
    "entity_named": f'<script type="application/ld&plus;json">{HOWTO}</script>',
    "entity_slash": f'<script type="application&#x2F;ld+json">{HOWTO}</script>',
    "no_space_between_attrs": f'<script id="s"type="application/ld+json">{HOWTO}</script>',
    "slash_before_attr": f'<script/type="application/ld+json">{HOWTO}</script>',
    "apostrophe_in_unquoted": f"<script type=application/ld+json data-owner=O'Reilly>{HOWTO}</script>",
    "charset_parameter": f'<script type="application/ld+json; charset=utf-8">{HOWTO}</script>',
    "end_tag_slash": f"{LD}{HOWTO}</script/>",
    "end_tag_attribute": f'{LD}{HOWTO}</script foo="1">',
    "previous_script_odd_end": f"<script>var a=1;</script/>\n{LD}{HOWTO}</script>",
    "never_closed": f"<html><head>{LD}{HOWTO}\n</head><body></body></html>",
}


@pytest.mark.parametrize("page", HIDDEN_BLOCK_PAGES.values(), ids=HIDDEN_BLOCK_PAGES.keys())
def test_block_hidden_by_surrounding_markup_is_found(tmp_path: Path, page: str) -> None:
    assert _code(tmp_path, page) == 2


@pytest.mark.skipif(
    not hasattr(HTMLParser, "RCDATA_CONTENT_ELEMENTS"),
    reason="this Python's HTMLParser predates RCDATA handling of <title>/<textarea>",
)
@pytest.mark.parametrize("wrapper", ["title", "textarea"])
def test_script_text_inside_rcdata_does_not_hide_the_block(tmp_path: Path, wrapper: str) -> None:
    page = f"<{wrapper}>Come inserire lo <script> di GA</{wrapper}>{LD}{HOWTO}</script>"
    assert _code(tmp_path, page) == 2


def test_commented_out_legacy_schema_is_not_live(tmp_path: Path) -> None:
    page = f"<!-- {LD}{HOWTO}</script> -->{LD}" + '{"@context":"https://schema.org","@type":"Organization","name":"x"}</script>'
    result = _launch(_file(tmp_path, page))
    assert (result.returncode, result.stderr) == (0, "")


# --- encodings --------------------------------------------------------------

DOC = f"<!doctype html><html><head>\n{LD}{HOWTO}</script>\n</head></html>\n"


@pytest.mark.parametrize(
    "raw",
    [
        b"\xff\xfe" + DOC.encode("utf-16-le"),
        b"\xfe\xff" + DOC.encode("utf-16-be"),
        b"\xef\xbb\xbf" + DOC.encode("utf-8"),
    ],
    ids=["utf16le_bom", "utf16be_bom", "utf8_bom"],
)
def test_bom_encoded_file_is_decoded(tmp_path: Path, raw: bytes) -> None:
    assert _code(tmp_path, raw) == 2


def test_utf16_without_bom_is_unverifiable_not_silent(tmp_path: Path) -> None:
    result = _launch(_file(tmp_path, DOC.encode("utf-16-le")))
    assert result.returncode == 2
    assert "could NOT be validated" in result.stderr


# --- template exemption cannot launder literal content -----------------------


@pytest.mark.parametrize(
    "name,page",
    [
        ("value.php", f'{LD}{{"@context":"https://schema.org","@type":"HowTo","step":<?php echo json_encode($s); ?>}}</script>'),
        ("placeholder.php", f'{LD}{{"@context":"https://schema.org","@type":"LocalBusiness","name":"[Business Name]","geo":<?php echo $g; ?>}}</script>'),
        ("attr.php", '<script type="application/ld+json" <?php echo $nonce; ?>>' + HOWTO + "</script>"),
        ("attr.ejs", '<script type="application/ld+json" <%- nonceAttr %>>' + HOWTO + "</script>"),
        ("mustache.html", f'{LD}{{"@context":"https://schema.org","@type":"HowTo","name":"Guida {{{{ x }}}}",}}</script>'),
    ],
)
def test_literal_retired_type_or_placeholder_beside_template_blocks(tmp_path: Path, name: str, page: str) -> None:
    assert _code(tmp_path, page, name) == 2


# --- JSON the browser rejects -------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        '{"@context":"https://schema.org","@type":"Offer","price":NaN}',
        '{"@context":"https://schema.org","@type":"AggregateRating","ratingValue":Infinity}',
        ' {"@context":"https://schema.org","@type":"Product","name":"x"} ',
    ],
    ids=["nan", "infinity", "nbsp_wrapped"],
)
def test_json_that_json_parse_rejects_blocks_in_static_html(tmp_path: Path, body: str) -> None:
    assert _code(tmp_path, f"{LD}{body}</script>") == 2


def test_very_long_integer_is_not_invalid_json(tmp_path: Path) -> None:
    body = '{"@context":"https://schema.org","@type":"Product","sku":' + "9" * 5000 + "}"
    assert _code(tmp_path, f"{LD}{body}</script>") == 0


# --- container shapes cannot hide content ------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        '{"@context":"https://schema.org","@graph":{"@type":"HowTo","name":"x"}}',
        '{"@context":"https://schema.org","@graph":{"@type":"LocalBusiness","name":"[Business Name]"}}',
        f"[[{HOWTO}]]",
        '{"@context":"https://schema.org","@graph":[[{"@type":"HowTo","name":"x"}]]}',
    ],
    ids=["graph_object", "graph_object_placeholder", "list_of_lists", "graph_list_of_lists"],
)
def test_container_shape_does_not_hide_content(tmp_path: Path, body: str) -> None:
    assert _code(tmp_path, f"{LD}{body}</script>") == 2


# --- placeholders: tighter matching, with positive controls ------------------


def _product(**fields: str) -> str:
    return f"{LD}" + json.dumps({"@context": "https://schema.org", "@type": "Product", **fields}) + "</script>"


@pytest.mark.parametrize(
    "fields",
    [
        {"name": 'Portainserti magnetico [Inserti 1/4"] 60 mm'},
        {"description": "Premi [Insert] per sovrascrivere"},
        {"url": "https://example.it/negozi?filter[city]=milano"},
        {"name": "HOW TO REPLACE A BIKE CHAIN"},
        {"name": "LAMA DI RICAMBIO SISTEMA QUICK-REPLACE"},
        {"image": "https://cdn.example.it/img/REPLACE_KIT_A.jpg"},
        {"description": "BATTERY DIED AFTER A WEEK, HAD TO REPLACE IT."},
    ],
    ids=["insert_in_name", "insert_key", "city_in_url", "caps_title", "caps_erp_name", "file_name", "caps_review"],
)
def test_real_text_is_not_a_placeholder(tmp_path: Path, fields: dict) -> None:
    result = _launch(_file(tmp_path, _product(**fields)))
    assert (result.returncode, result.stderr) == (0, "")


@pytest.mark.parametrize(
    "fields",
    [
        {"name": "[Business Name]"},
        {"telephone": "[Phone]"},
        {"description": "Try [Your Product] free"},
        {"description": "Call [INSERT PHONE NUMBER] today"},
        {"name": "REPLACE"},
        {"name": "REPLACE_TITLE_2"},
        {"description": "Made by REPLACE_WITH_BRAND in Italy"},
        {"url": "https://[Your Domain]/product"},
    ],
    ids=["business_name", "phone", "your_product", "insert", "bare_replace", "replace_digits", "replace_token", "url_hole"],
)
def test_placeholder_still_blocks(tmp_path: Path, fields: dict) -> None:
    result = _launch(_file(tmp_path, _product(**fields)))
    assert result.returncode == 2
    assert "placeholder" in result.stderr


def test_recipe_steps_are_not_retired_howto(tmp_path: Path) -> None:
    body = json.dumps({
        "@context": "https://schema.org", "@type": "Recipe", "name": "Pasta",
        "recipeInstructions": [{"@type": "HowToSection", "itemListElement": [{"@type": "HowToStep", "text": "Boil"}]}],
    })
    assert _code(tmp_path, f"{LD}{body}</script>") == 0


# --- code that prints JSON-LD is not "Invalid JSON" --------------------------

CODE_FILES = {
    "wp_echo_concat.php": "<?php\necho '<script type=\"application/ld+json\">' . wp_json_encode( $schema ) . '</script>';\n",
    "wp_printf.php": "<?php printf( '<script type=\"application/ld+json\">%s</script>', wp_json_encode( $d ) );",
    "php_dq_interp.php": "<?php echo \"<script type='application/ld+json'>$json</script>\";",
    "next_closed.tsx": '<script type="application/ld+json" dangerouslySetInnerHTML={{ __html: JSON.stringify(ld) }}></script>',
    "next_self_closing.tsx": (
        '<head><script type="application/ld+json" dangerouslySetInnerHTML={{ __html: JSON.stringify(o) }} />\n'
        '<script async src="https://www.googletagmanager.com/gtag/js?id=G-1"></script></head>'
    ),
    "js_filled.html": '<script type="application/ld+json" id="ld"></script><script>document.getElementById("ld").textContent="{}"</script>',
}


@pytest.mark.parametrize("name", CODE_FILES.keys())
def test_code_that_prints_json_ld_is_not_blocked(tmp_path: Path, name: str) -> None:
    result = _launch(_file(tmp_path, CODE_FILES[name], name))
    assert result.returncode == 0, result.stderr


def test_invalid_literal_in_source_file_warns_but_static_html_blocks(tmp_path: Path) -> None:
    body = f'{LD}{{"@context":"https://schema.org","@type":"Organization","name":"x",}}</script>'
    assert _code(tmp_path, body, "page.html") == 2
    source = _launch(_file(tmp_path, body, "page.php"))
    assert source.returncode == 0
    assert "not valid JSON on disk" in json.loads(source.stdout)["hookSpecificOutput"]["additionalContext"]


# --- launcher contract ----------------------------------------------------------


def test_missing_hook_script_file_is_not_a_block(tmp_path: Path) -> None:
    result = _launch(_file(tmp_path, f"{LD}{HOWTO}</script>"), hook=tmp_path / "missing.py")
    assert result.returncode == 1
    assert "hook script not found" in result.stderr


def test_unexpected_exit_code_is_reported_not_passed_through(tmp_path: Path) -> None:
    odd = tmp_path / "odd.py"
    odd.write_text("import sys\nsys.exit(3)\n", encoding="utf-8")
    result = _launch(_file(tmp_path, "x", "page.txt"), hook=odd)
    assert result.returncode == 1
    assert "exited 3" in result.stderr


def test_python_environment_cannot_turn_a_block_into_a_pass(tmp_path: Path) -> None:
    result = _launch(_file(tmp_path, f"{LD}{HOWTO}</script>"), env_overrides={"PYTHONINSPECT": "1"})
    assert result.returncode == 2


def test_argv_token_that_is_not_a_file_is_resolved_not_skipped(tmp_path: Path) -> None:
    result = _launch(_file(tmp_path, f"{LD}{HOWTO}</script>"), argv_extra=("not-a-path",))
    assert result.returncode == 2


def test_nul_byte_in_path_is_a_clean_notice(tmp_path: Path) -> None:
    result = _launch(str(tmp_path / "bad\x00name.html"))
    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    assert "    at " not in result.stderr  # no Node stack trace


@pytest.mark.skipif(os.name != "nt", reason="NTFS alternate data stream syntax")
def test_ntfs_data_stream_suffix_is_still_checked(tmp_path: Path) -> None:
    page = _file(tmp_path, f"{LD}{HOWTO}</script>")
    assert _launch(f"{page}::$DATA").returncode == 2


# --- cost ---------------------------------------------------------------------


def test_many_unclosed_script_openers_finish_quickly(tmp_path: Path) -> None:
    started = time.monotonic()
    result = _launch(_file(tmp_path, "<script " * 200_000, "big.php"))
    assert time.monotonic() - started < 10
    assert result.returncode in (0, 2)


def test_output_is_capped(tmp_path: Path) -> None:
    page = "".join(f'{LD}{{"@context":"https://schema.org","@type":"HowTo","name":"n{i}","description":"[Business Name]"}}</script>' for i in range(3000))
    result = _launch(_file(tmp_path, page))
    assert result.returncode == 2
    assert "more" in result.stderr
    assert len(result.stderr.splitlines()) < 60
