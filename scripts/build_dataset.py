from __future__ import annotations

import argparse
import csv
import json
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
CDRAGON_DIR = DATA_DIR / "cdragon"
MATCHES_DIR = DATA_DIR / "matches"
DATASETS_DIR = DATA_DIR / "datasets"

PARTICIPANT_COLUMNS = [
    "patch",
    "game_id",
    "game_creation",
    "game_duration",
    "split",
    "team_id",
    "participant_id",
    "win",
    "champion_id",
    "champion_name",
    "champion_roles",
    "ally_champion_ids",
    "enemy_champion_ids",
    "ally_roles",
    "enemy_roles",
    "augment_count",
    "augment_ids",
    "augment_1_id",
    "augment_2_id",
    "augment_3_id",
    "augment_4_id",
    "augment_5_id",
    "augment_6_id",
    "champ_level",
    "kills",
    "deaths",
    "assists",
    "gold_earned",
    "total_damage_to_champions",
]

AUGMENT_PICK_COLUMNS = [
    "patch",
    "game_id",
    "game_creation",
    "game_duration",
    "split",
    "team_id",
    "participant_id",
    "win",
    "champion_id",
    "champion_name",
    "champion_roles",
    "slot",
    "augment_count",
    "augment_id",
    "augment_name_id",
    "augment_name",
    "rarity",
    "tags",
    "in_kiwi_catalog",
    "is_guest_of_honor",
    "other_augment_ids",
]


def load_champions() -> dict[int, dict[str, Any]]:
    path = CDRAGON_DIR / "raw" / "champion-summary.json"
    if not path.exists():
        raise FileNotFoundError(f"Missing {path}. Run scripts/fetch_cdragon.py first.")
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {
        int(item["id"]): {
            "name": item.get("name", ""),
            "alias": item.get("alias", ""),
            "roles": item.get("roles", []),
        }
        for item in raw
        if int(item.get("id", -1)) > 0
    }


def load_augments() -> tuple[dict[int, dict[str, Any]], dict[int, dict[str, Any]]]:
    kiwi_path = CDRAGON_DIR / "mayhem_augments.json"
    cherry_path = CDRAGON_DIR / "raw" / "cherry-augments.json"
    if not kiwi_path.exists():
        raise FileNotFoundError(f"Missing {kiwi_path}. Run scripts/fetch_cdragon.py first.")

    kiwi_raw = json.loads(kiwi_path.read_text(encoding="utf-8"))
    kiwi = {int(item["id"]): item for item in kiwi_raw}

    cherry: dict[int, dict[str, Any]] = {}
    if cherry_path.exists():
        cherry_raw = json.loads(cherry_path.read_text(encoding="utf-8"))
        cherry = {int(item["id"]): item for item in cherry_raw}

    return kiwi, cherry


def resolve_augment(
    augment_id: int,
    kiwi: dict[int, dict[str, Any]],
    cherry: dict[int, dict[str, Any]],
) -> tuple[dict[str, Any], bool]:
    if augment_id in kiwi:
        item = kiwi[augment_id]
        name_id = item.get("augmentNameId", "")
        return (
            {
                "augment_name_id": name_id,
                "augment_name": (item.get("name") or "").strip(),
                "rarity": item.get("rarity", ""),
                "tags": item.get("tags", []),
                "in_kiwi_catalog": 1,
                "is_guest_of_honor": 1 if name_id.startswith("GoH_") else 0,
            },
            True,
        )

    if augment_id in cherry:
        item = cherry[augment_id]
        name_id = item.get("augmentNameId", "")
        return (
            {
                "augment_name_id": name_id,
                "augment_name": (item.get("nameTRA") or "").strip(),
                "rarity": item.get("rarity", ""),
                "tags": item.get("augmentDisplayTags", []),
                "in_kiwi_catalog": 0,
                "is_guest_of_honor": 1 if name_id.startswith("GoH_") else 0,
            },
            True,
        )

    return (
        {
            "augment_name_id": "",
            "augment_name": "",
            "rarity": "",
            "tags": [],
            "in_kiwi_catalog": 0,
            "is_guest_of_honor": 0,
        },
        False,
    )


