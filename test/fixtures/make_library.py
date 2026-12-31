"""Synthetic photo libraries for the ordering tests and HIT runs.

``two_year_library`` spans two years of family events with known folder names
and taken times — the fixture the freshness and long-run coverage assertions
need. Deterministic: no randomness, fixed dates relative to a fixed ``now``.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from epiframe.photos.model import Photo

# (event folder, days before ``now`` of the first photo, photo count)
EVENTS: tuple[tuple[str, int, int], ...] = (
    ("wedding_2026", 3, 12),
    ("italy_2025", 200, 15),
    ("christmas_2025", 360, 10),
    ("prague_2025", 420, 8),
    ("birthday_2025", 500, 4),
    ("summer_2025", 540, 14),
    ("easter_2025", 620, 6),
    ("carnival_2025", 700, 5),
    ("newyear_2025", 720, 7),
    ("vintage_2024", 900, 9),
)

NOW = datetime(2026, 12, 25, 12, 0)


def two_year_library(now: datetime = NOW) -> list[Photo]:
    """90 photos across ten events spanning two years, chronological inside."""
    photos: list[Photo] = []
    for name, days_ago, count in EVENTS:
        start = now - timedelta(days=days_ago)
        for index in range(count):
            photos.append(
                Photo(
                    f"{name}/img_{index:03d}.jpg",
                    "Local",
                    start + timedelta(minutes=7 * index),
                )
            )
    return photos
