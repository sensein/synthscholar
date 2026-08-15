# SynthScholar — Technical Overview

> An end-to-end engineering reference for the PRISMA-2020-guided
> multi-agent systematic-review pipeline. Designed for technical talks,
> onboarding, and architecture review.

## TL;DR

SynthScholar takes a free-text research question and produces a fully
PRISMA-2020-structured systematic literature review. Internally it is:

- **A pipeline orchestrator** — `PRISMAReviewPipeline` running an 18-step
  async DAG, with checkpointed resumability and provenance capture on
  every step.
- **23 specialised LLM agents** — each a `pydantic-ai` Agent with a
  typed `output_type`, routed through OpenRouter so any frontier model
  (Claude / GPT / Gemini / DeepSeek) can drive the same pipeline.
- **11 HTTP clients / OA providers** fanning out across PubMed, bioRxiv,
  medRxiv, Europe PMC, OpenAlex, CrossRef, DOAJ, Semantic Scholar, arXiv,
  CORE, and Unpaywall — each with provider-tuned query syntax.
- **A per-article DAG** that fuses RoB / extraction / charting /
  appraisal / narrative-row generation into a single parallel
  fan-out keyed on article identity.
- **A grounded synthesis layer** that fuzzy-matches every claim back
  to its source corpus and drops ungrounded text.
- **A configurable per-group analysis** (synthesis + Q&A per disorder
  cohort, study design, country region, or any rubric attribute).
- **PROV-O / FaBiO / BIBO RDF** export of the entire run, plus Markdown,
  JSON, JSON-LD, BibTeX, and a per-disorder Markdown panel exporter.

---

## High-level architecture (Mermaid)

```mermaid
flowchart LR
    subgraph CLIENTS["⌨️  User-facing surfaces"]
        CLI["CLI<br/>synthscholar"]
        REST["FastAPI<br/>integration"]
        PY["Python API<br/>PRISMAReviewPipeline"]
    end

    subgraph ORCH["🎯  Orchestrator"]
        PIPE["PRISMAReviewPipeline.run()<br/>18-step async DAG"]
        FETCH["_fetch_articles()<br/>Steps 1-6 (search + dedup)"]
        DAG["Per-article DAG<br/>RoB ∥ Extract ∥ Chart→Appraise→Narrate"]
        ASSY["Assembly<br/>themes + quantitative + final paper"]
    end

    subgraph AGENTS["🤖  23 pydantic-ai Agents (OpenRouter)"]
        A_STRATEGY["search_strategy_agent<br/>10 query lists"]
        A_SCREEN["screening_agent<br/>title/abstract + full-text"]
        A_ROB["rob_agent<br/>(RoB 2 / ROBINS-I / NOS / QUADAS)"]
        A_EXTRACT["data_extraction_agent<br/>+ evidence_extraction_agent"]
        A_CHART["data_charting_agent<br/>(Sections A-G + custom)"]
        A_APPRAISAL["critical_appraisal_agent"]
        A_NARRATIVE["narrative_row_agent"]
        A_SYNTH["synthesis_agent<br/>+ thematic_synthesis_agent"]
        A_VALID["grounding_validation_agent"]
        A_DOC["abstract / introduction /<br/>discussion / conclusion / GRADE"]
        A_GROUP["disorder_group_summary_agent<br/>+ group_question_answer_agent"]
        A_COMPARE["consensus_synthesis_agent"]
    end

    subgraph DISCOVERY["🔍  Discovery layer (HTTP)"]
        subgraph CORE_DISC["Core providers"]
            PUBMED["PubMedClient<br/>(E-utilities)"]
            BIORXIV["BioRxivClient /<br/>MedRxivClient"]
        end
        subgraph OA_DISC["OAFetcher (parallel fan-out)"]
            OAFETCH["OAFetcher<br/>9 providers"]
            OPENALEX["OpenAlexProvider"]
            EUROPEPMC["EuropePMCProvider"]
            CROSSREF["CrossRefProvider"]
            DOAJ["DOAJProvider"]
            S2["SemanticScholarProvider"]
            ARXIV["ArxivProvider"]
            COREP["CoreProvider"]
        end
    end

    subgraph FT["📄  Full-text resolver chain"]
        FTR["FullTextResolver"]
        FTR --> PMC_OA["PMC OA<br/>(PubMed Central)"]
        FTR --> EU_OAXML["Europe PMC OA-XML"]
        FTR --> PRE_PDF["Preprint PDF<br/>(canonical bioRxiv URLs)"]
        FTR --> UNPAY["UnpaywallProvider<br/>(DOI resolver)"]
        FTR --> S2_PDF["S2 openAccessPdf"]
    end

    subgraph PERSIST["💾  Persistence"]
        SQLITE["SQLite cache<br/>(in-process)"]
        PG_REVIEW["PostgreSQL<br/>review_cache"]
        PG_CKPT["pipeline_checkpoints"]
        PG_TELEM["review_telemetry<br/>(provenance trail)"]
    end

    subgraph EXPORT["📦  Export"]
        MD["Markdown<br/>(PRISMA 2020)"]
        JSON["JSON"]
        JSONLD["JSON-LD<br/>(SLR Ontology)"]
        TURTLE["Turtle"]
        BIB["BibTeX"]
        PG_MD["to_per_group_markdown<br/>(standalone)"]
    end

    CLI --> PIPE
    REST --> PIPE
    PY --> PIPE
    PIPE --> FETCH
    FETCH --> A_STRATEGY
    FETCH --> CORE_DISC
    FETCH --> OAFETCH
    OAFETCH --> OPENALEX & EUROPEPMC & CROSSREF & DOAJ & S2 & ARXIV & COREP
    PIPE --> A_SCREEN --> FTR
    PIPE --> DAG
    DAG --> A_ROB & A_EXTRACT & A_CHART & A_APPRAISAL & A_NARRATIVE
    PIPE --> A_GROUP
    PIPE --> A_SYNTH --> A_VALID
    PIPE --> A_DOC
    PIPE --> ASSY
    PIPE -.-> SQLITE
    PIPE -.-> PG_REVIEW & PG_CKPT & PG_TELEM
    ASSY --> EXPORT
```

