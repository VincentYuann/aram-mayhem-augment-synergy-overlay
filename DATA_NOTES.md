# Data Pipeline Notes & Design Decisions

Reference notes documenting the terminology, file layout, edge cases, and modeling-prep decisions made in Steps 1–2 of this project.

## 1. Terminology & Internal Codenames

| Term | Meaning |
|---|---|
| **`ARAM: Mayhem` / `KIWI` / `queueId: 2400`** | The same game mode under three labels: display name (`ARAM: Mayhem`), internal `gameMode` (`KIWI`), and queue ID (`2400`). |
| **`CHERRY` / `cherry-augments.json`** | `CHERRY` is Arena's (`queueId: 1700`) internal codename. Riot stores both Arena and ARAM: Mayhem augments inside `cherry-augments.json`, so it serves as the master static dictionary that we filter down to `KIWI`. |
| **`augment-lists.json`** | Maps mode names (`CHERRY`, `KIWI`, `KIWI_JADE`) to the augment paths enabled in each mode. |
| **`KIWI_JADE`** | A 188-augment subset of the 244 `KIWI` entries; tracked via `in_kiwi_jade` for reference. |
| **`mayhem_augments.json`** | Our custom cleaned catalog (239 `KIWI` augments) built by filtering `cherry-augments.json` and attaching local icon paths + Arena English descriptions where available. |
| **`Guest of Honor` (`GoH_*`)** | Match-wide modifiers that sit on top of normal augments (e.g., *Debonair Zed* adding gold and hats, or *Pentakill* event augments `GoH_PentakillAug_*`). |
| **LCU** | Local League Client API used for match history because Riot's public `match-v5` API blocks `queueId: 2400` (`HTTP 403`). |
| **CommunityDragon (`cdragon`)** | Community-maintained mirror of unpacked static game JSON and PNG icons, used because Data Dragon does not expose augment metadata. |

## 2. Obtained vs. Custom Files

```text
data/
├── last_patch.txt                   # Custom: tracks last synced patch (major.minor)
├── cdragon/
│   ├── raw/                         # Obtained directly from CommunityDragon (untouched)
│   │   ├── cherry-augments.json     # Master augment dictionary (Arena + Mayhem + GoH)
│   │   ├── augment-lists.json       # Mode-to-augment filter lists
│   │   ├── champion-summary.json    # Champion ID -> name, alias, roles
│   │   ├── queues.json              # Queue ID definitions
│   │   └── arena_en_us.json         # English descriptions for shared Arena augment names
│   ├── icons/                       # Obtained: 384 PNG augment icons (small/large)
│   └── mayhem_augments.json         # Custom: filtered KIWI catalog with local icon paths
├── matches/
│   ├── crawl_state.json             # Custom: BFS bookmark (queued/visited PUUIDs, seen gameIds)
│   └── 16.24/<gameId>.json          # Obtained from LCU: raw queueId 2400 match JSONs
└── datasets/
    └── 16.24/                       # Custom: Step 2 outputs (from scripts/build_dataset.py)
        ├── participants.csv         # 1 row per player per match (650 rows for 65 matches)
        ├── augment_picks.csv        # 1 row per picked augment (2,708 rows for 65 matches)
        └── metadata.json            # Audit summary, counts, and split verification
```

## 3. Key Decisions & Edge Cases

### Why Arena (`CHERRY`) files appear in a Mayhem-only project
- **No Arena match data is used.** Every match in `data/matches/` is strictly `queueId: 2400` (`KIWI`). Arena match augment IDs do not match Mayhem's catalog (`0/35` matched).
- Only two static CommunityDragon files mention Arena:
  1. `cherry-augments.json` — downloaded solely as the master dictionary and immediately filtered to `KIWI` when building `mayhem_augments.json`.
  2. `arena_en_us.json` — used only to fill English description text for the 97 Mayhem augments that share a name with Arena (since `summaryDescription` is empty in `cherry-augments.json` and there is no `kiwi_en_us.json`). The other 142 Mayhem-only augments keep empty descriptions.

### Deduplication vs. keeping both winners and losers
- Matches are deduplicated by **`gameId`** so the same match is never saved or counted twice.
- Inside each match, **all 10 players (5 wins and 5 losses) are intentionally kept.** Winning and losing rows do not cancel out because each player has different champions and augments; the model needs both outcomes to separate strong picks from weak ones.

### `crawl_state.json` and sampling bias
- `crawl_state.json` tracks already-visited player `puuid`s, queued `puuid`s, and archived `gameId`s so subsequent runs on the same patch resume cleanly without re-fetching the same player histories.
- **Player-diversity bias:** LCU only returns ~20–30 recent matches per player, and each crawled match adds 9 other players to the BFS queue, so the crawler naturally spreads across many players rather than overfitting to a handful of playstyles.
- **Known limitation (MMR skew):** Seeding BFS from a single player's lobby biases the sample toward that player's skill bracket. Seeding from multiple players/ranks later mitigates this.

### Guest of Honor (`GoH_PentakillAug_*`) IDs
- During Step 2 validation of the initial 65 `16.24` matches, 5 augment IDs (`3170`, `3171`, `3172`, `3173`, `3176` — 82 occurrences) were missing from `mayhem_augments.json`.
- **Root cause:** Their entries in `augment-lists.json` had an extra `GuestOfHonorAugments/PentakillAugments/` subdirectory prefix, so `fetch_cdragon.py`'s prefix strip did not match their `augmentNameId` in `cherry-augments.json`.
- **Fix applied in `scripts/build_dataset.py`:** Falls back to raw `cherry-augments.json` by ID so zero IDs are unresolved, and adds two **custom** flag columns to `augment_picks.csv`:
  - `in_kiwi_catalog` (`0` = resolved via fallback, `1` = present in `mayhem_augments.json`)
  - `is_guest_of_honor` (`1` if `augmentNameId` starts with `GoH_`, else `0`)
