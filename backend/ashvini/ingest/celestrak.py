
"""CelesTrak general perturbations data.

Satellite data is downloaded in CSV format and cached locally for two hours.
If CelesTrak is temporarily unavailable, an older valid cached catalogue
is used whenever one exists.
"""

import logging
import time
from collections.abc import Iterable
from pathlib import Path

import httpx

from ..orbits.elements import OrbitRecord, parse_omm_csv

log = logging.getLogger(__name__)

GP_URL = "https://celestrak.org/NORAD/elements/gp.php"
USER_AGENT = "Ashvini/0.1 (+https://github.com/JiteshJain123/Ashvini)"
CACHE_SECONDS = 2 * 3600


def cache_path(cache_dir: Path, group: str) -> Path:
    return cache_dir / f"celestrak-{group}.csv"


def read_cache(path: Path, max_age_s: float) -> str | None:
    if not path.exists():
        return None

    if time.time() - path.stat().st_mtime > max_age_s:
        return None

    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        log.warning("Could not read CelesTrak cache: %s", path)
        return None


def download_group(client: httpx.Client, group: str) -> str:
    log.info("Downloading CelesTrak CSV group: %s", group)

    resp = client.get(
        GP_URL,
        params={"GROUP": group, "FORMAT": "csv"},
    )

    if resp.status_code != 200:
        log.error("CELESTRAK STATUS: %s", resp.status_code)
        log.error("CELESTRAK RESPONSE: %s", resp.text[:2000])

    # Do not automatically retry failed requests.
    resp.raise_for_status()

    csv_text = resp.text

    # Check that the response is valid CelesTrak CSV before caching it.
    records = parse_omm_csv(csv_text)

    if not records:
        raise ValueError(f"CelesTrak returned no records for group {group!r}")

    return csv_text


def fetch_group(
    client: httpx.Client,
    group: str,
    cache_dir: Path,
) -> list[OrbitRecord]:

    path = cache_path(cache_dir, group)

    # 1. Try fresh cache first.
    cached = read_cache(path, CACHE_SECONDS)

    if cached is not None:
        try:
            records = parse_omm_csv(cached)
            log.info("Using fresh CelesTrak cache for %s", group)
            return records
        except (ValueError, KeyError, TypeError) as exc:
            log.warning("Fresh CelesTrak cache is invalid for %s: %s", group, exc)

    # 2. Download fresh CSV data.
    try:
        csv_text = download_group(client, group)
        records = parse_omm_csv(csv_text)

        # Save only valid CSV data.
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = path.with_suffix(".tmp")
        temp_path.write_text(csv_text, encoding="utf-8")
        temp_path.replace(path)

        log.info("Saved CelesTrak CSV cache for %s", group)
        return records

    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        log.warning("CelesTrak download failed for %s: %s", group, exc)

        # 3. Try an older cached catalogue.
        stale = read_cache(path, float("inf"))

        if stale is not None:
            try:
                records = parse_omm_csv(stale)
                log.warning("Using older cached satellite data for %s", group)
                return records
            except (ValueError, KeyError, TypeError) as cache_exc:
                log.error("Older CelesTrak cache is invalid: %s", cache_exc)

        # 4. No valid cache is available.
        raise RuntimeError(
            f"CelesTrak failed for group {group!r} "
            "and no valid cached catalogue is available."
        ) from exc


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
            "Accept": "text/csv",
        },
        follow_redirects=True,
    )

    try:
        records = []

        for group in groups:
            group_records = fetch_group(client, group, cache_dir)
            records.extend(group_records)

        return newest_per_object(records)

    finally:
        if own_client:
            client.close()
