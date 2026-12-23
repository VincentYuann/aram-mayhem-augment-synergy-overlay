# ARAM: Mayhem Overlay

Personal, local ARAM: Mayhem (`queueId: 2400`) augment tier and synergy reference tool.

## Setup

1. Copy `.env.example` to `.env`:
   ```powershell
   Copy-Item .env.example .env
   ```
2. Paste your own Riot Personal/Development API key into `.env` (`RIOT_API_KEY=...`). Never commit `.env`.

## Roadmap

1. **Fetch & Cache Data (Python):** Download CommunityDragon's augment map (`cherry-augments.json`, `augment-lists.json` for `KIWI` / ARAM: Mayhem) and icons into `data/`. Use `RIOT_API_KEY` from `.env` (`account-v1`, `match-v5`, `queueId: 2400`) with rate-limiting (`100 req / 2 min`, `Retry-After`) to crawl an initial batch of matches across multiple players/lobbies.
2. **Explore & Build Dataset (Python):** Join `playerAugment1–4` IDs with CommunityDragon names, rarity, tags, champion, team comp, patch, and slot. Split **80% train / 20% test by `matchId`** (ideally chronological).
3. **Train & Benchmark Models (Python):** Compare a **v1 smoothed-count baseline** against **v2 tabular ML** (Logistic Regression / Ridge and/or LightGBM) on the same 80/20 split using `log-loss` / `ROC-AUC`. Export the best model and S–D tier mapping (no raw win rates).
4. **Live Detection (Python):** Poll `https://127.0.0.1:2999/liveclientdata/activeplayer` for live champion/team context, and capture the 3 augment card regions at ~2–5 FPS (or hotkey) using icon matching + OCR fallback.
5. **Overlay UI (`PyQt` or `Electron`):** Display S–D tier badges and synergy tags for all 3 offered cards in a transparent, always-on-top, click-through window (Borderless Windowed mode).

## Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md) — key design decisions and tradeoffs (CommunityDragon vs. local `.wad` extraction, standalone vs. Overwolf, detection, ML baseline vs. v2, PyQt vs. Electron).

## Notes

- Uses official Riot APIs (`account-v1`, `match-v5`), [CommunityDragon](https://raw.communitydragon.org/) for augment metadata/icons, and local Live Client Data (`127.0.0.1:2999`) / screen capture.
- No memory reading, DLL injection, gameplay automation, or raw augment win-rate display.
- Not endorsed by Riot Games and does not reflect the views or opinions of Riot Games or anyone officially involved in producing or managing Riot Games properties.