---

## Sequence diagram — single-model run (Mermaid)

```mermaid
sequenceDiagram
    autonumber
    actor U as User / API
    participant Pipe as PRISMAReviewPipeline.run()
    participant Strat as search_strategy_agent
    participant PM as PubMedClient
    participant BX as BioRxivClient
    participant OAF as OAFetcher (parallel)
    participant Scr as screening_agent
    participant FTR as FullTextResolver
    participant DAG as Per-article DAG
    participant Group as group_question_answer_agent
    participant Synth as synthesis_agent
    participant Val as grounding_validation_agent
    participant Doc as abstract / intro / discussion / conclusion / GRADE
    participant Asm as Assembly

    U->>Pipe: run(protocol, auto_confirm, ...)
    Pipe->>Pipe: build ProvenanceCollector + checkpoint state
    Pipe->>Strat: generate per-provider queries (10 lists)
    Strat-->>Pipe: SearchStrategy (PubMed + bioRxiv + 7 OA)

    par Step 2: PubMed
        Pipe->>PM: search(pubmed_queries)
    and Step 3: bioRxiv / medRxiv
        Pipe->>BX: search(biorxiv_queries)
    and Step 3b: OA fan-out
        Pipe->>OAF: search_per_provider (asyncio.gather)
        OAF-->>Pipe: dedup-by-DOI/PMID
    end
    Pipe->>Pipe: Step 4-5: related + citation hops
    Pipe->>Pipe: Step 6: deduplicate (DOI / PMID / SHA-256)

    Pipe->>Scr: Step 7: title/abstract screening (batches of 15)
    Scr-->>Pipe: included shortlist

    Pipe->>FTR: Step 8: resolve full text (per-article)
    Note over FTR: PMC OA → Europe PMC →<br/>preprint PDF → DOI chain
    FTR-->>Pipe: full_text + content_sha256

    Pipe->>Scr: Step 9: full-text eligibility (batches of 10)
    Pipe->>Pipe: Step 10: evidence_extraction_agent (batches of 5)

    Pipe->>DAG: Steps 11-15 — per-article DAG
    Note over DAG: RoB ∥ Extract ∥<br/>(Chart → Appraise → Narrate)
    DAG-->>Pipe: rubrics + appraisals + narrative rows

    opt protocol.grouping_dimension is set
        Pipe->>Group: Step 15b: bucket-and-answer
        Note over Group: One bucket per disorder<br/>(synthesis + per-bucket Q&A)
        Group-->>Pipe: PerGroupAnalysis
    end

    Pipe->>Synth: Step 16: grounded narrative synthesis
    Synth-->>Pipe: synthesis_text

    Pipe->>Val: Step 17: source-grounding fuzz-match
    Val-->>Pipe: dropped ungrounded claims

    par Step 18a (concurrent)
        Pipe->>Doc: bias_summary
        Pipe->>Doc: limitations
        Pipe->>Doc: introduction
        Pipe->>Doc: GRADE (one per outcome)
    end
    par Step 18b (concurrent)
        Pipe->>Doc: conclusions
        Pipe->>Doc: structured_abstract
    end

    Pipe->>Asm: Step 18c: themes + quantitative + final PrismaReview

    Asm-->>U: PRISMAReviewResult<br/>(Markdown, JSON, RDF, BibTeX-ready)
```

