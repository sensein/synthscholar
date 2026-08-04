# Provenance & Process Audit

Every SynthScholar review records *how* the analysis was produced — not just what. This guide explains what is captured, where it lives, and how to read it.

## What is captured

Eight categories of provenance ride on every `PRISMAReviewResult`:

| Category | Field on result | What it answers |
|---|---|---|
| **Run configuration** | `run_configuration` | Which model, which CLI flags, which env vars were present (values **never** stored), package version, started-at timestamp. |
| **Plan iterations** | `plan_iterations` | Every plan the search-strategy agent produced, the operator's feedback, the decision (`approved` / `rejected` / `feedback` / `auto_confirmed`). |
| **Search iterations** | `search_iterations` | Every PubMed/bioRxiv/medRxiv query, each citation-hop expansion, each related-articles round — with seeds, new PMIDs, durations. |
| **Agent invocations** | `agent_invocations` | One record per `agent.run()` call: step name, iteration mode, model, tokens, retries, tool-call summary, target PMID/outcome, prompt snapshot, success flag. |
| **Source hashes** | `Article.content_sha256` | SHA-256 of every parsed full-text body, for reproducibility checks. |
| **Per-publication source** | `Article.source` (also `DataChartingRubric.database_retrieved`, `SourceMetadata.database_retrieved_from`) | Which database each article was identified from: `pubmed_search`, `biorxiv`, `medrxiv`, `related_{N}`, `hop_{N}`, or an OA-provider name (`openalex`, `europepmc`, `crossref`, `doaj`, `semanticscholar`). |
| **Per-database PRISMA numbers** | `flow.db_pubmed` / `db_biorxiv` / `db_medrxiv` / `db_related` / `db_hops` / `db_other_sources` | The PRISMA 2020 Item 16a identification breakdown — sum equals `flow.total_identified`. `db_other_sources` is a `dict[str, int]` covering any source not in the named set. |
| **Iteration mode** | per-invocation tag | Distinguishes `zero_shot` (single call) from `iterative_with_human_feedback`, `iterative_with_fallback`, `iterative_expansion`, `hierarchical_reduce`, `self_check_retry`, `validated_against_source`. |

## Why this matters

The classic question is: *were the search queries any good, or did the LLM just guess once?* SynthScholar's answer is auditable:

- The **plan-iteration history** records every query version the operator saw, the feedback they gave, and the regeneration that resulted. Queries are explicitly **not** zero-shot — they are iterated against human review until the operator approves.
- The **iteration-mode tag** on every other agent invocation tells you whether that step ran once, fell back through providers, expanded seeds, or sharded-and-merged a large corpus.

## Where it lives

**Always (in-memory + JSON export):** `result.run_configuration`, `result.plan_iterations`, `result.agent_invocations`, `result.search_iterations`, and `Article.content_sha256` are returned on every `PRISMAReviewResult` and serialized to JSON via `to_json(result)`.

**Markdown export:** every `to_markdown(result)` ends with a **Provenance — How This Analysis Was Produced** section showing run configuration, iterative-vs-zero-shot phase summary, plan-iteration history with operator feedback, search-iteration trail, and per-invocation token / latency telemetry.

**Turtle / JSON-LD export:** `to_turtle(result)` / `to_jsonld(result)` emit:

- `slr:RunConfiguration` linked from the review via `prov:used`
- `slr:PlanIteration` chain (each plan a `prov:Entity`, linked by `prov:wasRevisionOf` to the previous version)
- `slr:SearchIteration` activities with `prov:startedAtTime` and discovered PMIDs
- `slr:AgentInvocation` activities (each a `prov:Activity`) with `slr:iteration_mode`, model, tokens, requests, tool-call summary
- `slr:content_sha256` on every included article

**PostgreSQL (full audit trail):** when `--pg-dsn` is set **and migration 005 is applied**, the complete provenance trail is persisted to a `review_telemetry` row keyed by `review_id`:

```sql
psql "$SYNTHSCHOLAR_PG_DSN" -f synthscholar/cache/migrations/005_add_review_telemetry.sql
```

