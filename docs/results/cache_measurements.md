# Cache measurements

| Mode | Paired queries | Avg LLM calls | Avg prompt tokens | Avg completion tokens | Avg estimated tokens | Avg embedding calls | Avg latency ms | Avg estimated cost USD |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| off | 0 | NA | NA | NA | NA | NA | NA | NA |
| cold | 0 | NA | NA | NA | NA | NA | NA | NA |
| warm | 0 | NA | NA | NA | NA | NA | NA | NA |

Selected queries: 3. Completed paired queries: 0.

Run incomplete: Qdrant preflight failed (ResponseHandlingException). NA means unmeasured, never zero savings.

Off bypasses both LRUs. Cold clears both once before the batch; entries can be reused within that batch. Warm repeats the batch without clearing. Model startup and corpus preflight are excluded. Only complete paired query IDs enter averages. Failed attempts are retained in cache_requests.jsonl. Stage times overlap and must not be summed. Fixed mode order, external/server caches, stochastic generation and different retry counts can affect latency/tokens; this is not proof of a quality-neutral speedup. No analysis/embedding results are mocked. Prices are editable paid text list-price assumptions, not an invoice; free tiers, provider cache discounts, tools, infrastructure and local embedding compute are excluded. Completion tokens include reported thinking tokens. Fallback tokens are explicitly estimated using an offline Unicode word/punctuation tokenizer, not Gemini's tokenizer; unknown failed completions leave cost undefined. Counts and means are written without display rounding. See cache_manifest.json for source, flags and prices.
