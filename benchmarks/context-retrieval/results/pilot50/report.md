# Context retrieval benchmark

**No single winner** on recall of unchanged context within 4K tokens (34 instances). Statistically tied with the leader: PPR, RRF, RRF + Jev, top 25, RRF + Jev, top 200, RRF + Jev, top 50, RRF + Jev, top 100.

**Recommended hybrid: RRF + Jev, top 25.** The cheapest shortlist whose recall is not credibly below the best (RRF + Jev, top 25): recall 0.459, $0.0006 and 1.7 s median per change. Against RRF alone: -0.010 recall [-0.04, 0.02], 2 wins, 3 losses, 29 ties.

Run `de19b92564306fb1`: 50 of 50 instances compared, 0 failures. All strategies ranked the same candidates (mean 10093 per instance) under the same budget rules. Jev spend in this workdir: $1.8137 of a $5.00 cap. Intervals are 95% bootstrap.

## Leaderboard

Unchanged context, 4K tokens. Precision is the share of retrieved tokens that are relevant.

| Strategy | Recall | Precision | nDCG@10 | Recall per 1K | Budget used | P50 | P95 | Cost |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| EGO | 0.257 [0.14, 0.38] | 0.078 | 0.116 | 0.064 | 100% | 1.3 s | 8.0 s | $0 |
| PPR | 0.490 [0.36, 0.62] | 0.175 | 0.320 | 0.123 | 100% | 1.3 s | 8.0 s | $0 |
| BM25 | 0.281 [0.16, 0.41] | 0.138 | 0.195 | 0.070 | 100% | 101 ms | 348 ms | $0 |
| diffctx | 0.246 [0.12, 0.38] | 0.090 | – | 0.070 | 88% | 1.7 s | 8.4 s | $0 |
| RRF | 0.468 [0.34, 0.60] | 0.188 | 0.260 | 0.118 | 100% | 1.6 s | 8.4 s | $0 |
| RRF + Jev, top 25 | 0.459 [0.33, 0.59] | 0.166 | 0.285 | 0.115 | 100% | 1.7 s | 8.4 s | $0.0006 |
| RRF + Jev, top 50 | 0.452 [0.33, 0.57] | 0.169 | 0.279 | 0.113 | 100% | 1.7 s | 8.4 s | $0.0011 |
| RRF + Jev, top 100 | 0.443 [0.32, 0.57] | 0.184 | 0.289 | 0.111 | 100% | 1.8 s | 8.6 s | $0.0022 |
| RRF + Jev, top 200 | 0.454 [0.33, 0.58] | 0.202 | 0.295 | 0.114 | 100% | 2.0 s | 8.6 s | $0.0044 |

Best possible selection: 0.877. Candidate discovery reached 0.914. Latency excludes shared discovery (1.8 s mean).

## diffctx paper metrics

File-level, as in the diffctx paper: changed code is charged, gold files are the patch files plus every annotated file, fragments hit on any line overlap.

