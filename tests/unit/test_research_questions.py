"""Unit tests for the question-first research-question view of a review.

Covers the pivot itself (`build_index`) and the three merges it feeds:
Markdown appendix, JSON block, RDF nodes — plus the two properties that keep a
re-export honest, idempotence and no-op-when-unasked.
"""

from __future__ import annotations

import json

import pytest

from synthscholar.export import to_json, to_markdown, to_turtle
from synthscholar.models import (
    Article,
    DataChartingRubric,
    EvidenceSpan,
    PRISMAFlowCounts,
    PRISMANarrativeRow,
    PRISMAReviewResult,
    ResearchQuestion,
    ReviewProtocol,
)
from synthscholar.research_questions import (
    build_index,
    merge_json,
    merge_markdown,
)

SLR = "https://w3id.org/slr-ontology/"


def _result(*, questions=None, charting_questions=None, custom=None,
            n_articles=2, narrative_answer="") -> PRISMAReviewResult:
    arts, rubrics, rows = [], [], []
    for i in range(1, n_articles + 1):
        sid = f"S-{i:03d}"
        arts.append(Article(pmid=f"p{i}", title=f"Study {i}", abstract="A",
                            year="2024", doi=f"10.1/{i}"))
        rubrics.append(DataChartingRubric(
            source_id=sid, title=f"Study {i}", year="2024", doi=f"10.1/{i}",
            custom_fields=dict(custom or {}),
        ))
        rows.append(PRISMANarrativeRow(source_id=sid,
                                       review_specific_questions=narrative_answer))
    return PRISMAReviewResult(
        research_question="RQ",
        protocol=ReviewProtocol(title="T", review_id="review_test_0001",
                                research_questions=list(questions or []),
                                charting_questions=list(charting_questions or [])),
        flow=PRISMAFlowCounts(included_synthesis=n_articles),
        included_articles=arts,
        data_charting_rubrics=rubrics,
        narrative_rows=rows,
        # One grounded span so the export emits Appendix A, as a real review
        # does — the research-question appendix has to slot in after it.
        evidence_spans=[EvidenceSpan(text="Quote.", paper_pmid="p1",
                                     paper_title="Study 1", section="results",
                                     grounded=True)],
        timestamp="2026-01-01T00:00:00Z",
    )


# ── build_index ───────────────────────────────────────────────────────────────

def test_index_is_empty_when_nothing_was_charted():
    assert build_index(_result()) == {}


def test_declared_questions_carry_their_id_theme_and_title():
    result = _result(
        questions=[ResearchQuestion(question_id="RQ4.5",
                                    question="How is the model validated?",
                                    theme="Computational techniques",
                                    short_title="Validation strategy")],
        custom={"RQ4.5": "Five-fold cross-validation."},
    )
    q = build_index(result)["questions"][0]
    assert (q["question_id"], q["theme"], q["short_title"]) == (
        "RQ4.5", "Computational techniques", "Validation strategy")
    assert q["question_text"] == "How is the model validated?"
    assert q["n_studies_charted"] == 2 and q["n_studies_total"] == 2
    assert [a["pmid"] for a in q["answers"]] == ["p1", "p2"]


def test_theme_falls_back_to_the_major_id_and_title_to_the_question():
    result = _result(
        questions=[ResearchQuestion(question_id="RQ1.1",
                                    question="Groups compared: which cohorts?")],
        custom={"RQ1.1": "ASD and TD."},
    )
    q = build_index(result)["questions"][0]
    assert q["theme"] == "RQ1"
    assert q["short_title"] == "Groups compared"


def test_plain_charting_questions_still_work_and_keep_protocol_order():
    result = _result(
        questions=[ResearchQuestion(question_id="RQ1.1", question="First?")],
        charting_questions=["Which instrument was used?"],
        custom={"RQ1.1": "a", "Which instrument was used?": "b"},
    )
    ix = build_index(result)
    assert [q["question_id"] for q in ix["questions"]] == ["RQ1.1", ""]
    assert ix["questions"][1]["slug"] == "which-instrument-was-used"


def test_an_unasked_answer_is_reported_not_dropped():
    result = _result(charting_questions=[], custom={"Stray note": "kept"})
    assert build_index(result)["questions"][0]["question_text"] == "Stray note"


def test_blank_answers_are_not_counted_as_charted():
    result = _result(
        questions=[ResearchQuestion(question_id="RQ1.1", question="Q?")],
        custom={"RQ1.1": "   "},
    )
    assert build_index(result) == {}


def test_charting_question_prompts_prefix_the_id_for_the_agent():
    protocol = ReviewProtocol(
        research_questions=[ResearchQuestion(question_id="RQ1.1", question="Q one?")],
        charting_questions=["Q two?", "Q one?"],
    )
    # "Q one?" is already covered by RQ1.1 and must not be asked twice.
    assert protocol.charting_question_prompts() == ["RQ1.1 Q one?", "Q two?"]


# ── the three merges ──────────────────────────────────────────────────────────

@pytest.fixture()
def charted() -> PRISMAReviewResult:
    return _result(
        questions=[
            ResearchQuestion(question_id="RQ1.1", question="Which cohorts?",
                             theme="Participants"),
            ResearchQuestion(question_id="RQ4.5", question="How validated?",
                             theme="Methods"),
        ],
        custom={"RQ1.1": "ASD and TD.", "RQ4.5": "Five-fold CV."},
        narrative_answer="x" * 900,
    )