- **Modeling rule:** Exclude `is_guest_of_honor == 1` when computing **S–D tier cutoffs** (they are labeled `kGold` in `cherry-augments.json`, which would otherwise distort normal Gold card tiers). All normal augments played in those same matches are kept.
- **Why not rate augments per GoH mode?** Not every GoH emits an augment ID in `playerAugment1–6` (for example, *Debonair Zed* modifies gold rewards without adding a slot ID), and splitting by `(champion, augment, GoH)` would heavily fragment sample sizes. Deferred until a much larger dataset exists.

### Chronological 80/20 split by `game_id`
- Valid matches are sorted by `(gameCreation, gameId)`. The oldest 80% are tagged `train` and the newest 20% are tagged `test`, with `overlap_game_ids: 0` verified in `metadata.json`.
- Splitting whole matches by `game_id` prevents **data leakage** (having some players from a match in `train` and other players from the same match in `test`).
- Splitting chronologically simulates predicting future games from past games on the same patch.

### Why two CSVs (`participants.csv` vs. `augment_picks.csv`)
Both CSVs represent the exact same matches at two granularities. Example from match `5700238538` (Kayle):

**`participants.csv` — 1 row per player (650 rows):**

| `game_id` | `champion_name` | `win` | `augment_1_id` | `augment_2_id` | `augment_3_id` | `augment_4_id` |
|---|---|---|---|---|---|---|
| `5700238538` | Kayle | `1` | `1030` | `1061` | `1081` | `1058` |

- Includes team comps, roles, and all augment slots on one row so Step 3's **joint regression** can fit every augment on a board simultaneously (credit assignment).

**`augment_picks.csv` — 1 row per augment pick (2,708 rows):**

| `game_id` | `champion_name` | `win` | `slot` | `augment_name` | `rarity` |
|---|---|---|---|---|---|
| `5700238538` | Kayle | `1` | `1` | Eureka | `kPrismatic` |
| `5700238538` | Kayle | `1` | `2` | Ok Boomerang | `kGold` |
| `5700238538` | Kayle | `1` | `3` | Tap Dancer | `kPrismatic` |
| `5700238538` | Kayle | `1` | `4` | Mystic Punch | `kPrismatic` |

- Unpacks each player's picks into individual rows with metadata, `other_augment_ids`, and GoH flags for Step 3's **smoothed-count baseline** and **within-rarity S–D tiering**.

### Live detection observation (for Step 4)
- Certain Guest of Honor modifiers visually alter augment cards in-game (e.g., *Debonair Zed* overlays a gold coin stack on the top-right corner of the card icon).
- Card titles and tag pills below the icon remain clean and high-contrast, reinforcing the hybrid **icon-matching + OCR fallback** design in [ARCHITECTURE.md](ARCHITECTURE.md).

## 4. Design FAQ

**Why not use Riot's official `match-v5` API?**
Riot returns an empty list for `queueId: 2400` and `HTTP 403` when fetching an ARAM: Mayhem match by ID, and Data Dragon does not expose augment metadata. CommunityDragon + the local LCU read-only endpoints fill those gaps.

**If both winners and losers from the same match are included, don't they cancel out?**
No. Each of the 10 players has a different champion and augment set. Matches are deduplicated by `gameId` so no game is counted twice, while both winning and losing rows are kept so the model can learn which combinations correlate with winning vs. losing.

**When a player wins with 4 augments, all 4 get `win = 1`. How do you tell which card was strong?**
Over many games, a strong augment wins across varied pairings. In Step 3, joint regression (Logistic Regression / Ridge) fits all augments on a board simultaneously so individual card weights separate from weak cards riding along, rather than relying only on raw per-card averages.

**Won't Prismatic augments always outrank Silver and Gold?**
Yes in absolute power, which is why the model keeps `rarity` as a feature while **S–D tiers are computed separately within each rarity pool** (`kSilver` vs. `kSilver`, `kGold` vs. `kGold`, `kPrismatic` vs. `kPrismatic`), matching how the in-game 3-card picker works.

**Why include `slot` and `augment_count`?**
Longer games reach 5–6 augments, and `GoH_PentakillAug_*` entries can occupy extra slots. Tracking `slot` and `augment_count` helps separate game-length / "win-more" effects from individual card strength.

**Why split 80/20 chronologically by `game_id` instead of randomly splitting rows?**
Random row splitting lets players from the same match appear in both `train` and `test` (data leakage). Splitting whole matches chronologically evaluates whether past games on the patch predict future unseen games.

**Doesn't crawling from one player's match history bias the dataset toward a few players or one MMR?**
LCU only returns ~20–30 recent matches per player, and each match adds 9 other players to the BFS queue, preventing a handful of players from dominating the dataset. Skill-bracket skew (starting from one lobby's MMR) is a real limitation, addressed later by seeding BFS from multiple players/ranks.

**How are hotfixes and new patches handled?**
Matches are stored under `major.minor` folders (e.g., `16.24`), so hotfixes stay grouped and older patches are archived locally rather than deleted. On a new patch, `scripts/update_patch_data.py` refreshes CommunityDragon assets and starts a fresh crawl; recency weighting can blend in the previous patch as a warm start until enough new-patch games accumulate.

**Why are `GoH_PentakillAug_*` rows flagged instead of deleted from the raw data?**
Keeping the raw fallback records (`in_kiwi_catalog=0`, `is_guest_of_honor=1`) prevents silent data loss and preserves context if ever needed for control features, while allowing Step 3 to cleanly filter them out of normal S–D tier cutoffs.

