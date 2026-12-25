/* Plain-English definitions for every term on the results page. Strategy entries add the
   report's own one-line description (report.about) as the technical detail. */

export const TERMS = {
  change: {
    term: "Change",
    text: "One real pull request (a bug fix or feature) from a public open-source repository, taken from the ContextBench Verified dataset. 500 were sampled and 498 could be scored.",
  },
  needed: {
    term: "Needed code",
    text: "Unchanged code that human annotators marked as necessary to understand the change. It is the answer key. Annotators may have missed some, so it is not exhaustive.",
  },
  candidate: {
    term: "Candidate",
    text: "A fragment of unchanged code (a function, class or block) that a strategy may choose to show. Every strategy picks from the same pool, about 12,000 candidates per change.",
  },
  budget: {
    term: "Budget",
    text: "How much extra code fits next to the change, measured in tokens (a token is a few characters of code). 8K means 8,000 tokens, roughly a few hundred lines. Bigger budgets show more code but cost more reviewer or model attention.",
  },
  recall: {
    term: "Recall",
    text: "Of the needed pieces of code (each a function or block the annotators marked), the share a strategy put in front of the reviewer within the budget, averaged over changes. A piece counts as found when at least half of its lines are shown. 55% means it found a little over half. Higher is better. Changes with no needed unchanged code are left out.",
  },
  inside: {
    term: "Inside the changed files",
    text: "Needed code that sits in a file the change already edits, for example another function in the same file.",
  },
  outside: {
    term: "In other files",
    text: "Needed code that sits in a file the change does not touch, for example a helper or caller elsewhere in the repository. Harder to find.",
  },
  strategy: {
    term: "Strategy",
    text: "A method for ranking the candidates. The top-ranked candidates are packed into the budget until it is full.",
  },
  ci: {
    term: "95% confidence interval",
    text: "The range the true average plausibly falls in, given this sample. A wide interval means less certainty. Drawn as a whisker around a dot.",
  },
  clustered: {
    term: "Clustered",
    text: "Changes from the same repository resemble each other, so the intervals resample whole repositories rather than single changes. This gives wider, more honest intervals. Every claim on this page uses them.",
  },
  tied: {
    term: "Tied",
    text: "The 95% clustered interval of the difference between two strategies, measured on the same changes, includes zero. The data cannot tell them apart.",
  },
  oracle: {
    term: "Best possible",
    text: "The oracle: a selection that knows the answer key and packs only needed code, from the same candidates and within the same budget. It is the ceiling any strategy could reach.",
  },
  discovery: {
    term: "Discovery",
    text: "The first step, shared by every strategy: diffctx finds the candidates. Needed code that discovery misses can never be shown, however good the ranking.",
  },
  ranking_loss: {
    term: "Ranked too low",
    text: "The needed code was a candidate and would have fitted, but the strategy ranked other code above it.",
  },
  budget_loss: {
    term: "Didn't fit",
    text: "The needed code would not fit in the budget even if a strategy chose perfectly.",
  },
  pilot: {
    term: "Pilot",
    text: "The first 50 changes. We looked at results on them while choosing settings, so they are exploratory: they can suggest, not confirm.",
  },
  validation: {
    term: "Validation",
    text: "199 changes nobody had looked at, scored only after every setting and the code were frozen. The confirmatory test for the LLM hybrid.",
  },
  combined: {
    term: "Combined",
    text: "Pilot and validation together: the 249 changes where the paid LLM hybrid ran. Descriptive, because it mixes exploratory and unseen changes.",
  },
  full: {
    term: "All 500",
    text: "All 498 scorable changes, for the strategies that need no paid API. Confirmatory for the local strategies.",
  },
  confirmation: {
    term: "Held-out confirmation",
    text: "The 249 changes of the 500 where Jev had never run. PPR + Jev was designed after looking at the validation changes, so it was tested here instead, with its two comparisons and pass rule written down and the configuration frozen before the run.",
  },
  preregistered: {
    term: "Pre-registered",
    text: "Questions and comparisons written down before the unseen changes were scored. Results on them are confirmatory; anything else is exploratory.",
  },
  holm: {
    term: "Holm correction",
    text: "Testing 13 comparisons at once makes a lucky 'significant' result more likely. Holm correction raises each p-value to compensate.",
  },
  p: {
    term: "p-value",
    text: "How surprising the observed difference would be if the two strategies were really equal. Below 0.05 is called significant here.",
  },
  wlt: {
    term: "W–L–T",
    text: "Wins, losses and ties: on how many changes the first strategy found more, less or the same needed code as the second.",
  },
  frontier: {
    term: "Efficient frontier",
    text: "Strategies that no other strategy beats on recall, speed and cost at once. Everything else is worse on at least one with nothing gained.",
  },
  latency: {
    term: "Median time",
    text: "Typical (p50) time to rank and pack one change, excluding the shared discovery step. p95 is the slow tail: 1 change in 20 takes longer.",
  },
  offline: {
    term: "Offline indexing",
    text: "Time spent embedding code ahead of time. A deployed system does it before a review starts, so it is reported apart from review time.",
  },
  preparation: {
    term: "Preparation",
    text: "Building the code graph and candidate list for a change before any strategy runs. It timed out (600 s) on 2 changes, so no strategy could be scored on them.",
  },
  precision: {
    term: "Precision",
    text: "Of all the code a strategy sent, counted in tokens, the share that was needed code, averaged over changes. 12% means about one token in eight was on the answer key. It is low for every strategy because each one fills its whole budget, while the needed code is often much smaller than the budget. Compare strategies with each other, not with 100%.",
  },
  f1: {
    term: "F1",
    text: "One number that balances recall and precision (their harmonic mean); it is high only when both are. The report stores no F1, so this page computes it from the average recall and average precision shown next to it. It is not an average of per-change F1s and has no confidence interval.",
  },
  file_precision: {
    term: "File precision",
    text: "Of the files a strategy's selection touches, the share that contain needed code. Low when a strategy spreads its budget across many files.",
  },
  file_recall: {
    term: "File recall",
    text: "The share of files containing needed code that appear in the selection at all, as the diffctx paper measures it. Coarser than recall.",
  },
  ndcg: {
    term: "nDCG@10 and MRR",
    text: "Ranking-quality scores that reward putting needed code near the top of the list. Shown for engineers; recall is the headline.",
  },
};

