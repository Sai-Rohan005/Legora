---
title: Legora
emoji: ⚖️
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 7860
pinned: false
---

# Legora

> **Not legal advice.** Legora is an experimental research system, not a lawyer or a substitute for legal counsel. Answers may contain incorrect, outdated, incomplete, or unsupported legal statements. Verify the current law and consult a qualified lawyer before acting.

Finding the provisions relevant to a layperson's legal question requires navigating statute structure, terminology, cross-references and judgments. Legora explores retrieval-augmented answers over the Constitution of India, Bharatiya Nyaya Sanhita (BNS), Bharatiya Nagarik Suraksha Sanhita (BNSS), Bharatiya Sakshya Adhiniyam (BSA), and on-demand Indian Kanoon judgments, combining semantic retrieval, optional lexical retrieval, graph context and source checks. Its intended benefit is easier access to supporting material; the checked-in reports do **not** establish retrieval accuracy, answer quality or latency improvements.

Screenshot/GIF placeholders — no demonstration assets are supplied yet:

- [ ] Screenshot: a question, answer and retrieved statutory sources in Streamlit.
- [ ] Screenshot: an unsupported-citation warning and evaluation status.
- [ ] GIF: retrieval, graph context, retry and final response for a real query.

## Architecture

Python hosts a FastAPI backend and Streamlit HTTP client. Sentence Transformers
embeds questions, Qdrant stores statute vectors/payloads, BAAI/bge-reranker-large
reranks candidates, Neo4j supplies hierarchy/reference context, and Gemini performs
analysis, generation and judging.

```mermaid
flowchart TD
    UI[Streamlit / API query] --> A[Query analysis]
    A --> M[Multi-query search: embedding + dense retrieval]
    M --> F[Act metadata filter]
    F --> B{BM25 enabled?}
    B -->|yes| RRF[BM25 + dense reciprocal rank fusion]
    B -->|no| R[Rerank]
    RRF --> R
    R --> N[Neo4j expansion when requested]
    N --> G[Generation]
    UI --> K[Indian Kanoon judgments when requested]
    K --> G
    G --> C[Citation presence check]
    C --> J[LLM judge + citation score penalty]
    J --> D{Pass?}
    D -->|yes| O[Answer + sources + citation flags]
    D -->|retry within budget| T[Adjust retrieval or generation]
    T --> A
    D -->|budget exhausted| E[Return best attempt with its own flags]
```

The filter box is conceptual: the act constraint is passed into Qdrant search,
not applied after discarding search results. Explicit provision lookup, when
configured, prepends actual stored hits and preserves them after reranking.
Graph expansion follows `(child)-[:BELONGS_TO]->(parent)` upward and reverses
that traversal for descendants. Graph and judgment calls can be disabled per query.

Unsupported statutory citations lower the evaluation score and prevent PASS,
using the existing retry budget. The checker verifies source presence/identity;
it does not prove that a provision entails the answer's legal claim. The API
returns `unsupported_citations`, `citation_precision` and per-mention
`citation_checks`; precision is undefined for answers without citations.

## Corpus statistics

The source of this table is [results/corpus_stats.md](results/corpus_stats.md),
with machine-readable provenance in [corpus_stats.json](results/corpus_stats.json).
The read-only [counting script](scripts/corpus_stats.py) completed live storage
reads at the timestamp recorded in that report. Both dependencies reported OK.
These are stored record counts, not proof of complete or current statute coverage.

| Act | Unique stored chunks | Graph nodes | Directed graph edges |
|---|---:|---:|---:|
| BNS | 1025 | 1046 | 2233 |
| BNSS | 1694 | 1734 | 2461 |
| BSA | 556 | 569 | 641 |
| Constitution | 1569 | 1578 | 1877 |
| Unmapped | 0 | 0 | 0 |
| Total | 4844 | 4927 | 7212 |

Chunk counts deduplicate actual stored `chunk_id` values. The JSON also reports
raw points, duplicate chunk points and points without IDs when storage is readable.
Graph edges include every directed relationship, including inverse hierarchy
edges; cross-act edges belong to their source act. Chunk acts use recognized
metadata with an ID fallback; unresolved identities stay in the Unmapped row.
Freeze ingestion while collecting counts from both stores.

## Results recorded in this repository

**The A–G comparison remains incomplete.** A separate dense-only baseline has completed. All tables below reflect only checked-in
`results/` outputs. “Not evaluated” and “Not measured” are missing measurements,
not zero scores. No comparative improvement has been demonstrated; the dense baseline has its own bootstrap intervals.
Configuration defaults and sample sizes elsewhere in this README are experiment
settings, not measured outcomes.

