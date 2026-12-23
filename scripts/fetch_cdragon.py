"""Fetch and cache CommunityDragon metadata and icons for ARAM: Mayhem (KIWI).

Outputs under data/cdragon/:
  raw/cherry-augments.json
  raw/augment-lists.json
  raw/arena_en_us.json
  raw/queues.json
  mayhem_augments.json   (joined KIWI augment catalog with rarity, tags, descriptions, icon paths)
  icons/*.png            (downloaded small & large icon assets for KIWI augments)
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "data" / "cdragon"
RAW_DIR = OUT_DIR / "raw"
ICONS_DIR = OUT_DIR / "icons"

BASE_GAME_DATA = (
    "https://raw.communitydragon.org/latest/plugins/rcp-be-lol-game-data/global/default"
)
RAW_ENDPOINTS: dict[str, str] = {
    "cherry-augments.json": f"{BASE_GAME_DATA}/v1/cherry-augments.json",
    "augment-lists.json": f"{BASE_GAME_DATA}/v1/augment-lists.json",
    "queues.json": f"{BASE_GAME_DATA}/v1/queues.json",
    "arena_en_us.json": "https://raw.communitydragon.org/latest/cdragon/arena/en_us.json",
}

AUGMENT_PREFIX = "Maps/ModeSpecificData/Augments/"


def asset_path_to_url(asset_path: str) -> str:
    rel = asset_path.removeprefix("/lol-game-data/assets/").lstrip("/").lower()
    return f"{BASE_GAME_DATA}/{rel}"


def fetch_raw_json(client: httpx.Client) -> dict[str, Any]:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    loaded: dict[str, Any] = {}
    for filename, url in RAW_ENDPOINTS.items():
        print(f"Fetching {filename} ...")
        resp = client.get(url)
        resp.raise_for_status()
        data = resp.json()
        (RAW_DIR / filename).write_text(
            json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        loaded[filename] = data
    return loaded


def build_arena_desc_lookup(arena_data: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    by_api_name: dict[str, dict[str, Any]] = {}
    by_name: dict[str, dict[str, Any]] = {}
    for aug in arena_data.get("augments", []):
        api_name = (aug.get("apiName") or "").lower()
        name = (aug.get("name") or "").strip().lower()
        if api_name:
            by_api_name[api_name] = aug
        if name:
            by_name[name] = aug
    return by_api_name, by_name


def build_mayhem_catalog(
    cherry_augments: list[dict[str, Any]],
    augment_lists: list[dict[str, Any]],
    arena_data: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[str]]:
    by_name_id: dict[str, dict[str, Any]] = {
        a["augmentNameId"]: a for a in cherry_augments if "augmentNameId" in a
    }
    lists_by_mode: dict[str, list[str]] = {
        entry["modeName"]: [
            s.removeprefix(AUGMENT_PREFIX) for s in entry.get("augmentList", [])
        ]
        for entry in augment_lists
    }

    kiwi_names = lists_by_mode.get("KIWI", [])
    kiwi_jade_set = set(lists_by_mode.get("KIWI_JADE", []))
    arena_by_api, arena_by_name = build_arena_desc_lookup(arena_data)

    catalog: list[dict[str, Any]] = []
    missing: list[str] = []

    for name_id in kiwi_names:
        aug = by_name_id.get(name_id)
        if aug is None:
            missing.append(name_id)
            continue

        stripped_api = name_id.removeprefix("ARAM_").lower()
        display_name = (aug.get("nameTRA") or "").strip()
        arena_match = arena_by_api.get(stripped_api) or arena_by_name.get(
            display_name.lower()
        )

        small_path = aug.get("augmentSmallIconPath") or ""
        large_path = aug.get("augmentLargeIconPath") or ""

        small_filename = Path(small_path).name.lower() if small_path else ""
        large_filename = Path(large_path).name.lower() if large_path else ""

        catalog.append(
            {
                "id": aug["id"],
                "augmentNameId": name_id,
                "name": display_name,
                "rarity": aug.get("rarity", ""),
                "tags": aug.get("augmentDisplayTags", []),
                "in_kiwi_jade": name_id in kiwi_jade_set,
                "description": (
                    aug.get("summaryDescription")
                    or (arena_match.get("desc") if arena_match else "")
                    or ""
                ),
                "tooltip": (arena_match.get("tooltip") if arena_match else "") or "",
                "description_source": (
                    "cherry-augments"
                    if aug.get("summaryDescription")
                    else ("arena_en_us" if arena_match else "")
                ),
                "icon_small_url": asset_path_to_url(small_path) if small_path else "",
                "icon_large_url": asset_path_to_url(large_path) if large_path else "",
                "icon_small_file": f"icons/{small_filename}" if small_filename else "",
                "icon_large_file": f"icons/{large_filename}" if large_filename else "",
            }
        )

    catalog.sort(key=lambda item: (item["rarity"], item["name"].lower()))
    return catalog, missing


def download_icon(client: httpx.Client, url: str, dest: Path) -> tuple[str, str]:
    if dest.exists() and dest.stat().st_size > 0:
        return ("skipped", dest.name)
    try:
        resp = client.get(url)
        if resp.status_code != 200:
            return (f"http_{resp.status_code}", f"{dest.name} ({url})")
        dest.write_bytes(resp.content)
        return ("downloaded", dest.name)
    except Exception as exc:
        return ("error", f"{dest.name}: {exc}")


def download_icons(catalog: list[dict[str, Any]], max_workers: int = 12) -> dict[str, list[str]]:
    ICONS_DIR.mkdir(parents=True, exist_ok=True)
    jobs: dict[Path, str] = {}
    for item in catalog:
        for url_key, file_key in (
            ("icon_small_url", "icon_small_file"),
            ("icon_large_url", "icon_large_file"),
        ):
            url = item.get(url_key)
            rel_file = item.get(file_key)
            if url and rel_file:
                jobs[OUT_DIR / rel_file] = url

    results: dict[str, list[str]] = {"downloaded": [], "skipped": [], "failed": []}
    with httpx.Client(timeout=20.0, follow_redirects=True) as client:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {
                pool.submit(download_icon, client, url, dest): dest
                for dest, url in jobs.items()
            }
            for fut in as_completed(futures):
                status, detail = fut.result()
                if status in ("downloaded", "skipped"):
                    results[status].append(detail)
                else:
                    results["failed"].append(f"{status}: {detail}")
    return results


def main() -> int:
    skip_icons = "--no-icons" in sys.argv
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    with httpx.Client(timeout=30.0, follow_redirects=True) as client:
        raw = fetch_raw_json(client)

    catalog, missing = build_mayhem_catalog(
        cherry_augments=raw["cherry-augments.json"],
        augment_lists=raw["augment-lists.json"],
        arena_data=raw["arena_en_us.json"],
    )

    catalog_path = OUT_DIR / "mayhem_augments.json"
    catalog_path.write_text(
        json.dumps(catalog, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    rarities = Counter(item["rarity"] for item in catalog)
    desc_sources = Counter(item["description_source"] or "none" for item in catalog)

    print(f"\nSaved {len(catalog)} KIWI (ARAM: Mayhem) augments -> {catalog_path}")
    if missing:
        print(f"Missing in cherry-augments.json ({len(missing)}): {missing[:10]}")
    print(f"By rarity: {dict(rarities)}")
    print(f"Description sources: {dict(desc_sources)}")

    if not skip_icons:
        print("\nDownloading icons ...")
        icon_stats = download_icons(catalog)
        print(
            f"Icons: {len(icon_stats['downloaded'])} downloaded, "
            f"{len(icon_stats['skipped'])} cached, "
            f"{len(icon_stats['failed'])} failed"
        )
        for fail in icon_stats["failed"][:10]:
            print(f"  FAIL: {fail}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