def major_minor_patch(game_version: str) -> str:
    parts = game_version.split(".")
    if len(parts) >= 2:
        return f"{parts[0]}.{parts[1]}"
    return game_version


def list_match_files(patch: str) -> tuple[str, list[Path]]:
    patch_dirs = sorted(p for p in MATCHES_DIR.iterdir() if p.is_dir())
    if not patch_dirs:
        raise FileNotFoundError(f"No patch directories found in {MATCHES_DIR}")

    if patch == "latest":
        target = patch_dirs[-1]
        return target.name, sorted(target.glob("*.json"))

    if patch == "all":
        files: list[Path] = []
        for d in patch_dirs:
            files.extend(sorted(d.glob("*.json")))
        return "all", files

    target = MATCHES_DIR / patch
    if not target.exists():
        raise FileNotFoundError(f"Patch directory not found: {target}")
    return patch, sorted(target.glob("*.json"))


def is_valid_match(match: dict[str, Any]) -> tuple[bool, str]:
    if match.get("queueId") != 2400:
        return False, "wrong_queue"
    participants = match.get("participants") or []
    if len(participants) != 10:
        return False, "wrong_participant_count"
    if any(p.get("stats", {}).get("gameEndedInEarlySurrender") for p in participants):
        return False, "early_surrender"
    team_wins = {p.get("teamId"): bool(p.get("stats", {}).get("win")) for p in participants}
    if len(team_wins) != 2 or len(set(team_wins.values())) != 2:
        return False, "invalid_team_wins"
    return True, ""


