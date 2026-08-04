# FastAPI Integration

This guide shows how to expose SynthScholar as an HTTP service, from a minimal
single-file app to production patterns with progress streaming, plan confirmation,
and polling.

## 1 — Minimal Complete App

A single-file `app.py` that you can copy-paste and run. Sync request/response
pattern — client makes one call, server runs the full review, returns the result.

```python
# app.py
import os
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from synthscholar import (
    PRISMAReviewPipeline,
    ReviewProtocol,
    CompareReviewResult,
    PRISMAReviewResult,
    to_markdown, to_json, to_bibtex,
    to_compare_markdown, to_compare_json,
)

app = FastAPI(title="SynthScholar API", version="0.2.9")

# Allow your UI origin
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://localhost:3000"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── Request schema ──────────────────────────────────────────────────────────
class ProtocolRequest(BaseModel):
    title: str
    objective: str = ""
    population: str = ""
    intervention: str = ""
    comparison: str = ""
    outcome: str = ""
    inclusion_criteria: str
    exclusion_criteria: str
    registration: str = ""


class ReviewRequest(BaseModel):
    protocol: ProtocolRequest
    model: str = "anthropic/claude-sonnet-4"
    rob_tool: str = "RoB 2"
    max_results: int = 20
    concurrency: int = 5
    auto: bool = True


class CompareRequest(ReviewRequest):
    compare_models: list[str]            # ≥ 2 models
    consensus_model: str | None = None


# ── Single-model review ─────────────────────────────────────────────────────
@app.post("/review")
async def run_review(req: ReviewRequest) -> dict:
    api_key = os.environ.get("OPENROUTER_API_KEY")
    if not api_key:
        raise HTTPException(500, "OPENROUTER_API_KEY not set")

    pipeline = PRISMAReviewPipeline(
        protocol=ReviewProtocol(**req.protocol.model_dump()),
        api_key=api_key,
        model_name=req.model,
        rob_tool=req.rob_tool,
        max_results=req.max_results,
        concurrency=req.concurrency,
    )

    try:
        result: PRISMAReviewResult = await pipeline.run(auto=req.auto)
    except Exception as exc:
        raise HTTPException(500, f"Pipeline failed: {exc}") from exc

    # model_dump(mode="json") returns the full structured result — every field
    # the non-compare UI renders (prisma_flow, evidence, screening, charting,
    # appraisal, grounding, bias, GRADE, etc.) is already in this object.
    return result.model_dump(mode="json")


# ── Compare-mode review ─────────────────────────────────────────────────────
@app.post("/review/compare")
async def run_compare(req: CompareRequest) -> dict:
    if len(set(req.compare_models)) < 2:
        raise HTTPException(400, "compare_models must contain ≥ 2 unique models")

    api_key = os.environ.get("OPENROUTER_API_KEY")
    if not api_key:
        raise HTTPException(500, "OPENROUTER_API_KEY not set")

    pipeline = PRISMAReviewPipeline(
        protocol=ReviewProtocol(**req.protocol.model_dump()),
        api_key=api_key,
        rob_tool=req.rob_tool,
        max_results=req.max_results,
        concurrency=req.concurrency,
    )

    try:
        result: CompareReviewResult = await pipeline.run_compare(
            models=req.compare_models,
            consensus_model=req.consensus_model,
        )
    except Exception as exc:
        raise HTTPException(500, f"Compare run failed: {exc}") from exc

    # Each model's full PRISMAReviewResult lives at model_results[i].result —
    # your UI can render every non-compare tab per model using this data.
    return result.model_dump(mode="json")


# ── Exports ──────────────────────────────────────────────────────────────────
from fastapi.responses import PlainTextResponse

@app.post("/review/export/{fmt}")
async def export_review(fmt: Literal["md", "json", "bib"], req: ReviewRequest):
    pipeline = PRISMAReviewPipeline(
        protocol=ReviewProtocol(**req.protocol.model_dump()),
        api_key=os.environ["OPENROUTER_API_KEY"],
        model_name=req.model,
    )
    result = await pipeline.run(auto=True)

    if fmt == "md":   return PlainTextResponse(to_markdown(result), media_type="text/markdown")
    if fmt == "json": return PlainTextResponse(to_json(result), media_type="application/json")
    if fmt == "bib":  return PlainTextResponse(to_bibtex(result), media_type="application/x-bibtex")
```