| Strategy | File recall 2K | File recall 4K | File recall 8K | File recall auto | File precision 8K | Non-trivial file recall 8K | Fragment recall 4K | Line F1 4K |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| EGO | 0.748 [0.66, 0.83] | 0.784 [0.70, 0.86] | 0.819 [0.75, 0.88] | – | 0.355 | 0.190 | 0.703 | 0.379 |
| PPR | 0.713 [0.62, 0.80] | 0.751 [0.67, 0.83] | 0.796 [0.72, 0.86] | – | 0.498 | 0.086 | 0.748 | 0.285 |
| BM25 | 0.729 [0.64, 0.81] | 0.787 [0.71, 0.86] | 0.840 [0.78, 0.90] | – | 0.323 | 0.231 | 0.741 | 0.341 |
| diffctx | 0.776 [0.69, 0.85] | 0.816 [0.74, 0.88] | 0.846 [0.79, 0.90] | 0.871 [0.82, 0.92] | 0.237 | 0.305 | 0.693 | 0.273 |
| RRF | 0.728 [0.64, 0.81] | 0.774 [0.69, 0.85] | 0.823 [0.75, 0.89] | – | 0.454 | 0.203 | 0.754 | 0.308 |
| RRF + Jev, top 25 | 0.748 [0.66, 0.83] | 0.779 [0.70, 0.85] | 0.808 [0.74, 0.87] | – | 0.426 | 0.128 | 0.761 | 0.319 |
| RRF + Jev, top 50 | 0.749 [0.66, 0.83] | 0.786 [0.71, 0.86] | 0.825 [0.76, 0.89] | – | 0.413 | 0.205 | 0.771 | 0.322 |
| RRF + Jev, top 100 | 0.752 [0.67, 0.83] | 0.792 [0.72, 0.86] | 0.843 [0.78, 0.90] | – | 0.385 | 0.280 | 0.776 | 0.341 |
| RRF + Jev, top 200 | 0.759 [0.68, 0.84] | 0.805 [0.74, 0.87] | 0.877 [0.82, 0.92] | – | 0.389 | 0.444 | 0.778 | 0.355 |

Every candidate together reaches file recall 0.961. The paper reports 0.739 for diffctx on all 500 ContextBench Verified instances at 8K.

## Shortlist recall

Share of relevant unchanged code inside the top N of RRF, before any budget: the most a reranker of that shortlist can recover.

| Top N | All files | Changed files | Other files |
| --- | --- | --- | --- |
| 10 | 0.282 [0.15, 0.42] | 0.425 | 0.000 |
| 25 | 0.423 [0.29, 0.55] | 0.617 | 0.045 |
| 50 | 0.529 [0.40, 0.65] | 0.762 | 0.096 |
| 100 | 0.605 [0.48, 0.72] | 0.835 | 0.213 |
| 200 | 0.704 [0.58, 0.82] | 0.896 | 0.366 |
| 400 | 0.755 [0.65, 0.85] | 0.928 | 0.461 |

## Hybrid shortlist sizes

Recall within 4K tokens; difference against the best shortlist.

| Shortlist | Recall | File recall | Cost per change | P50 | P95 | Against best |
| --- | --- | --- | --- | --- | --- | --- |
| 25 | 0.459 | 0.779 | $0.0006 | 1.7 s | 8.4 s | best |
| 50 | 0.452 | 0.786 | $0.0011 | 1.7 s | 8.4 s | -0.007 [-0.09, 0.05] |
| 100 | 0.443 | 0.792 | $0.0022 | 1.8 s | 8.6 s | -0.016 [-0.12, 0.07] |
| 200 | 0.454 | 0.805 | $0.0044 | 2.0 s | 8.6 s | -0.005 [-0.11, 0.09] |

## Wins, losses and ties

Per instance, recall within 4K tokens. Row against column: wins–losses–ties.

|  | EGO | PPR | BM25 | diffctx | RRF | RRF + Jev, top 25 | RRF + Jev, top 50 | RRF + Jev, top 100 | RRF + Jev, top 200 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| EGO | · | 3–18–13 | 4–7–23 | 10–7–17 | 2–18–14 | 3–17–14 | 1–17–16 | 1–16–17 | 1–17–16 |
| PPR | 18–3–13 | · | 15–3–16 | 20–2–12 | 6–3–25 | 7–3–24 | 6–5–23 | 10–8–16 | 10–9–15 |
| BM25 | 7–4–23 | 3–15–16 | · | 14–9–11 | 2–15–17 | 2–15–17 | 0–16–18 | 1–18–15 | 2–17–15 |
| diffctx | 7–10–17 | 2–20–12 | 9–14–11 | · | 2–21–11 | 2–21–11 | 3–21–10 | 3–19–12 | 4–20–10 |
| RRF | 18–2–14 | 3–6–25 | 15–2–17 | 21–2–11 | · | 3–2–29 | 3–7–24 | 6–9–19 | 6–8–20 |
| RRF + Jev, top 25 | 17–3–14 | 3–7–24 | 15–2–17 | 21–2–11 | 2–3–29 | · | 2–7–25 | 6–9–19 | 6–9–19 |
| RRF + Jev, top 50 | 17–1–16 | 5–6–23 | 16–0–18 | 21–3–10 | 7–3–24 | 7–2–25 | · | 6–5–23 | 7–7–20 |
| RRF + Jev, top 100 | 16–1–17 | 8–10–16 | 18–1–15 | 19–3–12 | 9–6–19 | 9–6–19 | 5–6–23 | · | 3–6–25 |
| RRF + Jev, top 200 | 17–1–16 | 9–10–15 | 17–2–15 | 20–4–10 | 8–6–20 | 9–6–19 | 7–7–20 | 6–3–25 | · |