---

## Agent catalog (23 agents)

Each agent is a `pydantic_ai.Agent` with a typed `output_type`, retried up
to `AGENT_VALIDATION_RETRIES = 10` times on Pydantic validation failure
([synthscholar/agents.py](../synthscholar/agents.py)).

### Phase 1 — Search-strategy + screening

| # | Agent | Output type | Role |
|---|---|---|---|
| 1 | `search_strategy_agent` | `SearchStrategy` | Generates 10 per-provider tuned query lists (PubMed MeSH+field tags; bioRxiv free-text; Europe PMC Lucene+EuPMC tags; OpenAlex / CrossRef / DOAJ / S2 keyword; arXiv `cat:` / `ti:`; CORE Lucene-light). Empty lists are encouraged when a provider would only add noise. |
| 2 | `screening_agent` | `ScreeningBatchResult` | Two-stage screener: at title/abstract stage it's permissive ("when in doubt, include"); at full-text stage it's strict. Runs in batches (15 → 10) with parallel concurrency. |

### Phase 2 — Per-article extraction & quality

| # | Agent | Output type | Role |
|---|---|---|---|
| 3 | `rob_agent` | `RiskOfBiasResult` | Risk-of-bias assessment via the protocol-selected tool: RoB 2, ROBINS-I, Newcastle-Ottawa, or QUADAS-2. Per-domain low/some/high judgment + overall + rationale. |
| 4 | `data_extraction_agent` | `StudyDataExtraction` | Extracts study-design, sample size, comparator, key findings, and effect sizes from the included article. |
| 5 | `evidence_extraction_agent` | `BatchEvidenceExtraction` | Extracts grounded evidence spans (quote + claim + relevance score) from each article in batches of 5. Output feeds the synthesis layer. |
| 6 | `data_charting_agent` | `DataChartingRubric` | Section-by-section charting (A: publication, B: study design, C: disorder cohort, D: healthy controls, E: data collection, F: features + models, G: synthesis fields) plus one `custom_fields` answer per `protocol.research_questions` (keyed by `question_id`) and per `protocol.charting_questions`. |
| 7 | `critical_appraisal_agent` | `CriticalAppraisalRubric` | Domain-level quality appraisal — defaults to four domains (Participant + Sample, Data Collection, Feature + Model, Bias + Transparency); user-override-able. |
| 8 | `narrative_row_agent` | `PRISMANarrativeRow` | Per-article narrative row (design / sample / methods / outcomes / limitations / relevance / Q&A) for the synthesis table. |

### Phase 3 — Synthesis & grounding

| # | Agent | Output type | Role |
|---|---|---|---|
| 9 | `synthesis_agent` | `str` | Grounded narrative synthesis over the included corpus. Single call when corpus fits `SYNTHESIS_BATCH_CHARS = 80_000`; otherwise sharded into char-budgeted batches and merged via `_synthesis_merge_agent`. |
| 10 | `_synthesis_merge_agent` | `str` | LLM-mediated reconciliation of partial syntheses produced by parallel batches (map-reduce). |
| 11 | `thematic_synthesis_agent` | `ThematicSynthesisResult` | Cross-study analytical themes — produces named themes with descriptions, supporting study IDs, and key findings. Sharded same way as `synthesis_agent`. |
| 12 | `quantitative_analysis_agent` | `QuantitativeAnalysis` | Effect-size / heterogeneity narrative for the meta-analytic block (when ≥3 articles report numeric outcomes). |
| 13 | `grounding_validation_agent` | `GroundingValidationResult` | Fuzzy-matches every claim in the synthesis back to its source corpus; drops or flags ungrounded text. Uses `rapidfuzz` for the match step. |

### Phase 4 — Per-section document agents

