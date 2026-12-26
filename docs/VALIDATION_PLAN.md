# Test & Validation Plan

This document records how we evaluate crawler choices, sample sizes, bias vs. variance tradeoffs, and ML models for ARAM: Mayhem (`queueId: 2400` / `KIWI`) — so every decision is backed by fair, leak-free comparisons rather than guesswork.

## Quick Roadmap (Plain English)

> **Our pipeline in one paragraph:** Since we can't risk spending hours crawling a huge dataset with the wrong collector—and complex models overfit on small data—we start with the simple model that handles small data best (`L2 Logistic Regression`, plus an optional lightweight LightGBM check) to test our 3 winning crawlers (`bfs`, `strided_hybrid`, `strided_id_gap`) on **one shared, unbiased holdout** (same exam, zero `game_id` overlap). Then we go all-in scaling the best crawler in checkpoints (`3k → 10k → 20k → up to 50k`), checking the learning curve for **both** a linear model and a tree model so we don't stop early just because the simple model flattened. When training our ~5 different ML models (including the simple baseline), we **keep tuning separate from the final test set** (using `80%` train with **5-fold `GroupKFold` by `game_id`** inside it + `20%` locked newest test—or chronological `60/20/20` / `70/15/15` once we're at `10k–50k+`), compare models using **paired `game_id`-bootstrap differences** and **probability calibration** (not just `ROC-AUC`), sanity-check the winner against **community tier lists + our own games**, optionally refit the winner on `train + val`, and export `tiers-<patch>.json`.

Think of the whole setup with three words:
- **Textbook** = training data (from a crawler)
- **Student** = ML model (Logistic Regression, LightGBM, etc.)
- **Exam** = test set (held-out unseen matches — always kept the same inside a comparison)

1. **Pick the best textbook first (small, fast).** Compare the `3` winning crawlers (`bfs`, `strided_hybrid`, `strided_id_gap`) on the **exact same unbiased exam** (`strided_id_gap` holdout, zero `game_id` overlap). *(The other 2 modes stay at `100` because their strided upgrades strictly beat them.)*
2. **Grow the winning textbook in steps.** Move `3k → 10k → 20k → up to 50k` (restarting the League Client every ~3k–5k matches for RAM). Plot learning curves for **both** linear and tree models so we stop when scores genuinely level off.
3. **Keep tuning separate from the final exam.** Never tune settings by peeking at the final test set:
   - *At `3k–10k` matches:* `80%` train (**5-fold `GroupKFold` by `game_id`** inside it acts as `validation`) + `20%` **locked newest `test`**.
   - *At `10k–50k+` matches:* either the same `80 + inner CV / 20`, or a simple chronological **`60/20/20` (`70/15/15`)** split (`oldest = train → middle = val → newest = test`).
4. **Pick the best student (~5 model families, including the simple baseline).** Grade all models on the same locked exam using **paired `game_id`-bootstrap differences** (`ΔAUC` / `Δlog-loss`), plus a quick **calibration check** (`mean(pred) - mean(actual)`), since trees can distort probabilities even when their ranking looks good.
5. **Sanity-check & ship.** Make sure within-rarity S–D tiers broadly agree with **community tier lists** (`arammeta`, `aramhex-data`) and **our own games**, optionally refit the winning config on `train + val`, and export `tiers-<patch>.json`.

## 1. Why We Built Our Own Collector (Community Resources Check)

Before designing any validation or ML pipeline, we verified what existing resources actually provide:

| Resource | What it provides | Limitation for ML & validation |
|---|---|---|
| **CommunityDragon** (`raw.communitydragon.org/latest/`) | Static unpacked game JSON (`cherry-augments.json`, `augment-lists.json`, `champion-summary.json`, `queues.json`, `arena_en_us.json`) and 384 PNG icons. | **No match history, win rates, or player stats.** Even UI plugin folders (`rcp-fe-lol-match-history/`, `rcp-fe-lol-champion-statistics/`) only contain static client UI bundles. |
| **Riot `match-v5` API** | Official cloud match history. | Returns empty list / `HTTP 403 Forbidden` for `queueId: 2400`. |
| **`Lanternko/arammeta`** | Pre-aggregated current-patch tier-list JSON (`arammeta.com/api/tier-list.json`) + open-source LCU crawler code (`src/aram_nn/lcu/`). | **Aggregate tables only** (no raw per-match rows). Can't train joint regression, model augment synergies, control for `slot` / game-length bias, or run chronological `game_id` splits. Requires attribution & light access if displayed. |
| **`czgreat/aramhex-data`** | Patch-versioned aggregate snapshots (`patches/<patch>/normal/`). | **Aggregate tables only.** Great for schema, filtering, and sample-size cross-checks, not custom match-level modeling. |
| **`Yhprum/mayhem-tracker`** | Local match-history tracker app (SQLite pattern). | Not a public downloadable dataset; confirms LCU history is capped at ~20 games (larger backfills rely on internal SGP APIs / `/entitlements/v1/token` JWTs). |

**Bottom line:** We use CommunityDragon for all static assets and study community repos for proven patterns and benchmarks, while using our own read-only local LCU crawler (`scripts/fetch_lcu_matches.py`, no JWT/SGP tokens) to obtain raw match-level data we can model and validate cleanly.

---

## 2. Crawler Algorithm, Speed, RAM & Bias Tradeoffs

From our live NA1 benchmarks in [CRAWLER_EXPERIMENTS.md](CRAWLER_EXPERIMENTS.md):

| Mode | Speed | Est. 10k | Est. 50k | Unique players | Max / 1 player | Time-of-day spread | Notes |
|---|---:|---:|---:|---:|---:|---|---|
| **`bfs`** | **`113.6 / min`** (~6,816/hr) | ~1.5 hrs | ~7.3 hrs | `76.4%` *(over 2k)* | **44** | Skewed (`55.4%` in `00–06h UTC`, `40×` skew) | Fastest raw unique *matches*, but repeats players & clusters in one lobby/MMR/time bubble. |
| **Strided `hybrid`** | `63.8 / min` (~3,828/hr) | ~2.6 hrs | ~13.1 hrs | `83.4%` *(over 400)* | **9** | **`24/24` UTC hrs** (305h span) | Balanced speed, capped repeats, full-week coverage. |
| **Strided `id-gap`** | `41.3 / min` (~2,478/hr) | ~4.0 hrs | ~20.2 hrs | **`99.3%`** *(over 400)* | **2** | **`22/24` UTC hrs** (102h span) | Cleanest statistical sample; zero snowball/MMR bias. |

- **RAM management:** All three modes grow `LeagueClient` RAM over long runs (`~0.75 MB/match` for `id-gap`, `~0.98 MB/match` for `hybrid`, and `~8–12 MB` per history for `bfs`). Plan to restart the League Client periodically (roughly every **3k–5k matches** depending on system RAM).
- **Is skewed data ever okay?** Not all skew hurts equally:
  - *Outcome balance (`win` 0/1):* Never skewed — every valid match is strictly 5 wins / 5 losses.
  - *Time-of-day skew:* Low–moderate impact on relative augment strength.
  - *Repeated players (i.i.d. violation):* Moderate impact — one player playing 44 games can distort `(champion, augment)` estimates and shrinks effective sample size.
  - *MMR / lobby-bubble skew:* Moderate–high impact for server-wide tiers (though mild skew toward your own bracket can occasionally be fine for a personal overlay).
  - **Rule:** Don't guess whether bias hurts—test it on a **shared, unbiased holdout**.

---

## 3. Sample Size Reality Check (Why 500 Is Only a Smoke Test)

With ~170 champions and ~239 augments (and noisy 5v5 outcomes where expected single-augment `ROC-AUC` is roughly `0.52–0.58`):

| Valid matches | Player rows | Avg games / champion | Avg picks / `(champ, augment)` pair | Best use |
|---:|---:|---:|---:|---|
| **500** | 5,000 | ~29 | ~0–2 | Pipeline smoke test, leakage check, global `augment`-only comparison. |
| **3,224** *(current)* | 32,240 | ~190 | single digits–low teens | v1 baseline + regularized linear model + initial learning curve. |
| **10k–20k** | 100k–200k | ~600–1,200 | tens | Strong v1 champion-conditioned models & GBDT comparisons. |
| **30k–50k+** | 300k–500k | ~1,750–3,000 | dozens–hundreds | Richer interactions & v2 augment-to-augment synergy pairs. |

- **Overfit vs. underfit risk on 500 matches:**
  - Unregularized `(champ × augment)` models and deep trees **will overfit**.
  - Strongly regularized linear models (L2 Logistic / Ridge) **will lean toward underfitting** — stable, but noisy (`±0.015–0.03` AUC standard error can hide small differences between crawlers).
- **Takeaway:** Never pick a final algorithm from a tiny decimal difference on 500 matches without **confidence intervals**.

---

## 4. Staged Validation Workflow

### Stage 1 — Crawler Comparison (Shared Unbiased Test Set)
- **Do NOT give each crawler its own 80/20 split** — `bfs`'s own test set would share repeated players and time skew, making its score look artificially easier.
- Train on equal slices (`500 bfs`, `500 strided_hybrid`, `500 strided_id_gap`) with **zero `game_id` overlap** against the holdout.
- Grade all three on the **exact same unseen, unbiased test set** (e.g., `strided_id_gap` matches).
- Evaluate:
  - Global `augment`-only effects first (higher sample density per feature).
  - `log-loss` (lower is better) and `ROC-AUC` (higher is better) with **bootstrap confidence intervals** resampled by `game_id`.
- **Decision rule:** If `strided_id_gap` clearly beats `bfs` at equal sample size, prioritize unbiased data. If they are statistically tied, balance speed vs. coverage (`strided_hybrid` is the default candidate).

### Stage 2 — Scaling & Learning Curve
- Scale up with the confirmed crawler in checkpoints (e.g., **`3k → 10k → 20k → up to 50k`** matches on the same patch).
- At each checkpoint, measure held-out `log-loss` / `ROC-AUC` on the unseen test set.
- **Stop condition:** Continue scaling while validation metrics keep improving meaningfully; stop once the learning curve flattens to avoid wasted crawl time.

### Stage 3 — ML Model Bake-Off (One Chronological 80/20 Split by `game_id`)
- Sort all valid matches by `(gameCreation, gameId)`:
  - **Oldest 80% = `train`**
  - **Newest 20% = `test`** (`overlap_game_ids: 0` verified in `metadata.json`)
- Compare **~5 genuinely distinct model families** on the **exact same 80/20 split**:
  1. **Smoothed-count baseline** (v1 sanity check, ~20 lines).
  2. **L2 Logistic Regression** (linear main effects: `champion`, `augment`, `slot`, `rarity`).
  3. **Regularized interaction model** (ElasticNet / Ridge / Logistic with sparse `(champion × augment)` pairs).
  4. **Gradient-boosted trees** (LightGBM / XGBoost for non-linear mixed features).
  5. **Factorization Machine or small Embedding Net** (for sparse interactions / v2 synergies at 20k–50k+).
- Select the winner using held-out **`log-loss`**, **`ROC-AUC`**, and **`game_id`-level bootstrap CIs** (not training accuracy).

### Stage 4 — External & Personal Sanity Checks (Secondary Validation)
These are **guardrails**, not the primary grading metric or training target:
- **Community tier lists** (`arammeta`, `aramhex-data` on the same patch):
  - Check **rank correlation** (e.g., Spearman correlation of within-rarity S–D tiers) and inspect large outliers.
  - Purpose: catch silent bugs (wrong augment ID mapping, flipped `win` label, Guest of Honor cards leaking into `kGold`).
  - Do **not** blindly force our model to match community tables—different sample pools, skill brackets, and smoothing methods naturally produce minor shifts.
- **Personal gameplay & match data:**
  - Quick qualitative gut-check on champions and augments we know well.
  - Too small to be a statistical benchmark, so never override the held-out test metrics solely on personal anecdote.

---

## 5. Health Check Summary (What "Good" vs. "Red Flag" Looks Like)

| Check | Healthy signal | Red flag (investigate before scaling) |
|---|---|---|
| **Data leakage** | `overlap_game_ids == 0` between train & test | Any shared `game_id` across splits |
| **Signal above chance** | Test `ROC-AUC > 0.50` (typically `0.52–0.58`) | `ROC-AUC ≈ 0.50` or worse on global effects |
| **Calibration** | `log-loss` improves over constant 50% baseline (`0.6931`) | Overconfident predictions worse than baseline |
| **Crawler bias** | `bfs` ≈ `strided_hybrid` ≈ `strided_id_gap` within CI | `bfs` drops clearly behind unbiased modes on shared holdout |
| **Community sanity check** | Broad agreement on clear S-tier and D-tier outliers | Inverted tiers, unresolved IDs, or `GoH_*` distorting `kGold` |
| **Learning curve** | Held-out error drops smoothly with more data | Curve flat (stop crawling) or diverging from train (overfitting) |

---

## 6. Step 3 Outputs, Graphs & Export Gate

When running Step 3, save concrete evidence so results are easy to inspect at a glance:

- **Results table:** Compare `Baseline` vs. each ML model on the exact same held-out test set with `log-loss`, `ROC-AUC`, **95% `game_id`-bootstrap CIs** (e.g., 1,000 resamples), and `%` of resamples where the winner beats the runner-up.
- **Comparison charts** (save under `docs/figures/` and embed the best ones in `README.md` once generated):
  1. `01_crawler_bias.png` — UTC hour distribution & player repeat counts (`bfs` vs. `strided_hybrid` vs. `strided_id_gap`).
  2. `02_learning_curve.png` — held-out `log-loss` / `ROC-AUC` as sample size grows (`500 → 3k → 10k → 20k`).
  3. `03_roc_calibration.png` — ROC and calibration curves for Baseline vs. ML models on the held-out 20%.
  4. `04_feature_drivers.png` — top augment, champion, `slot`, and `rarity` effects (coefficients or SHAP).
  5. `05_community_sanity_check.png` — within-rarity S–D tier comparison vs. `arammeta` / `aramhex-data`.
- **Hard export gate in `train.py`:** Only write `tiers-<patch>.json` if `overlap_game_ids == 0`, `Test ROC-AUC > 0.50`, and `Test log-loss < 0.6931` (better than a 50/50 guess).
- **Basic data tests:** Small `pytest` check confirming schema, zero unresolved augment IDs, and `GoH_*` flags before training.
- **Later (Step 5):** Add one live overlay screenshot at the top of `README.md` and publish `tiers-<patch>.json` via **GitHub Releases**.

---

## 7. ML Best Practices, Guardrails & Sources (Agent Reference)

Quick reminders for future Step 3 implementation, grounded in authoritative ML engineering docs:

- **Shared unbiased holdout for collection comparisons:** Keep one clean, unbiased holdout set when testing crawlers; never compare models on separate per-crawler test splits. *(Google *Rules of ML* Rules #6, #34; MLCC `dividing-datasets`)*
- **Forward-in-time + grouped splitting:** Group all 10 rows of a match by `game_id` (`GroupKFold` / `StratifiedGroupKFold`) to stop within-match leakage, and split chronologically (`oldest = train → middle = val → newest = test`) rather than putting old matches in val/test. *(scikit-learn `cross_validation.html`; Google *Rules of ML* Rules #33, #37)*
- **Separate tuning (`val`) from final evaluation (`test`):** Never tune hyperparameters, pick features, or fit encoders/scalers on the final test set—wrap preprocessing inside a `Pipeline` and use **5-fold `GroupKFold` inside the 80% train** (or chronological `60/20/20` / `70/15/15` at `10k–50k+`). Use a fixed integer `random_state` on splitters so all models see identical folds. *(scikit-learn `common_pitfalls.html`, `plot_nested_cross_validation_iris.html`)*
- **Single split instability below ~20k samples:** On noisy, low-AUC (`0.52–0.58`) problems, a single split can flip model rankings. Keep the final test set locked and rely on grouped CV / repeated splits during development; after choosing the winner, refit its config on `train + val` before exporting. *(Frank Harrell, *Split-Sample Model Validation*; Raschka, Part 2)*
- **Test paired differences, not overlapping individual CIs:** Do not eyeball whether two individual CIs overlap, avoid naive paired t-tests across correlated CV folds, and avoid DeLong's test on clustered/nested rows. Use **paired match-cluster bootstrap** (resample `game_id`s, inspect the 95% CI of `ΔAUC` and `Δlog-loss`) and optionally `permutation_test_score` on tiny sets to verify signal > chance. *(Raschka `confidence-intervals-for-ml.html`; scikit-learn `plot_grid_search_stats.html`; Demler et al. 2012)*
- **Learning curves for multiple capacities:** High-bias linear models plateau earlier than higher-capacity tree models (LightGBM/XGBoost). Plot learning curves for **both** a linear model and a tree model before deciding more data won't help. *(scikit-learn `learning_curve.html`, `plot_learning_curve.html`)*
- **Calibration & prediction bias:** `ROC-AUC` only measures ranking. Tree ensembles can distort probabilities and heavy L2 regularization can cause prediction bias (`mean(y_pred) != mean(y_true)`). Check prediction bias + reliability diagrams (`CalibrationDisplay`); if needed, calibrate trees strictly on out-of-fold / validation predictions (`CalibratedClassifierCV`). *(scikit-learn `calibration.html`; Google MLCC `prediction-bias`, *Rules of ML* Rule #14)*
- **Repeated-player nuance:** `game_id` grouping prevents within-match leakage. Because v1 features exclude player IDs, players don't leak directly by ID, though correlated outcomes from heavy repeat players remain a known caveat when interpreting BFS samples.

### References
- scikit-learn — [Common pitfalls and recommended practices](https://scikit-learn.org/stable/common_pitfalls.html), [Cross-validation](https://scikit-learn.org/stable/modules/cross_validation.html), [Learning curves](https://scikit-learn.org/stable/modules/learning_curve.html), [Probability calibration](https://scikit-learn.org/stable/modules/calibration.html), [Statistical comparison of models (`plot_grid_search_stats`)](https://scikit-learn.org/stable/auto_examples/model_selection/plot_grid_search_stats.html)
- Google Developers — [Rules of Machine Learning](https://developers.google.com/machine-learning/guides/rules-of-ml), [Dividing datasets](https://developers.google.com/machine-learning/crash-course/overfitting/dividing-datasets), [Prediction bias](https://developers.google.com/machine-learning/crash-course/classification/prediction-bias)
- Frank Harrell — [Split-Sample Model Validation](https://www.fharrell.com/post/split-val/)
- Sebastian Raschka — [Model Evaluation, Model Selection, and Algorithm Selection (arXiv:1811.12808)](https://arxiv.org/abs/1811.12808), [Confidence Intervals for ML (2022)](https://sebastianraschka.com/blog/2022/confidence-intervals-for-ml.html)
- Demler, Pencina & D'Agostino (2012) — [Misuse of DeLong test for nested models (PubMed 22415937)](https://pubmed.ncbi.nlm.nih.gov/22415937/)
