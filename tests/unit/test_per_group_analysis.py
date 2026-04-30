"""Unit tests for per-group analysis (synthesis + Q&A per bucket)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from synthscholar import agents as agents_mod
from synthscholar.agents import (
    AgentDeps,
    labels_from_rubrics,
    run_per_group_analysis,
)
from synthscholar.export import to_markdown, to_per_group_markdown
from synthscholar.models import (
    Article,
    DataChartingRubric,
    GroupQuestionAnswer,
    GroupSummary,
    PerGroupAnalysis,
    PRISMAReviewResult,
    ReviewProtocol,
)


def _art(pmid: str) -> Article:
    return Article(pmid=pmid, title=f"T{pmid}", abstract="A")


def _rubric(source_id: str, **fields) -> DataChartingRubric:
    return DataChartingRubric(source_id=source_id, **fields)


def _deps() -> AgentDeps:
    return AgentDeps(
        protocol=ReviewProtocol(question="test"),
        api_key="test",
        model_name="test",
        model=object(),
    )


@pytest.fixture
def stub_traced(monkeypatch):
    """Stub run_traced so the agent step never makes an LLM call.

    Discriminates between summary calls and Q&A calls by inspecting the
    agent's name and returns shape-correct stubs for each.
    """
    calls: list[dict] = []

    async def _stub(agent, prompt, *, deps, model, step_name, iteration_mode="zero_shot", **_):
        calls.append({"agent": agent.name, "step": step_name, "prompt_head": prompt[:80]})
        first_line = prompt.splitlines()[0]
        if step_name == "per_group_summary":
            label = first_line.removeprefix("Disorder label: ").strip()
            out = GroupSummary(
                label=label, n_studies=999,
                aggregate_finding=f"Stubbed summary for {label}.",
                representative_pmids=[], caveats="",
            )
        else:  # per_group_question_answer
            label = first_line.removeprefix("Group label: ").strip()
            # Question is always on the second line (after "Group label: …")
            qline = prompt.splitlines()[1]
            question = qline.removeprefix("Question: ").strip()
            out = GroupQuestionAnswer(
                question=question,
                answer=f"Stubbed answer for [{label}] ({question}).",
                supporting_pmids=["111", "222"],
                caveats="",
            )
        return SimpleNamespace(output=out)

    monkeypatch.setattr(agents_mod, "run_traced", _stub)
    return calls


# ─── ReviewProtocol cap validation ───────────────────────────────────────────

class TestProtocolGroupQuestionCap:
    def test_default_questions_at_cap_ok(self):
        ReviewProtocol(default_group_questions=["q"] * 10)

    def test_default_questions_over_cap_raises(self):
        with pytest.raises(ValidationError):
            ReviewProtocol(default_group_questions=["q"] * 11)

    def test_per_group_questions_at_cap_ok(self):
        ReviewProtocol(per_group_questions={"Depression": ["q"] * 10})

    def test_per_group_questions_over_cap_raises(self):
        with pytest.raises(ValidationError):
            ReviewProtocol(per_group_questions={"Depression": ["q"] * 11})


# ─── labels_from_rubrics generalisation ──────────────────────────────────────

class TestLabelsFromRubrics:
    def test_buckets_by_arbitrary_attribute(self):
        rubrics = [
            _rubric("1", study_design="RCT"),
            _rubric("2", study_design="Cohort"),
            _rubric("3", study_design="RCT"),
        ]
        labels = labels_from_rubrics(rubrics, "study_design")
        assert labels == {"1": "RCT", "2": "Cohort", "3": "RCT"}

    def test_disorder_back_compat(self):
        rubrics = [_rubric("1", disorder_cohort="Depression")]
        # Same shape as labels_from_rubrics(rubrics, 'disorder_cohort')
        from synthscholar.agents import disorder_labels_from_rubrics
        assert disorder_labels_from_rubrics(rubrics) == {"1": "Depression"}

    def test_unknown_attribute_raises_attribute_error(self):
        rubrics = [_rubric("1")]
        with pytest.raises(AttributeError):
            labels_from_rubrics(rubrics, "totally_not_a_real_field")

    def test_empty_list_returns_empty_mapping(self):
        assert labels_from_rubrics([], "disorder_cohort") == {}


# ─── run_per_group_analysis core flow ────────────────────────────────────────

class TestRunPerGroupAnalysis:
    @pytest.mark.asyncio
    async def test_empty_articles_short_circuits(self):
        out = await run_per_group_analysis([], [], _deps())
        assert isinstance(out, PerGroupAnalysis)
        assert out.dimension == "disorder_cohort"
        assert out.n_articles_synthesized == 0
        assert out.n_groups == 0
        assert out.groups == []

    @pytest.mark.asyncio
    async def test_default_questions_applied_to_every_group(self, stub_traced):
        arts = [_art("1"), _art("2"), _art("3"), _art("4")]
        rubrics = [
            _rubric("1", disorder_cohort="Depression"),
            _rubric("2", disorder_cohort="Depression"),
            _rubric("3", disorder_cohort="Epilepsy"),
            _rubric("4", disorder_cohort="Epilepsy"),
        ]
        out = await run_per_group_analysis(
            arts, rubrics, _deps(),
            default_questions=["What scales are used?", "What sample sizes?"],
            topic="motor + mood",
        )
        assert out.n_groups == 2
        for entry in out.groups:
            assert entry.n_studies == 2
            assert len(entry.answers) == 2
            qs = {qa.question for qa in entry.answers}
            assert qs == {"What scales are used?", "What sample sizes?"}

    @pytest.mark.asyncio
    async def test_per_group_questions_override_defaults(self, stub_traced):
        arts = [_art("1"), _art("2"), _art("3"), _art("4")]
        rubrics = [
            _rubric("1", disorder_cohort="Depression"),
            _rubric("2", disorder_cohort="Depression"),
            _rubric("3", disorder_cohort="Epilepsy"),
            _rubric("4", disorder_cohort="Epilepsy"),
        ]
        out = await run_per_group_analysis(
            arts, rubrics, _deps(),
            default_questions=["default Q"],
            per_group_questions={
                "Depression": ["depression-specific Q1", "depression-specific Q2"],
                # Epilepsy not listed → falls back to defaults.
            },
        )
        by_label = {e.label: e for e in out.groups}
        assert {qa.question for qa in by_label["Depression"].answers} == {
            "depression-specific Q1", "depression-specific Q2",
        }
        assert [qa.question for qa in by_label["Epilepsy"].answers] == ["default Q"]

    @pytest.mark.asyncio
    async def test_per_group_overrides_match_case_insensitively(self, stub_traced):
        arts = [_art("1"), _art("2")]
        rubrics = [
            _rubric("1", disorder_cohort="Depression"),
            _rubric("2", disorder_cohort="Depression"),
        ]
        out = await run_per_group_analysis(
            arts, rubrics, _deps(),
            per_group_questions={"DEPRESSION": ["upper Q"]},  # different casing
        )
        assert len(out.groups) == 1
        assert [qa.question for qa in out.groups[0].answers] == ["upper Q"]

    @pytest.mark.asyncio
    async def test_no_questions_yields_summary_only(self, stub_traced):
        arts = [_art("1"), _art("2")]
        rubrics = [
            _rubric("1", disorder_cohort="Depression"),
            _rubric("2", disorder_cohort="Depression"),
        ]
        out = await run_per_group_analysis(arts, rubrics, _deps())
        assert out.n_groups == 1
        assert out.groups[0].answers == []
        # Summary stub still runs.
        assert out.groups[0].summary.label == "Depression"

    @pytest.mark.asyncio
    async def test_unlabeled_articles_counted(self, stub_traced):
        arts = [_art("1"), _art("2"), _art("3")]
        rubrics = [_rubric("1", disorder_cohort="Depression")]  # 2/3 unlabeled
        out = await run_per_group_analysis(arts, rubrics, _deps())
        assert out.n_articles_synthesized == 3
        assert out.unlabeled_count == 2
        assert out.n_groups == 1

    @pytest.mark.asyncio
    async def test_arbitrary_dimension_works(self, stub_traced):
        arts = [_art("1"), _art("2"), _art("3")]
        rubrics = [
            _rubric("1", study_design="RCT"),
            _rubric("2", study_design="RCT"),
            _rubric("3", study_design="Cohort"),
        ]
        out = await run_per_group_analysis(
            arts, rubrics, _deps(),
            dimension="study_design",
            default_questions=["What blinding was used?"],
        )
        assert out.dimension == "study_design"
        assert {e.label for e in out.groups} == {"RCT", "Cohort"}

    @pytest.mark.asyncio
    async def test_driver_enforces_question_cap(self):
        with pytest.raises(ValueError, match="max 10 questions"):
            await run_per_group_analysis(
                [_art("1")], [_rubric("1", disorder_cohort="X")],
                _deps(), default_questions=["q"] * 11,
            )


# ─── Exporters ───────────────────────────────────────────────────────────────

def _result_with_per_group() -> PRISMAReviewResult:
    return PRISMAReviewResult(
        research_question="Test",
        per_group_analysis=PerGroupAnalysis(
            dimension="disorder_cohort",
            topic="Test topic",
            n_articles_synthesized=4, n_groups=2, unlabeled_count=0,
            groups=[
                __import__("synthscholar.models", fromlist=["GroupAnalysisEntry"]).GroupAnalysisEntry(
                    label="Depression", n_studies=2,
                    summary=GroupSummary(
                        label="Depression", n_studies=2,
                        aggregate_finding="Two studies on depression.",
                        representative_pmids=["111"],
                    ),
                    answers=[
                        GroupQuestionAnswer(
                            question="What sample sizes?",
                            answer="n=120 and n=85.",
                            supporting_pmids=["111", "222"],
                        ),
                    ],
                ),
                __import__("synthscholar.models", fromlist=["GroupAnalysisEntry"]).GroupAnalysisEntry(
                    label="Epilepsy", n_studies=2,
                    summary=GroupSummary(
                        label="Epilepsy", n_studies=2,
                        aggregate_finding="Two studies on epilepsy.",
                    ),
                    answers=[],
                ),
            ],
        ),
    )


class TestExporters:
    def test_to_markdown_includes_per_group_section(self):
        md = to_markdown(_result_with_per_group())
        assert "Per-Disorder Cohort Analysis" in md
        assert "#### Depression" in md
        assert "#### Epilepsy" in md
        assert "What sample sizes?" in md
        assert "n=120 and n=85." in md
        assert "PMID:111" in md

    def test_to_per_group_markdown_standalone(self):
        md = to_per_group_markdown(_result_with_per_group())
        assert md.startswith("# Per-Disorder Cohort Analysis")
        assert "Test topic" in md
        assert "#### Depression" in md
        assert "What sample sizes?" in md

    def test_to_per_group_markdown_empty_when_no_analysis(self):
        result = PRISMAReviewResult(research_question="Test")
        assert to_per_group_markdown(result) == ""