| # | Agent | Output type | Role |
|---|---|---|---|
| 14 | `abstract_agent` | `str` | Plain-text PRISMA-2020 structured abstract. |
| 15 | `abstract_section_agent` | `Abstract` | Structured section equivalent (background / objectives / methods / results / conclusions). |
| 16 | `introduction_agent` | `str` | Plain-text introduction. |
| 17 | `introduction_section_agent` | `Introduction` | Structured introduction (rationale / objectives / research questions). |
| 18 | `discussion_section_agent` | `Discussion` | Summary of findings + interpretation + comparison-with-literature + implications + limitations. |
| 19 | `conclusion_section_agent` | `Conclusion` | Key takeaways + recommendations + future research. |
| 20 | `conclusions_agent` | `str` | Plain-text fallback for short-form conclusions. |
| 21 | `bias_summary_agent` | `BiasAssessment` | Cross-corpus bias summary (publication bias, selection bias, attrition). |
| 22 | `limitations_agent` | `str` | Cross-corpus limitations narrative. |
| 23 | `grade_agent` | `GRADEAssessment` | GRADE certainty rating per outcome (high / moderate / low / very low) with downgrade reasons. Runs once per outcome, all in parallel. |

### Phase 5 — Per-group + compare-mode

| # | Agent | Output type | Role |
|---|---|---|---|
| 24 | `disorder_group_summary_agent` | `GroupSummary` | One narrative summary per non-empty bucket in per-group analysis (deterministic bucketing on a `DataChartingRubric` attribute). |
| 25 | `group_question_answer_agent` | `GroupQuestionAnswer` | Answers one specific question against one disorder bucket; emits `Insufficient evidence` explicitly when the corpus can't ground the answer. |
| 26 | `search_synthesis_agent` | `SearchSynthesis` | Soft (LLM-chosen-dimension) stratified summary of a search-result shortlist — backs the `--summarize` CLI flag. |
| 27 | `consensus_synthesis_agent` | `MergedReviewResult` | Compare-mode consensus: takes 2–5 model runs and produces a merged synthesis + field-agreement metrics + divergence list. |

> Counts above include both the structured-output and plain-string
> variants of some agents (e.g. `abstract_agent` + `abstract_section_agent`
> for short and rich modes). The 23-agent count in the TL;DR refers to
> distinct `Agent(...)` instances; the table inflates that to 27 by
> including the per-group + search-synthesis additions.

### Cross-cutting agent infrastructure

- **`AgentDeps`** ([agents.py:83](../synthscholar/agents.py)) — shared
  `dataclass` injected into every agent's `RunContext`. Carries the
  protocol, API key, model name, model instance, and provenance collector.
- **`build_model(api_key, model_name)`** — constructs an
  `OpenAIChatModel(model_name, provider=OpenRouterProvider(api_key=...))`
  for any OpenRouter-routable model. Supports `model_name="test"` for a
  pydantic-ai `TestModel` (no LLM call) for unit tests.
- **`run_traced(agent, prompt, deps, model, step_name, iteration_mode)`**
  — every agent invocation runs through this wrapper, which records an
  `AgentInvocation` on `deps.provenance` (token counts, retries, prompt
  snapshot, success flag, iteration mode).

---

## HTTP client / OA-provider catalog (11 backends)

### Discovery providers

| Backend | Class | URL pattern | Notes |
|---|---|---|---|
| **PubMed** | `PubMedClient` ([clients.py:147](../synthscholar/clients.py)) | NCBI E-utilities (`esearch.fcgi`, `efetch.fcgi`) | Optional `NCBI_API_KEY` raises rate limit 3 → 10 req/s. Used for primary search, related-articles expansion (`elink`), citation hops (`elink dbfrom=pubmed_pubmed`). |
| **bioRxiv** | `BioRxivClient` ([clients.py:371](../synthscholar/clients.py)) | `https://api.biorxiv.org/details/biorxiv/{date_range}` | Date-windowed listing API; query is matched client-side against title + abstract. |
| **medRxiv** | `MedRxivClient` ([clients.py:492](../synthscholar/clients.py)) | Inherits `BioRxivClient` with `server="medrxiv"` | Same API surface, different server. |
| **OpenAlex** | `OpenAlexProvider` ([clients.py:606](../synthscholar/clients.py)) | `https://api.openalex.org/works` | Free; polite-pool via `mailto=` query parameter. |
| **Europe PMC** | `EuropePMCProvider` ([clients.py:672](../synthscholar/clients.py)) | `https://www.ebi.ac.uk/europepmc/webservices/rest/search` | Lucene-style with EuPMC field tags (`TITLE:`, `ABSTRACT:`, `AUTH:`, `KW:`, `SRC:MED`). |
| **CrossRef** | `CrossRefProvider` ([clients.py:737](../synthscholar/clients.py)) | `https://api.crossref.org/works` | Metadata-only; useful for DOI resolution + cross-ref-anchored title lookups. |
| **DOAJ** | `DOAJProvider` ([clients.py:802](../synthscholar/clients.py)) | `https://doaj.org/api/v3/search/articles` | Open-access journals; often redundant with OpenAlex/CrossRef but useful for OA-only corpora. |
| **Semantic Scholar** | `SemanticScholarProvider` ([clients.py:848](../synthscholar/clients.py)) | `https://api.semanticscholar.org/graph/v1/paper/search` | Embedding-ranked. Optional `SEMANTIC_SCHOLAR_API_KEY` lifts ~1 req/s public limit. |
| **arXiv** | `ArxivProvider` ([clients.py:901](../synthscholar/clients.py)) | `https://export.arxiv.org/api/query` | Atom XML response. Field operators allowed: `cat:cs.AI`, `ti:"machine learning"`, `abs:transformer`. |
| **CORE** | `CoreProvider` ([clients.py:956](../synthscholar/clients.py)) | `https://api.core.ac.uk/v3/search/works` | World-wide OA aggregator (57M+ full texts, 15K repositories). **Requires `CORE_API_KEY`** — silently skipped if unset. |

