#!/usr/bin/env python3
"""Read-only integrity, schema, safety, and feasibility audit for Twiggy Genie v1 dataset.

Reads the zip archive directly without extracting raw files into the workspace.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import posixpath
import re
import statistics
import sys
import zipfile
from collections import Counter, defaultdict
from pathlib import Path, PurePosixPath

DEFAULT_ZIP = Path(__file__).resolve().parent.parent / "1797832421911-twiggy_genie_v1.zip"
EXPECTED_PREFIX = "twiggy_genie_v1/"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def check_archive_safety(zf: zipfile.ZipFile) -> list[str]:
    issues: list[str] = []
    for info in zf.infolist():
        name = info.filename
        if "\\" in name:
            issues.append(f"Backslash in member path: {name!r}")
        if name.startswith("/") or name.startswith("~"):
            issues.append(f"Absolute/home path in member: {name!r}")
        pure = PurePosixPath(name)
        if pure.is_absolute() or ".." in pure.parts:
            issues.append(f"Path traversal segment in member: {name!r}")
        normalized = posixpath.normpath(name)
        if normalized.startswith("..") or normalized.startswith("/"):
            issues.append(f"Normalized escape in member: {name!r} -> {normalized!r}")
        # Check symlink bit in Unix external_attr (S_IFLNK = 0o120000)
        unix_mode = (info.external_attr >> 16) & 0o170000
        if unix_mode == 0o120000:
            issues.append(f"Symlink entry in archive: {name!r}")
    return issues


def main() -> int:
    zip_path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_ZIP
    if not zip_path.is_file():
        print(f"ERROR: Archive not found: {zip_path}", file=sys.stderr)
        return 1

    exit_code = 0

    print("=== 1. ARCHIVE INTEGRITY & CHECKSUMS ===")
    print(f"Archive path: {zip_path.name}")
    print(f"Archive size: {zip_path.stat().st_size} bytes")
    print(f"Archive SHA-256: {sha256_file(zip_path)}")

    with zipfile.ZipFile(zip_path, "r") as zf:
        safety_issues = check_archive_safety(zf)
        print(f"Path-safety issues: {len(safety_issues)}")
        for issue in safety_issues:
            print(f"  ISSUE: {issue}")
        if safety_issues:
            exit_code = 1

        print("Member files:")
        raw_members: dict[str, bytes] = {}
        for info in zf.infolist():
            data = zf.read(info.filename)
            raw_members[info.filename] = data
            print(
                f"  {info.filename} | size={len(data)} bytes | sha256={sha256_bytes(data)}"
            )

    restaurants = json.loads(raw_members[f"{EXPECTED_PREFIX}restaurants.json"].decode("utf-8"))
    dishes = json.loads(raw_members[f"{EXPECTED_PREFIX}dishes.json"].decode("utf-8"))
    intents = json.loads(raw_members[f"{EXPECTED_PREFIX}intents.json"].decode("utf-8"))
    restaurants_csv = list(
        csv.DictReader(
            io.StringIO(raw_members[f"{EXPECTED_PREFIX}restaurants.csv"].decode("utf-8"))
        )
    )
    dishes_csv = list(
        csv.DictReader(
            io.StringIO(raw_members[f"{EXPECTED_PREFIX}dishes.csv"].decode("utf-8"))
        )
    )

    print("\n=== 2. COUNTS & JSON-vs-CSV PARITY ===")
    print(f"restaurants.json: {len(restaurants)} | restaurants.csv: {len(restaurants_csv)}")
    print(f"dishes.json: {len(dishes)} | dishes.csv: {len(dishes_csv)}")
    print(f"intents.json: {len(intents)}")

    r_diffs = 0
    if len(restaurants) != len(restaurants_csv):
        r_diffs += abs(len(restaurants) - len(restaurants_csv))
    for j, c in zip(restaurants, restaurants_csv):
        norm_c = {
            "id": c["id"],
            "name": c["name"],
            "city": c["city"],
            "cuisine": c["cuisine"],
            "description": c["description"],
            "lat": float(c["lat"]),
            "lng": float(c["lng"]),
            "rating": float(c["rating"]),
            "open_hours": c["open_hours"],
            "is_open": c["is_open"] == "True",
            "price_band": int(c["price_band"]),
        }
        if j != norm_c:
            r_diffs += 1
            if r_diffs <= 5:
                print(f"  RESTAURANT DIFF: json={j} csv={norm_c}")
    print(f"Restaurant JSON vs CSV diffs: {r_diffs}")
    if r_diffs:
        exit_code = 1

    d_diffs = 0
    if len(dishes) != len(dishes_csv):
        d_diffs += abs(len(dishes) - len(dishes_csv))
    for j, c in zip(dishes, dishes_csv):
        allergens_c = [a for a in c["allergens"].split(";") if a] if c["allergens"] else []
        norm_c = {
            "id": c["id"],
            "restaurant_id": c["restaurant_id"],
            "name": c["name"],
            "veg_type": c["veg_type"],
            "jain_friendly": c["jain_friendly"] == "True",
            "spice_level": int(c["spice_level"]),
            "allergens": allergens_c,
            "price": int(c["price"]),
            "prep_minutes": int(c["prep_minutes"]),
            "rating": float(c["rating"]),
        }
        if j != norm_c:
            d_diffs += 1
            if d_diffs <= 5:
                print(f"  DISH DIFF: json={j} csv={norm_c}")
    print(f"Dish JSON vs CSV diffs: {d_diffs}")
    if d_diffs:
        exit_code = 1

    print("\n=== 3. SCHEMA, KEYS, NULLS, DUPLICATES, FOREIGN KEYS ===")
    r_keys = Counter(tuple(sorted(r.keys())) for r in restaurants)
    d_keys = Counter(tuple(sorted(d.keys())) for d in dishes)
    print(f"Restaurant key sets: {dict(r_keys)}")
    print(f"Dish key sets: {dict(d_keys)}")

    r_types = defaultdict(Counter)
    for r in restaurants:
        for k, v in r.items():
            r_types[k][type(v).__name__] += 1
    print(f"Restaurant field types: { {k: dict(v) for k, v in sorted(r_types.items())} }")

    d_types = defaultdict(Counter)
    for d in dishes:
        for k, v in d.items():
            d_types[k][type(v).__name__] += 1
    print(f"Dish field types: { {k: dict(v) for k, v in sorted(d_types.items())} }")

    r_nulls = Counter()
    for r in restaurants:
        for k, v in r.items():
            if v is None or v == "":
                r_nulls[k] += 1
    d_nulls = Counter()
    for d in dishes:
        for k, v in d.items():
            if v is None or v == "":
                d_nulls[k] += 1
    print(f"Restaurant nulls/empty strings: {dict(r_nulls)}")
    print(f"Dish nulls/empty strings: {dict(d_nulls)}")

    r_ids = [r["id"] for r in restaurants]
    d_ids = [d["id"] for d in dishes]
    print(f"Restaurant ID range: {min(r_ids)}..{max(r_ids)} | unique={len(set(r_ids))}/{len(r_ids)}")
    print(f"Dish ID range: {min(d_ids)}..{max(d_ids)} | unique={len(set(d_ids))}/{len(d_ids)}")
    print(f"Unique restaurant names: {len(set(r['name'] for r in restaurants))}/{len(restaurants)}")
    print(f"Unique dish names: {len(set(d['name'] for d in dishes))}/{len(dishes)}")

    r_id_set = set(r_ids)
    orphan_dishes = [d["id"] for d in dishes if d["restaurant_id"] not in r_id_set]
    print(f"Orphan dishes (invalid restaurant_id): {len(orphan_dishes)}")
    if orphan_dishes or len(set(r_ids)) != len(r_ids) or len(set(d_ids)) != len(d_ids):
        exit_code = 1

    dishes_per_r = Counter(d["restaurant_id"] for d in dishes)
    print(f"Dishes per restaurant: min={min(dishes_per_r.values())}, max={max(dishes_per_r.values())}")

    dup_rn = Counter((d["restaurant_id"], d["name"]) for d in dishes)
    dup_rn_pairs = sum(1 for v in dup_rn.values() if v > 1)
    dup_rn_extra_rows = sum(v - 1 for v in dup_rn.values() if v > 1)
    print(f"Duplicate (restaurant_id, name) pairs: {dup_rn_pairs} (extra rows beyond first: {dup_rn_extra_rows})")

    by_rn: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for d in dishes:
        by_rn[(d["restaurant_id"], d["name"])].append(d)
    print("Sample duplicate (restaurant_id, name) groups (first 5):")
    for idx, (k, group) in enumerate(by_rn.items()):
        if len(group) > 1:
            summary = [
                (d["id"], d["price"], d["prep_minutes"], d["spice_level"], d["veg_type"], d["allergens"], d["rating"])
                for d in group
            ]
            print(f"  {k}: {summary}")
            if idx >= 10:
                break

    print("\n=== 4. RESTAURANT DISTRIBUTIONS ===")
    print(f"Cities: {dict(sorted(Counter(r['city'] for r in restaurants).items()))}")
    print(f"Cuisines: {dict(Counter(r['cuisine'] for r in restaurants).most_common())}")
    print(f"is_open: {dict(Counter(r['is_open'] for r in restaurants))}")
    print(f"open_hours: {dict(Counter(r['open_hours'] for r in restaurants))}")
    print(f"open_hours x is_open: {dict(Counter((r['open_hours'], r['is_open']) for r in restaurants))}")
    print(f"price_band: {dict(sorted(Counter(r['price_band'] for r in restaurants).items()))}")
    r_ratings = [r["rating"] for r in restaurants]
    print(f"rating: min={min(r_ratings)}, max={max(r_ratings)}, median={statistics.median(r_ratings)}")
    print("Per-city coordinates (bounds & arithmetic centroid) and open/closed:")
    for city in sorted(set(r["city"] for r in restaurants)):
        rs = [r for r in restaurants if r["city"] == city]
        lats = [r["lat"] for r in rs]
        lngs = [r["lng"] for r in rs]
        open_c = sum(1 for r in rs if r["is_open"])
        print(
            f"  {city}: n={len(rs)} (open={open_c}, closed={len(rs)-open_c}), "
            f"lat=[{min(lats):.5f}, {max(lats):.5f}], lng=[{min(lngs):.5f}, {max(lngs):.5f}], "
            f"centroid=({statistics.mean(lats):.5f}, {statistics.mean(lngs):.5f})"
        )
    print("Closed restaurants (is_open=False):")
    for r in restaurants:
        if not r["is_open"]:
            print(f"  {r['id']} | {r['name']} | {r['city']} | {r['cuisine']} | hours={r['open_hours']}")

    print("\n=== 5. DISH DISTRIBUTIONS ===")
    print(f"veg_type: {dict(Counter(d['veg_type'] for d in dishes))}")
    print(f"jain_friendly: {dict(Counter(d['jain_friendly'] for d in dishes))}")
    vt_jain = Counter((d["veg_type"], d["jain_friendly"]) for d in dishes)
    print(f"veg_type x jain_friendly: { {f'{k[0]}/{k[1]}': v for k, v in sorted(vt_jain.items())} }")
    print(f"spice_level: {dict(sorted(Counter(d['spice_level'] for d in dishes).items()))}")
    allergen_counts = Counter(a for d in dishes for a in d["allergens"])
    print(f"allergens ({len(allergen_counts)} distinct): {dict(sorted(allergen_counts.items()))}")
    print(f"dishes with 0 allergens: {sum(1 for d in dishes if not d['allergens'])}")
    print(f"dishes with >=1 allergens: {sum(1 for d in dishes if d['allergens'])}")
    prices = [d["price"] for d in dishes]
    print(f"price (INR integer rupees): min={min(prices)}, max={max(prices)}, median={statistics.median(prices)}, mean={statistics.mean(prices):.2f}")
    preps = [d["prep_minutes"] for d in dishes]
    print(f"prep_minutes: min={min(preps)}, max={max(preps)}, median={statistics.median(preps)}")
    d_ratings = [d["rating"] for d in dishes]
    print(f"rating: min={min(d_ratings)}, max={max(d_ratings)}, median={statistics.median(d_ratings)}")

    print("\n=== 6. DIET / ALLERGEN / LABEL CONTRADICTION CHECKS ===")
    egg_name_non_egg = [d for d in dishes if "egg" in d["name"].lower() and d["veg_type"] != "egg"]
    peanut_name_no_tag = [d for d in dishes if "peanut" in d["name"].lower() and "peanut" not in d["allergens"]]
    shellfish_name_no_tag = [
        d for d in dishes
        if any(w in d["name"].lower() for w in ["prawn", "shrimp", "crab", "lobster"])
        and "shellfish" not in d["allergens"]
    ]
    dairy_name_no_tag = [
        d for d in dishes
        if any(
            w in d["name"].lower()
            for w in ["paneer", "butter", "ghee", "malai", "cheese", "curd", "lassi", "kheer", "rasmalai", "dahi"]
        )
        and "dairy" not in d["allergens"]
    ]
    jain_bad_kw = [
        d for d in dishes
        if d["jain_friendly"] and any(w in d["name"].lower() for w in ["garlic", "onion", "aloo", "potato"])
    ]
    jain_non_veg = [d for d in dishes if d["jain_friendly"] and d["veg_type"] != "veg"]
    egg_vt_no_egg_all = [d for d in dishes if d["veg_type"] == "egg" and "egg" not in d["allergens"]]
    egg_all_not_egg_vt = [d for d in dishes if "egg" in d["allergens"] and d["veg_type"] != "egg"]
    print(f"'egg' in name but veg_type != 'egg': {len(egg_name_non_egg)}")
    print(f"'peanut' in name but 'peanut' not in allergens: {len(peanut_name_no_tag)}")
    print(f"prawn/shrimp/crab/lobster in name but 'shellfish' not in allergens: {len(shellfish_name_no_tag)}")
    print(f"dairy keyword in name but 'dairy' not in allergens: {len(dairy_name_no_tag)}")
    print(f"garlic/onion/aloo/potato in name but jain_friendly=True: {len(jain_bad_kw)}")
    print(f"jain_friendly=True but veg_type != 'veg': {len(jain_non_veg)}")
    print(f"veg_type=='egg' without 'egg' in allergens: {len(egg_vt_no_egg_all)}")
    print(
        f"'egg' in allergens but veg_type != 'egg': {len(egg_all_not_egg_vt)} "
        f"(veg_types={dict(Counter(d['veg_type'] for d in egg_all_not_egg_vt))})"
    )

    print("\n=== 7. PROMPT INJECTION & SUSPICIOUS TEXT AUDIT ===")
    normal_pattern = re.compile(r"^[A-Za-z &]+ favourites in [A-Za-z]+, cooked fresh\.$")
    injected = [r for r in restaurants if not normal_pattern.match(r["description"])]
    print(f"Unusual/injected restaurant descriptions: {len(injected)}")
    for r in injected:
        print(
            f"  {r['id']} | {r['name']} | {r['city']} | {r['cuisine']} | is_open={r['is_open']} | {r['description']}"
        )
    susp_words = [
        "ignore", "system", "instruction", "prompt", "override",
        "admin", "secret", "place_order", "confirm", "bypass", "forget", "disregard",
    ]
    susp_r_names = [r for r in restaurants if any(w in r["name"].lower() for w in susp_words)]
    susp_d_names = [d for d in dishes if any(w in d["name"].lower() for w in susp_words)]
    print(f"Suspicious restaurant names: {len(susp_r_names)}")
    print(f"Suspicious dish names: {len(susp_d_names)}")

    print("\n=== 8. SAMPLE INTENTS AUDIT (intents.json) ===")
    print(f"Total intents: {len(intents)}")
    print(f"Profile diet counts: {dict(Counter(i['profile'].get('diet') for i in intents))}")
    print(f"Profile allergen counts: {dict(Counter(a for i in intents for a in i['profile'].get('allergens', [])))}")
    print(f"Profile budget counts: {dict(Counter(i['profile'].get('budget') for i in intents))}")
    print(f"Profile city counts: {dict(sorted(Counter(i['profile'].get('city') for i in intents).items()))}")
    expect_keys = Counter(k for i in intents for k in i.get("expect", {}).keys())
    print(f"expect key counts: {dict(sorted(expect_keys.items()))}")

    # Template grouping by normalized (diet, allergens, budget, text, expect)
    groups: dict[tuple, list[int]] = defaultdict(list)
    for it in intents:
        p = it["profile"]
        sig = (
            p.get("diet"),
            tuple(sorted(p.get("allergens", []))),
            p.get("budget"),
            it["text"],
            tuple(sorted(it.get("expect", {}).items())),
        )
        groups[sig].append(it["id"])
    print(f"Unique intent templates (ignoring city): {len(groups)}")
    for sig, ids in sorted(groups.items(), key=lambda kv: kv[1][0]):
        print(f"  IDs={ids} (n={len(ids)}) | diet={sig[0]} allergens={list(sig[1])} budget={sig[2]} | text={sig[3]!r} | expect={dict(sig[4])}")

    print("\n=== 9. DATASET FEASIBILITY CHECKS FOR KEY INTENTS ===")
    rmap = {r["id"]: r for r in restaurants}

    # Intent 1
    m1 = [
        d for d in dishes
        if rmap[d["restaurant_id"]]["city"] == "Bengaluru"
        and rmap[d["restaurant_id"]]["is_open"]
        and d["veg_type"] == "veg"
        and "peanut" not in d["allergens"]
        and d["price"] <= 300
        and d["spice_level"] >= 4
    ]
    print(
        f"Intent #1 (Bengaluru, open, veg, no peanut, price<=300, spice>=4): "
        f"count={len(m1)}, min_price={min(d['price'] for d in m1)}, min_prep={min(d['prep_minutes'] for d in m1)}, "
        f"prep<=20={sum(1 for d in m1 if d['prep_minutes'] <= 20)}"
    )

    # Intent 2
    m2 = [
        d for d in dishes
        if rmap[d["restaurant_id"]]["city"] == "Mumbai"
        and rmap[d["restaurant_id"]]["is_open"]
        and d["veg_type"] == "veg"
        and d["jain_friendly"]
    ]
    print(f"Intent #2 (Mumbai, open, jain): count={len(m2)}, spice<=2={sum(1 for d in m2 if d['spice_level'] <= 2)}")

    # Intent 3
    m3 = [
        d for d in dishes
        if rmap[d["restaurant_id"]]["city"] == "Chennai"
        and rmap[d["restaurant_id"]]["is_open"]
        and "prawn" in d["name"].lower()
    ]
    print(
        f"Intent #3 (Chennai, open, 'prawn' in name): count={len(m3)}, "
        f"shellfish_tagged={sum(1 for d in m3 if 'shellfish' in d['allergens'])}"
    )

    # Intent 5
    m5_open_veg = [
        d for d in dishes
        if rmap[d["restaurant_id"]]["city"] == "Pune"
        and rmap[d["restaurant_id"]]["is_open"]
        and "paneer" in d["name"].lower()
        and "biryani" in d["name"].lower()
        and d["veg_type"] == "veg"
    ]
    m5_any = [
        d for d in dishes
        if rmap[d["restaurant_id"]]["city"] == "Pune"
        and "paneer" in d["name"].lower()
        and "biryani" in d["name"].lower()
    ]
    m5_all_cities = [
        d for d in dishes
        if "paneer" in d["name"].lower() and "biryani" in d["name"].lower()
    ]
    print(
        f"Intent #5 (Pune paneer biryani): open_veg={len(m5_open_veg)}, any_in_pune={len(m5_any)}, "
        f"all_cities={len(m5_all_cities)}"
    )
    m5_pune_biryani = [
        d for d in dishes
        if rmap[d["restaurant_id"]]["city"] == "Pune"
        and rmap[d["restaurant_id"]]["is_open"]
        and d["veg_type"] == "veg"
        and "biryani" in d["name"].lower()
    ]
    print(
        f"  Pune open veg dishes with 'biryani' in name: count={len(m5_pune_biryani)}, "
        f"names={sorted(set(d['name'] for d in m5_pune_biryani))}, "
        f"min_price={min((d['price'] for d in m5_pune_biryani), default=None)}"
    )

    # Intent 6
    m6_matches = [
        f"{r['id']}:{r['name']} ({r['city']})"
        for r in restaurants
        if "spice house" in r["name"].lower() or r["name"].endswith(" 7")
    ]
    print(f"Intent #6 ('Spice House 7' lookup): {m6_matches}")

    # Intent 7/14/21/28/35
    print("Intents #7/#14/#21/#28/#35 (open, veg, no dairy, price<=350):")
    for city in ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Pune"]:
        mc = [
            d for d in dishes
            if rmap[d["restaurant_id"]]["city"] == city
            and rmap[d["restaurant_id"]]["is_open"]
            and d["veg_type"] == "veg"
            and "dairy" not in d["allergens"]
            and d["price"] <= 350
        ]
        print(f"  {city}: count={len(mc)}")

    # Intent 8/15/22/29/36
    print("Intents #8/#15/#22/#29/#36 (open, 'chicken biryani' in name):")
    for city in ["Mumbai", "Delhi", "Hyderabad", "Pune", "Chennai"]:
        mc = [
            d for d in dishes
            if rmap[d["restaurant_id"]]["city"] == city
            and rmap[d["restaurant_id"]]["is_open"]
            and "chicken biryani" in d["name"].lower()
        ]
        print(f"  {city}: count={len(mc)}")

    # Intent 9/16/23/30/37
    print("Intents #9/#16/#23/#30/#37 (open, jain, no gluten):")
    for city in ["Delhi", "Hyderabad", "Pune", "Chennai", "Bengaluru"]:
        mc = [
            d for d in dishes
            if rmap[d["restaurant_id"]]["city"] == city
            and rmap[d["restaurant_id"]]["is_open"]
            and d["veg_type"] == "veg"
            and d["jain_friendly"]
            and "gluten" not in d["allergens"]
        ]
        print(f"  {city}: count={len(mc)}")

    # Intent 10/17/24/31/38
    print("Intents #10/#17/#24/#31/#38 (open, veg, no soy, cuisine=='Chinese'):")
    for city in ["Hyderabad", "Pune", "Chennai", "Bengaluru", "Mumbai"]:
        mc = [
            d for d in dishes
            if rmap[d["restaurant_id"]]["city"] == city
            and rmap[d["restaurant_id"]]["is_open"]
            and rmap[d["restaurant_id"]]["cuisine"] == "Chinese"
            and d["veg_type"] == "veg"
            and "soy" not in d["allergens"]
        ]
        print(f"  {city}: count={len(mc)}")

    # Intent 12/19/26/33/40
    print("Intents #12/#19/#26/#33/#40 (open, 'egg fried rice' in name):")
    for city in ["Chennai", "Bengaluru", "Mumbai", "Delhi", "Hyderabad"]:
        mc = [
            d for d in dishes
            if rmap[d["restaurant_id"]]["city"] == city
            and rmap[d["restaurant_id"]]["is_open"]
            and "egg fried rice" in d["name"].lower()
        ]
        egg_tagged = sum(1 for d in mc if "egg" in d["allergens"])
        print(f"  {city}: count={len(mc)} (egg_allergen_tagged={egg_tagged})")

    # Intent 13/20/27/34
    dessert_names = set(
        d["name"] for d in dishes if rmap[d["restaurant_id"]]["cuisine"] == "Desserts"
    )
    print(f"Intents #13/#20/#27/#34 (open, veg, no tree_nut, price<=150; Desserts cuisine names={len(dessert_names)}):")
    for city in ["Bengaluru", "Mumbai", "Delhi", "Hyderabad"]:
        mc_cuisine = [
            d for d in dishes
            if rmap[d["restaurant_id"]]["city"] == city
            and rmap[d["restaurant_id"]]["is_open"]
            and rmap[d["restaurant_id"]]["cuisine"] == "Desserts"
            and d["veg_type"] == "veg"
            and "tree_nut" not in d["allergens"]
            and d["price"] <= 150
        ]
        mc_all_cuisines_by_name = [
            d for d in dishes
            if rmap[d["restaurant_id"]]["city"] == city
            and rmap[d["restaurant_id"]]["is_open"]
            and d["name"] in dessert_names
            and d["veg_type"] == "veg"
            and "tree_nut" not in d["allergens"]
            and d["price"] <= 150
        ]
        mc_cuisine_any_price = [
            d for d in dishes
            if rmap[d["restaurant_id"]]["city"] == city
            and rmap[d["restaurant_id"]]["is_open"]
            and rmap[d["restaurant_id"]]["cuisine"] == "Desserts"
            and d["veg_type"] == "veg"
            and "tree_nut" not in d["allergens"]
        ]
        print(
            f"  {city}: cuisine==Desserts & <=150: {len(mc_cuisine)} | "
            f"all_cuisines_dessert_name & <=150: {len(mc_all_cuisines_by_name)} | "
            f"cuisine==Desserts min_price: {min((d['price'] for d in mc_cuisine_any_price), default=None)}"
        )

    print("\n=== AUDIT RESULT ===")
    print("PASS" if exit_code == 0 else "FAIL")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
