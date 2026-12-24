# LCU Crawler Experiments & Optimization Notes

This document records how we questioned, researched, benchmarked, and refined our read-only local League Client (LCU) ARAM: Mayhem (`queueId: 2400` / `KIWI`) crawler — **without** using `/entitlements/v1/token` JWTs or Riot's internal SGP APIs.

## 1. Starting Point & Constraints
- **Why local LCU?** Riot's official Web API (`match-v5`) returns `HTTP 403 Forbidden` for `queueId: 2400` (`KIWI`).
- **Safety boundary:** Stay strictly read-only, single-threaded, and polite (`--delay 0.25s`, `Retry-After` `429` cooldown `60–300s`). Do **not** extract `/entitlements/v1/token` or call internal SGP endpoints directly.
- **Core questions we set out to answer:**
  1. How fast can a polite read-only LCU crawler safely go?
  2. How do we maximize **unique players** (minimize lobby/MMR/time-of-day bias) and **low duplicate waste**?
  3. How do we avoid Riot's **League Client RAM leak** (every `/products/lol/{puuid}/matches` call caches ~8–12 MB in `LeagueClient` RAM and never clears it)?

## 2. Community GitHub Repo Findings (Read-Only Inspection)
Cloned and inspected read-only (no third-party code executed against the live client):
- **[`Lanternko/arammeta`](https://github.com/Lanternko/arammeta):**
  - LCU's match-history plugin serves **one request at a time** (doubling workers from 2 → 4 barely moved throughput: ~1,950 → ~2,040 games/hr).
  - Real-world TW production throughput averaged **24.5–41.4 matches/min** (~1,470–2,480/hr) once duplicates and DB contention kicked in.
  - Documented the **~8–10 MB per-PUUID RAM leak** in `LeagueClient`.
  - Clever idea: **ID-gap sweeping** — calling `/lol-match-history/v1/games/{gameId}` directly without calling player histories (zero per-PUUID leak, covers ~100% of server games vs. snowball BFS's ~48%).
- **[`Yhprum/mayhem-tracker`](https://github.com/Yhprum/mayhem-tracker):** Confirmed LCU's own player history endpoint is capped at **20 games** (larger backfills require internal SGP APIs).
- **[`valkia/aramgg_client`](https://github.com/valkia/aramgg_client):** Uses **250 ms** sequential pacing (`~4 req/s` ceiling), exponential backoff, and honors `Retry-After`.
- **[`czgreat/aramhex-data`](https://github.com/czgreat/aramhex-data) / [`arammayhem/aram-mayhem-data`](https://github.com/arammayhem/aram-mayhem-data):** Data/reference repos; `aramhex-data`'s `16.24` filtering rules matched ours (5v5, no early surrender, deduplicated augments per player).

## 3. Insights & Bugs Uncovered from Saved `16.24` JSONs
After running 3 parallel read-only analyst subagents over our `2,272` cached `16.24` match files:
- **`gameId` shard blocks:** NA1 allocates `gameId`s in **~185-ID blocks** (not strictly monotonic in time across blocks — e.g., a 15-ID jump crossed `-17.2 min`). Inside a single block, player uniqueness was **100.0%** (`580/580`, `530/530`).
- **NA1 throughput & time-of-day clustering:** NA1 burns **~25.7k IDs/hr (~616k IDs/day)** — peaking at ~55–57k IDs/hr (`02–05h UTC`) and dipping to ~10–18k IDs/hr (`10–13h UTC`). Consequently:
  - 100 consecutive `id-gap` games fit inside a single **17.2-minute slice**.
  - Jumping `-500` or `-1,000` IDs only shifts ~1–2 minutes; covering ~24 hours requires **`--stride 35000`**.
  - Our initial `bfs` 2,072-match dataset had `55.4%` of matches inside `00–06h UTC` (`40×` skew vs. `11h UTC`).
- **2× cold vs. warm latency split:**
  - Cold HTTP `200` (`id-gap`): median **`0.510s`** (remote hydration).
  - Warm HTTP `200` (`bfs` / `1-hop` after `/matches`): median **`0.251s`**.
  - HTTP `404` (`id-gap`): fast-fails `< 0.25s`, padded to **`0.25s`** by `--delay 0.25`. (So `--delay 0.25` is already absorbed on cold `200`s and only paces `404`s.)
- **Why uncapped `hybrid` underperformed on uniqueness:** Appending all 10 participants per seed game drained **90/90** 1-hop games from **Seed #1 alone** (Seeds #2–#10 unused) and hit two premade duos (`13/14` and `7/7` shared games).
- **RAM scaling trap:** Setting `--hybrid-per-player 1–2` without picking 1 player/seed or capping histories actually *multiplies* the leak (~3–9 GB per 1,000 matches).
- **Bugs fixed in `scripts/fetch_lcu_matches.py`:**
  - Replaced lexicographic `g_patch < target_patch` (broken for `"16.9" < "16.24"`) with numeric `patch_tuple`.
  - Persisted `checked_seed_puuids` in `crawl_state.json` so repeat runs never re-query the same seed.
  - Added team-interleaved `pick_seed_puuids` (`--hybrid-players-per-seed 1` or `2` to avoid intra-team premades).
  - Added `--hybrid-early-abort 3` to bail out on premade/duplicate-heavy histories.
  - Raised state flush interval from `5` → `25` matches (state JSON is ~1.4 MB).
  - Added `time_span` / unique `UTC hrs` / `histories` / `req/match` / player uniqueness metrics to every run summary.

## 4. Algorithm Comparison (5 Live NA1 Benchmarks + 1 Analyzed Design)
All live tests ran sequentially on NA1, patch `16.24`, `--delay 0.25`, with **`0` HTTP `429` errors**.

| # | Algorithm | Speed | Req / match | Histories | Unique / 1,000 seats | Max by 1 player | Time span (UTC hrs) | Measured RAM Δ |
|---:|---|---:|---:|---:|---:|---:|---:|---:|
| 1 | **`bfs`** *(2,000-match run / 100m slices)* | **113.6 / min** | **~1.05** | ~7–8 / 100 | 843–857 (`84.3–85.7%`)* | 6–15 *(44 all 2k)* | Recent / binge skew | Grows (~8–12 MB/hist) |
| 2 | **Plain `id-gap`** *(100m)* | 45.3 / min | 3.54 | **0** | 993 (`99.3%`) | **2** | 0.3h *(17 min)* | **`-79.5 MB`** (O(1)) |
| 3 | **Uncapped `hybrid`** *(100m, `P=10, K=all`)* | 98.4 / min | 1.25 | ~8 | 814 (`81.4%`) | 21 | Single cursor | ~80 MB† |
| 4 | **Strided `id-gap`** *(100m, `burst=5, stride=35k`)* | 41.3 / min | 4.15 | **0** | **995 (`99.5%`)** | **2** | **25.4h** (**16** UTC hrs) | **`+49.9 MB`** (O(1)) |
| 5 | **Strided 1-seed `hybrid`** *(100m, `P=1, K=8, stride=35k`)* | **62.9 / min** | **1.77** | 12 | 853 (`85.3%`) | **9** | **207.3h** (**21/24** UTC hrs) | **`+144.3 MB`** (~12 MB/hist) |
| 6 | **Budgeted Strided-Hybrid + Auto-Switch** *(analyzed, not yet implemented)* | ~45–90 / min | ~1.7–4.1 | Capped | ~90–99% | ≤9 | All hours / days | Hard cap, then O(1) |

*\*Across all 2,072 `bfs` matches: `15,833 / 20,720` (`76.4%`) unique players, `1,476` repeat players, max `44` games by one player.*
*†Client had just restarted (`1,387.8 → 884.5 MB`); Windows trimmed idle startup pages, masking the ~80 MB history leak.*

## 5. Final Design: Best of All Worlds (No JWT Required)
All three complementary modes live in [scripts/fetch_lcu_matches.py](scripts/fetch_lcu_matches.py):
- **Patch-day bootstrap:** `--mode bfs --max-matches 10` (~5s; grabs a fresh `gameId` to anchor `id-gap`, with recent-cached-player fallback if you haven't played yet).
- **Canonical / bulk / unbiased dataset (zero RAM leak at any scale):**
  ```powershell
  uv run python scripts/fetch_lcu_matches.py --mode id-gap --burst 5 --stride 35000 --max-matches 500 --patch 16.24
  ```
  `99.5%` unique players, ~25h / 16 UTC hours per 100 matches, `0` player histories, ~2,500 matches/hr.
- **Fast, all-week varied small-to-medium fill:**
  ```powershell
  uv run python scripts/fetch_lcu_matches.py --mode hybrid --hybrid-seeds 12 --hybrid-players-per-seed 1 --hybrid-per-player 8 --stride 35000 --max-matches 200 --patch 16.24
  ```
  `62.9 matches/min`, `21/24` UTC hours across 8.6 days, max `9` games/player (~12 MB RAM per seed history).
- **Future optional upgrade (#6):** Add a `--history-budget` auto-switch in `hybrid` that automatically flips to Strided `id-gap` once a session's history count or RAM delta hits a ceiling, plus binary-search patch boundary detection and per-match `crawl_source` tagging for bias auditing.

## 6. 400-Match Follow-Up (Building Clean 500 vs 500 vs 500 ML Samples)
To compare modes inside Step 3 ML (`data/matches/mode_manifests.json`), we collected `+400` more matches of each winning mode (`0` errors, `0` `429`s):

| Run (+400 matches) | Speed | Req / match | Histories | Unique / 4,000 seats | Max by 1 player | Time span (UTC hrs) | Measured RAM Δ |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Strided `id-gap`** | 41.3 / min | 3.85 (`759` `404`) | **0** | **`3,973` (`99.3%`)** | **2** | 102.3h (`22/24`) | **`+301.4 MB`** |
| **Strided 1-seed `hybrid`** | **63.8 / min** | **1.77** (`211` `404`) | 45 | `3,336` (`83.4%`) | **9** | **305.3h (`24/24`)** | **`+391.6 MB`** |

- **Empirical RAM correction:** On a 400-match run, `id-gap` was **not literally 0 MB** — it grew **`+301.4 MB`** (~0.75 MB/saved match, likely from caching ~782 `200 OK` match details), while `hybrid` grew **`+391.6 MB`** (~0.98 MB/saved match — only ~90 MB more for 45 player histories). Both stayed very healthy (`1,491 → 2,181 MB` across 800 matches).
- **Clean manifest ready for Step 3 (`data/matches/mode_manifests.json`):** `bfs=2,072`, `strided_id_gap=500`, `strided_hybrid=500`, `plain_id_gap=100`, `uncapped_hybrid=100` (**3,272** raw JSONs → **3,224 valid matches**, `32,240` player rows, `135,211` augment picks).
