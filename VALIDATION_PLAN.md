# Test & Validation Plan

This document records how we evaluate crawler choices, sample sizes, bias vs. variance tradeoffs, and ML models for ARAM: Mayhem (`queueId: 2400` / `KIWI`) — so every decision is backed by fair, leak-free comparisons rather than guesswork.

## Quick Roadmap (Plain English)

Instead of picking a huge match count upfront, we work in small steps and stop once more data stops helping:

1. **Start with the `3,224` matches we already have.** Make sure the pipeline works cleanly (no shared games between train and test), exclude Guest of Honor cards from tier cutoffs, and tune simple settings first (which features we include, how strongly we keep rare pairs from dominating) — fixing settings is free and much faster than crawling for hours.
2. **Grow the dataset in steps, not all at once.** Move from `3k → 10k → 20k` (and only go higher if scores keep improving). For v1 (`champion + augment`), `10k–20k` matches is usually plenty; `30k–100k` is only worth considering if we later build v2 (augment-to-augment combos).
3. **Check every step against three references:**
   - **Our unseen, unbiased test games** (the main grade — tells us if predictions actually hold up).
   - **The simple baseline math** (tells us whether ML is actually worth keeping).
   - **Community tier lists + our own games** (a sanity check to catch obvious mistakes or flipped labels — not something we blindly copy).
4. **Stop when scores level off and export `tiers-<patch>.json`.** Keep whichever wins (ML or simple baseline) and put it straight into the overlay.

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
