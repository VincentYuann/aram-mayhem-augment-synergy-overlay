# See ARCHITECTURE.md §4 for why LCU is used instead of match-v5 and its limits.
from __future__ import annotations

import argparse
import base64
import json
import re
import subprocess
import time
from collections import Counter, deque
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
MATCHES_DIR = ROOT / "data" / "matches"
STATE_PATH = MATCHES_DIR / "crawl_state.json"
CATALOG_PATH = ROOT / "data" / "cdragon" / "mayhem_augments.json"

def discover_lcu_credentials() -> tuple[str, str]:
    result = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            "(Get-CimInstance Win32_Process -Filter \"Name='LeagueClientUx.exe'\").CommandLine",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    cmdline = result.stdout.strip()
    if not cmdline:
        raise SystemExit("LeagueClientUx.exe is not running. Open the League Client first.")
    port_match = re.search(r"--app-port=(\d+)", cmdline)
    token_match = re.search(r'--remoting-auth-token=([^\s"]+)', cmdline)
    if not port_match or not token_match:
        raise SystemExit("Could not extract --app-port or --remoting-auth-token from LeagueClientUx.exe.")
    port, password = port_match.group(1), token_match.group(1)
    token = base64.b64encode(f"riot:{password}".encode("ascii")).decode("ascii")
    return f"https://127.0.0.1:{port}", f"Basic {token}"


def patch_prefix(game_version: str) -> str:
    parts = (game_version or "").split(".")
    if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
        return f"{parts[0]}.{parts[1]}"
    return "unknown"


def patch_tuple(patch: str) -> tuple[int, int] | None:
    parts = patch.split(".")
    if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
        return (int(parts[0]), int(parts[1]))
    return None


def is_older_patch(patch: str, target: str) -> bool:
    pt, tt = patch_tuple(patch), patch_tuple(target)
    if pt is None or tt is None:
        return False
    return pt < tt


def pick_seed_puuids(
    detail: dict[str, Any], limit: int, exclude: set[str]
) -> list[str]:
    if limit <= 0:
        return []
    team_by_pid = {
        p.get("participantId"): p.get("teamId")
        for p in detail.get("participants", [])
    }
    team_buckets: dict[int, list[str]] = {}
    fallback: list[str] = []
    for pi in detail.get("participantIdentities", []):
        puuid = pi.get("player", {}).get("puuid")
        if not puuid or puuid in exclude:
            continue
        tid = team_by_pid.get(pi.get("participantId"))
        if tid in (100, 200):
            team_buckets.setdefault(tid, []).append(puuid)
        else:
            fallback.append(puuid)

    chosen: list[str] = []
    # Interleave teams so limit=2 picks one player from each side (avoids intra-team premades).
    t100 = team_buckets.get(100, [])
    t200 = team_buckets.get(200, [])
    for idx in range(max(len(t100), len(t200))):
        for bucket in (t100, t200):
            if idx < len(bucket) and len(chosen) < limit:
                chosen.append(bucket[idx])
    for puuid in fallback:
        if len(chosen) >= limit:
            break
        chosen.append(puuid)
    return chosen


class LCUClient:
    def __init__(self, base_url: str, auth_header: str, delay: float = 0.25) -> None:
        self.base_url = base_url
        self.delay = max(0.0, delay)
        self._last_call = 0.0
        self.requests = 0
        self.status_404 = 0
        self.status_429 = 0
        self._consecutive_429 = 0
        self._http = httpx.Client(
            verify=False,
            timeout=httpx.Timeout(20.0, connect=5.0),
            headers={"Authorization": auth_header, "Accept": "application/json"},
        )

    def close(self) -> None:
        self._http.close()

    def get_json(
        self, path: str, params: dict[str, Any] | None = None, max_retries: int = 3
    ) -> Any:
        url = f"{self.base_url}{path}"
        for attempt in range(1, max_retries + 1):
            elapsed = time.monotonic() - self._last_call
            if elapsed < self.delay:
                time.sleep(self.delay - elapsed)
            self._last_call = time.monotonic()
            self.requests += 1

            try:
                resp = self._http.get(url, params=params)
            except httpx.RequestError as exc:
                wait = 1.5 * attempt
                print(f"  [network] {exc} — retrying in {wait:.1f}s ({attempt}/{max_retries})")
                time.sleep(wait)
                continue

            if resp.status_code == 429:
                self.status_429 += 1
                self._consecutive_429 += 1
                header_wait = float(resp.headers.get("Retry-After", "60"))
                cooldown = min(300.0, max(60.0, header_wait) * self._consecutive_429)
                print(
                    f"  [HTTP 429] cooling down {cooldown:.0f}s "
                    f"({attempt}/{max_retries})"
                )
                time.sleep(cooldown)
                continue
            if resp.status_code >= 500:
                wait = min(30.0, 2.0 * attempt)
                print(
                    f"  [HTTP {resp.status_code}] backing off {wait:.1f}s "
                    f"({attempt}/{max_retries})"
                )
                time.sleep(wait)
                continue
            if resp.status_code == 404:
                self._consecutive_429 = 0
                self.status_404 += 1
                return None
            resp.raise_for_status()
            self._consecutive_429 = 0
            return resp.json()
        return None