Run it:

```bash
export OPENROUTER_API_KEY="sk-or-..."
pip install fastapi uvicorn synthscholar
uvicorn app:app --reload
```

Call it:

```bash
curl -X POST http://localhost:8000/review \
  -H "Content-Type: application/json" \
  -d '{
    "protocol": {
      "title": "Machine learning for sepsis prediction",
      "inclusion_criteria": "adult ICU, ML methods, mortality outcome",
      "exclusion_criteria": "pediatric, reviews"
    },
    "model": "anthropic/claude-sonnet-4"
  }'
```

## 2 — Typed Python Client

For Python consumers, skip HTTP entirely and use the library directly:

```python
import asyncio
from synthscholar import PRISMAReviewPipeline, ReviewProtocol

async def main():
    protocol = ReviewProtocol(
        title="ML for sepsis prediction",
        inclusion_criteria="adult ICU, ML methods",
        exclusion_criteria="pediatric, reviews",
    )
    pipeline = PRISMAReviewPipeline(protocol=protocol, api_key="sk-or-...")

    # Option A — single model
    result = await pipeline.run(auto=True)
    print(f"Included: {len(result.included_articles)}")
    print(f"Synthesis: {result.synthesis.synthesis_text[:400]}")

    # Option B — compare mode
    compare = await pipeline.run_compare(
        models=["anthropic/claude-sonnet-4", "openai/gpt-4o"],
    )
    for run in compare.model_results:
        if run.succeeded:
            print(f"{run.model_name}: {len(run.result.included_articles)} articles")
    print("Consensus:", compare.merged.consensus_synthesis[:300])

asyncio.run(main())
```

## 3 — Server-Sent Events (progress streaming)

When a review takes minutes, stream progress to the browser instead of making
the client wait on one long HTTP request:

```python
from fastapi.responses import StreamingResponse
import asyncio, json

@app.post("/review/stream")
async def review_stream(req: ReviewRequest):
    pipeline = PRISMAReviewPipeline(
        protocol=ReviewProtocol(**req.protocol.model_dump()),
        api_key=os.environ["OPENROUTER_API_KEY"],
        model_name=req.model,
    )

    async def events():
        q: asyncio.Queue = asyncio.Queue()

        def on_update(msg: str):
            q.put_nowait({"type": "progress", "message": msg})

        async def run():
            try:
                result = await pipeline.run(update_callback=on_update, auto=True)
                q.put_nowait({"type": "done", "result": result.model_dump(mode="json")})
            except Exception as exc:
                q.put_nowait({"type": "error", "message": str(exc)})
            finally:
                q.put_nowait(None)

        asyncio.create_task(run())

        while True:
            item = await q.get()
            if item is None:
                break
            yield f"data: {json.dumps(item)}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream")
```

JavaScript client:

```js
const es = new EventSource("/review/stream", {
  method: "POST",
  body: JSON.stringify(protocol),
});
es.onmessage = (e) => {
  const data = JSON.parse(e.data);
  if (data.type === "progress") appendLog(data.message);
  if (data.type === "done")     { es.close(); renderResult(data.result); }
  if (data.type === "error")    { es.close(); showError(data.message); }
};
```

## 4 — Plan Confirmation (interactive)

When you don't pass `auto=True`, the pipeline pauses after generating a search
plan and waits for user approval. Use this pattern to wire it through HTTP:

```python
from synthscholar import ReviewPlan

pending_plans: dict[str, ReviewPlan] = {}
plan_decisions: dict[str, bool] = {}

@app.post("/review/interactive")
async def start_interactive(req: ReviewRequest):
    review_id = req.protocol.title[:40]    # use uuid in production

    pipeline = PRISMAReviewPipeline(
        protocol=ReviewProtocol(**req.protocol.model_dump()),
        api_key=os.environ["OPENROUTER_API_KEY"],
        model_name=req.model,
    )

    async def confirm(plan: ReviewPlan) -> bool:
        pending_plans[review_id] = plan
        for _ in range(300):           # wait up to 5 min
            await asyncio.sleep(1)
            if review_id in plan_decisions:
                return plan_decisions.pop(review_id)
        return False                    # timeout → reject

    result = await pipeline.run(plan_confirm_callback=confirm)
    return result.model_dump(mode="json")


@app.get("/plans/{review_id}")
def get_pending_plan(review_id: str):
    plan = pending_plans.get(review_id)
    if not plan:
        raise HTTPException(404, "No pending plan")
    return plan.model_dump(mode="json")


@app.post("/plans/{review_id}/decision")
def decide_plan(review_id: str, approved: bool):
    plan_decisions[review_id] = approved
    pending_plans.pop(review_id, None)
    return {"ok": True}
```

## 5 — Polling Fallback

For environments where SSE is blocked (some proxies, older mobile Safari),
kick the review off asynchronously and let clients poll:

```python
from uuid import uuid4

results: dict[str, dict] = {}

@app.post("/review/async")
async def start_async(req: ReviewRequest):
    review_id = str(uuid4())
    results[review_id] = {"status": "running"}

    async def run():
        pipeline = PRISMAReviewPipeline(
            protocol=ReviewProtocol(**req.protocol.model_dump()),
            api_key=os.environ["OPENROUTER_API_KEY"],
            model_name=req.model,
        )
        try:
            r = await pipeline.run(auto=True)
            results[review_id] = {"status": "done", "result": r.model_dump(mode="json")}
        except Exception as exc:
            results[review_id] = {"status": "error", "message": str(exc)}

    asyncio.create_task(run())
    return {"review_id": review_id}


@app.get("/review/async/{review_id}")
def poll(review_id: str):
    return results.get(review_id, {"status": "unknown"})
```

JavaScript:

```js
async function pollReview(id) {
  while (true) {
    const r = await fetch(`/review/async/${id}`).then(r => r.json());
    if (r.status === "done")  return r.result;
    if (r.status === "error") throw new Error(r.message);
    await new Promise(r => setTimeout(r, 2000));
  }
}
```

## 6 — Surfacing Provenance to the UI

Every `PRISMAReviewResult` carries the full process provenance — run configuration, plan iterations, search iterations, per-invocation telemetry, **per-publication source attribution** (`Article.source`), and **per-database PRISMA identification numbers** (`result.flow.db_*`). Expose it as a small helper endpoint:

```python
@app.get("/review/{review_id}/provenance")
async def get_provenance(review_id: str):
    """Return the iterative-vs-zero-shot summary + plan history for a finished review.

    Lightweight — the same information is on `result.run_configuration`,
    `result.plan_iterations`, etc. — but pre-aggregated for UI display.
    """
    result = REVIEW_RESULTS.get(review_id)  # your storage
    if not result:
        raise HTTPException(404)

    from collections import Counter
    invs = result.agent_invocations
    mode_counts = Counter(i.iteration_mode for i in invs)
    f = result.flow
    return {
        "configuration": result.run_configuration.model_dump() if result.run_configuration else None,
        "iteration_modes": dict(mode_counts),
        "n_invocations": len(invs),
        "total_input_tokens": sum(i.input_tokens for i in invs),
        "total_output_tokens": sum(i.output_tokens for i in invs),
        "plan_iterations": [pi.model_dump() for pi in result.plan_iterations],
        "search_iterations": [si.model_dump() for si in result.search_iterations],
        # Per-database PRISMA Item 16a identification numbers
        "prisma_identification": {
            "db_pubmed": f.db_pubmed,
            "db_biorxiv": f.db_biorxiv,
            "db_medrxiv": f.db_medrxiv,
            "db_related": f.db_related,
            "db_hops": f.db_hops,
            "db_other_sources": f.db_other_sources,  # dict[str, int]
            "total_identified": f.total_identified,
        },
        # Per-publication source provenance for the included corpus
        "included_sources": [
            {"pmid": a.pmid, "source": a.source, "doi": a.doi}
            for a in result.included_articles
        ],
    }
```