## Paired differences

Leader minus each strategy, recall of unchanged context within 4K tokens.

| Leader | Other | Difference | Wins | Losses | Ties |
| --- | --- | --- | --- | --- | --- |
| PPR | RRF | +0.022 [-0.02, 0.08] | 6 | 3 | 25 |
| PPR | RRF + Jev, top 25 | +0.032 [-0.01, 0.09] | 7 | 3 | 24 |
| PPR | RRF + Jev, top 200 | +0.036 [-0.07, 0.15] | 10 | 9 | 15 |
| PPR | RRF + Jev, top 50 | +0.038 [-0.04, 0.13] | 6 | 5 | 23 |
| PPR | RRF + Jev, top 100 | +0.047 [-0.05, 0.15] | 10 | 8 | 16 |
| PPR | BM25 | +0.209 [0.09, 0.34] | 15 | 3 | 16 |
| PPR | EGO | +0.233 [0.12, 0.36] | 18 | 3 | 13 |
| PPR | diffctx | +0.245 [0.14, 0.35] | 20 | 2 | 12 |

## Latency by phase

Mean per change. Discovery is shared by every strategy; Jev time is estimated at the configured concurrency, so cached and live runs agree.

| Strategy | Discovery | Graph build | Rank | Fusion | Jev api | Selection | Packing | Total P50 | Total P95 | With discovery P50 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| EGO | 1.8 s | 2.0 s | 0 ms | – | – | – | 0 ms | 1.3 s | 8.0 s | 2.9 s |
| PPR | 1.8 s | 2.0 s | 1 ms | – | – | – | 0 ms | 1.3 s | 8.0 s | 2.9 s |
| BM25 | 1.8 s | – | 125 ms | – | – | – | 1 ms | 101 ms | 348 ms | 1.2 s |
| diffctx | 1.8 s | 2.0 s | 137 ms | – | – | 230 ms | – | 1.7 s | 8.4 s | 3.2 s |
| RRF | 1.8 s | 2.0 s | 126 ms | 42 ms | – | – | 1 ms | 1.6 s | 8.4 s | 3.2 s |
| RRF + Jev, top 25 | 1.8 s | 2.0 s | 126 ms | 34 ms | 50 ms | – | 1 ms | 1.7 s | 8.4 s | 3.2 s |
| RRF + Jev, top 50 | 1.8 s | 2.0 s | 126 ms | 42 ms | 96 ms | – | 1 ms | 1.7 s | 8.4 s | 3.3 s |
| RRF + Jev, top 100 | 1.8 s | 2.0 s | 126 ms | 56 ms | 193 ms | – | 1 ms | 1.8 s | 8.6 s | 3.4 s |
| RRF + Jev, top 200 | 1.8 s | 2.0 s | 126 ms | 62 ms | 342 ms | – | 1 ms | 2.0 s | 8.6 s | 3.5 s |
| Full Jev | 986 ms | – | – | – | 11.6 s | – | 1 ms | 5.1 s | 43.0 s | 5.4 s |

## API usage

Per change. Cost is what each strategy would pay on its own; shared answers are paid for once.

