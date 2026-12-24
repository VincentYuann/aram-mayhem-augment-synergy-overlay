# Architecture & Design Tradeoffs

This document records the key technical choices, alternatives considered, and tradeoffs for this local ARAM: Mayhem (`queueId: 2400`) augment tier & synergy overlay.

## 1. Augment Metadata & Icons: CommunityDragon vs. Local Extraction vs. Data Dragon
- **Chosen:** **CommunityDragon** (`raw.communitydragon.org/latest/...`) — specifically `cherry-augments.json`, `augment-lists.json` (`modeName: "KIWI"` for ARAM: Mayhem), and icon PNGs.
- **Why not Data Dragon?** Riot's official Data Dragon CDN does not expose ARAM: Mayhem / Arena augment JSON (`augments.json` returns HTTP `403`).
- **Tradeoff vs. unpacking local `.wad` patch files:**
  - *Self-extraction pros:* Zero external CDN dependency; full offline control.
  - *Self-extraction cons:* Requires building/maintaining a `.wad` parser and re-extracting every patch.
  - *CommunityDragon pros:* Community-maintained, free, no API key, and serves the exact same unpacked static JSON/icons over HTTPS in a single request, updated automatically on `/latest/`.
  - *CommunityDragon cons:* External community host (mitigated by caching the downloaded JSON/icons locally under `data/`). Note that `summaryDescription` is empty in `cherry-augments.json`, though `cdragon/arena/en_us.json` covers descriptions for shared Arena augment names.

## 2. Platform: Standalone vs. Overwolf
- **Chosen:** **Standalone local overlay** (Borderless Windowed mode).
- **Tradeoff vs. Overwolf (`ow-native` / `ow-electron`):**
  - *Overwolf pros:* Built-in GEP `augments` event (exact offered and picked IDs, zero OCR), fullscreen support, managed updates.
  - *Overwolf cons:* Rejects personal-use and overlay-only apps, requires monetization (Ads/Tebex), and requires Riot Production API approval (12+ month review backlog).
  - *Standalone pros:* Zero third-party app lock-in, works immediately with a Personal/Development Riot API key (bring-your-own-key), open-source friendly.
  - *Standalone cons:* Requires screen capture/detection for live augment cards and runs in Borderless Windowed mode only.

## 3. Live Augment Detection: Icon Matching + OCR vs. Pure OCR
- **Constraint:** Neither Riot's Web API (`spectator-v5`) nor local Live Client Data (`127.0.0.1:2999/liveclientdata/*`) exposes live offered or picked augments. Memory reading / DLL injection is avoided due to Vanguard.
- **Options:**
  - *Pure OCR:* Works standalone, but stylized fonts cause misreads and add latency (~30–150 ms); sensitive to resolution/UI scale.
  - *Icon / template matching (OpenCV / hashing vs. CommunityDragon icons):* Faster, language-independent, and resistant to font styling; still depends on screen layout/scaling.
  - *Recommended hybrid:* Detect card screen state → match icons first, fall back to OCR + fuzzy matching. Capture at ~2–5 FPS (or hotkey) rather than 60 FPS to keep CPU/battery usage low.

## 4. Data Collection: Local LCU Crawler (Why Not Riot `match-v5`)
- **Verified blocker on Riot's public Web API (`match-v5`):**
  - `GET /lol/match/v5/matches/by-puuid/{puuid}/ids?queue=2400` returns `HTTP 200 []` (empty) even for players who actively played ARAM: Mayhem that week.
  - `GET /lol/match/v5/matches/{matchId}` on a valid Mayhem match ID returns **`HTTP 403 Forbidden`**.
  - Arena (`queueId: 1700`, `CHERRY`) returns `200`, but its augment IDs do not match the `KIWI` catalog (`0/35` matched `mayhem_augments.json`).
  - `spectator-v5` and `127.0.0.1:2999/liveclientdata/*` do not expose augments.
