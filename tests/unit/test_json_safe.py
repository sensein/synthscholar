"""Regression tests for the tolerant JSON parser.

Guards against the failure mode reported in v0.0.7 where NCBI / CORE / LLM
output containing raw control characters in string values would crash the
pipeline with ``json.JSONDecodeError: Invalid control character``.
"""

from __future__ import annotations

import json
import logging

import httpx
import pytest
from pydantic import BaseModel

from synthscholar._json_safe import (
    loads,
    loads_response,
    model_validate_json_safe,
)


# ── Strict-parse fast path stays correct ─────────────────────────────────────


def test_loads_passes_through_well_formed_json():
    """Well-formed JSON must round-trip without going through the repair path."""
    assert loads('{"a": 1, "b": "hello"}') == {"a": 1, "b": "hello"}
    assert loads('[1, 2, 3]') == [1, 2, 3]
    assert loads('"plain string"') == "plain string"


def test_loads_accepts_bytes():
    assert loads(b'{"x": 42}') == {"x": 42}


def test_loads_preserves_pretty_printed_json():
    """Inter-token whitespace (\\t \\n \\r) is valid JSON — must not be touched."""
    pretty = '{\n  "a": 1,\n\t"b": 2\r\n}'
    assert loads(pretty) == {"a": 1, "b": 2}


# ── Control-character repair ─────────────────────────────────────────────────


def test_loads_repairs_unescaped_newline_in_string():
    """Raw \\n inside a JSON string violates RFC 8259 but is the common upstream bug."""
    bad = '{"q": "line1\nline2"}'
    assert loads(bad, source="test") == {"q": "line1\nline2"}


def test_loads_repairs_tab_in_string():
    bad = '{"q": "col1\tcol2"}'
    assert loads(bad) == {"q": "col1\tcol2"}


def test_loads_repairs_arbitrary_control_chars():
    bad = '{"a": "\x01\x02\x03 oh no"}'
    assert loads(bad) == {"a": "\x01\x02\x03 oh no"}


def test_loads_logs_warning_with_source(caplog):
    bad = '{"q": "oops\x07bell"}'
    with caplog.at_level(logging.WARNING, logger="synthscholar._json_safe"):
        loads(bad, source="ncbi:esearch")
    assert any(
        "repaired malformed JSON" in r.message and "ncbi:esearch" in r.message
        for r in caplog.records
    )


# ── Errors that are NOT control-char issues must propagate ───────────────────


def test_loads_propagates_truncated_json():
    with pytest.raises(json.JSONDecodeError):
        loads('{"missing_close": "x"')


def test_loads_propagates_garbage():
    with pytest.raises(json.JSONDecodeError):
        loads('not json at all')


def test_loads_propagates_when_repair_does_not_help():
    """If the only issue ISN'T control chars, the strict error must still raise."""
    with pytest.raises(json.JSONDecodeError):
        loads('{"a":')  # truncated — strict=False can't help


# ── httpx integration ────────────────────────────────────────────────────────


class _FakeResponse:
    """Minimal stand-in for httpx.Response that exposes .text + .request."""
    def __init__(self, text: str, url: str = "https://example.test/x"):
        self.text = text
        self.request = httpx.Request("GET", url)


def test_loads_response_parses_well_formed_payload():
    resp = _FakeResponse('{"results": [1, 2, 3]}')
    assert loads_response(resp) == {"results": [1, 2, 3]}


def test_loads_response_repairs_control_chars():
    resp = _FakeResponse('{"q": "with\x01ctrl"}', url="https://eutils.ncbi.nlm.nih.gov/x")
    assert loads_response(resp, source="ncbi") == {"q": "with\x01ctrl"}


def test_loads_response_url_used_as_default_source(caplog):
    resp = _FakeResponse('{"k": "\x02"}', url="https://api.core.ac.uk/v3/search/works")
    with caplog.at_level(logging.WARNING, logger="synthscholar._json_safe"):
        loads_response(resp)
    assert any("api.core.ac.uk" in r.message for r in caplog.records)