### Retrieval ablation

Source: [retrieval_ablation.md](results/retrieval_ablation.md).
[retrieval_ablation.csv](results/retrieval_ablation.csv) contains only a header.
The latest attempt was blocked by Gemini HTTP 429. The A–G comparison has not completed.

| Configuration | BM25/RRF | Exact lookup | Recall@5 | MRR |
|---|---|---|---|---|
| A | False | False | Not evaluated | Not evaluated |
| B | False | False | Not evaluated | Not evaluated |
| C | False | False | Not evaluated | Not evaluated |
| D | False | False | Not evaluated | Not evaluated |
| E | False | False | Not evaluated | Not evaluated |
| F | False | False | Not evaluated | Not evaluated |
| G | True | True | Not evaluated | Not evaluated |

The presets compare dense search, act filtering, multi-query expansion,
reranking, legal boosts, graph context and BM25 fusion; their precise definitions
are in [the evaluation guide](eval/README.md#retrieval-ablation-benchmark).
Root/exact Recall@1/5/10, MRR, nDCG@10, graph context recall, per-intent breakdowns,
bootstrap intervals and failure lists have not been computed in these outputs.

A separate completed [dense-only baseline](results/dense_baseline/retrieval_ablation.md)
uses 35 reviewed questions: 30 BNS and 5 BNSS. It contains no BSA or Constitution
questions and does not establish an improvement over another configuration.

| Configuration | Match | Questions | Recall@5 | MRR |
|---|---|---:|---:|---:|
| A only | Root provision | 35 | 80.00% | 0.7233 |
| A only | Exact chunk | 35 | 77.14% | 0.6709 |

Bootstrap intervals and per-intent results are in that report and its CSV. The
pending A–G table above is a separate, incomplete run; do not treat missing rows
as zeros or infer improvements from the baseline.

### Answer quality

Source: [answer_eval.md](results/answer_eval.md): the latest attempt was blocked by
Gemini quota; no complete answer batch or answer metrics are available.

| Measure | Recorded result |
|---|---|
| Citation precision | Not measured |
| Unsupported-citation rate | Not measured |
| Answer contains expected provision | Not measured |
| Context-supported expected provision | Not measured |
| Out-of-scope refusal rate | Not measured |

These are citation/coverage/scope measures, not a legal correctness guarantee.

### Latency and quality trade-offs

Source: [latency.md](results/latency.md): no paired measurements. Stores are now
populated; reviewed gold questions are still required for the planned comparison.

| Stage | Before p50 / p95 (ms) | After cold p50 / p95 (ms) | After warm p50 / p95 (ms) |
|---|---|---|---|
| Analysis | Not measured | Not measured | Not measured |
| Embedding | Not measured | Not measured | Not measured |
| Vector search | Not measured | Not measured | Not measured |
| Rerank | Not measured | Not measured | Not measured |
| Neo4j expansion | Not measured | Not measured | Not measured |
| Generation | Not measured | Not measured | Not measured |
| Judge | Not measured | Not measured | Not measured |
| Total | Not measured | Not measured | Not measured |

The planned before/after Recall@5 and citation-precision comparisons, and the
quality effect of skipping the judge, are also unmeasured. No speedup is accepted
as an improvement from these reports.

### Judge validation

Source: [judge_validation.md](results/judge_validation.md): no completed manual
agreement or consistency report.

| Measure | Recorded result |
|---|---|
| Agreement accuracy | Not measured |
| Cohen's kappa | Not measured |
| Confusion matrix | Not measured |
| Overall-score / manual-label Pearson correlation | Not measured |
| Overall-score / manual-label Spearman correlation | Not measured |
| Score variance across temperature-zero reruns | Not measured |

## Design decisions and unsuccessful experiments

- Keep dense retrieval as the default; BM25/RRF, exact lookup and legal boosts
  have explicit evaluation switches. BM25/exact lookup remain off by default
  pending the Recall@5/MRR evidence missing from the ablation report.
- Use statute hierarchy and references for context, while keeping graph expansion
  optional. More context can include irrelevant material; no quality gain is
  established by the current results.
- Separate deterministic citation-presence checks from LLM judging. A judge score
  cannot override an unsupported citation, and a high score alone is not proof
  of correctness.
- Concurrent vector I/O, batched graph expansion and bounded analysis/embedding
  LRUs are opt-in. Input-order merging preserves tie behavior; caches normalize
  whitespace while preserving case and punctuation. Timeouts and bounded transient
  retries limit individual external calls, not total query duration.
- Evaluate only human-reviewed gold items, retain actual reports and leave
  undefined metrics undefined. Do not promote generated labels to ground truth.

**What did not help:** no completed comparative experiment identifies an
unsuccessful algorithmic method yet. The dense-only baseline completed, while
the A–G and answer evaluations stopped on Gemini quota. Storage and a small
reviewed cohort are now available; wider act coverage is still missing.
Those are setup blockers, not evidence that BM25, graph expansion, reranking,
legal boosts or caching failed. Claiming negative or positive findings would
invent results. Judge skipping is unavailable: enabling its flag fails fast
until a reviewed comparison establishes no quality loss.

## Known limitations and future work

- **Not legal advice; no human lawyer validation is documented.** Obtain qualified
  legal review before considering real-world use.
- Stored record counts are measured above; completeness, amendment currency and
  provision coverage remain unverified. Named acts do not imply that every provision was ingested.
  State laws, other central statutes and the full body of case law are not a
  demonstrated coverage claim. Indian Kanoon access is on-demand.
- PDF/OCR layout can lose numbering, boundaries, provisos or explanations.
  Citation matching and root-level metrics can miss substantive interpretation
  errors. Out-of-scope refusal recognition uses wording heuristics.
- Judge reliability, human agreement and temperature-zero consistency have not
  been measured. The generator and judge use the configured Gemini model;
  their agreement is not independent expert validation.
- External services, model versions and corpus changes affect availability and
  reproducibility. Sequential per-worker queries, aggregate retries and model
  memory use limit deployment scalability.

Next steps are to audit corpus/reference completeness; broaden the reviewed
cohort to the remaining acts; collect lawyer-reviewed judge labels; complete the ablations, answer evaluation, judge study
and latency runs; document regressions as well as improvements; and only then
consider enabling optional retrieval/performance methods or judge bypass.

## Quickstart

Use Docker with Compose. No PDFs, source text or credentials are committed.

```bash
cp .env.example .env
# Edit credentials and obtain the statute sources described below.
make ingest
# Starts api, ui, qdrant and neo4j, with healthchecks and persistent volumes:
docker compose up -d --build
```

Open the UI at `http://localhost:7860`, API docs at
`http://localhost:8000/docs`, and Neo4j Browser at `http://localhost:7474`.
Published ports bind to loopback. API startup loads the embedder/reranker and may
initially download weights; the UI waits for API dependency health, including
Gemini reachability. The current result files do not establish that this stack
has completed a live end-to-end deployment.

`make ingest` starts/waits for the databases and loads statutes through
[scripts/ingest.sh](scripts/ingest.sh). The same parsed documents feed the
existing chunkers and graph builders; bounded vector batches use stable UUIDs.
It upserts without clearing stores, is not transactional across both stores,
and does not prune deleted provisions or convert legacy integer point IDs.
Use an explicit migration/fresh stores for corpus replacement and restart the
API after ingestion, especially for a BM25 snapshot. `docker compose down`
retains named database/model volumes. Sources mount read-only; `.env`, PDFs,
local data and model caches are excluded from the application image.

### Obtain source files

Place English text PDFs in `data/statutes/` with these basenames:

| File | Official source |
|---|---|
| `bns.pdf` | [India Code: BNS](https://www.indiacode.nic.in/indiacode/handle/123456789/20062?col=123456789%2F1362&view_type=search), or the [NCRB New Criminal Laws portal](https://www.ncrb.mha.gov.in/uploads/SankalanPortal/Index.html) |
| `bnss.pdf` | BNSS gazette from the [NCRB portal](https://www.ncrb.mha.gov.in/uploads/SankalanPortal/Index.html) |
| `bsa.pdf` | BSA gazette from the [NCRB portal](https://www.ncrb.mha.gov.in/uploads/SankalanPortal/Index.html) |
| `constitution.pdf` | English edition from the [Legislative Department documents](https://www.legislative.gov.in/documents) |

Reviewed UTF-8 `bns.txt`, `bnss.txt`, `bsa.txt` and `constitution.txt` take
precedence over same-name PDFs. Image-only pages require reviewed OCR text;
there is no automatic silent OCR. Inspect numbering and contents-page/layout
artifacts. Record source URL, edition/amendment date and download date locally.
Successful parsing does not prove complete statute coverage. Do not commit
copyrighted PDFs or annotated commercial editions.

The ingestion adapter removes recognized Constitution editorial footnote blocks
before parsing. Constitution schedules are parsed separately from articles;
amendment appendices are excluded. BNSS/BSA schedules currently lack a dedicated
ingestion path and are excluded with a warning, rather than attached to the last
section. When child parsing produces conflicting IDs, ingestion retains that
entire section/article as one chunk and omits its ambiguous children from both
stores, with a warning. Full parent text is preserved, but exact child-ID coverage
is reduced for those provisions. Use `--strict-children` to reject that fallback.
Duplicate root provisions and empty chunks still fail validation. Review these
warnings and re-evaluate retrieval quality before relying on the resulting corpus.

### Environment variables

Settings load `.env`; environment variables take precedence. Restart after
changes. See [.env.example](.env.example) and [legora/config.py](legora/config.py).

| Variables | Purpose |
|---|---|
| `GEMINI_API_KEY`, `GEMINI_MODEL` | Required API key; configured analysis/generation/judge model |
| `QDRANT_URL`, `QDRANT_API_KEY` | Required URL; optional local auth key |
| `NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD` | Required graph connection settings |
| `KANOON_TOKEN` | Required backend judgment-service token |
| `TOP_K`, `RERANK_K`, `JUDGMENT_K` | Retrieval limits |
| `PASS_THRESHOLD`, `MAX_ATTEMPTS` | Evaluation threshold and total attempt budget |
| `API_BASE_URL`, `API_TIMEOUT_SECONDS` | Streamlit HTTP settings |
| `EXTERNAL_TIMEOUT_SECONDS`, `QUERY_LOCK_TIMEOUT_SECONDS` | Per-call and queue deadlines |
| `USE_BM25`, `EXACT_ID_LOOKUP` | Optional lexical fusion and provision lookup |
| `VECTOR_SEARCH_WORKERS`, `BATCH_GRAPH_EXPANSION`, `ENABLE_QUERY_CACHE` | Opt-in performance switches |
| `SKIP_JUDGE_HIGH_CONFIDENCE` | Keep false; bypass is unavailable pending quality evidence |
| `LOG_LEVEL` | JSON logging verbosity |

For Compose's official Neo4j image, the initial username is `neo4j`; choose your
own strong password. Changing `.env` alone does not reset an existing database
password. Compose overrides database URLs with internal service addresses; the
UI receives only its API URL/timeout. Keep host-accessible URLs in `.env` for
host-side commands. Blank `QDRANT_API_KEY` disables local Qdrant auth.

`POST /query` accepts a question and optional retrieval/source controls;
`GET /health` checks Qdrant, Neo4j and Gemini reachability. The latter does not
verify generation quota or corpus completeness. Logs correlate stage latency,
candidate count and attempt by request ID, without logging prompts or keys.
See [the API models](api/models.py) for the response contract.

## Reproduce every table

Use Python 3.11 for host commands. Install the pinned developer dependencies
(or run Python commands through the API container with appropriate volume mounts):

```bash
python -m pip install -r requirements-dev.txt
python -m scripts.ingest --check-only --data-dir data/statutes
```

First restore/ingest the corpus. Generate draft questions from actual stored
provisions, then review each question and supporting IDs explicitly:

```bash
python -m eval.sample
python -m eval.generate
python -m eval.review
```

Only reviewed items may enter metrics; answerable questions are additionally
required for retrieval ablations. Drafts are not an evaluation set. Generation,
review/resume, model/corpus reproducibility and metric definitions are documented
in [eval/README.md](eval/README.md). The following commands produce each report:

| README table | Reproduction command | Authoritative report |
|---|---|---|
| Corpus | `python -m scripts.corpus_stats` | `results/corpus_stats.md` and `.json` |
| Retrieval A–G | `python -m eval.run_retrieval_eval --configs A B C D E F G --seed 42` | `results/retrieval_ablation.md` and `.csv` |
| Answer quality | `python -m eval.run_answer_eval` | `results/answer_eval.md` and `.json` |
| Latency / paired quality | `python -m eval.profile_pipeline --count 50 --seed 42 --workers 4` | `results/latency.md` and `.json` |
| Judge agreement / variance | Commands below | `results/judge_validation.md` |

Judge validation requires a real answer export and manual labeling:

```bash
python -m eval.judge_validation export --count 50 --seed 42
# Fill my_label (correct/partially/incorrect) and my_notes in results/judge_validation.csv.
python -m eval.judge_validation consistency
python -m eval.judge_validation report
```

The judge reruns use the same frozen answer/context, temperature zero, and fresh
calls. Sampling seeds and caches improve reproducibility but do not guarantee
identical live model outputs. Keep corpus/model versions fixed. The ablation
runner saves query analyses on disk; `--offline-analysis` requires cache hits.
The latency runner records baseline, cold-start and warm-cache modes and flags
observed Recall@5/citation-precision regressions. Missing inputs stop evaluation
rather than inventing scores. After a completed run, consult the regenerated
`results/` files and update this README snapshot from those outputs only.

Development checks: `make lint`, `make typecheck`, `make test`. The GitHub Actions
workflow runs these checks, uploads coverage, validates Compose and builds the
Docker image without publishing. Runtime/developer dependencies are pinned;
this is not a hash-locked transitive dependency graph. No test or CI pass rate
is claimed here because those measurements are not recorded in `results/`.
## Optional LangGraph citation-repair pipeline

Set `USE_LANGGRAPH=true` in `.env` and restart the API to use the five-node
`StateGraph` in `LegalRag/langgraph_pipeline.py`. The default is `false`, which
retains the existing stage-aware retry loop. `MAX_ATTEMPTS` counts generation
attempts, including the first draft, in both implementations.

```mermaid
flowchart LR
    S([Start]) --> A[analyze_query]
    A --> R[retrieve: filtered multi-query search and optional BM25]
    R --> K[rerank: cross-encoder, graph and judgment context]
    K --> G[generate]
    G --> V[verify_citations: grounding check and LLM judge]
    V -->|Unsupported citations and attempts below MAX_ATTEMPTS: add failure reasons| G
    V -->|Citations supported or budget exhausted| E([Finish: best-scoring answer])
```

The typed state holds the query analysis, dense/fused candidates, reranked chunks,
draft, citation report, attempt count and accumulated per-node milliseconds.
Models and clients are shared with the existing startup-loaded pipeline; each
invocation gets fresh state. Retrieval, reranking, graph expansion and judgment
fetching run once. Only generation and verification repeat. Citation failures
are passed to the next prompt as correction instructions, separately from legal
evidence. The judge and citation score penalties retain their existing meaning.
Citation retries also retain the legacy output-budget increase and temperature
decrease, with temperature bounded at zero for larger retry budgets.

This narrower retry route keeps context fixed and cannot repair missing retrieval
evidence. Unlike the legacy loop, a judge-only failure does not retry: it returns
`FAIL` internally. Exhaustion returns the first highest-scoring draft with its
matching citation report, rather than raising. The additive API field
`unverified_citations` is `true` when that returned answer has unsupported
citations; `unsupported_citations` lists them. A clear citation check proves source
presence, not legal correctness, and an answer without citations is not treated
as a citation failure. Upstream service errors still use the existing API error
mapping. No checkpointer, persistent graph state or additional model is enabled.

Run `make test` for the offline suite, including first-draft success, citation
repair, budget exhaustion, best-answer selection and API compatibility checks.

## Request usage and cache measurement

Every pipeline query, including the LangGraph path, has a context-local usage
accumulator. `logs/usage.jsonl` receives one JSON line per completed or failed
query; change `USAGE_LOG_PATH` to choose the destination. Successful `/query`
responses include the same summary in the optional `usage` field. Logs contain
counts, model names, correlation IDs and timings, never prompts, answers or keys.
Log-write failures emit a fixed error message without replacing the query result.

The wrappers cover Gemini analysis, Kanoon rewriting, generation and judging,
plus the gold-drafting call and local embedding encodes in the ingestion/search
helpers. LLM calls count physical attempts inside retries. Embedding calls count
actual `encode` invocations, including one invocation for a batch, rather than
cache lookups or individual texts. Usage follows copied worker contexts and
counters are locked. Stage times include retries; nested stage durations overlap.

`prompt_tokens` and `completion_tokens` each separate `actual` API-reported
counts from `estimated` fallback counts. Completion totals include reported
thinking tokens. Missing usage uses an offline Unicode word/punctuation
tokenizer, explicitly identified in `estimated_tokenizer`; it is an approximation
of text, not Gemini's tokenizer, and cannot reconstruct hidden thinking or API
schema overhead. Failed calls with unseen output increment
`unknown_completion_calls`, so their cost is left undefined rather than zero.

The request-path data LRUs are `query` (analysis keyed by model, prompt,
normalized question and seed) and `embedding` (model and normalized question).
Both retain the existing `ENABLE_QUERY_CACHE` enablement flag.
`DISABLE_CACHE=all`, `embedding`, or `query` overrides the corresponding data
cache; blank leaves enablement unchanged. A bypass is recorded as both a miss
and a bypass. The evaluation-only `query_analysis_disk` cache also respects
`query`/`all`. Configuration LRUs (`settings`, `client_settings`) are counted
separately and retain their singleton semantics. The BM25 corpus snapshot is an
index, not an analysis/embedding response cache; these flags do not rebuild it.

Run the experiment with the real reviewed gold questions:

```bash
python -m scripts.measure_cache --gold eval/gold.jsonl
# Optional small pilot:
python -m scripts.measure_cache --gold eval/gold.jsonl --limit 3
# Default gold path is data/gold_questions.jsonl. If absent, supply your own list:
python -m scripts.measure_cache --queries-file /path/to/questions.txt
```

The modes hold retrieval/generation options fixed: `off` bypasses both LRUs,
`cold` clears them once before the batch, and `warm` repeats that batch without
clearing. The experiment enables the data LRUs explicitly and runs in its own
process. Cold mode can reuse entries populated earlier in its batch. Only query
IDs completed in all three modes enter averages; raw failed-request counters
are retained. Corpus preflight and one model startup are excluded. An optional
`--request-interval` spaces Gemini calls, and any such waiting is included in
query latency. Fixed order, server caches and stochastic retries can affect the
comparison; inspect attempts and citation precision in the raw rows before
claiming a quality-neutral speedup.

Outputs are `docs/results/cache_measurements.md`, `cache_measurements.csv`,
`cache_requests.jsonl` and `cache_manifest.json`. Missing measurements remain
`NA`, never invented zeros. The source hash, model, retrieval flags and retry
budget are recorded. Reports contain only question IDs, not query/source text.

Edit `PRICE_PER_1M_TOKENS_USD` in `scripts/measure_cache.py`, or pass both
`--prompt-price` and `--completion-price`. The included Gemini 2.5 Flash-Lite
paid text assumptions are $0.10/$0.40 per million input/output tokens, checked
against [Gemini pricing](https://ai.google.dev/gemini-api/docs/pricing#gemini-2.5-flash-lite).
Other models have no assumed price. These are estimated token list-price costs,
not invoices: free-tier allowances, provider caching discounts, tools and local
embedding/infrastructure costs are excluded. Numeric output is not display-rounded.

## Human-verified retrieval benchmark

This benchmark has its own schema and human-review gate. Generated questions are
**candidates, never ground truth**. Existing `eval/gold.jsonl` reviews are not
silently converted into this dataset. The target is exactly 100 accepted questions
across all four acts, including at least 30 questions you write independently.
Authorship is your explicit attestation; software cannot independently prove it
or decide whether the legal labels are correct.

Draft candidates from a real stored-chunk snapshot, or omit `--catalog` to scroll
the configured Qdrant `legal_rag` collection:

```bash
python -m scripts.generate_candidates --catalog eval/provisions.jsonl
# Optional: prepare the source/sampling plan without using Gemini.
python -m scripts.generate_candidates --catalog eval/provisions.jsonl --prepare-only
python -m scripts.review_candidates export
```

Sampling is seeded and balanced across distinct provision roots in BNS, BNSS,
BSA and the Constitution. The default plan samples 25 roots per act; generation
visits the acts in round-robin order. You can stop/resume with `--limit` without
overwriting saved drafts. A 70-candidate pool plus 30 human questions can form
the final 100, while the default 100-candidate pool gives room for rejections.
`data/candidates.jsonl` retains each question's exact source chunk ID and readable
section/article reference. The source snapshot and sampling/model manifest are
stored alongside it.

The prompt requests everyday scenarios and paraphrases. Generation rejects
explicit act/section references and copied source words of at least five letters
that occur in at most two distinct provisions (`--rare-max-df` changes this rule).
Overlapping chunks count once per provision. This is an auditable overlap
heuristic, not a guarantee against semantic or lexical bias; inspect questions
for unnatural phrasing and copied legal terminology during review.
Failed drafts receive explicit retry feedback. Sources still failing after three
tries are skipped and recorded in `data/candidates.rejections.jsonl`; they are
not silently approved. Quota/upstream failures stop generation and preserve progress.

Open `data/candidate_review.csv`. Read each source, edit the question and
`gold_provisions` (a JSON list of stored chunk/root IDs), then set `decision` to
`accept` or `reject`. Additional valid provisions are welcome; recall treats all
listed provisions as relevant targets. The `act` column is the primary act for
per-act reporting, even when extra supporting provisions cross acts. Sources can
also be inspected with:

```bash
python -m scripts.review_candidates show --id BNS-303
```

Write at least 30 questions in the blank `human-*` rows, label them from source
text, set `human_authored=yes`, and explicitly accept them. Editing an LLM draft
does not make it hand-authored. Re-exporting the CSV appends new drafts while
preserving existing edits. Finalize only after you have exactly 100 accepted rows:

```bash
python -m scripts.review_candidates finalize
```

This writes `data/gold_questions.jsonl` with exactly `id`, `question`, `act`,
`gold_provisions`, and `split` (`dev`/`test`). Chunk labels are normalized to root
provisions. A receipt binds the gold bytes, source snapshot, review CSV, candidate
file and authorship provenance. Re-finalization requires a new version/output;
approved files are not silently replaced. Questions sharing any supporting root,
including through multi-provision chains, stay in one split. Splitting is seeded,
approximately stratified by act and targets 20% test; exact counts depend on
connected groups. Every act must occur in both splits, or finalization fails.

Tune only on dev, then freeze the complete experiment after the last dev run:

```bash
python -m eval.run_benchmark --split dev --corpus-revision statutes-v1
python -m eval.run_benchmark --split dev --corpus-revision statutes-v1 \
  --freeze-plan data/benchmark_plan.json --resume
python -m eval.run_benchmark --split test --corpus-revision statutes-v1 \
  --frozen-plan data/benchmark_plan.json --final-evaluation
```

The test gate checks the frozen gold/configuration/code/package fingerprint
before query analysis. A test-exposure lock prevents evaluating the same gold
version with changed settings; interruptions can resume the same protocol with
`--resume`. The analysis cache is separated by split and checkpoint fingerprints
include the actual analysis outputs. Freeze the corpus and model versions while
running and update `--corpus-revision` after ingestion/graph changes. A revision
label is your assertion, not an automatic content hash of live databases.
The tools cannot prevent someone from opening the test labels or deleting locks;
if test results influence a change, collect a new independent test set.
The cache-cost experiment also uses **dev only** when given this new gold schema.

The four fixed ablations share one retrieval implementation:

1. Original-question dense search without an act filter.
2. Dense search plus query-analysis act filtering and multi-query expansion.
3. The same candidates plus the cross-encoder reranker, without legal-boost heuristics.
4. The same ranked results plus Neo4j expansion from the top ten seeds.

No gold act or support label enters query analysis. Candidate budgets are identical;
BM25 and exact-ID shortcuts are disabled for these comparisons. Metrics are
root-provision Recall@1/3/5/10, candidate-budget-truncated MRR and Hit@10, per
primary act and overall, with question-level bootstrap 95% intervals and counts.
Duplicate chunks consume ranking positions. Graph context is unranked and has a
separate context-recall measure; it cannot be credited with a fictional Recall@5
gain. The report includes observed deltas and explicitly marks components with
no observed gain or mixed results. Small-sample intervals are not proof of
statistical significance or equivalence.

`--answers` optionally spends one Gemini generation per question/configuration
at temperature zero, then runs the deterministic citation check without an
extra judge. This uses the normal backend environment configuration. It measures
single-pass answer citation-source presence, not production retry-loop quality
or legal correctness. Uncited answers are excluded from the pass-rate denominator
and the cited-answer count is shown. Without the flag this metric is unmeasured.
Freeze/test must use the same answer-check option.

Results go to `docs/results/benchmark.md` and `benchmark.csv`, with commit hash,
dirty-worktree flag, models, corpus revision and complete config in the header.
Split-specific reports preserve dev/test outputs; per-question IDs and retrieved
versus expected provisions are in `benchmark_<split>_details.jsonl`. CSV files
have two `#` metadata lines before their column header. Missing review labels,
failed dependencies or interrupted runs produce no fabricated scores; completed
pairs can be resumed from checkpoints. Run `make test` for hand-computed metric,
review, split and holdout-gate tests.

## Local load tests with Locust

These are **local benchmark results, not production numbers**. The API serves
`POST /query` with `query`, optional `top_k`, `include_graph` and
`include_judgments`. The load workload includes graph expansion and sets
`include_judgments=false`, keeping the Indian Kanoon provider out of the measurement.
It samples only the dev split of `data/gold_questions.jsonl`; if that file is
absent, four synthetic example questions are used and labeled as fallback input.
An existing but invalid/empty gold file causes an error rather than silently
changing the workload. The exact query population is frozen and hashed per run.

Install the optional client tools in a separate environment so Locust/gevent do
not affect the API runtime:

```bash
python3 -m venv .venv-loadtest
.venv-loadtest/bin/python -m pip install -r requirements-loadtest.txt
# Start Docker Desktop/Engine and ensure the stored corpus is available first.
sh scripts/run_loadtests.sh
```

The runner builds the API image, starts the Compose stack, checks that Qdrant
and Neo4j contain data, and runs nine headless phases. Stubbed-LLM phases use
1, 5, 10 and 25 users, each initially cold and then prewarmed. One additional
one-user phase uses the real LLM. Default active time is 120 seconds per phase,
with up to 60 seconds of bounded request draining; `--duration` accepts 120–180
active seconds. Query/think streams use seed 42 and think time is uniform over
1–3 seconds. The default client deadline is 60 seconds. `--no-build` reuses the
local image. The controller accepts only loopback targets.
Before changing Compose services it requires 10 GiB of host free space; the
threshold is configurable with `--min-free-gib` and is recorded in the manifest.
This is a preflight minimum, not a guarantee that an image/model download will fit.

Each phase gets a fresh single-worker API process. Cold means empty in-process
analysis/embedding LRUs at the start, which fill during traffic. Warm restarts
the API and runs one sequential query pass before measurement. That pass and
model startup are excluded; the OS, model-file and database caches are not
flushed. Finite LRUs may evict entries. Per-phase client counters retain observed
data-cache hits/misses from successful responses. Restarting also discards work
still queued after a client timeout. The existing API query lock remains enabled:
more users measure queueing, not parallel inference inside one worker.

`STUB_LLM=true` replaces runtime Gemini analysis, generation, judging and query
rewriting with deterministic fixtures and a fixed delay per call
(`STUB_LLM_LATENCY_MS=100`). Analysis retains the original query without an act
filter. The fake judge accepts the first draft and the generated answer visibly
says `STUB_LLM: LOCAL LOAD TEST ONLY`; it is not legal content or a quality score.
The real embedder, vector searches, reranker, Neo4j expansion and LRUs remain
active. Stub calls are counted separately as `usage.stub_llm_calls`, never as
provider calls/tokens. Health probing Gemini in this mode checks the local
substitute, and all HTTP responses identify the mode through
`X-Legora-LLM-Mode`. The load client rejects mode mismatches.

Real-LLM mode uses real query analysis, generation, judging and possible retries;
its workload can differ from the stub's. Do not subtract the two latency numbers
and call the difference pure provider latency, or compare their answer quality.
The low-concurrency real phase makes actual provider calls and is subject to
your quota/billing. The script reapplies the base `.env` API configuration on exit;
check the report's restoration status if interrupted or Docker fails. Normal use
should retain `STUB_LLM=false`.

Raw Locust statistics, history, failures, exceptions, client counters and a
progress manifest are saved under `results/loadtests/<run-id>/` (gitignored).
The report is `docs/results/loadtest.md`, and an archived copy is kept in each
run directory. It records the actual machine/OS/RAM/CPU, Docker VM resources
when available, client package versions, commit and dirty status, API image,
server configuration, query hash, phase timings and exit codes. It reports RPS,
p50/p95/p99, error rate, identifiable timeouts and unfinished requests. Generic
HTTP 502 errors may include upstream timeouts whose type is intentionally hidden
by the API. Percentiles are Locust histogram estimates over completed samples;
failures and client deadline censoring must be considered. Errors, exceptions,
mode mismatches and killed requests are explicitly flagged. Missing runs stay
`NA`; no local measurement is represented as production capacity.

Rebuild a report from existing CSVs without sending traffic:

```bash
.venv-loadtest/bin/python -m loadtests.report \
  results/loadtests/<run-id>/manifest.json --output docs/results/loadtest.md
```

Client settings use the `LEGORA_LOAD_` prefix, for example
`LEGORA_LOAD_SEED`, `LEGORA_LOAD_TOP_K`, `LEGORA_LOAD_GOLD_PATH`,
`LEGORA_LOAD_REQUEST_TIMEOUT_SECONDS`, `LEGORA_LOAD_THINK_MIN_SECONDS` and
`LEGORA_LOAD_THINK_MAX_SECONDS`. `loadtests/locustfile.py` can also be run manually
with [Locust's headless flags](https://docs.locust.io/en/2.37.10/running-without-web-ui.html);
set `LEGORA_LOAD_EXPECTED_MODE` to match the running API. Run `make test` for the
offline stub integration and hand-made CSV/error-report tests.
