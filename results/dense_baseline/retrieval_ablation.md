# Retrieval ablation

Values are macro query means with percentile bootstrap 95% confidence intervals.

| Config | Act filter | Multi-query | Rerank | Legal boost | Graph | BM25/RRF | Exact lookup |
|---|---|---|---|---|---|---|---|
| A | False | False | False | False | False | False | False |

| Config | Match | Intent | n | Recall@1 | Recall@5 | Recall@10 | MRR | nDCG@10 | Graph context recall | Combined context recall |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A | exact | all | 35 | 0.571 [0.428, 0.743] | 0.771 [0.629, 0.914] | 0.829 [0.686, 0.943] | 0.671 [0.539, 0.800] | 0.705 [0.574, 0.826] | — | — |
| A | root | all | 35 | 0.657 [0.514, 0.829] | 0.800 [0.657, 0.914] | 0.829 [0.686, 0.943] | 0.723 [0.592, 0.858] | 0.744 [0.611, 0.873] | — | — |

## Per-intent breakdown

| Config | Match | Intent | n | Recall@1 | Recall@5 | Recall@10 | MRR | nDCG@10 | Graph context recall | Combined context recall |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A | exact | definition | 2 | 0.000 [0.000, 0.000] | 0.500 [0.000, 1.000] | 0.500 [0.000, 1.000] | 0.167 [0.000, 0.333] | 0.250 [0.000, 0.500] | — | — |
| A | exact | procedure | 5 | 0.400 [0.000, 0.800] | 0.600 [0.200, 1.000] | 0.800 [0.400, 1.000] | 0.543 [0.210, 0.900] | 0.597 [0.269, 0.926] | — | — |
| A | exact | punishment | 27 | 0.630 [0.444, 0.815] | 0.815 [0.667, 0.926] | 0.852 [0.704, 0.963] | 0.720 [0.562, 0.854] | 0.747 [0.592, 0.877] | — | — |
| A | exact | rights | 1 | 1.000 [1.000, 1.000] | 1.000 [1.000, 1.000] | 1.000 [1.000, 1.000] | 1.000 [1.000, 1.000] | 1.000 [1.000, 1.000] | — | — |
| A | root | definition | 2 | 0.000 [0.000, 0.000] | 0.500 [0.000, 1.000] | 0.500 [0.000, 1.000] | 0.167 [0.000, 0.333] | 0.250 [0.000, 0.500] | — | — |
| A | root | procedure | 5 | 0.600 [0.200, 1.000] | 0.800 [0.400, 1.000] | 0.800 [0.400, 1.000] | 0.710 [0.420, 1.000] | 0.726 [0.400, 1.000] | — | — |
| A | root | punishment | 27 | 0.704 [0.519, 0.852] | 0.815 [0.667, 0.926] | 0.852 [0.704, 0.963] | 0.757 [0.602, 0.893] | 0.775 [0.622, 0.907] | — | — |
| A | root | rights | 1 | 1.000 [1.000, 1.000] | 1.000 [1.000, 1.000] | 1.000 [1.000, 1.000] | 1.000 [1.000, 1.000] | 1.000 [1.000, 1.000] | — | — |

## Worst 10 query/configuration failures

- **A / single-bns-014** (punishment): If someone causes death by using explosives to threaten India's integrity, what is the punishment they can face?
  Expected: `["BNS-113"]`; retrieved top 10: `["BNS-288", "BNS-118(1)", "BNS-152", "BNS-111(2)", "BNS-122(1)", "BNS-230", "BNS-230(1)", "BNS-286", "BNS-327(2)", "BNS-324(6)"]`; root Recall@10=0.000, exact Recall@10=0.000.
- **A / single-bns-017** (definition): What does the term 'offence' mean according to the provided legal text?
  Expected: `["BNS-2"]`; retrieved top 10: `["BNS-1-EXP-None", "BNSS-203", "BNSS-237", "BNS-240-EXP-None", "BNSS-234(4)", "BNS-248", "BNSS-200", "BNS-212-EXP-None", "BNS-248(0)", "BNSS-33(2)"]`; root Recall@10=0.000, exact Recall@10=0.000.