def test_markdown_gains_an_appendix_grouped_by_theme(charted):
    md = to_markdown(charted)
    assert "## Appendix B: Research-Question Charting" in md
    assert md.index("### Participants") < md.index("### Methods")
    assert md.count("#### RQ1.1 — Which cohorts") == 1
    assert md.count("**S-001**") >= 2  # one per question


def test_markdown_appendix_sorts_before_a_later_appendix(charted):
    md = to_markdown(charted)
    assert md.index("## Appendix A") < md.index("## Appendix B: Research-Question")


def test_long_narrative_cells_become_a_cross_reference(charted):
    md = to_markdown(charted)
    row = next(line for line in md.split("\n")
               if line.startswith("| S-001 |") and "Appendix" in line)
    assert "See [Appendix B](#appendix-b-research-question-charting)" in row
    assert "x" * 900 not in md


def test_short_narrative_cells_are_left_inline():
    result = _result(
        questions=[ResearchQuestion(question_id="RQ1.1", question="Which cohorts?")],
        custom={"RQ1.1": "ASD and TD."},
        narrative_answer="[RQ1.1] ASD and TD.",
    )
    md = to_markdown(result)
    assert "| [RQ1.1] ASD and TD. |" in md


def test_markdown_merge_is_idempotent(charted):
    once = to_markdown(charted)
    assert merge_markdown(once, build_index(charted)) == once


def test_json_block_is_a_view_not_a_field(charted):
    data = json.loads(to_json(charted))
    assert data["research_questions"]["n_questions"] == 2
    # Re-validating drops it, and re-exporting regenerates it from the rubrics.
    revalidated = PRISMAReviewResult.model_validate(data)
    assert not hasattr(revalidated, "research_questions")
    assert json.loads(to_json(revalidated))["research_questions"]["n_questions"] == 2


def test_json_merge_is_idempotent(charted):
    once = to_json(charted)
    assert merge_json(once, build_index(charted)) == once


def test_turtle_carries_queryable_question_nodes(charted):
    rdflib = pytest.importorskip("rdflib")
    g = rdflib.Graph()
    g.parse(data=to_turtle(charted), format="turtle")
    rows = list(g.query("""
        PREFIX slr: <https://w3id.org/slr-ontology/>
        PREFIX bibo: <http://purl.org/ontology/bibo/>
        SELECT ?pmid ?answer WHERE {
          ?q a slr:ResearchQuestion ; slr:question_id "RQ4.5" ; slr:has_answer ?a .
          ?a slr:answer_text ?answer ; slr:about_source ?s .
          ?s bibo:pmid ?pmid .
        } ORDER BY ?pmid
    """))
    assert [(str(r.pmid), str(r.answer)) for r in rows] == [
        ("p1", "Five-fold CV."), ("p2", "Five-fold CV.")]


def test_review_links_its_questions(charted):
    rdflib = pytest.importorskip("rdflib")
    g = rdflib.Graph()
    g.parse(data=to_turtle(charted), format="turtle")
    linked = set(g.objects(None, rdflib.URIRef(SLR + "has_research_question")))
    typed = set(g.subjects(rdflib.RDF.type, rdflib.URIRef(SLR + "ResearchQuestion")))
    assert linked and linked == typed
    # slr:research_question stays the review's question text, never a node
    assert all(isinstance(o, rdflib.Literal)
               for o in g.objects(None, rdflib.URIRef(SLR + "research_question")))


def test_every_slr_term_exported_is_declared_in_the_ontology(charted):
    rdflib = pytest.importorskip("rdflib")
    from pathlib import Path

    import synthscholar
    owl = Path(synthscholar.__file__).parent / "ontology" / "slr_ontology.owl.ttl"
    declared = set(rdflib.Graph().parse(owl).subjects())
    g = rdflib.Graph()
    g.parse(data=to_turtle(charted), format="turtle")
    used = set(g.predicates()) | set(g.objects(None, rdflib.RDF.type))
    assert not sorted(str(u) for u in used if str(u).startswith(SLR) and u not in declared)


def test_question_iri_is_stable_under_the_review(charted):
    rdflib = pytest.importorskip("rdflib")
    g = rdflib.Graph()
    g.parse(data=to_turtle(charted), format="turtle")
    qs = {str(s) for s in g.subjects(rdflib.RDF.type, rdflib.URIRef(SLR + "ResearchQuestion"))}
    assert any(u.endswith(":question:RQ4.5") or u.endswith("/question/RQ4.5") for u in qs)


def test_graph_merge_is_idempotent(charted):
    rdflib = pytest.importorskip("rdflib")
    from synthscholar.research_questions import add_to_graph

    g = rdflib.Graph()
    g.parse(data=to_turtle(charted), format="turtle")
    before = len(g)
    add_to_graph(g, build_index(charted))
    assert len(g) == before


def test_a_review_without_questions_is_untouched():
    result = _result()
    md, data = to_markdown(result), json.loads(to_json(result))
    assert "Research-Question Charting" not in md
    assert "research_questions" not in data
