"""Regression tests for ``PRISMAReviewPipeline.run()`` initialisation.

Three recent bugs slipped past the unit suite because no test exercised
``run()`` from entry to early-return:

1. ``'AcquisitionResult' object has no attribute 'strategy'`` — ``run()``
   was reading dead bindings off ``acq`` that the dataclass never carried.
2. ``name '_ckpt_step' is not defined`` — the resumable-run state was
   referenced after merge fallout but never initialised in the surviving
   ``run()`` body.
3. ``name 'provenance' is not defined`` — the provenance collector that
   the result-stamping + telemetry-persistence code at the end of
   ``run()`` reads was never created in the surviving body.

Each bug manifested only at full pipeline execution. These tests stub
``_fetch_articles`` so we reach (and exit through) ``run()``'s body without
any HTTP / LLM calls — the empty-corpus fast-return path covers the entire
init block where every bug lived.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from synthscholar.models import (
    PRISMAFlowCounts,
    PRISMAReviewResult,
    ReviewProtocol,
)
from synthscholar.pipeline import (
    AcquisitionResult,
    PRISMAReviewPipeline,
)


def _make_pipeline() -> PRISMAReviewPipeline:
    """Pipeline configured for offline empty-corpus run.

    No DB cache (so the cache-lookup branch short-circuits cleanly), no
    real API key check beyond truthiness, ``test`` model so build_model
    returns the in-memory pydantic-ai TestModel.
    """
    return PRISMAReviewPipeline(
        api_key="test",
        model_name="test",
        protocol=ReviewProtocol(question="test question", review_id="run-init-regression"),
    )


@pytest.fixture
def empty_acq():
    """An ``AcquisitionResult`` with no articles — triggers run()'s
    fast-return path right after acquisition without exercising
    screening / extraction / synthesis."""
    return AcquisitionResult(deduped=[], all_search_queries=["q1"], flow=PRISMAFlowCounts())


# ─── Acquisition-result contract ─────────────────────────────────────────────


class TestAcquisitionResultContract:
    """Regression: ``run()`` only reads fields ``AcquisitionResult`` actually has."""

    def test_dataclass_carries_exactly_three_fields(self):
        # Three fields. If somebody adds 'strategy' or 'all_articles'
        # without updating run() we want it to be a deliberate choice.
        assert set(AcquisitionResult.__dataclass_fields__) == {
            "deduped", "all_search_queries", "flow",
        }

    def test_run_reads_only_the_three_canonical_fields(self):
        import inspect
        src = inspect.getsource(PRISMAReviewPipeline.run)
        # Bad reads (old dead bindings) must stay gone
        assert "acq.strategy" not in src, (
            "run() reads acq.strategy — AcquisitionResult doesn't carry "
            "it; this regressed before"
        )
        assert "acq.all_articles" not in src, (
            "run() reads acq.all_articles — AcquisitionResult doesn't "
            "carry it; this regressed before"
        )
        # Good reads must still be present
        assert "acq.deduped" in src
        assert "acq.flow" in src
        assert "acq.all_search_queries" in src


# ─── _ckpt_step / _ckpt / _save_ckpt initialisation ──────────────────────────


class TestCheckpointStateInitialised:
    """Regression: ``run()`` initialises every checkpoint variable it later reads."""

    @pytest.mark.asyncio
    async def test_run_executes_without_nameerror_for_ckpt_step(self, empty_acq):
        """End-to-end: stub fetch → empty corpus → run completes cleanly.

        If ``_ckpt_step`` (or ``_ckpt`` or ``_completed_stages``) regressed
        to undefined, the empty-corpus fast-return wouldn't fire because
        Python would crash trying to resolve the names anywhere in the
        body that references them — including inside the cache-check
        branch.
        """
        pipeline = _make_pipeline()

        async def fake_fetch(self, **_kwargs):
            return empty_acq

        with patch.object(PRISMAReviewPipeline, "_fetch_articles", new=fake_fetch):
            result = await pipeline.run(auto_confirm=True)

        assert isinstance(result, PRISMAReviewResult)
        assert result.synthesis_text == "No articles found matching the search criteria."

    @pytest.mark.asyncio
    async def test_run_accepts_external_checkpoint_kwarg(self, empty_acq):
        """``checkpoint=`` resumes from a prior payload — exercises ``_ckpt`` init."""
        pipeline = _make_pipeline()
        external_ckpt = {"last_completed_step": 3, "some_payload": [1, 2, 3]}

        async def fake_fetch(self, **_kwargs):
            return empty_acq

        with patch.object(PRISMAReviewPipeline, "_fetch_articles", new=fake_fetch):
            result = await pipeline.run(
                auto_confirm=True,
                checkpoint=external_ckpt,
            )
        assert isinstance(result, PRISMAReviewResult)

    @pytest.mark.asyncio
    async def test_run_accepts_on_checkpoint_callback(self, empty_acq):
        """``on_checkpoint=`` is wired into ``_save_ckpt``."""
        pipeline = _make_pipeline()
        captured: list[dict] = []

        def on_ckpt(payload: dict) -> None:
            captured.append(payload)

        async def fake_fetch(self, **_kwargs):
            return empty_acq

        with patch.object(PRISMAReviewPipeline, "_fetch_articles", new=fake_fetch):
            result = await pipeline.run(
                auto_confirm=True,
                on_checkpoint=on_ckpt,
            )
        # Empty-corpus fast-return doesn't trigger a save — empty list is OK.
        # The point of the test is that the callback contract doesn't crash.
        assert isinstance(result, PRISMAReviewResult)


# ─── ProvenanceCollector initialisation ─────────────────────────────────────


class TestProvenanceInitialised:
    """Regression: ``run()`` constructs a ``ProvenanceCollector`` and writes
    ``self.deps.provenance`` so the per-article DAG and the result-stamping
    code at the end of ``run()`` see the same collector."""

    @pytest.mark.asyncio
    async def test_provenance_attached_to_deps_before_acquisition(self, empty_acq):
        captured: dict = {}

        async def recording_fetch(self, **kwargs):
            # By the time _fetch_articles runs, deps.provenance must already
            # be set so it inherits the same collector instance.
            captured["deps_provenance"] = self.deps.provenance
            return empty_acq

        pipeline = _make_pipeline()
        with patch.object(PRISMAReviewPipeline, "_fetch_articles", new=recording_fetch):
            result = await pipeline.run(auto_confirm=True)

        assert isinstance(result, PRISMAReviewResult)
        assert captured["deps_provenance"] is not None
        # Same instance survives until run() completes (no rebinding mid-run).
        assert pipeline.deps.provenance is captured["deps_provenance"]
        # And the run_configuration block was populated.
        assert pipeline.deps.provenance.run_configuration is not None

    @pytest.mark.asyncio
    async def test_run_configuration_captures_pipeline_kwargs(self, empty_acq):
        pipeline = _make_pipeline()
        async def fake_fetch(self, **_):
            return empty_acq

        with patch.object(PRISMAReviewPipeline, "_fetch_articles", new=fake_fetch):
            await pipeline.run(
                auto_confirm=True,
                max_plan_iterations=7,
                output_synthesis_style="bullet_list",
            )

        rc = pipeline.deps.provenance.run_configuration
        assert rc is not None
        # pipeline_kwargs is a free-form dict on RunConfiguration; spot-check
        # that the values we passed in actually round-tripped.
        kw = rc.model_dump().get("pipeline_kwargs", {})
        assert kw.get("auto_confirm") is True
        assert kw.get("max_plan_iterations") == 7
        assert kw.get("output_synthesis_style") == "bullet_list"


# ─── _fetch_articles call shape ──────────────────────────────────────────────


class TestFetchArticlesCallShape:
    """Regression: ``run()`` calls ``_fetch_articles`` with kwargs only.

    Earlier crash: ``_fetch_articles(proto, up, auto_confirm=auto_confirm, ...)``
    bound ``up`` positionally to the ``auto_confirm`` slot, then collided
    with the explicit keyword.
    """

    @pytest.mark.asyncio
    async def test_fetch_call_uses_keyword_args_only(self, empty_acq):
        captured: dict = {}

        async def recording_fetch(self, *args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = dict(kwargs)
            return empty_acq

        pipeline = _make_pipeline()
        with patch.object(PRISMAReviewPipeline, "_fetch_articles", new=recording_fetch):
            await pipeline.run(auto_confirm=True)

        # Only ``self`` is positional — there's no second positional arg
        # being silently bound to ``auto_confirm``'s slot.
        assert captured["args"] == ()
        # All four kwargs ride through by name.
        assert set(captured["kwargs"]) >= {
            "progress_callback", "auto_confirm",
            "confirm_callback", "max_plan_iterations",
        }
        assert captured["kwargs"]["auto_confirm"] is True