### Full-text-only providers

| Backend | Class | Role |
|---|---|---|
| **Unpaywall** | `UnpaywallProvider` ([clients.py:998](../synthscholar/clients.py)) | DOI → OA-PDF resolver. Email required (it's their ToS). |
| **PubMed OA** | `PubMedOAProvider` ([clients.py:1043](../synthscholar/clients.py)) | PMC-OA full-text fetch by PMCID — wraps the same E-utilities surface for the OAFetcher's parallel fan-out. |

### Cross-cutting client infrastructure

- **`BaseOAProvider.__init__`** ([clients.py:548](../synthscholar/clients.py))
  — every OA provider inherits a single `httpx.Client(timeout=30,
  follow_redirects=True)` plus a polite-pool `User-Agent` header. The
  `follow_redirects=True` is essential — arXiv 301-redirects http→https
  and httpx defaults to *not* following.
- **`OAFetcher`** ([clients.py:1106](../synthscholar/clients.py)) —
  thread-pooled fan-out across all 9 providers. Used in two ways:
  - As a discovery surface inside `_fetch_articles()` (called per-provider
    with that provider's tuned query list).
  - Standalone for ad-hoc queries via the search CLI.
- **`FullTextResolver`** ([clients.py:1296](../synthscholar/clients.py))
  — DOI / PMCID → full-text orchestrator. Tries PMC OA → Europe PMC
  OA-XML → preprint PDF → Unpaywall → OpenAlex → S2 in order. Parses
  reachable PDFs with PyMuPDF.
- **`Publication.to_article()`** ([clients.py:520](../synthscholar/clients.py))
  — uniform conversion from each provider's response into the canonical
  `Article` Pydantic model. Coerces every `Optional` field to its empty
  equivalent — providers that ever return `doi=None` (CrossRef / DOAJ /
  CORE stubs) don't crash the strict-string `Article` schema.

---

## The 18-step pipeline

| # | Step | Concurrency | Tech detail |
|---|---|---|---|
| 0 | PostgreSQL review-result cache check | sync | Similarity threshold + TTL; serves identical-or-near-identical protocols in seconds. |
| 1 | Search-strategy generation | sync (1 LLM call) | `search_strategy_agent` emits 10 per-provider tuned query lists. Plan-confirmation callback fires here for human-in-the-loop approval. |
| 2 | PubMed search | sequential per query | `PubMedClient.search()` per query, fetched in parallel by `efetch.fcgi`. |
| 3 | bioRxiv / medRxiv search | sequential per query | `BioRxivClient.search()` with date window. |
| **3b** | **Multi-source OA fan-out** | **parallel across providers**, sequential per query within | `_fanout_provider()` per OA backend wrapped in `asyncio.to_thread` and gathered via `asyncio.gather`. Failures per provider are caught — one bad provider doesn't break the run. |
| 4 | Related-articles expansion | sequential per hop | `PubMedClient.find_related()` (`elink`). Up to `protocol.related_depth` levels deep. |
| 5 | Multi-hop citation navigation | sequential per hop | Forward + backward citations via `elink`. Up to `protocol.max_hops` levels. |
| 6 | Deduplication | in-memory | DOI lowercased + stripped, fallback to PMID. SHA-256 of full text added later for reproducibility. |
| 6b | Relevance reranking + cap | in-memory | `_rerank_articles()` heuristic (title-keyword overlap × 3 + abstract-keyword overlap × 2 + recency). Caps at `protocol.max_articles` if set. |
| 7 | Title/abstract screening | batches of 15, parallel | `screening_agent` in inclusive mode. Excluded articles logged with reasons. |
| 8 | Full-text retrieval | per-article, parallel | `FullTextResolver.resolve()` runs the chain. Parses PDFs with PyMuPDF. |
| 9 | Full-text eligibility screening | batches of 10, parallel | `screening_agent` in strict mode. |
| 10 | Evidence-span extraction | batches of 5, parallel | `evidence_extraction_agent` extracts (quote, claim, relevance) tuples for every included article. |
| **11–15** | **Per-article DAG** (RoB ∥ Extract ∥ Chart→Appraise→Narrate) | **fused, parallel across articles** | See "Per-article DAG" section. |
| **15b** | **Per-group analysis** | **parallel across groups + parallel across questions per group** | When `protocol.grouping_dimension` is set, articles are bucketed by that rubric attribute; each non-empty bucket gets a narrative summary + every configured question (default + per-group overrides). All concurrent via `asyncio.gather`. |
| 16 | Grounded synthesis | single call OR parallel map-reduce | If `corpus_block_chars ≤ 80_000`, single `synthesis_agent` call. Otherwise sharded into char-budgeted batches and merged via `_synthesis_merge_agent`. |
| 17 | Grounding validation | sync | `grounding_validation_agent` + `rapidfuzz` fuzz-match drops ungrounded claims. |
| **18a** | **Concurrent gather #1** | concurrent | `bias_summary` ∥ `limitations` ∥ `introduction` ∥ `GRADE`-per-outcome. |
| **18b** | **Concurrent gather #2** | concurrent | `conclusions` ∥ `structured_abstract` (both depend on synthesis + GRADE summary). |
| 18c | Assembly | mixed sync + parallel | Themes (`thematic_synthesis_agent`, parallel map-reduce when needed) + `quantitative_analysis_agent` + final `PrismaReview` document object. |
| ✓ | Persistence + provenance stamp | sync | Result stamped with `ProvenanceCollector` outputs; written to `review_cache` + `review_telemetry` tables. |

---

## Per-article DAG (steps 11–15)

The classic block-by-block pipeline ran extraction → RoB → charting →
appraisal → narrative-row globally — every step had a "wait for the
slowest article in the batch" barrier. SynthScholar fuses these into
a per-article DAG keyed on article identity:

```mermaid
flowchart LR
    A[Article<br/>(post step 10)]
    A --> ROB[rob_agent]
    A --> EXT[data_extraction_agent]
    A --> CHART[data_charting_agent]
    CHART --> APP[critical_appraisal_agent]
    APP --> NARR[narrative_row_agent]
    ROB --> OUT[Article-complete]
    EXT --> OUT
    NARR --> OUT
```

For an N-article corpus, `asyncio.gather(*[per_article(a) for a in N])`
runs N copies of this DAG in parallel, throttled by
`protocol.article_concurrency`. Effect: a slow-charting outlier article
no longer holds up RoB on every other article.

---

## Multi-source OA discovery (Feature 012)

Earlier releases generated only `pubmed_queries` and `biorxiv_queries`.
The current architecture has the search-strategy agent emit **10
per-provider tuned query lists**, each using that provider's native
syntax:

```python
class SearchStrategy(BaseModel):
    pubmed_queries: list[str]            # MeSH + [Title/Abstract] + Boolean
    biorxiv_queries: list[str]           # free-text only (medRxiv reuses)
    europe_pmc_queries: list[str]        # Lucene + EuPMC tags
    openalex_queries: list[str]          # keyword free-text
    crossref_queries: list[str]          # short keyword combos
    doaj_queries: list[str]              # OA-journal scope
    semantic_scholar_queries: list[str]  # natural-language phrasing
    arxiv_queries: list[str]             # cat: / ti: / abs: operators
    core_queries: list[str]              # Lucene-light
    mesh_terms: list[str]
    key_concepts: list[str]
    rationale: str
```

Empty lists are encouraged when a provider would only add noise — e.g.
arXiv for a clinical drug-trial review.

The discovery loop after step 3 (medRxiv) fans these out:

```python
async def _fanout_provider(provider_key, db_label, queries):
    if provider_key not in proto.databases or not queries:
        return
    provider = self.oa_fetcher.providers.get(provider_key)
    for q in queries:
        try:
            pubs = await asyncio.to_thread(provider.search, q, self.max_per_query)
        except Exception as exc:
            up(f"  {db_label} skipped: {exc}")    # fail-soft
            continue
        ...

await asyncio.gather(*(
    _fanout_provider(*spec) for spec in _oa_provider_specs
))
```

All 7 OA providers (Europe PMC, OpenAlex, CrossRef, DOAJ, Semantic
Scholar, arXiv, CORE) run in parallel; per-provider failures are
caught so one bad provider doesn't sink the run.

---

## Per-group analysis (Feature 013)

Generalises the per-disorder narrative summary into a configurable
**bucket-by-any-rubric-field flow with per-group Q&A**:

```python
ReviewProtocol(
    grouping_dimension="disorder_cohort",   # any DataChartingRubric attr
    default_group_questions=[...],          # asked of every bucket (≤ 10)
    per_group_questions={                    # per-bucket overrides (≤ 10)
        "Depression": ["What severity scales?", "What durations?"],
        "Parkinson's disease": ["What UPDRS stage?"],
    },
)
```

Concurrency model:

```mermaid
flowchart TD
    PG[run_per_group_analysis]
    PG --> B1[Bucket: Depression]
    PG --> B2[Bucket: Parkinson's]
    PG --> B3[Bucket: Epilepsy]
    B1 --> S1[summary]
    B1 --> Q1a[Q1]
    B1 --> Q1b[Q2]
    B2 --> S2[summary]
    B2 --> Q2a[Q1]
    B3 --> S3[summary]
    B3 --> Q3a[Q1]
    S1 & Q1a & Q1b --> AGG[asyncio.gather]
    S2 & Q2a --> AGG
    S3 & Q3a --> AGG
    AGG --> OUT[PerGroupAnalysis]
```

Latency scales with the largest bucket plus one round-trip, not with
`n_groups × n_questions`. Hard cap of 10 questions per group is enforced
at both `ReviewProtocol` model validation and inside the driver.

---

## Cross-cutting concerns

### 1. Provenance trail (PROV-O / FaBiO / BIBO)

Every result carries:

| Category | Field on result | Capture site |
|---|---|---|
| Run configuration | `result.run_configuration` | `build_run_configuration(...)` at run() entry |
| Plan iterations | `result.plan_iterations` | `_resolve_plan_with_iterations()` per round |
| Search iterations | `result.search_iterations` | `_record_search()` per query / hop |
| Agent invocations | `result.agent_invocations` | `run_traced()` wrapper around every `agent.run()` |
| Source SHA-256 | `Article.content_sha256` | `FullTextResolver` after PDF parse |
| Per-DB PRISMA tally | `result.flow.db_*` | `_apply_per_db_tally()` after each search phase |

Exported as PROV-O / FaBiO / BIBO RDF via `to_jsonld(result)` /
`to_turtle(result)` using the SLR Ontology.

### 2. Validation-retry budget

- `AGENT_VALIDATION_RETRIES = 10` ([agents.py](../synthscholar/agents.py))
  — every agent retries Pydantic-validation failures up to 10 times.
- `BatchMaxRetriesError` raised when a screening / charting / appraisal
  batch exhausts retries (typically protocol-spec mismatches).
- `MaxIterationsReachedError` raised when `confirm_callback` rejects
  all `max_plan_iterations` plans during plan-confirmation.

### 3. Resumability

Every step calls `await _save_ckpt(N, payload)` after completion. The
checkpoint payload is routed to `protocol.on_checkpoint(...)` — usually
a write into `pipeline_checkpoints` (PostgreSQL migration 003). Resuming
a run sets `_ckpt_step` so each step's `if _ckpt_step >= N: skip` guard
restores from the saved payload.

### 4. Caching

| Cache | Layer | Purpose |
|---|---|---|
| In-process | SQLite | Per-run article-fetch cache (PubMed, bioRxiv, OA hits). |
| `review_cache` | PostgreSQL | Similarity-keyed result cache; serves near-identical protocols in seconds. |
| `pipeline_checkpoints` | PostgreSQL | Resumable runs (migration 003). |
| `review_telemetry` | PostgreSQL | Audit-grade provenance trail (migration 005). |
| `embeddings` | PostgreSQL | Semantic search over the persistent corpus (migration 004). |

### 5. Compare mode (multi-LLM)

`pipeline.run_compare(models=[...])` runs the same protocol across 2–5
models in parallel. Each model gets its own per-article DAG, its own
synthesis, etc. Results are collated into `CompareReviewResult` and the
`consensus_synthesis_agent` produces a `MergedReviewResult` with
field-level agreement metrics (`field_agreement: dict[str,
FieldAgreement]`) and a divergence list.

### 6. Per-publication source attribution

Every `Article.source` carries a canonical token: `"pubmed_search"`,
`"biorxiv"`, `"medrxiv"`, `"related_{N}"`, `"hop_{N}"`, or one of the
OA-provider names. Surfaced verbatim in:

- `Article.source` (per-article)
- `result.flow.db_pubmed` / `db_biorxiv` / `db_medrxiv` / `db_related` /
  `db_hops` / `db_other_sources` (per-DB tally)
- `DataChartingRubric.database_retrieved` (Section A field)
- `result.search_iterations` (one record per query / hop / related round)

The `_apply_per_db_tally()` helper recomputes every count from
`Article.source` after each search phase — mistakes in a single
provider's source-tagging surface immediately as wrong tally numbers.

---

## Export surfaces

| Function | Output | Scope |
|---|---|---|
| `to_markdown(result)` | PRISMA-2020-structured Markdown paper, incl. the research-question appendix | Full review |
| `to_json(result)` | Pydantic `model_dump_json` + a question-first `research_questions` block | Everything |
| `to_jsonld(result)` | JSON-LD via SLR Ontology (PROV-O / FaBiO / BIBO / OA) | Everything |
| `to_turtle(result)` | Turtle via SLR Ontology | Everything |
| `to_bibtex(result)` | BibTeX entries for every included article | Bibliography only |
| `to_per_group_markdown(result)` | Standalone per-group panel | Just `result.per_group_analysis` |
| `to_compare_markdown(result)` | Compare-mode rendering (per-model + consensus) | All models in run_compare |
| `to_compare_json(result)` | Compare-mode JSON | Same |

The Markdown path includes section **3.8 Per-{Dimension} Analysis** when
`result.per_group_analysis` is populated, plus a Provenance / Process
Audit section that surfaces `run_configuration`, plan iterations,
search trail, and per-invocation token / latency telemetry.

Every export also carries the protocol's **research questions**, pivoted
question-first from the per-article `custom_fields`
([research_questions.py](../synthscholar/research_questions.py)): an appendix in
the Markdown, the `research_questions` block in the JSON, and
`slr:ResearchQuestion` / `slr:ChartingQuestionAnswer` nodes in the RDF. It hangs
off the exporters, so it applies to any review regardless of how the corpus was
assembled, and each merge is idempotent.

---

## Surfaces (CLI / REST / Python)

### CLI

```bash
synthscholar \
  --title "..." --inclusion "..." --exclusion "..." \
  --databases PubMed europe_pmc openalex semantic_scholar \
  --group-by disorder_cohort \
  --default-group-question "What sample sizes?" \
  --group-question Depression "What severity scales?" \
  --group-question Parkinson "What UPDRS stage?" \
  --rob-tool "RoB 2" --auto \
  --export md json turtle
```

### REST (FastAPI integration guide)

```python
@app.post("/review")
async def run_review(req: ReviewRequest) -> dict:
    pipeline = PRISMAReviewPipeline(
        protocol=ReviewProtocol(**req.protocol.model_dump()),
        api_key=os.environ["OPENROUTER_API_KEY"],
    )
    result = await pipeline.run(auto_confirm=True)
    return result.model_dump(mode="json")
```

Plus dedicated endpoints: `/review/stream` (SSE progress), `/review/{id}/per-group-analysis` (read or re-bucket), `/review/{id}/prisma-flow` (Item 16a numbers).

### Python

```python
from synthscholar import PRISMAReviewPipeline, ReviewProtocol, to_markdown

protocol = ReviewProtocol(title="...", grouping_dimension="study_design", ...)
pipeline = PRISMAReviewPipeline(api_key="sk-or-...", protocol=protocol)
result = await pipeline.run(auto_confirm=True)
print(to_markdown(result))
```

---

## Pointers (deep-dive references)

- [synthscholar/pipeline.py](../synthscholar/pipeline.py) — orchestrator + `_fetch_articles` + `run_compare`
- [synthscholar/agents.py](../synthscholar/agents.py) — every Agent + per-step driver function
- [synthscholar/clients.py](../synthscholar/clients.py) — every HTTP client / OA provider
- [synthscholar/export.py](../synthscholar/export.py) — Markdown / JSON / Turtle / BibTeX / per-group exporters
- [synthscholar/provenance.py](../synthscholar/provenance.py) — `ProvenanceCollector` + `run_traced`
- [synthscholar/models.py](../synthscholar/models.py) — every Pydantic model used as `output_type` or as a result field
- [docs/architecture.md](architecture.md) — alternate viewpoint with retry / grounding / storage detail
- [docs/api/pipeline.md](api/pipeline.md) — public API reference
- [docs/guides/fastapi.md](guides/fastapi.md) — FastAPI integration patterns
- [docs/guides/provenance.md](guides/provenance.md) — provenance audit guide
- [docs/guides/compare-mode.md](guides/compare-mode.md) — multi-LLM compare-mode walkthrough