The table holds JSONB columns for each provenance kind plus pre-computed totals (`n_invocations`, `total_input_tokens`, `total_output_tokens`, `n_plan_iterations`). Without migration 005 the JSON / Markdown / Turtle exports still carry everything — Postgres is the optional audit-grade store.

## Iteration modes (reference)

| Mode | When you'll see it | Example phases |
|---|---|---|
| `zero_shot` | Single LLM call, no loop | Screening, RoB, charting, appraisal, narrative rows, GRADE per outcome, abstract / introduction / conclusion sections |
| `iterative_with_human_feedback` | Plan regen until operator approves | Search-strategy generation |
| `iterative_with_fallback` | Cascade through providers until one succeeds | Full-text resolver chain (PMC → Europe PMC OA-XML → preprint PDF → Unpaywall → OpenAlex → Semantic Scholar) |
| `iterative_expansion` | Output of round N seeds round N+1 | Citation-hop search, related-articles depth expansion |
| `hierarchical_reduce` | Shard → partial → merge | Map-reduce synthesis, thematic synthesis, consensus synthesis (compare-mode) |
| `self_check_retry` | Schema-violation retry loop only — no semantic feedback | `_run_with_text_fallback` for schema-too-complex provider errors |
| `validated_against_source` | Zero-shot, then deterministic post-filter | Evidence extraction (LLM extract → `validation.filter_grounded` fuzzy match drops ungrounded), grounding validation |

## Privacy note — API keys are NEVER stored

`run_configuration.env_vars_present` is a `dict[str, bool]` recording **only the presence** of `OPENROUTER_API_KEY`, `NCBI_API_KEY`, `SYNTHSCHOLAR_EMAIL`, `SEMANTIC_SCHOLAR_API_KEY`, `CORE_API_KEY`, `SYNTHSCHOLAR_PG_DSN`. The values themselves never enter the result, the JSON export, the Markdown export, the Turtle graph, or the Postgres telemetry table.

## Reading the provenance trail in Python

```python
result = await pipeline.run(auto_confirm=True)

print(f"{len(result.plan_iterations)} plan iterations")
for pi in result.plan_iterations:
    print(f"  iter {pi.iteration_index}: {pi.decision} — {pi.user_feedback[:60]}")

# Iterative-vs-zero-shot summary
from collections import Counter
modes = Counter(i.iteration_mode for i in result.agent_invocations)
print(modes)
# Counter({'zero_shot': 87, 'hierarchical_reduce': 4,
#          'iterative_with_human_feedback': 1, 'validated_against_source': 8})

total_in = sum(i.input_tokens for i in result.agent_invocations)
total_out = sum(i.output_tokens for i in result.agent_invocations)
print(f"{total_in:,} input + {total_out:,} output tokens across "
      f"{len(result.agent_invocations)} invocations")
```

## Loading a past run's telemetry from Postgres

```python
from synthscholar.cache.store import CacheStore

store = CacheStore(dsn="postgresql://...")
await store.connect()
trail = await store.load_telemetry(review_id="my-review-2026-04-29")
print(trail["n_invocations"], "invocations,",
      trail["total_input_tokens"], "input tokens")
print(trail["plan_iterations"])  # JSONB → list[dict]
await store.close()
```

## Pushing the provenance graph to an external graph database

The Turtle / JSON-LD exports already carry the full PROV-O trail (run configuration, plan iterations, search iterations, agent invocations) using the SLR Ontology. To make that trail queryable across reviews, push it to a SPARQL-compatible triplestore — Oxigraph, Apache Jena Fuseki, GraphDB, Stardog, Virtuoso, Blazegraph, AllegroGraph all work.

Two wire protocols are supported:

| Protocol | When to use | Example endpoint path |
|---|---|---|
| `gsp` *(default)* | SPARQL 1.1 Graph Store HTTP Protocol — most modern triplestores | `/store` (Oxigraph), `/<dataset>/data` (Fuseki), `/repositories/<repo>/rdf-graphs/service` (GraphDB) |
| `update` | SPARQL 1.1 Update via `INSERT DATA` — universal fallback | `/update` |

### CLI