For UIs that want to **render the plan-iteration trail live during the run**, pair this with the SSE pattern: every time `pipeline.run()` calls `confirm_callback`, your handler can push the plan to the client and capture the operator's response. The captured plan iterations land on `result.plan_iterations` automatically when the run completes.

For audit-grade persistence (long after the request ends), enable migration 005 and the `review_telemetry` table is populated automatically — load it with:

```python
from synthscholar.cache.store import CacheStore

store = CacheStore(dsn=os.environ["SYNTHSCHOLAR_PG_DSN"])
await store.connect()
trail = await store.load_telemetry(review_id="my-review-id")
# trail["agent_invocations"]: list[dict] with full prompts + token counts
# trail["plan_iterations"]: list[dict] with operator feedback chain
await store.close()
```

See [the Provenance guide](provenance.md) for the field-by-field reference.

---

## 7 — Per-Disorder Synthesis Endpoint

`run_search_synthesis` lets the LLM choose the grouping dimension. When you want **strict, reproducible** strata — exactly one bucket per disorder — wire `run_per_disorder_synthesis` into a small endpoint that runs against a finished review's charted rubrics:

```python
from fastapi import HTTPException
from synthscholar.agents import (
    AgentDeps, disorder_labels_from_rubrics, run_per_disorder_synthesis,
)


class PerDisorderRequest(BaseModel):
    review_id: str
    min_articles_per_disorder: int = 1
    model: str | None = None  # optional override; falls back to the review's run model


@app.post("/review/{review_id}/per-disorder-synthesis")
async def per_disorder_synthesis(review_id: str, req: PerDisorderRequest):
    """Re-synthesize a finished review's included corpus, one bucket per disorder.

    Bucketing is deterministic (case-insensitive on the charted
    ``disorder_cohort`` field). Articles whose rubric carries no cohort are
    counted in ``unlabeled_count`` and excluded from synthesis.
    """
    result = REVIEW_RESULTS.get(review_id)  # your storage
    if not result:
        raise HTTPException(404, "review not found")
    if not result.data_charting_rubrics:
        raise HTTPException(409, "review has no charted rubrics — cannot bucket")

    labels = disorder_labels_from_rubrics(result.data_charting_rubrics)
    deps = AgentDeps(
        protocol=result.protocol,
        api_key=os.environ["OPENROUTER_API_KEY"],
        model_name=req.model or "anthropic/claude-sonnet-4",
    )
    synth = await run_per_disorder_synthesis(
        result.included_articles, labels, deps,
        topic=result.research_question,
        min_articles_per_disorder=req.min_articles_per_disorder,
    )
    return synth.model_dump()
```

Sample response:

```json
{
  "topic": "Speech-based screening across neurodegenerative and psychiatric disorders",
  "n_articles_synthesized": 18,
  "n_disorders": 3,
  "unlabeled_count": 1,
  "groups": [
    {"label": "Parkinson's disease", "n_studies": 8, "aggregate_finding": "...", "representative_pmids": ["..."]},
    {"label": "Alzheimer's disease", "n_studies": 6, "aggregate_finding": "...", "representative_pmids": ["..."]},
    {"label": "Major depressive disorder", "n_studies": 3, "aggregate_finding": "...", "representative_pmids": ["..."]}
  ],
  "overall_caveats": ""
}
```

Per-bucket calls run in parallel (`asyncio.gather`), so latency scales with the largest bucket plus one round-trip rather than the number of disorders. Sub-min-articles buckets are excluded from `groups` but their articles still count in `n_articles_synthesized`.

### 7a — Generalised per-group analysis endpoint (synthesis + Q&A per bucket)

The richer **`run_per_group_analysis`** lets the caller pick any rubric attribute as the grouping dimension and supply per-group questions. By default the pipeline auto-runs it post-charting (cached on `result.per_group_analysis`); the endpoint below also lets the UI re-run with different questions against an already-finished review's articles + rubrics:

```python
from typing import Optional
from synthscholar.agents import AgentDeps, run_per_group_analysis


class PerGroupRequest(BaseModel):
    dimension: str = "disorder_cohort"            # any rubric attribute
    default_questions: list[str] = []             # capped at 10
    per_group_questions: dict[str, list[str]] = {}  # capped at 10 per group
    min_articles_per_group: int = 1


@app.get("/review/{review_id}/per-group-analysis")
async def get_per_group_analysis(review_id: str):
    """Return the per-group analysis cached on the finished review.

    Idempotent — pure read of result.per_group_analysis. Returns 204 when no
    analysis was run for the review (the protocol's grouping_dimension was
    empty or no rubric carried that attribute).
    """
    result = REVIEW_RESULTS.get(review_id)
    if not result:
        raise HTTPException(404, "review not found")
    if not result.per_group_analysis:
        raise HTTPException(204, "no per-group analysis was run for this review")
    return result.per_group_analysis.model_dump()


@app.post("/review/{review_id}/per-group-analysis")
async def rerun_per_group_analysis(review_id: str, req: PerGroupRequest):
    """Re-bucket and re-answer with new dimension / questions.

    Useful when the UI surfaces the disorder grouping by default but the
    analyst wants to flip to study_design or country_region without
    re-running the full pipeline.
    """
    result = REVIEW_RESULTS.get(review_id)
    if not result:
        raise HTTPException(404, "review not found")
    if not result.data_charting_rubrics:
        raise HTTPException(409, "review has no charted rubrics — cannot bucket")

    deps = AgentDeps(
        protocol=result.protocol,
        api_key=os.environ["OPENROUTER_API_KEY"],
        model_name=result.protocol.title or "anthropic/claude-sonnet-4",
    )
    pg = await run_per_group_analysis(
        result.included_articles, result.data_charting_rubrics, deps,
        dimension=req.dimension,
        default_questions=req.default_questions,
        per_group_questions=req.per_group_questions,
        topic=result.research_question,
        min_per_group=req.min_articles_per_group,
    )
    return pg.model_dump()
```

Sample response (one group with one question):

```json
{
  "dimension": "disorder_cohort",
  "topic": "Speech-based screening",
  "n_articles_synthesized": 20,
  "n_groups": 4,
  "unlabeled_count": 1,
  "groups": [
    {
      "label": "Depression",
      "n_studies": 16,
      "summary": {
        "label": "Depression",
        "n_studies": 16,
        "aggregate_finding": "16 studies reporting AUC 0.79–0.91...",
        "representative_pmids": ["12345678", "23456789"]
      },
      "answers": [
        {
          "question": "What severity scales are reported?",
          "answer": "PHQ-9 in 11 studies (n=2840), HAM-D in 4 studies (n=412)...",
          "supporting_pmids": ["12345678", "23456789", "34567890"],
          "caveats": ""
        }
      ]
    }
  ]
}
```

Both endpoints share the model: each group carries `summary` (the existing narrative `GroupSummary`) plus `answers: list[GroupQuestionAnswer]`. The hard cap is 10 questions per group (validated at the model level — POSTing 11 returns a 422 from FastAPI). Per-group keys in `per_group_questions` match bucket labels case-insensitively, so `"DEPRESSION"` matches a `Depression` bucket. Bucketing on a non-existent rubric attribute returns 422 with a precise error.

---

## 8 — Production Notes

- **API key management**: don't accept the OpenRouter key over HTTP — keep it in `OPENROUTER_API_KEY` on the server. Your frontend never sees it.
- **Timeouts**: reviews can take 5–30 minutes. Raise `uvicorn --timeout-keep-alive 1800` and your reverse-proxy timeouts accordingly, or use the polling pattern.
- **Concurrency**: `concurrency=5` ⇒ 5 parallel LLM calls per article-processing stage. Bump to 10–20 for larger reviews; costs scale linearly.
- **PostgreSQL caching + telemetry**: pass `pg_dsn=` to `PRISMAReviewPipeline` and near-duplicate protocols are served in seconds. Apply migration 005 to also persist the per-run provenance trail (`review_telemetry`).
- **Background workers**: for heavy usage, move `pipeline.run()` off the request thread into Celery / RQ / arq and keep FastAPI just for submission + status.
- **CORS + auth**: scope `CORSMiddleware` tightly, and put this behind your own auth layer (JWT, session, API key).