| Strategy | Questions | Sent this run | Requests | Input tokens | Cost per change | Cost, all changes |
| --- | --- | --- | --- | --- | --- | --- |
| RRF + Jev, top 25 | 25 | 1250 | 1.0 | 14,359 | $0.0006 | $0.0302 |
| RRF + Jev, top 50 | 50 | 1250 | 2.0 | 27,117 | $0.0011 | $0.0569 |
| RRF + Jev, top 100 | 100 | 2493 | 4.0 | 53,384 | $0.0022 | $0.1121 |
| RRF + Jev, top 200 | 199 | 4896 | 7.0 | 104,555 | $0.0044 | $0.2196 |
| Full Jev | 9421 | 92271 | 238.7 | 3,684,774 | $0.1548 | $1.5476 |

Ledger: 2806 requests, 43,182,294 input tokens, $1.8137, 0 unsuccessful.

## By language

Recall of unchanged context and diffctx file recall, 4K tokens.

| Group | Instances | Strategy | Recall | File recall |
| --- | --- | --- | --- | --- |
| python | 27 | EGO | 0.164 | 0.757 |
|  |  | PPR | 0.377 | 0.717 |
|  |  | BM25 | 0.202 | 0.736 |
|  |  | diffctx | 0.216 | 0.803 |
|  |  | RRF | 0.366 | 0.752 |
|  |  | RRF + Jev, top 25 | 0.342 | 0.762 |
|  |  | RRF + Jev, top 50 | 0.376 | 0.762 |
|  |  | RRF + Jev, top 100 | 0.389 | 0.772 |
|  |  | RRF + Jev, top 200 | 0.390 | 0.785 |
| typescript | 10 | EGO | 0.400 | 0.950 |
|  |  | PPR | 0.900 | 0.950 |
|  |  | BM25 | 0.400 | 0.950 |
|  |  | diffctx | 0.500 | 0.950 |
|  |  | RRF | 0.900 | 0.950 |
|  |  | RRF + Jev, top 25 | 0.900 | 0.950 |
|  |  | RRF + Jev, top 50 | 0.700 | 0.950 |
|  |  | RRF + Jev, top 100 | 0.600 | 0.950 |
|  |  | RRF + Jev, top 200 | 0.600 | 0.950 |
| javascript | 8 | EGO | 0.432 | 0.690 |
|  |  | PPR | 0.584 | 0.623 |
|  |  | BM25 | 0.444 | 0.780 |
|  |  | diffctx | 0.219 | 0.744 |
|  |  | RRF | 0.518 | 0.648 |
|  |  | RRF + Jev, top 25 | 0.532 | 0.648 |
|  |  | RRF + Jev, top 50 | 0.550 | 0.690 |
|  |  | RRF + Jev, top 100 | 0.564 | 0.690 |
|  |  | RRF + Jev, top 200 | 0.607 | 0.729 |
| c | 2 | EGO | 0.167 | 0.569 |
|  |  | PPR | 0.333 | 0.569 |
|  |  | BM25 | 0.167 | 0.569 |
|  |  | diffctx | 0.000 | 0.569 |
|  |  | RRF | 0.333 | 0.569 |
|  |  | RRF + Jev, top 25 | 0.333 | 0.569 |
|  |  | RRF + Jev, top 50 | 0.333 | 0.569 |
|  |  | RRF + Jev, top 100 | 0.167 | 0.569 |
|  |  | RRF + Jev, top 200 | 0.167 | 0.569 |
| cpp | 1 | EGO | 0.000 | 0.588 |
|  |  | PPR | 0.000 | 0.588 |
|  |  | BM25 | 0.000 | 0.588 |
|  |  | diffctx | 0.000 | 0.529 |
|  |  | RRF | 0.000 | 0.588 |
|  |  | RRF + Jev, top 25 | 0.000 | 0.588 |
|  |  | RRF + Jev, top 50 | 0.000 | 0.588 |
|  |  | RRF + Jev, top 100 | 0.000 | 0.588 |
|  |  | RRF + Jev, top 200 | 0.000 | 0.588 |
| java | 1 | EGO | – | 1.000 |
|  |  | PPR | – | 1.000 |
|  |  | BM25 | – | 1.000 |
|  |  | diffctx | – | 1.000 |
|  |  | RRF | – | 1.000 |
|  |  | RRF + Jev, top 25 | – | 1.000 |
|  |  | RRF + Jev, top 50 | – | 1.000 |
|  |  | RRF + Jev, top 100 | – | 1.000 |
|  |  | RRF + Jev, top 200 | – | 1.000 |
| rust | 1 | EGO | – | 1.000 |
|  |  | PPR | – | 1.000 |
|  |  | BM25 | – | 1.000 |
|  |  | diffctx | – | 1.000 |
|  |  | RRF | – | 1.000 |
|  |  | RRF + Jev, top 25 | – | 1.000 |
|  |  | RRF + Jev, top 50 | – | 1.000 |
|  |  | RRF + Jev, top 100 | – | 1.000 |
|  |  | RRF + Jev, top 200 | – | 1.000 |

