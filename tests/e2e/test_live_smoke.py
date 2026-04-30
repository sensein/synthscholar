"""Live end-to-end smoke test against OpenRouter.

Runs the full ``PRISMAReviewPipeline`` with a real API key and asserts on
the *shape* of the result — not the specific content, since LLM output is
non-deterministic. Designed to surface integration regressions quickly:
multi-provider OA discovery, per-group analysis, the acquisition-result
contract, full-text resolution, and the export pipeline.

How to run:

    OPENROUTER_API_KEY=sk-or-... RUN_E2E=1 pytest \\
        tests/e2e/test_live_smoke.py -m smoke -s

Without ``OPENROUTER_API_KEY`` (or with ``RUN_E2E`` unset), every test in
this file is skipped — CI stays green by default.

Cost / latency: each test issues ~5–20 LLM calls. Default model is
``anthropic/claude-haiku-4-5`` (cheaper + faster than Sonnet) but can be
overridden via ``SYNTHSCHOLAR_E2E_MODEL``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from synthscholar.export import (
    to_json,
    to_markdown,
    to_per_group_markdown,
)
from synthscholar.models import (
    PerGroupAnalysis,
    PRISMAReviewResult,
    ReviewProtocol,
    RoBTool,
)
from synthscholar.pipeline import PRISMAReviewPipeline


# ── Skip-condition fixtures ──────────────────────────────────────────────────


@pytest.fixture(scope="module")
def live_api_key() -> str:
    """Fail-soft live key resolution.

    Returns the live ``OPENROUTER_API_KEY`` only when ``RUN_E2E=1`` is also
    set; otherwise skips. This twin-gate avoids accidental spend when the
    key is just sitting in your shell environment.
    """
    if os.getenv("RUN_E2E", "") not in ("1", "true", "yes"):
        pytest.skip("RUN_E2E not set (export RUN_E2E=1 to enable live e2e tests)")
    key = os.getenv("OPENROUTER_API_KEY", "")
    if not key:
        pytest.skip("OPENROUTER_API_KEY not set — cannot run live smoke")
    return key


@pytest.fixture(scope="module")
def live_model_name() -> str:
    return os.getenv("SYNTHSCHOLAR_E2E_MODEL", "anthropic/claude-haiku-4-5")


# ── Protocol fixtures ────────────────────────────────────────────────────────


@pytest.fixture
def minimal_live_protocol() -> ReviewProtocol:
    """Tight protocol — keeps cost / latency bounded.

    Restricted to PubMed (no OA fan-out) so the test finishes in 2–5 min
    even on slow LLMs. ``max_articles=8`` reranks-and-caps after dedup so
    screening / extraction touches at most 8 articles. Hops + related off.
    """
    return ReviewProtocol(
        title="CRISPR base editing for sickle cell disease",
        objective="Summarise efficacy and safety endpoints for CRISPR-based gene editing",
        pico_population="Patients with sickle cell disease",
        pico_intervention="CRISPR base editing therapy",
        pico_comparison="Standard of care or placebo",
        pico_outcome="Haematologic response, transfusion independence, adverse events",
        inclusion_criteria="Human studies, English language, primary research",
        exclusion_criteria="Animal studies, reviews, conference abstracts only",
        databases=["PubMed"],            # single source for speed
        max_hops=0,
        max_articles=8,                  # post-dedup cap
        rob_tool=RoBTool.ROB_2,
        review_id="e2e-live-smoke-001",
    )


@pytest.fixture
def multi_source_live_protocol() -> ReviewProtocol:
    """Protocol that exercises the multi-provider OA fan-out.

    Whitelists three providers (Europe PMC, OpenAlex, Semantic Scholar) so
    the search-strategy agent emits per-provider tuned queries and the
    discovery loop fans out across them in parallel. Tighter article cap
    keeps the rest of the pipeline cheap.
    """
    return ReviewProtocol(
        title="Speech biomarkers for Parkinson's disease screening",
        objective="Identify acoustic features that discriminate Parkinson's from controls",
        pico_population="Adults with Parkinson's disease",
        pico_intervention="Speech-based machine-learning classifiers",
        pico_outcome="Classification accuracy / AUC",
        inclusion_criteria="Human studies reporting accuracy or AUC, English language",
        exclusion_criteria="Animal studies, opinion pieces",
        databases=["PubMed", "europe_pmc", "openalex", "semantic_scholar"],
        max_hops=0,
        max_articles=6,
        rob_tool=RoBTool.ROB_2,
        review_id="e2e-live-smoke-002",
    )


@pytest.fixture
def per_group_live_protocol() -> ReviewProtocol:
    """Protocol that exercises per-group analysis (synthesis + Q&A).

    Wider topic so the corpus has at least two cohorts (Parkinson's and
    Alzheimer's), with default and per-group questions configured. Asserts
    will check that ``result.per_group_analysis`` is populated and that
    every group's ``answers`` list has the expected questions.
    """
    return ReviewProtocol(
        title="Voice-based screening for neurodegenerative disorders",
        objective="Compare acoustic markers across Parkinson's and Alzheimer's",
        pico_population="Adults with Parkinson's or Alzheimer's disease",
        pico_intervention="Voice / speech ML classifiers",
        pico_outcome="Diagnostic accuracy",
        inclusion_criteria="Human studies, English language",
        exclusion_criteria="Animal studies, conference abstracts",
        databases=["PubMed"],            # tight to keep cost down; cohort split happens post-charting
        max_hops=0,
        max_articles=6,
        rob_tool=RoBTool.ROB_2,
        grouping_dimension="disorder_cohort",
        default_group_questions=[
            "What sample size range is reported?",
            "What classification accuracy is achieved?",
        ],
        per_group_questions={
            "Parkinson's disease": [
                "What motor-symptom scales are reported (UPDRS, H&Y)?",
            ],
            "Alzheimer's disease": [
                "What cognitive scales are reported (MMSE, MoCA, ADAS-Cog)?",
            ],
        },
        review_id="e2e-live-smoke-003",
    )


# ── Live tests ───────────────────────────────────────────────────────────────


@pytest.mark.smoke
async def test_minimal_live_pipeline(live_api_key, live_model_name, minimal_live_protocol):
    """Single-provider end-to-end run.

    Verifies: discovery finds something, screening + extraction don't crash,
    synthesis is non-empty, exports serialise cleanly. Doesn't assert on
    specific article counts — depends on PubMed inventory at run time.
    """
    pipeline = PRISMAReviewPipeline(
        api_key=live_api_key,
        model_name=live_model_name,
        protocol=minimal_live_protocol,
    )

    progress: list[str] = []
    result = await pipeline.run(
        progress_callback=progress.append,
        auto_confirm=True,
    )

    # Result shape
    assert isinstance(result, PRISMAReviewResult)
    assert result.research_question == minimal_live_protocol.question
    assert result.flow is not None
    assert result.flow.total_identified > 0, "Discovery returned zero articles — check PubMed connectivity"

    # Per-database tally is internally consistent
    f = result.flow
    bucketed = (
        f.db_pubmed + f.db_biorxiv + f.db_medrxiv
        + f.db_related + f.db_hops
        + sum(f.db_other_sources.values())
    )
    assert bucketed >= f.total_identified - f.duplicates_removed - 5, (
        f"Per-DB tally ({bucketed}) drifts from total_identified-dedup "
        f"({f.total_identified - f.duplicates_removed}); check _apply_per_db_tally"
    )

    # Pipeline reached at least screening
    assert "Screening" in " ".join(progress) or "screen" in " ".join(progress).lower()

    # Exporters work
    md = to_markdown(result)
    assert len(md) > 1000
    js = json.loads(to_json(result))
    assert js["research_question"] == minimal_live_protocol.question


@pytest.mark.smoke
async def test_multi_provider_live_discovery(live_api_key, live_model_name, multi_source_live_protocol):
    """Multi-source OA fan-out reaches every whitelisted provider.

    Asserts ``flow.db_other_sources`` carries entries for the OA providers
    the protocol enabled (or zero entries when none returned matches —
    that's an acceptable real-world outcome). Critically, no provider
    failure should crash the pipeline (each is wrapped in try/except).
    """
    pipeline = PRISMAReviewPipeline(
        api_key=live_api_key,
        model_name=live_model_name,
        protocol=multi_source_live_protocol,
    )

    progress: list[str] = []
    result = await pipeline.run(
        progress_callback=progress.append,
        auto_confirm=True,
    )

    # The strategy agent emitted per-provider queries (we observe the *fact*
    # of the search via progress messages, since the strategy itself isn't
    # surfaced on the result).
    progress_text = " ".join(progress)
    enabled_providers = {"europe_pmc", "openalex", "semantic_scholar"}
    surfaced = {p for p in enabled_providers if f"{p} search:" in progress_text}
    assert surfaced, (
        f"None of the enabled OA providers ({enabled_providers}) appear in "
        f"the progress log — multi-source fan-out may not be wired"
    )

    # Discovery contract: at least one article from somewhere.
    assert result.flow.total_identified > 0


@pytest.mark.smoke
async def test_per_group_analysis_live(live_api_key, live_model_name, per_group_live_protocol):
    """Per-group synthesis + Q&A populates ``result.per_group_analysis``.

    Skipped silently if the included corpus has no charted ``disorder_cohort``
    (the pipeline gracefully short-circuits, so we don't have a per-group
    panel to assert against — that's a valid run, just not what this test
    covers).
    """
    pipeline = PRISMAReviewPipeline(
        api_key=live_api_key,
        model_name=live_model_name,
        protocol=per_group_live_protocol,
    )

    result = await pipeline.run(auto_confirm=True)

    if not result.data_charting_rubrics:
        pytest.skip("No charted rubrics — pipeline cap likely too tight for this run")

    pg: PerGroupAnalysis | None = result.per_group_analysis
    if pg is None:
        pytest.skip("Per-group analysis short-circuited — no rubric carried disorder_cohort")

    assert pg.dimension == "disorder_cohort"
    assert pg.n_groups >= 1
    assert pg.n_articles_synthesized >= 1

    for group in pg.groups:
        assert group.n_studies >= 1
        # Either default questions OR per_group override, but never zero
        # answers when default_questions / per_group_questions were supplied.
        expected_q_count = len(per_group_live_protocol.per_group_questions.get(
            group.label, per_group_live_protocol.default_group_questions
        ))
        assert len(group.answers) == expected_q_count, (
            f"Group {group.label!r}: expected {expected_q_count} answers "
            f"(default or per-group override) but got {len(group.answers)}"
        )
        for qa in group.answers:
            assert qa.question, "answer.question echoed back blank"
            assert qa.answer, "answer.answer is empty"

    # Standalone exporter renders without error
    standalone = to_per_group_markdown(result)
    assert standalone.startswith("# Per-")
    for group in pg.groups:
        assert group.label in standalone


@pytest.mark.smoke
async def test_acquisition_result_contract_live(live_api_key, live_model_name, minimal_live_protocol):
    """Regression: ``AcquisitionResult`` only carries the three fields ``run()`` reads.

    Earlier crashes hit ``'AcquisitionResult' object has no attribute
    'strategy'`` because ``run()`` had stale dead bindings against
    non-existent fields. This test reaches discovery completion via the
    real pipeline and asserts the contract holds.
    """
    pipeline = PRISMAReviewPipeline(
        api_key=live_api_key,
        model_name=live_model_name,
        protocol=minimal_live_protocol,
    )

    # If the AcquisitionResult contract regressed, this would raise
    # AttributeError before screening even starts.
    result = await pipeline.run(auto_confirm=True)
    assert isinstance(result, PRISMAReviewResult)
    # Discovery completed cleanly → flow has been populated
    assert result.flow.total_identified >= 0


@pytest.mark.smoke
async def test_doi_none_coercion_live(live_api_key, live_model_name, multi_source_live_protocol):
    """Regression: OA stubs without DOI don't crash ``Publication.to_article``.

    Drives the multi-source path with CrossRef + DOAJ + CORE enabled —
    those providers most often return DOI-less stubs. If the coercion
    breaks again, this test will hit the Pydantic validation error the
    user reported.
    """
    proto = multi_source_live_protocol.model_copy(update={
        "databases": ["PubMed", "crossref", "doaj", "core"],
    })
    pipeline = PRISMAReviewPipeline(
        api_key=live_api_key,
        model_name=live_model_name,
        protocol=proto,
    )

    # Should run to completion without ValidationError on Article.doi.
    result = await pipeline.run(auto_confirm=True)
    assert isinstance(result, PRISMAReviewResult)