The endpoint can be supplied as a full URL **or** composed from host + path. Auth can be supplied as a single `user:pass` / `Bearer …` string **or** as separate user / password fields. Each flag has a matching `PRISMA_GRAPH_DB_*` environment variable.

```bash
# Composed host + separate user/password (recommended for secrets management)
synthscholar --title "..." --inclusion "..." --exclusion "..." \
  --graph-db-host http://localhost:7878 \
  --graph-db-user admin \
  --graph-db-password "$OXIGRAPH_PASSWORD" \
  --graph-db-named-graph https://your.org/reviews/run-001
```

```bash
# Or set everything via env vars and run with no extra flags
export PRISMA_GRAPH_DB_HOST=http://localhost:7878
export PRISMA_GRAPH_DB_USER=admin
export PRISMA_GRAPH_DB_PASSWORD='...'
export PRISMA_GRAPH_DB_NAMED_GRAPH=https://your.org/reviews/$(date +%Y%m%d-%H%M%S)
synthscholar --title "..." --inclusion "..." --exclusion "..."
```

```bash
# GraphDB Cloud with API token in a custom header (no Basic auth)
synthscholar --title "..." \
  --graph-db-endpoint https://<instance>.graphdb.ontotext.com/repositories/reviews/rdf-graphs/service \
  --graph-db-header "X-GraphDB-Repository-Token:rtk_..." \
  --graph-db-named-graph https://your.org/reviews/latest
```

```bash
# Stardog with Bearer JWT via SPARQL Update
synthscholar --title "..." \
  --graph-db-endpoint https://stardog.example.com/db1/update \
  --graph-db-protocol update \
  --graph-db-auth "Bearer $STARDOG_JWT"
```

### Environment variables

All graph-DB settings can be supplied via `PRISMA_GRAPH_DB_*` env vars. A matching CLI flag overrides the env var at runtime.

| Env var | Maps to | Example |
|---|---|---|
| `PRISMA_GRAPH_DB_HOST` | base URL | `http://localhost:7878` |
| `PRISMA_GRAPH_DB_PATH` | endpoint path | `/store` *(default)*, `/update`, `/myds/data` |
| `PRISMA_GRAPH_DB_ENDPOINT` | full URL — overrides `HOST+PATH` | `http://localhost:7878/store` |
| `PRISMA_GRAPH_DB_USER` | Basic-auth username | `admin` |
| `PRISMA_GRAPH_DB_PASSWORD` | Basic-auth password | `…` |
| `PRISMA_GRAPH_DB_AUTH` | full auth — overrides `USER+PASSWORD` | `Bearer eyJhbGc…` |
| `PRISMA_GRAPH_DB_NAMED_GRAPH` | target named graph IRI | `https://your.org/reviews/run-001` |
| `PRISMA_GRAPH_DB_PROTOCOL` | `gsp` or `update` | `gsp` |
| `PRISMA_GRAPH_DB_REPLACE` | use HTTP PUT instead of POST | `true` |
| `PRISMA_GRAPH_DB_HEADERS` | extra headers, semicolon-separated | `X-API-Key:abc;X-Tenant:42` |
| `PRISMA_GRAPH_DB_TIMEOUT` | seconds (float) | `60` |

### Programmatic API (for embedding in your own service)

For API-integration use, `GraphDBConfig` reads the same env vars and exposes a one-shot `push()`:

```python
from synthscholar.ontology.rdf_push import GraphDBConfig
from synthscholar.export import to_oxigraph_store

# A — load config from env vars (12-factor / containers)
cfg = GraphDBConfig.from_env()

# B — or construct explicitly
cfg = GraphDBConfig(
    host="http://localhost:7878",
    user="admin",
    password="…",
    named_graph="https://your.org/reviews/run-001",
    replace=True,                # HTTP PUT instead of POST
)

# Inspect what was resolved before pushing
print(cfg.resolved_endpoint)     # → "http://localhost:7878/store"
print(cfg.resolved_auth)         # → "admin:…"
assert cfg.is_configured()

# Push from a finished review
store = to_oxigraph_store(prisma_review_result)
status = store.push_with_config(cfg)   # returns HTTP status code
```

