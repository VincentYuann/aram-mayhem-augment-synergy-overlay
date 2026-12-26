# ARAM: Mayhem Overlay

Personal, local ARAM: Mayhem (`queueId: 2400`) augment tier and synergy reference tool.

## Setup

1. Copy `.env.example` to `.env`:
   ```powershell
   Copy-Item .env.example .env
   ```
2. Paste your own Riot Personal/Development API key into `.env` (`RIOT_API_KEY=...`). Never commit `.env`.

## Roadmap

1. **Fetch & Cache Data (Python — done):** We initially tried Riot's official cloud API (`match-v5`), but it blocks ARAM: Mayhem (`queueId: 2400`) with `403 Forbidden`. After checking how community repos solved this, we switched to a polite, read-only local League Client (LCU) crawler (`scripts/fetch_lcu_matches.py`) paired with CommunityDragon metadata and icons (`scripts/fetch_cdragon.py`), orchestrated by `scripts/update_patch_data.py`.
2. **Explore & Build Dataset (Python — done):** Join `playerAugment1–6` IDs with CommunityDragon names, rarity, tags, champion names/roles, team comp, patch, and slot (`scripts/build_dataset.py`). Split **80% train / 20% test by `gameId`** chronologically so no match leaks across splits.
3. **Train & Benchmark Models (Python):** Compare a **v1 smoothed-count baseline** against **v2 tabular ML** (Logistic Regression / Ridge and/or LightGBM) on the same 80/20 split using `log-loss` / `ROC-AUC`. Export the best model and S–D tier mapping (no raw win rates).
4. **Live Detection (Python):** Poll `https://127.0.0.1:2999/liveclientdata/activeplayer` for live champion/team context, and capture the 3 augment card regions at ~2–5 FPS (or hotkey) using icon matching + OCR fallback.
5. **Overlay UI (`PyQt` or `Electron`):** Display S–D tier badges and synergy tags for all 3 offered cards in a transparent, always-on-top, click-through window (Borderless Windowed mode).

## Documentation

These docs preserve our architectural decisions, data discoveries, and tradeoffs in plain English:

- [ARCHITECTURE.md](ARCHITECTURE.md) — why we pivoted from Riot's cloud API (`403`) to a local read-only crawler, CommunityDragon vs. local file extraction, standalone vs. Overwolf, live detection, ML plan, and UI options.
- [docs/DATA_NOTES.md](docs/DATA_NOTES.md) — what each downloaded and generated file contains, edge cases found in real match data (e.g., Guest of Honor augments), and how the CSV tables are structured.
- [docs/CRAWLER_EXPERIMENTS.md](docs/CRAWLER_EXPERIMENTS.md) — how we studied community repos, questioned our crawler's speed/bias/RAM usage, tested 5 live approaches (`bfs`, `id-gap`, and `hybrid` variants), and picked the best tradeoffs without using internal auth tokens.
- [docs/VALIDATION_PLAN.md](docs/VALIDATION_PLAN.md) — how we verify community resources, compare crawlers on a shared unbiased holdout, check sample sizes/overfitting/learning curves, bake off ~5 ML model families on a chronological 80/20 split, and sanity-check results against community tier lists and personal games.

## Notes

- Uses [CommunityDragon](https://raw.communitydragon.org/) for static metadata/icons, read-only local League Client endpoints (`127.0.0.1`) for match history (since cloud `match-v5` returns `403` for `queueId: 2400`), and local Live Client Data (`127.0.0.1:2999`) / screen capture for live detection.
- No memory reading, DLL injection, gameplay automation, or raw augment win-rate display.
- Not endorsed by Riot Games and does not reflect the views or opinions of Riot Games or anyone officially involved in producing or managing Riot Games properties.
