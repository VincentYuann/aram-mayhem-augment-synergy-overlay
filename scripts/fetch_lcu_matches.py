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


class LCUClient:
    def __init__(self, base_url: str, auth_header: str, delay: float = 0.35) -> None:
        self.base_url = base_url
        self.delay = max(0.0, delay)
        self._last_call = 0.0
        self._http = httpx.Client(
            verify=False,
            timeout=15.0,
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

            try:
                resp = self._http.get(url, params=params)
            except httpx.RequestError as exc:
                wait = 1.5 * attempt
                print(f"  [network] {exc} — retrying in {wait:.1f}s ({attempt}/{max_retries})")
                time.sleep(wait)
                continue

            if resp.status_code == 429 or resp.status_code >= 500:
                retry_after = float(resp.headers.get("Retry-After", str(2.0 * attempt)))
                print(
                    f"  [HTTP {resp.status_code}] backing off {retry_after:.1f}s "
                    f"({attempt}/{max_retries})"
                )
                time.sleep(retry_after)
                continue
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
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
        "--delay", type=float, default=0.35, help="Seconds to sleep between LCU requests"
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
    target_patch = args.patch

    try:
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
            f"Starting crawl: target={args.max_matches} new matches, delay={args.delay}s, "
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
        state["seen_game_ids"] = sorted(seen_game_ids)
        state["seen_puuids"] = list(seen_puuids)
        state["queued_puuids"] = list(puuid_queue)
        save_state(state)

    if saved_matches:
        summarize_matches(saved_matches)
    else:
        print("\nNo new ARAM: Mayhem matches saved.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