- **Chosen primary collector (`scripts/fetch_lcu_matches.py`):** Local League Client (LCU) read-only BFS crawler (approach inspired by [`Lanternko/arammeta`](https://github.com/Lanternko/arammeta)).
  - Dynamically detects the running League Client's local port and temporary auth token from the process (instead of reading `lockfile` from a hardcoded install path, so it works on any drive).
  - Supports 3 modes: **`bfs`** (fast fresh-queue snowball + patch-day bootstrap), **`id-gap`** (direct `/games/{id}` walk with optional `--burst`/`--stride` for `99.5%` uniqueness, all-day coverage, and **O(1) RAM**), and **`hybrid`** (strided 1-seed-per-game 1-hop BFS with `--hybrid-per-player` cap and early-abort premade filter). See [CRAWLER_EXPERIMENTS.md](CRAWLER_EXPERIMENTS.md) for the full 5-way live benchmark, bug fixes, and community repo comparison.
  - `GET /lol-match-history/v1/products/lol/{puuid}/matches` returns recent matches for **any** player in the lobby (including `queueId: 2400` / `gameMode: "KIWI"`).
  - `GET /lol-match-history/v1/games/{gameId}` returns all 10 players, `championId`, `win`, `playerAugment1–6` (which match `mayhem_augments.json` IDs 100%), and `participantIdentities` (next BFS `puuid`s).
  - Archives raw matches under `data/matches/<patch>/<gameId>.json` with resumable BFS state in `data/matches/crawl_state.json`, so matches stay saved after scrolling off the client.
- **LCU limitations & caveats:**
  - **Unsupported internal API:** No official Riot web docs; Riot can change, throttle, or disable LCU endpoints in any patch.
  - **Client must be running:** Cannot run headless on a cloud server without an active League Client.
  - **~20–30 recent matches per player:** Solved by BFS-snowballing across the 10 players in each match and archiving locally.
  - **Rate / stability risk:** Use polite request pacing (`--delay 0.35s` default) and backoff on `429`/`5xx` to avoid hammering the client.
  - **MMR bias:** Starting from one player's lobby skews toward that player's skill bracket; seed from multiple players/ranks later (e.g., via `league-v4` + `account-v1`).
  - **Public distribution note:** If ever shipped publicly using LCU endpoints, Riot requires documenting which LCU endpoints are used on the Developer Portal.
- **Keeping data fresh per patch:**
  - Partition archived matches by `major.minor` patch prefix (e.g., `data/matches/16.24/`), so hotfixes stay together and old patches are kept locally (gitignored) rather than deleted.
  - On each new patch: check CommunityDragon `content-metadata.json` → re-run `scripts/fetch_cdragon.py` if changed → run `scripts/fetch_lcu_matches.py --reset-queue` (orchestrated by `scripts/update_patch_data.py`, which skips silently if the League Client isn't open).
  - *Recency weighting:* on day 1 of a new patch with few games, keep the previous patch at a lower weight (`0.3×–0.5×`) as a warm start and fade it out as new-patch matches accumulate.
  - *Cooldown & caps (no spamming during a 1-month patch):* only crawl if `> 24h` since the last crawl or still below the target cap (e.g., `1,000` matches); only retrain when new matches grow meaningfully (e.g., `+100` or `+10%`).
  - *Expected timings:* patch check `~1s`, CommunityDragon refresh `~2s` (icons cached), offline train `~1–10s` on CPU, LCU crawl `~1–2 min` per 100 matches.
  - *Triggering:* startup auto-check + manual `"Refresh Data"` button in the overlay UI (Step 5), or a Windows shortcut / Task Scheduler running `uv run python scripts/update_patch_data.py`.
- **Optional community benchmark (cross-check only):**
  - [`Lanternko/arammeta`](https://github.com/Lanternko/arammeta) (`arammeta.com/api/tier-list.json`, current patch only; requires clickable `"Data: AramMeta"` attribution if its numbers are shown, light access per patch, never republish raw tables).
  - [`czgreat/aramhex-data`](https://github.com/czgreat/aramhex-data) (versioned patch snapshots under `patches/<patch>/normal/`).
  - Always strip raw augment win rates (`wr`) from anything displayed in the app/overlay.

## 5. Rating Scope: v1 (Champion-Based) vs. Future v2 (Synergy-Based)
- **v1 — Current Plan (Option 1):** Rate each of the 3 offered augments based on **your champion** (and inferred game/rarity type if useful).
  - *Why start here:* Much less data needed, simpler to build, no need to track mid-game picks, and fits Riot's *"static data available prior to the game"* wording cleanly.
- **v2 — Optional Future Upgrade (Option 2):** Factor in **already-picked augments** (still skipping items to avoid extra noise).
  - *How it works:* The app tracks picked cards (screen detection + optional hotkey backup). On completed matches, train on final augment sets (`playerAugment1–4`) by hiding one augment as the "candidate" and treating the rest as "already picked."
  - *Caveat:* Learns final-set synergies, not exact mid-game order or what unpicked cards it beat.

## 6. Modeling: Baseline vs. Tabular ML
- **Evaluation:** **80% train / 20% test split by `matchId`** (ideally older matches = train, newer = test), evaluating both models on the exact same unseen test set using `log-loss` / `ROC-AUC`.
- **Baseline:** Simple smoothed counts per `(champion, augment)` (~20 lines). Quick sanity check and benchmark to prove ML helps.
- **ML model:** Lightweight tabular model (compare **Logistic Regression / Ridge** for sparse IDs vs. **LightGBM / XGBoost** for mixed features). CPU inference takes ~1–5 ms (screen capture/OCR is the real bottleneck).
- **Modeling notes (credit assignment & rarity):**
  - Joint regression (Logistic Regression / Ridge) fits all augments on a board simultaneously so strong cards separate from weak ones riding along; `slot` (`playerAugment1–6`) helps control for game-length / win-more bias.
  - Compute **S–D tiers separately within each rarity pool** (`kSilver` vs. `kSilver`, `kGold` vs. `kGold`, `kPrismatic` vs. `kPrismatic`) while keeping `rarity` as a feature in the model.
- **Known caveats:** One augment only explains a small part of a 5v5 game (expect ROC-AUC roughly `0.52–0.58`), and later augments have game-length / "win-more" bias.

## 7. Overlay UI: PyQt vs. Electron
- **PyQt6 / PySide6:** Single Python process (data + detection + UI), lighter (~50–100 MB RAM), better for older/budget laptops; clunkier styling than CSS.
- **Electron + Python worker:** Plays to web/full-stack strengths (HTML/CSS/Tailwind/React), heavier (~150–300 MB RAM, roughly 1–2 Chrome tabs), needs a tiny local IPC bridge.

## Compliance Boundaries
- **No raw augment win rates** anywhere (websites, apps, or overlays).
- Stick to **pre-game / static S–D tier ratings and synergy tags** across all 3 offered cards—don't dictate picks or automate gameplay.
- Give players helpful info and choices rather than telling them what to click.
- Never commit or embed API keys (`.env` is `.gitignore`d; public repo follows bring-your-own-key).

## Community References
Helpful open-source repos discovered while validating the ARAM: Mayhem (`queueId: 2400` / `KIWI`) data pipeline:
- [`Lanternko/arammeta`](https://github.com/Lanternko/arammeta) — LCU BFS snowball crawler (`src/aram_nn/lcu/`), stats engine (`scripts/tierlist_engine.py`), and current-patch JSON benchmark (`arammeta.com/api/tier-list.json`; requires clickable `"Data: AramMeta"` attribution if its numbers are displayed).
- [`czgreat/aramhex-data`](https://github.com/czgreat/aramhex-data) — patch-versioned ARAM: Mayhem aggregate datasets (`patches/<patch>/normal/`, `DATA-SOURCES-16.24.md`) useful for schema and sample-size cross-checks.
- [`arammayhem/aram-mayhem-data`](https://github.com/arammayhem/aram-mayhem-data) — public index/notes repo for `arammayhem.com` patch tracking and pick-rate/combo references.
- [`Yhprum/mayhem-tracker`](https://github.com/Yhprum/mayhem-tracker) — open-source local LCU ARAM: Mayhem match-history tracker (SQLite storage pattern).
