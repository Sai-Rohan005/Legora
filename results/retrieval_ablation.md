# Retrieval ablation — not run

Gemini HTTP 429 was confirmed by a live analysis-preparation attempt. The current eligible cohort has 35 reviewed questions (30 BNS, 5 BNSS); 15 query analyses are cached. The A–G comparison is incomplete; completed-pair checkpoints now preserve future work. A separate dense-only baseline completed under results/dense_baseline/. No improvement is established.

| Configuration | BM25/RRF | Exact lookup | Recall@5 | MRR |
|---|---|---|---|---|
| A | False | False | Not evaluated | Not evaluated |
| B | False | False | Not evaluated | Not evaluated |
| C | False | False | Not evaluated | Not evaluated |
| D | False | False | Not evaluated | Not evaluated |
| E | False | False | Not evaluated | Not evaluated |
| F | False | False | Not evaluated | Not evaluated |
| G | True | True | Not evaluated | Not evaluated |

BM25 remains disabled by default pending reviewed Recall@5/MRR evidence.
