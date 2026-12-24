# See ARCHITECTURE.md §4 for per-patch refresh strategy.
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

import httpx

from fetch_lcu_matches import discover_lcu_credentials, patch_prefix

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
LAST_PATCH_FILE = DATA_DIR / "last_patch.txt"
CATALOG_PATH = DATA_DIR / "cdragon" / "mayhem_augments.json"
CONTENT_META_URL = "https://raw.communitydragon.org/latest/content-metadata.json"


def fetch_latest_patch() -> str:
    resp = httpx.get(CONTENT_META_URL, timeout=15.0, follow_redirects=True)
    resp.raise_for_status()
    return patch_prefix(resp.json().get("version", ""))


def read_last_patch() -> str:
    if not LAST_PATCH_FILE.exists():
        return ""
    return LAST_PATCH_FILE.read_text(encoding="utf-8").strip()


def write_last_patch(patch: str) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    LAST_PATCH_FILE.write_text(patch, encoding="utf-8")


def run_script(script_name: str, extra_args: list[str]) -> None:
    cmd = [sys.executable, str(ROOT / "scripts" / script_name), *extra_args]
    subprocess.run(cmd, check=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--max-matches", type=int, default=500)
    parser.add_argument("--delay", type=float, default=0.25)
    parser.add_argument("--force-cdragon", action="store_true")
    parser.add_argument("--skip-crawl", action="store_true")
    parser.add_argument("--skip-dataset", action="store_true")
    args = parser.parse_args()

    latest_patch = fetch_latest_patch()
    last_patch = read_last_patch()
    patch_changed = bool(last_patch) and latest_patch != last_patch

    print(f"Latest patch: {latest_patch} (previous: {last_patch or 'none'})")

    if args.force_cdragon or patch_changed or not CATALOG_PATH.exists():
        print("Refreshing CommunityDragon metadata and icons ...")
        run_script("fetch_cdragon.py", [])
    else:
        print("CommunityDragon already up to date.")

    if args.skip_crawl:
        write_last_patch(latest_patch)
        return 0

    try:
        discover_lcu_credentials()
    except SystemExit as exc:
        print(f"Skipping LCU crawl: {exc}")
        write_last_patch(latest_patch)
        return 0

    crawl_args = [
        "--patch",
        latest_patch,
        "--max-matches",
        str(args.max_matches),
        "--delay",
        str(args.delay),
    ]
    if patch_changed:
        print(f"Patch changed ({last_patch} -> {latest_patch}); resetting BFS queue.")
        crawl_args.append("--reset-queue")

    run_script("fetch_lcu_matches.py", crawl_args)
    write_last_patch(latest_patch)

    if not args.skip_dataset:
        patch_matches_dir = DATA_DIR / "matches" / latest_patch
        if patch_matches_dir.exists() and any(patch_matches_dir.glob("*.json")):
            print(f"Rebuilding dataset for patch {latest_patch} ...")
            run_script("build_dataset.py", ["--patch", latest_patch])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