## By change size (changed-code tokens)

Recall of unchanged context and diffctx file recall, 4K tokens.

| Group | Instances | Strategy | Recall | File recall |
| --- | --- | --- | --- | --- |
| under 100 | 27 | EGO | 0.423 | 0.871 |
|  |  | PPR | 0.746 | 0.864 |
|  |  | BM25 | 0.436 | 0.898 |
|  |  | diffctx | 0.470 | 0.902 |
|  |  | RRF | 0.746 | 0.871 |
|  |  | RRF + Jev, top 25 | 0.724 | 0.871 |
|  |  | RRF + Jev, top 50 | 0.655 | 0.871 |
|  |  | RRF + Jev, top 100 | 0.624 | 0.871 |
|  |  | RRF + Jev, top 200 | 0.607 | 0.895 |
| 100–399 | 10 | EGO | 0.143 | 0.900 |
|  |  | PPR | 0.340 | 0.792 |
|  |  | BM25 | 0.143 | 0.825 |
|  |  | diffctx | 0.072 | 0.900 |
|  |  | RRF | 0.217 | 0.842 |
|  |  | RRF + Jev, top 25 | 0.217 | 0.842 |
|  |  | RRF + Jev, top 50 | 0.264 | 0.875 |
|  |  | RRF + Jev, top 100 | 0.271 | 0.900 |
|  |  | RRF + Jev, top 200 | 0.349 | 0.917 |
| 400–1,599 | 9 | EGO | 0.091 | 0.544 |
|  |  | PPR | 0.201 | 0.507 |
|  |  | BM25 | 0.127 | 0.562 |
|  |  | diffctx | 0.000 | 0.585 |
|  |  | RRF | 0.229 | 0.557 |
|  |  | RRF + Jev, top 25 | 0.201 | 0.584 |
|  |  | RRF + Jev, top 50 | 0.281 | 0.584 |
|  |  | RRF + Jev, top 100 | 0.285 | 0.588 |
|  |  | RRF + Jev, top 200 | 0.299 | 0.571 |
| 1,600+ | 4 | EGO | 0.000 | 0.445 |
|  |  | PPR | 0.162 | 0.445 |
|  |  | BM25 | 0.095 | 0.445 |
|  |  | diffctx | 0.000 | 0.549 |
|  |  | RRF | 0.033 | 0.445 |
|  |  | RRF + Jev, top 25 | 0.129 | 0.445 |
|  |  | RRF + Jev, top 50 | 0.129 | 0.445 |
|  |  | RRF + Jev, top 100 | 0.176 | 0.445 |
|  |  | RRF + Jev, top 200 | 0.224 | 0.445 |

## Full Jev on its 10 predetermined instances

5 need unchanged context. Every strategy on the same instances.