- **A / single-bns-020** (punishment): I instigated someone to commit murder, but they did not go through with it. What is the punishment I could face?
  Expected: `["BNS-55"]`; retrieved top 10: `["BNS-46-EXP-3", "BNS-109", "BNS-46-EXP-4", "BNS-49", "BNS-46-EXP-2", "BNS-110", "BNS-46", "BNS-3(8)", "BNS-3(9)", "BNS-122(1)"]`; root Recall@10=0.000, exact Recall@10=0.000.
- **A / single-bns-028** (punishment): If I instigate someone to commit a crime, and they commit it because of my instigation, what punishment can I face?
  Expected: `["BNS-49"]`; retrieved top 10: `["BNS-46-EXP-4", "BNS-192", "BNS-122(1)", "BNS-351(3)", "BNS-46-EXP-3", "BNS-131", "BNS-308(6)", "BNS-136", "BNS-351", "BNS-111(3)"]`; root Recall@10=0.000, exact Recall@10=0.000.
- **A / single-bns-029** (punishment): I was asked to testify in court about a car accident I witnessed. I told the judge that the red car ran the stop sign, but I actually saw the blue car run the stop sign. What legal trouble could I be in?
  Expected: `["BNS-227"]`; retrieved top 10: `["BSA-156", "BSA-156(0)(b)", "BSA-156(0)(d)", "BSA-156(0)(c)", "BSA-159-ILL-0", "BSA-156(0)", "BSA-156-ILL-c", "BSA-156(0)(a)", "BSA-156-ILL-d", "BSA-159"]`; root Recall@10=0.000, exact Recall@10=0.000.
- **A / single-bnss-005** (procedure): I was involved in a series of similar petty thefts over several months, and the police want to charge me with all of them at once. Is it legal for them to try me for multiple offences in a single trial?
  Expected: `["BNSS-242"]`; retrieved top 10: `["BNSS-244", "BNSS-243(4)", "BNSS-201(3)", "BNSS-246", "BNSS-201", "BNSS-241", "BNSS-246(0)", "BNSS-243(3)", "BNSS-243", "BNSS-204"]`; root Recall@10=0.000, exact Recall@10=0.000.
- **A / single-bns-021** (punishment): If I attempt to cause death but only cause hurt, what is the punishment I could face?
  Expected: `["BNS-110"]`; retrieved top 10: `["BNS-123", "BNS-109", "BNS-109(1)", "BNS-122(1)", "BNS-118", "BNS-118(1)", "BNS-324(6)", "BNS-122", "BNS-226", "BNS-110"]`; root Recall@10=1.000, exact Recall@10=1.000.
- **A / single-bns-004** (punishment): I was threatened with injury to stop me from reporting a crime to the police. What is the punishment for the person who threatened me?
  Expected: `["BNS-225"]`; retrieved top 10: `["BNS-232(1)", "BNS-224", "BNS-225", "BNS-232", "BNS-351", "BNS-195(2)", "BNS-351(3)", "BNS-351(1)", "BNS-308(3)", "BNS-333"]`; root Recall@10=1.000, exact Recall@10=1.000.
- **A / single-bns-019** (punishment): I broke into a house with the intention of stealing. What is the maximum jail time I could face?
  Expected: `["BNS-332"]`; retrieved top 10: `["BNS-331(3)", "BNS-331(4)", "BNS-332", "BNS-332(0)", "BNS-331(1)", "BNS-331(5)", "BNS-331(7)", "BNS-329(4)", "BNS-331", "BNS-134"]`; root Recall@10=1.000, exact Recall@10=1.000.
- **A / single-bns-030** (definition): If I intentionally cause someone's death, am I guilty of murder?
  Expected: `["BNS-101"]`; retrieved top 10: `["BNS-102", "BNS-3(8)", "BNS-101", "BNS-100", "BNS-3(9)", "BNS-46-EXP-3", "BNS-109", "BNS-110", "BNS-109(2)", "BNS-106"]`; root Recall@10=1.000, exact Recall@10=1.000.
