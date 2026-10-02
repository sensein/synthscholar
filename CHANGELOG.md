# Changelog

All notable changes to **synthscholar** are documented here. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project
loosely follows [SemVer](https://semver.org/spec/v2.0.0.html) during the
0.x series — minor breakage may occur between minor versions.

## [Unreleased]

### Added

- **Research questions are part of the protocol, and the report is organised by
  them.** `ReviewProtocol.research_questions` — a list of
  `ResearchQuestion(question_id, question, theme, short_title)` — sits with PICO
  and the eligibility criteria, because it is what the review answers. Each
  question is asked of every included study during charting (answered into that
  article's `DataChartingRubric.custom_fields`, keyed by `question_id`) and then
  reported question-first in all three exports:

  - `to_markdown` — an appendix, one section per question grouped by theme,
    listing every study's answer; the narrative table's oversized `Review Q&A`
    cells become a link to it instead of 23,000 characters inside one cell.
  - `to_json` — a top-level `research_questions` block: question id, text,
    theme, and each answer with its `source_id` / `pmid` / title / year.
  - `to_turtle` / `to_jsonld` — a `slr:ResearchQuestion` per question under a
    stable IRI (`<review-iri>/question/RQ1.1`), linked from the review by
    `slr:has_research_question` and to each `slr:ChartingQuestionAnswer` by
    `slr:has_answer` / `slr:answers_question` / `slr:about_source`, so a
    question is queryable without string-matching an id inside a literal.

  The pivot lives in the new `synthscholar.research_questions` module and hangs
  off the exporters rather than any one entry point, so it applies to every
  review — the pipeline's own searches as much as a supplied corpus. Per-study
  `custom_fields` are untouched: this is a second view, not a move. Every merge
  is idempotent, and `research_questions` is deliberately not a
  `PRISMAReviewResult` field, so a re-export regenerates it from the rubrics
  rather than carrying a stale copy forward.

  `protocol.charting_questions` (plain strings, no id or theme) still works
  unchanged and is reported the same way; `charting_question_prompts()` merges
  both lists for the charting agent, de-duplicated.

## [0.0.8] — 2026-05-05

### Fixed

- **Tolerant JSON parsing across HTTP and LLM boundaries.** Long-running
  reviews could abort with
  `json.JSONDecodeError: Invalid control character at: line 1 column N (char N-1)`
  when an upstream API (NCBI E-utilities, CORE) returned a response with
  raw `\x00–\x1F` bytes inside string values, or when an LLM emitted
  free-text JSON containing literal newlines, single quotes, unquoted keys,
  trailing commas, or truncated braces. A new `synthscholar._json_safe`
  module wraps every `r.json()` call site and the LLM text-fallback path
  in a layered repair pipeline:
  1. **pydantic-core strict** — fast path for well-formed JSON.
  2. **stdlib `json.loads(strict=False)`** — tolerates raw control
     characters in strings (the upstream-API failure mode).
  3. **[`json_repair`](https://github.com/mangiucugna/json_repair)** —
     repairs LLM-style malformations (truncation, single quotes, unquoted
     keys, trailing commas, smart quotes, embedded markdown fences).

  Each repair tier emits a `WARNING` log naming the source so production
  telemetry can surface flaky upstreams or chronically-bad agents. 23
  regression tests cover all three tiers, including a fixture that
  reproduces the exact char-85 NCBI failure originally reported.

### Added

- New optional dependency `json-repair>=0.40,<1.0` for tier-3 LLM-output
  repair. No new dependency for the HTTP path — that stays on stdlib.

## [0.0.7] — earlier

### Fixed

- Reinstated `run()` checkpoint-state initialisation; added `run()`
  regression + live smoke tests; arXiv search retries increased.

## [0.0.5] — earlier

### Fixed

- Coerced `Publication.to_article` Optional fields; added multi-provider
  and per-group regression tests.

[0.0.8]: https://github.com/sensein/synthscholar/releases/tag/v0.0.8
[0.0.7]: https://github.com/sensein/synthscholar/releases/tag/v0.0.7
[0.0.5]: https://github.com/sensein/synthscholar/releases/tag/v0.0.5