| Strategy | Recall 2K | Recall 4K | Recall 8K | File recall 4K | Cost | Full Jev against it |
| --- | --- | --- | --- | --- | --- | --- |
| EGO | 0.086 [0.00, 0.26] | 0.143 [0.00, 0.43] | 0.343 [0.00, 0.74] | 0.846 | $0 | +0.451 [0.08, 0.83] (4–0–1) |
| PPR | 0.486 [0.17, 0.89] | 0.508 [0.17, 0.89] | 0.565 [0.21, 0.94] | 0.813 | $0 | +0.086 [0.00, 0.26] (1–0–4) |
| BM25 | 0.314 [0.00, 0.71] | 0.343 [0.00, 0.74] | 0.587 [0.24, 0.94] | 0.846 | $0 | +0.251 [0.02, 0.63] (3–0–2) |
| diffctx | 0.229 [0.00, 0.63] | 0.229 [0.00, 0.63] | 0.251 [0.02, 0.63] | 0.840 | $0 | +0.365 [0.02, 0.74] (3–0–2) |
| RRF | 0.514 [0.20, 0.91] | 0.537 [0.20, 0.91] | 0.587 [0.24, 0.94] | 0.833 | $0 | +0.057 [0.00, 0.17] (1–0–4) |
| RRF + Jev, top 25 | 0.537 [0.20, 0.91] | 0.537 [0.20, 0.91] | 0.587 [0.24, 0.94] | 0.833 | $0.0007 | +0.057 [0.00, 0.17] (1–0–4) |
| RRF + Jev, top 50 | 0.587 [0.24, 0.94] | 0.587 [0.24, 0.94] | 0.587 [0.24, 0.94] | 0.866 | $0.0012 | +0.006 [-0.07, 0.09] (1–1–3) |
| RRF + Jev, top 100 | 0.359 [0.04, 0.71] | 0.587 [0.24, 0.94] | 0.587 [0.24, 0.94] | 0.886 | $0.0024 | +0.006 [-0.07, 0.09] (1–1–3) |
| RRF + Jev, top 200 | 0.537 [0.20, 0.91] | 0.594 [0.22, 0.97] | 0.667 [0.27, 1.00] | 0.813 | $0.0044 | +0.000 [0.00, 0.00] (0–0–5) |
| Full Jev | 0.537 [0.20, 0.91] | 0.594 [0.22, 0.97] | 0.744 [0.43, 1.00] | 0.866 | $0.1548 | · |

## Within and outside changed files

| Strategy | Recall within | Recall outside | Precision within | Precision outside |
| --- | --- | --- | --- | --- |
| EGO | 0.340 | 0.067 | 0.484 | 0.058 |
| PPR | 0.728 | 0.006 | 0.336 | 0.055 |
| BM25 | 0.429 | 0.046 | 0.473 | 0.061 |
| diffctx | 0.302 | 0.043 | 0.261 | 0.035 |
| RRF | 0.691 | 0.035 | 0.427 | 0.049 |
| RRF + Jev, top 25 | 0.653 | 0.045 | 0.408 | 0.107 |
| RRF + Jev, top 50 | 0.646 | 0.086 | 0.388 | 0.107 |
| RRF + Jev, top 100 | 0.564 | 0.143 | 0.395 | 0.162 |
| RRF + Jev, top 200 | 0.557 | 0.188 | 0.460 | 0.242 |

## Discovery or ranking

Share of unchanged gold. Not discovered: less than half is in the shared candidates.

| Strategy | Found | Missed by ranking | Missed by discovery |
| --- | --- | --- | --- |
| EGO | 0.257 | 0.657 | 0.086 |
| PPR | 0.490 | 0.424 | 0.086 |
| BM25 | 0.281 | 0.633 | 0.086 |
| diffctx | 0.246 | 0.668 | 0.086 |
| RRF | 0.468 | 0.446 | 0.086 |
| RRF + Jev, top 25 | 0.459 | 0.455 | 0.086 |
| RRF + Jev, top 50 | 0.452 | 0.462 | 0.086 |
| RRF + Jev, top 100 | 0.443 | 0.471 | 0.086 |
| RRF + Jev, top 200 | 0.454 | 0.460 | 0.086 |

## Data quality

440 annotated spans, 1 dropped because the file or lines do not exist at the evaluated revision, 395 whose text matches the base commit.