def load_state() -> dict[str, Any]:
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    return {
        "seen_game_ids": [],
        "seen_puuids": [],
        "queued_puuids": [],
        "last_patch": "",
    }


def save_state(state: dict[str, Any]) -> None:
    MATCHES_DIR.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, indent=2), encoding="utf-8")


def load_catalog_by_id() -> dict[int, dict[str, Any]]:
    if not CATALOG_PATH.exists():
        return {}
    items = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    return {int(item["id"]): item for item in items}


def collect_recent_cached_puuids(exclude: set[str], limit: int = 100) -> list[str]:
    files = sorted(
        (p for p in MATCHES_DIR.glob("*/*.json") if p.stem.isdigit()),
        key=lambda p: int(p.stem),
        reverse=True,
    )
    found: list[str] = []
    seen = set(exclude)
    for path in files:
        if len(found) >= limit:
            break
        try:
            detail = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        for pi in detail.get("participantIdentities", []):
            puuid = pi.get("player", {}).get("puuid")
            if puuid and puuid not in seen:
                seen.add(puuid)
                found.append(puuid)
                if len(found) >= limit:
                    break
    return found


def summarize_matches(matches: list[dict[str, Any]]) -> None:
    catalog = load_catalog_by_id()
    versions = Counter()
    queue_ids = Counter()
    game_modes = Counter()
    aug_ids: Counter[int] = Counter()
    unknown_ids: Counter[int] = Counter()
    puuids: set[str] = set()
    slot_counts: Counter[int] = Counter()
    samples: list[dict[str, Any]] = []

    for g in matches:
        versions[patch_prefix(g.get("gameVersion", ""))] += 1
        queue_ids[g.get("queueId")] += 1
        game_modes[g.get("gameMode", "unknown")] += 1
        for pi in g.get("participantIdentities", []):
            pid = pi.get("player", {}).get("puuid")
            if pid:
                puuids.add(pid)
        for p in g.get("participants", []):
            st = p.get("stats", {})
            augs = [
                st.get(f"playerAugment{i}")
                for i in range(1, 7)
                if st.get(f"playerAugment{i}")
            ]
            slot_counts[len(augs)] += 1
            for aid in augs:
                aug_ids[aid] += 1
                if catalog and aid not in catalog:
                    unknown_ids[aid] += 1
            if len(samples) < 3 and augs:
                samples.append(
                    {
                        "gameId": g.get("gameId"),
                        "patch": patch_prefix(g.get("gameVersion", "")),
                        "championId": p.get("championId"),
                        "win": st.get("win"),
                        "augments": [
                            f"{aid} ({catalog[aid]['name']}, {catalog[aid]['rarity']})"
                            if aid in catalog
                            else str(aid)
                            for aid in augs
                        ],
                    }
                )

    print("\n=== LCU Sample Summary ===")
    print(f"Matches saved this run: {len(matches)}")
    print(f"Unique players seen: {len(puuids)}")
    print(f"queueIds: {dict(queue_ids)}")
    print(f"gameModes: {dict(game_modes)}")
    print(f"Patches: {dict(versions)}")
    print(f"Augments per player distribution: {dict(sorted(slot_counts.items()))}")
    print(f"Total augment slots populated: {sum(aug_ids.values())} ({len(aug_ids)} unique IDs)")
    if catalog:
        print(
            f"IDs NOT in mayhem_augments.json: {len(unknown_ids)} "
            f"{dict(unknown_ids.most_common(10)) if unknown_ids else ''}"
        )
    if samples:
        print("\nSample participant rows:")
        for s in samples:
            print(
                f"  game={s['gameId']} patch={s['patch']} champId={s['championId']} "
                f"win={s['win']} {s['augments']}"
            )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Polite, resumable LCU crawler for ARAM: Mayhem (queueId: 2400)."
    )
    parser.add_argument("--max-matches", type=int, default=15, help="Max new matches to save")
    parser.add_argument(
        "--delay", type=float, default=0.25, help="Seconds to sleep between LCU requests"
    )
    parser.add_argument(
        "--mode",
        choices=("bfs", "id-gap", "hybrid"),
        default="bfs",
        help="bfs: player-history snowball; id-gap: walk gameIds directly; hybrid: id-gap seed games + 1-hop BFS (no recursion).",
    )
    parser.add_argument(
        "--hybrid-seeds",
        type=int,
        default=10,
        help="Number of id-gap seed matches to grab per cycle in hybrid mode.",
    )
    parser.add_argument(
        "--hybrid-per-player",
        type=int,
        default=0,
        help="Optional cap on new matches saved per seed player in hybrid mode (0 = no cap).",
    )
    parser.add_argument(
        "--hybrid-players-per-seed",
        type=int,
        default=1,
        help="Number of players to pull from each seed match in hybrid mode (1 or 2 avoids premades).",
    )
    parser.add_argument(
        "--hybrid-early-abort",
        type=int,
        default=3,
        help="Skip a hybrid seed player after this many consecutive already-seen current-patch Mayhem games.",
    )
    parser.add_argument(
        "--stride",
        type=int,
        default=0,
        help="Game-ID jump between bursts in id-gap or hybrid mode (e.g. 35000 spreads across ~24h).",
    )
    parser.add_argument(
        "--burst",
        type=int,
        default=0,
        help="Mayhem matches per stratum before applying --stride in id-gap mode (0 = continuous).",
    )
    parser.add_argument(
        "--flush-every",
        type=int,
        default=25,
        help="Save crawl_state.json every N newly saved matches (always saved on exit).",
    )
    parser.add_argument(
        "--window", type=int, default=20, help="Recent games per player to inspect (max ~30)"
    )
    parser.add_argument(
        "--patch", default=None, help="Only save matches matching this major.minor patch prefix"
    )
    parser.add_argument(
        "--seed-puuid", action="append", default=[], help="Extra seed PUUID(s) to enqueue"
    )
    parser.add_argument(
        "--reset-queue",
        action="store_true",
        help="Reset BFS queue to current summoner / seeds (keeps already-saved game IDs)",
    )
    args = parser.parse_args()

    base_url, auth_header = discover_lcu_credentials()
    MATCHES_DIR.mkdir(parents=True, exist_ok=True)

    state = load_state()
    seen_game_ids: set[int] = set(state.get("seen_game_ids", []))
    seen_puuids: set[str] = set() if args.reset_queue else set(state.get("seen_puuids", []))
    puuid_queue: deque[str] = (
        deque() if args.reset_queue else deque(state.get("queued_puuids", []))
    )

    for p in MATCHES_DIR.glob("*/*.json"):
        if p.stem.isdigit():
            seen_game_ids.add(int(p.stem))

    lcu = LCUClient(base_url, auth_header, delay=args.delay)
    saved_matches: list[dict[str, Any]] = []
    histories_queried = 0
    checked_seed_puuids: set[str] = set(state.get("checked_seed_puuids", []))
    target_patch = args.patch
    started_at = time.monotonic()

    def persist_state(cursor_val: int | None = None) -> None:
        state["seen_game_ids"] = sorted(seen_game_ids)
        state["seen_puuids"] = list(seen_puuids)
        state["queued_puuids"] = list(puuid_queue)
        state["checked_seed_puuids"] = list(checked_seed_puuids)
        if cursor_val is not None:
            state["id_gap_cursor"] = cursor_val
        save_state(state)

    try:
        if args.mode == "hybrid":
            if not seen_game_ids:
                raise SystemExit("hybrid mode needs at least one cached match ID (run bfs once first).")
            cursor = int(state.get("id_gap_cursor") or (max(seen_game_ids) - 1))
            older_patch_run = 0
            probed = 0
            print(
                f"Starting hybrid crawl: target={args.max_matches} new matches, "
                f"seeds_per_cycle={args.hybrid_seeds}, players_per_seed={args.hybrid_players_per_seed}, "
                f"per_player={args.hybrid_per_player or 'all'}, stride={args.stride}, "
                f"delay={args.delay}s, cursor={cursor}, cached={len(seen_game_ids)}"
            )
            while len(saved_matches) < args.max_matches and cursor > 0:
                seed_puuids: list[str] = []
                seed_games_found = 0
                burst_misses = 0
                while (
                    seed_games_found < args.hybrid_seeds
                    and len(saved_matches) < args.max_matches
                    and cursor > 0
                ):
                    gid = cursor
                    cursor -= 1
                    if gid in seen_game_ids:
                        continue
                    probed += 1
                    detail = lcu.get_json(f"/lol-match-history/v1/games/{gid}")
                    if not detail:
                        burst_misses += 1
                        if args.stride and burst_misses >= 40:
                            cursor = max(0, cursor - args.stride)
                            burst_misses = 0
                        continue
                    g_patch = patch_prefix(detail.get("gameVersion", ""))
                    if target_patch and g_patch != target_patch:
                        if is_older_patch(g_patch, target_patch):
                            older_patch_run += 1
                            if older_patch_run >= 50:
                                print(
                                    f"Reached {older_patch_run} consecutive games older than "
                                    f"{target_patch}; stopping."
                                )
                                cursor = 0
                                break
                        continue
                    older_patch_run = 0
                    if detail.get("queueId") != 2400 and detail.get("gameMode") != "KIWI":
                        burst_misses += 1
                        if args.stride and burst_misses >= 40:
                            cursor = max(0, cursor - args.stride)
                            burst_misses = 0
                        continue
                    burst_misses = 0
                    patch_dir = MATCHES_DIR / g_patch
                    patch_dir.mkdir(parents=True, exist_ok=True)
                    dest = patch_dir / f"{gid}.json"
                    dest.write_text(
                        json.dumps(detail, indent=2, ensure_ascii=False), encoding="utf-8"
                    )
                    seen_game_ids.add(gid)
                    saved_matches.append(detail)
                    seed_games_found += 1
                    state["last_patch"] = g_patch
                    print(
                        f"  [seed {seed_games_found}/{args.hybrid_seeds} | "
                        f"{len(saved_matches)}/{args.max_matches}] Saved {g_patch}/{gid}.json "
                        f"(probed={probed}, 404={lcu.status_404})"
                    )
                    picked = pick_seed_puuids(
                        detail,
                        args.hybrid_players_per_seed,
                        checked_seed_puuids | set(seed_puuids),
                    )
                    seed_puuids.extend(picked)
                    if args.stride:
                        cursor = max(0, cursor - args.stride)
                    if len(saved_matches) % args.flush_every == 0:
                        persist_state(cursor)

                for puuid in seed_puuids:
                    if len(saved_matches) >= args.max_matches:
                        break
                    checked_seed_puuids.add(puuid)
                    histories_queried += 1
                    hist = lcu.get_json(
                        f"/lol-match-history/v1/products/lol/{puuid}/matches",
                        params={"begIndex": 0, "endIndex": args.window},
                    )
                    if not hist:
                        continue
                    games = hist.get("games", {}).get("games", [])
                    mayhem_games = [
                        g for g in games if g.get("queueId") == 2400 or g.get("gameMode") == "KIWI"
                    ]
                    saved_for_player = 0
                    seen_streak = 0
                    for summary in mayhem_games:
                        if len(saved_matches) >= args.max_matches:
                            break
                        if args.hybrid_per_player and saved_for_player >= args.hybrid_per_player:
                            break
                        gid = summary.get("gameId")
                        if not gid:
                            continue
                        summary_patch = patch_prefix(summary.get("gameVersion", ""))
                        if target_patch and summary_patch != target_patch:
                            continue
                        if gid in seen_game_ids:
                            seen_streak += 1
                            if args.hybrid_early_abort and seen_streak >= args.hybrid_early_abort:
                                break
                            continue
                        seen_streak = 0
                        detail = lcu.get_json(f"/lol-match-history/v1/games/{gid}")
                        if not detail:
                            continue
                        g_patch = patch_prefix(detail.get("gameVersion", ""))
                        if target_patch and g_patch != target_patch:
                            continue
                        patch_dir = MATCHES_DIR / g_patch
                        patch_dir.mkdir(parents=True, exist_ok=True)
                        dest = patch_dir / f"{gid}.json"
                        dest.write_text(
                            json.dumps(detail, indent=2, ensure_ascii=False), encoding="utf-8"
                        )
                        seen_game_ids.add(gid)
                        saved_matches.append(detail)
                        saved_for_player += 1
                        state["last_patch"] = g_patch
                        print(
                            f"  [1-hop ...{puuid[-6:]} | {len(saved_matches)}/{args.max_matches}] "
                            f"Saved {g_patch}/{gid}.json"
                        )
                        if len(saved_matches) % args.flush_every == 0:
                            persist_state(cursor)
            persist_state(cursor)
        elif args.mode == "id-gap":
            if not seen_game_ids:
                raise SystemExit("id-gap mode needs at least one cached match ID (run bfs once first).")
            cursor = int(state.get("id_gap_cursor") or (max(seen_game_ids) - 1))
            older_patch_run = 0
            probed = 0
            burst_saved = 0
            burst_misses = 0
            print(
                f"Starting id-gap crawl: target={args.max_matches} new matches, "
                f"burst={args.burst or 'all'}, stride={args.stride}, "
                f"delay={args.delay}s, cursor={cursor}, cached={len(seen_game_ids)}"
            )
            while len(saved_matches) < args.max_matches and cursor > 0:
                gid = cursor
                cursor -= 1
                if gid in seen_game_ids:
                    continue
                probed += 1
                detail = lcu.get_json(f"/lol-match-history/v1/games/{gid}")
                if not detail:
                    burst_misses += 1
                    if args.stride and burst_misses >= 40:
                        cursor = max(0, cursor - args.stride)
                        burst_saved = 0
                        burst_misses = 0
                    continue
                g_patch = patch_prefix(detail.get("gameVersion", ""))
                if target_patch and g_patch != target_patch:
                    if is_older_patch(g_patch, target_patch):
                        older_patch_run += 1
                        if older_patch_run >= 50:
                            print(f"Reached {older_patch_run} consecutive games older than {target_patch}; stopping.")
                            break
                    continue
                older_patch_run = 0
                if detail.get("queueId") != 2400 and detail.get("gameMode") != "KIWI":
                    burst_misses += 1
                    if args.stride and burst_misses >= 40:
                        cursor = max(0, cursor - args.stride)
                        burst_saved = 0
                        burst_misses = 0
                    continue
                burst_misses = 0
                patch_dir = MATCHES_DIR / g_patch
                patch_dir.mkdir(parents=True, exist_ok=True)
                dest = patch_dir / f"{gid}.json"
                dest.write_text(
                    json.dumps(detail, indent=2, ensure_ascii=False), encoding="utf-8"
                )
                seen_game_ids.add(gid)
                saved_matches.append(detail)
                burst_saved += 1
                state["last_patch"] = g_patch
                print(
                    f"  [{len(saved_matches)}/{args.max_matches}] Saved {g_patch}/{gid}.json "
                    f"(probed={probed}, 404={lcu.status_404})"
                )
                if args.stride and args.burst and burst_saved >= args.burst:
                    cursor = max(0, cursor - args.stride)
                    burst_saved = 0
                    burst_misses = 0
                if len(saved_matches) % args.flush_every == 0:
                    persist_state(cursor)
            persist_state(cursor)
        else:
            for sp in args.seed_puuid:
                if sp not in seen_puuids:
                    seen_puuids.add(sp)
                    puuid_queue.append(sp)

            if not puuid_queue:
                me = lcu.get_json("/lol-summoner/v1/current-summoner")
                if not me or not me.get("puuid"):
                    raise SystemExit("Could not read current-summoner PUUID from LCU.")
                my_puuid = me["puuid"]
                seen_puuids.add(my_puuid)
                puuid_queue.append(my_puuid)
                print(f"Seeded BFS queue with current summoner (...{my_puuid[-6:]})")

            print(
                f"Starting crawl: mode=bfs, target={args.max_matches} new matches, delay={args.delay}s, "
                f"cached={len(seen_game_ids)}, queued_players={len(puuid_queue)}"
            )

            fallback_used = False
            while len(saved_matches) < args.max_matches:
                if not puuid_queue:
                    if not fallback_used and len(saved_matches) == 0:
                        fallback_used = True
                        fallback = collect_recent_cached_puuids(seen_puuids)
                        if fallback:
                            for fp in fallback:
                                seen_puuids.add(fp)
                                puuid_queue.append(fp)
                            print(
                                f"Queue empty with 0 new matches; fallback seeded "
                                f"{len(fallback)} recent cached players."
                            )
                            continue
                    break
                puuid = puuid_queue.popleft()
                hist = lcu.get_json(
                    f"/lol-match-history/v1/products/lol/{puuid}/matches",
                    params={"begIndex": 0, "endIndex": args.window},
                )
                if not hist:
                    continue
                games = hist.get("games", {}).get("games", [])
                mayhem_games = [
                    g for g in games if g.get("queueId") == 2400 or g.get("gameMode") == "KIWI"
                ]
                print(
                    f"Player ...{puuid[-6:]}: {len(mayhem_games)}/{len(games)} ARAM: Mayhem "
                    f"(saved={len(saved_matches)}/{args.max_matches})"
                )

                for summary in mayhem_games:
                    if len(saved_matches) >= args.max_matches:
                        break
                    gid = summary.get("gameId")
                    if not gid or gid in seen_game_ids:
                        continue
                    summary_patch = patch_prefix(summary.get("gameVersion", ""))
                    if target_patch and summary_patch != target_patch:
                        continue

                    detail = lcu.get_json(f"/lol-match-history/v1/games/{gid}")
                    if not detail:
                        continue

                    g_patch = patch_prefix(detail.get("gameVersion", ""))
                    if target_patch and g_patch != target_patch:
                        continue

                    patch_dir = MATCHES_DIR / g_patch
                    patch_dir.mkdir(parents=True, exist_ok=True)
                    dest = patch_dir / f"{gid}.json"
                    dest.write_text(
                        json.dumps(detail, indent=2, ensure_ascii=False), encoding="utf-8"
                    )
                    seen_game_ids.add(gid)
                    saved_matches.append(detail)
                    state["last_patch"] = g_patch
                    print(f"  [{len(saved_matches)}/{args.max_matches}] Saved {g_patch}/{gid}.json")

                    for pi in detail.get("participantIdentities", []):
                        other = pi.get("player", {}).get("puuid")
                        if other and other not in seen_puuids:
                            seen_puuids.add(other)
                            puuid_queue.append(other)

                    if len(saved_matches) % 5 == 0:
                        state["seen_game_ids"] = sorted(seen_game_ids)
                        state["seen_puuids"] = list(seen_puuids)
                        state["queued_puuids"] = list(puuid_queue)
                        save_state(state)
    finally:
        lcu.close()
        persist_state()

    elapsed = max(0.001, time.monotonic() - started_at)
    rate_per_min = len(saved_matches) / (elapsed / 60.0)
    req_per_match = lcu.requests / max(1, len(saved_matches))
    puuid_counts: Counter[str] = Counter()
    timestamps: list[int] = []
    utc_hours: set[int] = set()
    for g in saved_matches:
        ts = g.get("gameCreation")
        if ts:
            timestamps.append(int(ts))
            utc_hours.add((int(ts) // 3_600_000) % 24)
        for pi in g.get("participantIdentities", []):
            pid = pi.get("player", {}).get("puuid")
            if pid:
                puuid_counts[pid] += 1
    seats = sum(puuid_counts.values())
    unique_players = len(puuid_counts)
    repeats = sum(1 for c in puuid_counts.values() if c > 1)
    max_by_one = max(puuid_counts.values()) if puuid_counts else 0
    unique_pct = (unique_players / seats * 100.0) if seats else 0.0
    span_hrs = ((max(timestamps) - min(timestamps)) / 3_600_000.0) if len(timestamps) >= 2 else 0.0
    print(
        f"\nRun stats: mode={args.mode}, saved={len(saved_matches)}, "
        f"elapsed={elapsed:.1f}s ({rate_per_min:.1f} matches/min), "
        f"requests={lcu.requests} ({req_per_match:.2f}/match), "
        f"histories={histories_queried}, 404={lcu.status_404}, 429={lcu.status_429}, "
        f"unique={unique_players}/{seats} ({unique_pct:.1f}%), "
        f"repeat_players={repeats}, max_by_one={max_by_one}, "
        f"time_span={span_hrs:.1f}h ({len(utc_hours)} UTC hrs)"
    )

    if saved_matches:
        summarize_matches(saved_matches)
    else:
        print("\nNo new ARAM: Mayhem matches saved.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
