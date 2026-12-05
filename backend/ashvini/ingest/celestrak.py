
"""CelesTrak general perturbations data.

Satellite data is cached locally and reused for two hours.
If CelesTrak is temporarily unavailable, an older cached catalogue
is used whenever one exists.
"""

import json
import logging
import time
from collections.abc import Iterable
from pathlib import Path

import httpx

from ..orbits.elements import OrbitRecord, from_omm

log = logging.getLogger(__name__)

GP_URL = "https://celestrak.org/NORAD/elements/gp.php"
USER_AGENT = "Ashvini/0.1 (+https://github.com/JiteshJain123/Ashvini)"
CACHE_SECONDS = 2 * 3600


def cache_path(cache_dir: Path, group: str) -> Path:
    return cache_dir / f"celestrak-{group}.json"


def read_cache(path: Path, max_age_s: float) -> list[dict] | None:
    if not path.exists():
        return None

    if time.time() - path.stat().st_mtime > max_age_s:
        return None

    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, list) else None
    except (json.JSONDecodeError, OSError):
        log.warning("Invalid CelesTrak cache: %s", path)
        return None


def download_group(client: httpx.Client, group: str) -> list[dict]:
    log.info("Downloading CelesTrak group: %s", group)

    resp = client.get(
        GP_URL,
        params={"GROUP": group, "FORMAT": "json"},
    )

    if resp.status_code != 200:
        log.error("CELESTRAK STATUS: %s", resp.status_code)
        log.error("CELESTRAK RESPONSE: %s", resp.text[:2000])

    resp.raise_for_status()

    if not resp.text.lstrip().startswith("["):
        raise ValueError(
            f"CelesTrak returned unexpected data for {group}: "
            f"{resp.text[:200]}"
        )

    return resp.json()


def fetch_group(
    client: httpx.Client,
    group: str,
    cache_dir: Path,
) -> list[dict]:

    path = cache_path(cache_dir, group)

    # 1. Use fresh cached data.
    cached = read_cache(path, CACHE_SECONDS)

    if cached is not None:
        log.info("Using fresh CelesTrak cache for %s", group)
        return cached

    # 2. Try downloading fresh data.
    try:
        rows = download_group(client, group)

        # Save downloaded data.
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = path.with_suffix(".tmp")
        temp_path.write_text(json.dumps(rows))
        temp_path.replace(path)

        log.info("Saved CelesTrak cache for %s", group)
        return rows

    except (httpx.HTTPError, ValueError) as exc:

        log.warning(
            "CelesTrak download failed for %s: %s",
            group,
            exc,
        )

        # 3. Fall back to older cache.
        stale = read_cache(path, float("inf"))

        if stale is not None:
            log.warning(
                "Using stale cached satellite data for %s",
                group,
            )
            return stale

        # No cache available: fail clearly.
        raise RuntimeError(
            f"CelesTrak failed for group {group!r} "
            "and no cached catalogue is available."
        ) from exc


def records_from_rows(
    rows: Iterable[dict],
    source: str = "celestrak",
) -> list[OrbitRecord]:

    records = []

    for row in rows:
        try:
            records.append(from_omm(row, source))
        except (KeyError, ValueError) as exc:
            log.warning(
                "Skipping malformed GP record %s: %s",
                row.get("NORAD_CAT_ID"),
                exc,
            )

    return records


def newest_per_object(
    records: Iterable[OrbitRecord],
) -> list[OrbitRecord]:

    best: dict[int, OrbitRecord] = {}

    for rec in records:
        old = best.get(rec.norad_id)

        if (
            old is None
            or rec.satrec.jdsatepoch + rec.satrec.jdsatepochF
            > old.satrec.jdsatepoch + old.satrec.jdsatepochF
        ):
            best[rec.norad_id] = rec

    return list(best.values())


def fetch_catalogue(
    groups: list[str],
    cache_dir: Path,
    client: httpx.Client | None = None,
) -> list[OrbitRecord]:

    cache_dir.mkdir(parents=True, exist_ok=True)

    own_client = client is None

    client = client or httpx.Client(
        timeout=60,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
        follow_redirects=True,
    )

    try:
        records = []

        for group in groups:
            rows = fetch_group(client, group, cache_dir)
            records.extend(records_from_rows(rows))

        return newest_per_object(records)

    finally:
        if own_client:
            client.close()
