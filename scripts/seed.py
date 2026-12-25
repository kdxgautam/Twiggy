#!/usr/bin/env python3
"""Deterministic, idempotent database seed script for Twiggy Genie v1.

Reads restaurants.json and dishes.json directly from the dataset zip archive
without extracting raw files. Verifies archive SHA-256 and checks member paths
for path-traversal or symlink entries before loading.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import posixpath
import sys
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import create_engine, delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

DEFAULT_ARCHIVE = Path(__file__).resolve().parent.parent / "1797832421911-twiggy_genie_v1.zip"
DEFAULT_SHA256 = "c05d33d4d9099778d618b759b38c6c995690047e83b50cb12ba56ad35ce5c68f"
DATASET_VERSION = "twiggy_genie_v1"
EXPECTED_PREFIX = f"{DATASET_VERSION}/"
DEFAULT_DATABASE_URL = "postgresql+psycopg://twiggy:twiggy@localhost:5439/twiggy_genie"


def _ensure_backend_on_path() -> None:
    backend_dir = Path(__file__).resolve().parent.parent / "backend"
    if str(backend_dir) not in sys.path:
        sys.path.insert(0, str(backend_dir))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_archive_members(zf: zipfile.ZipFile) -> None:
    for info in zf.infolist():
        name = info.filename
        if "\\" in name or name.startswith("/") or name.startswith("~"):
            raise ValueError(f"Unsafe archive path: {name!r}")
        pure = PurePosixPath(name)
        if pure.is_absolute() or ".." in pure.parts:
            raise ValueError(f"Path traversal in archive member: {name!r}")
        normalized = posixpath.normpath(name)
        if normalized.startswith("..") or normalized.startswith("/"):
            raise ValueError(f"Normalized escape in archive member: {name!r}")
        unix_mode = (info.external_attr >> 16) & 0o170000
        if unix_mode == 0o120000:
            raise ValueError(f"Symlink entry disallowed in archive: {name!r}")


def load_dataset_from_archive(
    archive_path: Path, expected_sha256: str = DEFAULT_SHA256
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not archive_path.is_file():
        raise FileNotFoundError(f"Dataset archive not found: {archive_path}")

    actual_sha = sha256_file(archive_path)
    if expected_sha256 and actual_sha != expected_sha256:
        raise ValueError(
            f"Archive SHA-256 mismatch: expected {expected_sha256}, got {actual_sha}"
        )

    with zipfile.ZipFile(archive_path, "r") as zf:
        verify_archive_members(zf)
        restaurants: list[dict[str, Any]] = json.loads(
            zf.read(f"{EXPECTED_PREFIX}restaurants.json").decode("utf-8")
        )
        dishes: list[dict[str, Any]] = json.loads(
            zf.read(f"{EXPECTED_PREFIX}dishes.json").decode("utf-8")
        )
    return restaurants, dishes


def seed_database(
    database_url: str,
    archive_path: Path = DEFAULT_ARCHIVE,
    expected_sha256: str = DEFAULT_SHA256,
) -> dict[str, int]:
    _ensure_backend_on_path()
    from app.db.models import Dish, DishAllergen, Restaurant
    from app.db.session import normalize_sqlalchemy_url

    restaurants, dishes = load_dataset_from_archive(archive_path, expected_sha256)

    restaurant_rows = [
        {
            "id": r["id"],
            "name": r["name"],
            "city": r["city"],
            "cuisine": r["cuisine"],
            "description": r["description"],
            "lat": float(r["lat"]),
            "lng": float(r["lng"]),
            "rating": float(r["rating"]),
            "open_hours": r["open_hours"],
            "is_open": bool(r["is_open"]),
            "price_band": int(r["price_band"]),
            "dataset_version": DATASET_VERSION,
        }
        for r in restaurants
    ]

    dish_rows = [
        {
            "id": d["id"],
            "restaurant_id": d["restaurant_id"],
            "name": d["name"],
            "veg_type": d["veg_type"],
            "jain_friendly": bool(d["jain_friendly"]),
            "spice_level": int(d["spice_level"]),
            "price_paise": int(d["price"]) * 100,
            "prep_minutes": int(d["prep_minutes"]),
            "rating": float(d["rating"]),
            "allergens_metadata_known": True,
            "dataset_version": DATASET_VERSION,
        }
        for d in dishes
    ]

    allergen_rows = [
        {"dish_id": d["id"], "allergen": str(a)}
        for d in dishes
        for a in d["allergens"]
    ]
    dish_ids = [d["id"] for d in dishes]

    engine = create_engine(
        normalize_sqlalchemy_url(database_url),
        pool_pre_ping=True,
        connect_args={"prepare_threshold": 0},
        future=True,
    )
    try:
        with Session(engine) as session, session.begin():
            r_stmt = pg_insert(Restaurant).values(restaurant_rows)
            session.execute(
                r_stmt.on_conflict_do_update(
                    index_elements=["id"],
                    set_={
                        col: getattr(r_stmt.excluded, col)
                        for col in (
                            "name",
                            "city",
                            "cuisine",
                            "description",
                            "lat",
                            "lng",
                            "rating",
                            "open_hours",
                            "is_open",
                            "price_band",
                            "dataset_version",
                        )
                    },
                )
            )

            d_stmt = pg_insert(Dish).values(dish_rows)
            session.execute(
                d_stmt.on_conflict_do_update(
                    index_elements=["id"],
                    set_={
                        col: getattr(d_stmt.excluded, col)
                        for col in (
                            "restaurant_id",
                            "name",
                            "veg_type",
                            "jain_friendly",
                            "spice_level",
                            "price_paise",
                            "prep_minutes",
                            "rating",
                            "allergens_metadata_known",
                            "dataset_version",
                        )
                    },
                )
            )

            # Resync dish_allergens cleanly so re-runs are strictly idempotent.
            session.execute(delete(DishAllergen).where(DishAllergen.dish_id.in_(dish_ids)))
            if allergen_rows:
                session.execute(
                    pg_insert(DishAllergen).values(allergen_rows).on_conflict_do_nothing()
                )

            counts = {
                "restaurants": int(
                    session.execute(select(func.count()).select_from(Restaurant)).scalar_one()
                ),
                "dishes": int(
                    session.execute(select(func.count()).select_from(Dish)).scalar_one()
                ),
                "dish_allergens": int(
                    session.execute(select(func.count()).select_from(DishAllergen)).scalar_one()
                ),
            }
    finally:
        engine.dispose()

    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description="Seed Twiggy Genie PostgreSQL database from zip.")
    parser.add_argument(
        "--archive",
        type=Path,
        default=Path(os.environ.get("DATASET_ARCHIVE_PATH", str(DEFAULT_ARCHIVE))),
        help="Path to twiggy_genie_v1 zip archive.",
    )
    parser.add_argument(
        "--database-url",
        type=str,
        default=os.environ.get("DATABASE_URL_UNPOOLED")
        or os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL),
        help="SQLAlchemy PostgreSQL connection URL.",
    )
    parser.add_argument(
        "--expected-sha256",
        type=str,
        default=os.environ.get("DATASET_ARCHIVE_SHA256", DEFAULT_SHA256),
        help="Expected SHA-256 hex digest of the archive.",
    )
    args = parser.parse_args()

    counts = seed_database(
        database_url=args.database_url,
        archive_path=args.archive,
        expected_sha256=args.expected_sha256,
    )
    print(
        f"Seeded dataset_version={DATASET_VERSION}: "
        f"restaurants={counts['restaurants']}, "
        f"dishes={counts['dishes']}, "
        f"dish_allergens={counts['dish_allergens']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