def write_csv(path: Path, columns: list[str], rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def build_dataset(patch_arg: str, train_ratio: float, out_dir: Path | None) -> Path:
    if not 0.0 < train_ratio < 1.0:
        raise ValueError("--train-ratio must be strictly between 0 and 1")

    label, files = list_match_files(patch_arg)
    champions = load_champions()
    kiwi_augs, cherry_augs = load_augments()

    valid_matches: list[dict[str, Any]] = []
    skipped: Counter[str] = Counter()
    seen_game_ids: set[int] = set()

    for file_path in files:
        match = json.loads(file_path.read_text(encoding="utf-8"))
        game_id = int(match.get("gameId", 0))
        if game_id in seen_game_ids:
            skipped["duplicate_game_id"] += 1
            continue
        ok, reason = is_valid_match(match)
        if not ok:
            skipped[reason] += 1
            continue
        seen_game_ids.add(game_id)
        valid_matches.append(match)

    valid_matches.sort(key=lambda m: (int(m.get("gameCreation", 0)), int(m.get("gameId", 0))))
    if not valid_matches:
        raise RuntimeError(f"No valid matches found for patch={label}")

    # Split chronologically by gameId so no match leaks across train/test.
    split_idx = round(len(valid_matches) * train_ratio)
    split_idx = max(1, min(len(valid_matches) - 1, split_idx)) if len(valid_matches) > 1 else len(valid_matches)

    participant_rows: list[dict[str, Any]] = []
    augment_rows: list[dict[str, Any]] = []

    unknown_augs: Counter[int] = Counter()
    non_kiwi_augs: Counter[int] = Counter()
    rarities: Counter[str] = Counter()
    slot_counts: Counter[int] = Counter()
    aug_count_dist: Counter[int] = Counter()
    unique_champs: set[int] = set()
    unique_augs: set[int] = set()
    patches_seen: Counter[str] = Counter()

    for idx, match in enumerate(valid_matches):
        split = "train" if idx < split_idx else "test"
        game_id = int(match["gameId"])
        game_creation = int(match.get("gameCreation", 0))
        game_duration = int(match.get("gameDuration", 0))
        patch = major_minor_patch(str(match.get("gameVersion", label)))
        patches_seen[patch] += 1

        participants = match["participants"]
        team_champ_ids: dict[int, list[int]] = {}
        team_roles: dict[int, list[str]] = {}
        for p in participants:
            tid = int(p["teamId"])
            cid = int(p["championId"])
            team_champ_ids.setdefault(tid, []).append(cid)
            team_roles.setdefault(tid, []).extend(champions.get(cid, {}).get("roles", []))

        for p in participants:
            tid = int(p["teamId"])
            pid = int(p["participantId"])
            cid = int(p["championId"])
            champ = champions.get(cid, {"name": f"Champion_{cid}", "roles": []})
            stats = p["stats"]
            win = 1 if stats.get("win") else 0
            unique_champs.add(cid)

            slots = [int(stats.get(f"playerAugment{s}", 0) or 0) for s in range(1, 7)]
            picked = [(slot_i, aid) for slot_i, aid in enumerate(slots, start=1) if aid > 0]
            picked_ids = [aid for _, aid in picked]
            aug_count_dist[len(picked)] += 1

            other_tid = 200 if tid == 100 else 100
            ally_ids = [c for c in team_champ_ids.get(tid, []) if c != cid]
            enemy_ids = team_champ_ids.get(other_tid, [])
            ally_role_list = sorted(set(team_roles.get(tid, [])))
            enemy_role_list = sorted(set(team_roles.get(other_tid, [])))

            participant_rows.append(
                {
                    "patch": patch,
                    "game_id": game_id,
                    "game_creation": game_creation,
                    "game_duration": game_duration,
                    "split": split,
                    "team_id": tid,
                    "participant_id": pid,
                    "win": win,
                    "champion_id": cid,
                    "champion_name": champ["name"],
                    "champion_roles": "|".join(champ["roles"]),
                    "ally_champion_ids": "|".join(str(x) for x in ally_ids),
                    "enemy_champion_ids": "|".join(str(x) for x in enemy_ids),
                    "ally_roles": "|".join(ally_role_list),
                    "enemy_roles": "|".join(enemy_role_list),
                    "augment_count": len(picked),
                    "augment_ids": "|".join(str(aid) for aid in picked_ids),
                    "augment_1_id": slots[0],
                    "augment_2_id": slots[1],
                    "augment_3_id": slots[2],
                    "augment_4_id": slots[3],
                    "augment_5_id": slots[4],
                    "augment_6_id": slots[5],
                    "champ_level": int(stats.get("champLevel", 0)),
                    "kills": int(stats.get("kills", 0)),
                    "deaths": int(stats.get("deaths", 0)),
                    "assists": int(stats.get("assists", 0)),
                    "gold_earned": int(stats.get("goldEarned", 0)),
                    "total_damage_to_champions": int(stats.get("totalDamageDealtToChampions", 0)),
                }
            )

            for slot_i, aid in picked:
                meta, found = resolve_augment(aid, kiwi_augs, cherry_augs)
                if not found:
                    unknown_augs[aid] += 1
                elif not meta["in_kiwi_catalog"]:
                    non_kiwi_augs[aid] += 1
                unique_augs.add(aid)
                slot_counts[slot_i] += 1
                rarities[meta["rarity"] or "unknown"] += 1
                other_ids = [other_aid for other_slot, other_aid in picked if other_slot != slot_i]

                augment_rows.append(
                    {
                        "patch": patch,
                        "game_id": game_id,
                        "game_creation": game_creation,
                        "game_duration": game_duration,
                        "split": split,
                        "team_id": tid,
                        "participant_id": pid,
                        "win": win,
                        "champion_id": cid,
                        "champion_name": champ["name"],
                        "champion_roles": "|".join(champ["roles"]),
                        "slot": slot_i,
                        "augment_count": len(picked),
                        "augment_id": aid,
                        "augment_name_id": meta["augment_name_id"],
                        "augment_name": meta["augment_name"],
                        "rarity": meta["rarity"],
                        "tags": "|".join(meta["tags"]),
                        "in_kiwi_catalog": meta["in_kiwi_catalog"],
                        "is_guest_of_honor": meta["is_guest_of_honor"],
                        "other_augment_ids": "|".join(str(x) for x in other_ids),
                    }
                )

    dest = out_dir or (DATASETS_DIR / label)
    dest.mkdir(parents=True, exist_ok=True)

    write_csv(dest / "participants.csv", PARTICIPANT_COLUMNS, participant_rows)
    write_csv(dest / "augment_picks.csv", AUGMENT_PICK_COLUMNS, augment_rows)

    train_matches = valid_matches[:split_idx]
    test_matches = valid_matches[split_idx:]
    train_ids = {int(m["gameId"]) for m in train_matches}
    test_ids = {int(m["gameId"]) for m in test_matches}

    summary = {
        "patch_arg": label,
        "patches": dict(patches_seen),
        "total_matches": len(valid_matches),
        "train_matches": len(train_matches),
        "test_matches": len(test_matches),
        "train_ratio_actual": round(len(train_matches) / len(valid_matches), 4),
        "overlap_game_ids": len(train_ids & test_ids),
        "skipped_matches": dict(skipped),
        "train_time_range_ms": [
            int(train_matches[0]["gameCreation"]),
            int(train_matches[-1]["gameCreation"]),
        ],
        "test_time_range_ms": (
            [int(test_matches[0]["gameCreation"]), int(test_matches[-1]["gameCreation"])]
            if test_matches
            else []
        ),
        "participant_rows": len(participant_rows),
        "augment_pick_rows": len(augment_rows),
        "unique_champions": len(unique_champs),
        "unique_augments": len(unique_augs),
        "augments_per_player": dict(sorted(aug_count_dist.items())),
        "slot_counts": dict(sorted(slot_counts.items())),
        "rarity_counts": dict(rarities),
        "non_kiwi_catalog_augments": {str(k): v for k, v in sorted(non_kiwi_augs.items())},
        "unknown_augment_ids": {str(k): v for k, v in sorted(unknown_augs.items())},
    }
    (dest / "metadata.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return dest


def main() -> int:
    parser = argparse.ArgumentParser(description="Build ARAM: Mayhem training datasets from cached LCU matches.")
    parser.add_argument("--patch", default="latest", help="Patch folder (e.g. 16.24), 'latest', or 'all'.")
    parser.add_argument("--train-ratio", type=float, default=0.8, help="Chronological train split ratio by gameId.")
    parser.add_argument("--out-dir", type=Path, default=None, help="Output directory (defaults to data/datasets/<patch>).")
    args = parser.parse_args()

    dest = build_dataset(args.patch, args.train_ratio, args.out_dir)
    meta = json.loads((dest / "metadata.json").read_text(encoding="utf-8"))
    print(f"Built dataset -> {dest}")
    print(
        f"  Matches: {meta['total_matches']} "
        f"(train={meta['train_matches']}, test={meta['test_matches']}, "
        f"overlap={meta['overlap_game_ids']}, skipped={meta['skipped_matches']})"
    )
    print(
        f"  Rows: participants={meta['participant_rows']}, "
        f"augment_picks={meta['augment_pick_rows']}"
    )
    print(
        f"  Coverage: champions={meta['unique_champions']}, "
        f"augments={meta['unique_augments']}"
    )
    print(f"  Rarities: {meta['rarity_counts']}")
    print(f"  Slots: {meta['slot_counts']}")
    if meta["non_kiwi_catalog_augments"]:
        print(f"  Non-KIWI catalog (resolved via cherry-augments): {meta['non_kiwi_catalog_augments']}")
    if meta["unknown_augment_ids"]:
        print(f"  Unknown augment IDs: {meta['unknown_augment_ids']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