def test_loads_response_simulates_real_ncbi_failure():
    """The exact error format the user reported in v0.0.7."""
    # Char 85 control character — what NCBI sometimes emits in querytranslation
    payload = (
        '{"header":{"type":"esearch","version":"0.3"},"esearchresult":{"querytranslation":"x'
        + "\n"  # bare newline at column 86 → "Invalid control character at char 85"
        + 'and more"}}'
    )
    resp = _FakeResponse(payload, url="https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi")
    out = loads_response(resp, source="ncbi:esearch")
    assert out["esearchresult"]["querytranslation"].startswith("x\nand more")


# ── Pydantic helper ──────────────────────────────────────────────────────────


class _LLMOut(BaseModel):
    summary: str
    score: int = 0


def test_model_validate_json_safe_passes_well_formed():
    out = model_validate_json_safe(_LLMOut, '{"summary": "ok", "score": 5}')
    assert out.summary == "ok" and out.score == 5


def test_model_validate_json_safe_repairs_llm_control_chars():
    """LLMs sometimes emit raw \\n inside JSON strings — must still validate."""
    bad = '{"summary": "first line\nsecond line", "score": 3}'
    out = model_validate_json_safe(_LLMOut, bad)
    assert out.summary == "first line\nsecond line"
    assert out.score == 3


def test_model_validate_json_safe_propagates_validation_errors():
    """If JSON parses but fails schema validation, we get the pydantic error."""
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        # Wrong type for `score`
        model_validate_json_safe(_LLMOut, '{"summary": "x", "score": "not an int actually NaN"}')


# ── json_repair tier-3 coverage (LLM-disaster cases) ────────────────────────
#
# These reproduce the kinds of free-form output LLMs commonly emit that
# stdlib JSON cannot handle.  json_repair (https://github.com/mangiucugna/json_repair)
# fixes them; verify each one round-trips through model_validate_json_safe.


def test_model_validate_json_safe_handles_truncated_object():
    """LLM cut off mid-output — json_repair closes the brace."""
    truncated = '{"summary": "got cut off here", "score": 7'
    out = model_validate_json_safe(_LLMOut, truncated)
    assert out.summary == "got cut off here"
    assert out.score == 7


def test_model_validate_json_safe_handles_single_quotes():
    """LLM emitted Python-style dict literals."""
    pythonic = "{'summary': 'with single quotes', 'score': 4}"
    out = model_validate_json_safe(_LLMOut, pythonic)
    assert out.summary == "with single quotes"
    assert out.score == 4


def test_model_validate_json_safe_handles_unquoted_keys():
    """LLM dropped key quotes."""
    bad = '{summary: "no key quotes", score: 2}'
    out = model_validate_json_safe(_LLMOut, bad)
    assert out.summary == "no key quotes"
    assert out.score == 2


def test_model_validate_json_safe_handles_trailing_commas():
    bad = '{"summary": "trailing comma", "score": 1,}'
    out = model_validate_json_safe(_LLMOut, bad)
    assert out.summary == "trailing comma"


def test_model_validate_json_safe_handles_combined_disasters():
    """Real-world LLM output: truncated + single quotes + trailing commas."""
    awful = "{'summary': 'first\\nline\\nsecond', 'score': 9,"
    out = model_validate_json_safe(_LLMOut, awful)
    assert "first" in out.summary
    assert out.score == 9


def test_model_validate_json_safe_logs_repair_layer_used(caplog):
    """Verify the warning identifies which fallback fired."""
    with caplog.at_level(logging.WARNING, logger="synthscholar._json_safe"):
        model_validate_json_safe(
            _LLMOut, "{summary: 'x', score: 1}", source="test_agent",
        )
    msgs = [r.message for r in caplog.records]
    assert any("json_repair" in m and "test_agent" in m for m in msgs), msgs