For ad-hoc Turtle (e.g. pushing a saved `.ttl` file from disk):

```python
cfg.push(open("review.ttl").read())
```

### Auth styles supported

| Style | How to pass | Example DBs |
|---|---|---|
| HTTP Basic | `--graph-db-user`/`--graph-db-password` (or `--graph-db-auth user:pass`) | Fuseki, GraphDB, Stardog, Blazegraph, Virtuoso, AllegroGraph, Oxigraph behind a proxy |
| Bearer / JWT | `--graph-db-auth "Bearer eyJhbGc…"` | Stardog Cloud, OAuth-protected proxies |
| API key in custom header | `--graph-db-header X-API-Key:abc123` | GraphDB Cloud, Neptune-via-proxy, custom deployments |
| Repository token | `--graph-db-header X-GraphDB-Repository-Token:xyz` | GraphDB Cloud |
| Combine multiple | repeat `--graph-db-header`, optionally with `--graph-db-auth` | API gateways wrapping a Basic-auth backend |

### Verifying pushed data with SPARQL

Once a review's RDF lands in the triplestore (always inside a named graph if `--graph-db-named-graph` was set), it becomes queryable. Common patterns against an Oxigraph at `localhost:7878`:

```sparql
# Per-graph triple counts — use this to confirm your push landed
SELECT ?g (COUNT(*) AS ?n)
WHERE { GRAPH ?g { ?s ?p ?o } }
GROUP BY ?g
ORDER BY DESC(?n)
```

```sparql
# All included articles in a specific review
PREFIX slr:     <https://w3id.org/slr-ontology/>
PREFIX dcterms: <http://purl.org/dc/terms/>
PREFIX bibo:    <http://purl.org/ontology/bibo/>
SELECT ?article ?title ?pmid ?doi WHERE {
  GRAPH <https://your.org/reviews/run-001> {
    ?article a slr:IncludedSource ;
             dcterms:title ?title .
    OPTIONAL { ?article bibo:pmid ?pmid }
    OPTIONAL { ?article bibo:doi  ?doi  }
  }
}
```

```sparql
# Review-to-software-agent PROV chain (which model produced this review?)
PREFIX slr:  <https://w3id.org/slr-ontology/>
PREFIX prov: <http://www.w3.org/ns/prov#>
SELECT ?review ?model WHERE {
  GRAPH <https://your.org/reviews/run-001> {
    ?review a slr:SystematicReview ;
            prov:wasGeneratedBy/prov:wasAssociatedWith ?agent .
    ?agent slr:model_name ?model .
  }
}
```

```sparql
# Plan-iteration revision chain (the human-feedback audit trail in RDF form)
PREFIX prov: <http://www.w3.org/ns/prov#>
SELECT ?plan ?prev ?createdAt WHERE {
  GRAPH <https://your.org/reviews/run-001> {
    ?plan a prov:Entity ;
          prov:wasRevisionOf ?prev .
    OPTIONAL { ?plan prov:generatedAtTime ?createdAt }
  }
} ORDER BY ?createdAt
```

> **SPARQL gotcha:** `SELECT (COUNT(*) AS ?n) WHERE { ?s ?p ?o }` only counts the **default graph**. If your push targeted a named graph, that count will be `0` even though triples are present. Use `GRAPH ?g { ?s ?p ?o }` (per-graph) or `{ ?s ?p ?o } UNION { GRAPH ?g { ?s ?p ?o } }` (union of default + named) instead.

### Failure modes

The push step never aborts the rest of the pipeline — if the graph DB is unreachable or rejects the request, a `WARNING:` line is printed to stderr and the review's other outputs (Markdown, JSON, Postgres) still complete. The Turtle data lives in `result` until the process exits, so you can re-push later from a saved `.ttl` via `GraphDBConfig().push(open("review.ttl").read())`.

For 4xx / 5xx responses, the server's response body is included in the error so auth failures and quota errors are actionable, e.g.:

```text
WARNING: graph DB push failed: 401 Unauthorized from http://localhost:7878/store?graph=...
Response body: invalid api key for repository 'reviews'
```