/* Plain-English names for what each strategy is. The technical line comes from report.about. */
export const STRATEGY = {
  ppr: "Personalized PageRank. Starts at the changed code and walks the repository's code graph (calls, imports, references), ranking code that many short paths lead to. Free; runs locally.",
  "hybrid@100": "Our hybrid. RRF ranks everything, then Jev, a paid LLM ranking service, reorders the top 100.",
  "hybrid@200": "Our hybrid. RRF ranks everything, then Jev, a paid LLM ranking service, reorders the top 200.",
  ppr_jev: "The combination. PPR decides which slots go to the edited files and fills them; every slot PPR would give to another file goes to the best remaining pick of the top-200 hybrid instead. Same Jev cost as the top-200 hybrid.",
  rrf: "Reciprocal rank fusion. Merges the EGO, PPR and BM25 rankings into one. Free; it is the hybrid without the LLM step.",
  bm25_semantic: "Keyword search (BM25) and embedding search (Semantic) merged with reciprocal rank fusion.",
  semantic: "Embedding search. A small local model (47M parameters) scores how similar each candidate's text is to the diff.",
  bm25: "Classic keyword search between the diff and each candidate.",
  diffctx: "diffctx as shipped: an existing open-source context selector and the baseline we compare against. It chooses its own stopping point.",
  union: "EGO and BM25 rankings interleaved. Our construction.",
  ego: "diffctx's own graph expansion: a limited walk outward from the changed code.",
  aider: "The repository map from Aider, an open-source AI coding assistant, given the same inputs and mapped onto the same candidates.",
};
