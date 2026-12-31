from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

AKAKCE_URL = "https://www.akakce.com/brosurler/"
DEFAULT_QUEUE_PATH = Path("queue.json")
DEFAULT_SEEN_PATH = Path("seen_brochures.json")
DEFAULT_HISTORY_PATH = Path("posted_history.json")
DEFAULT_JOB_PATH = Path("current_job.json")
MAX_JOB_AGE_HOURS = 12

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": "https://www.akakce.com/",
}

BROCHURE_RE = re.compile(r"/brosurler/([a-z0-9-]+)-(\d+)/?$", re.IGNORECASE)
DATE_RE = re.compile(
    r"-(\d{1,2})-(ocak|subat|mart|nisan|mayis|haziran|temmuz|agustos|eylul|ekim|kasim|aralik)-(\d{4})(?:-|$)"
)
RAW_URL_RE = re.compile(r"(?:https?://www\.akakce\.com)?/brosurler/[a-z0-9%-]+-\d+/?", re.IGNORECASE)

MONTHS = {
    "ocak": 1, "subat": 2, "mart": 3, "nisan": 4, "mayis": 5, "haziran": 6,
    "temmuz": 7, "agustos": 8, "eylul": 9, "ekim": 10, "kasim": 11, "aralik": 12,
}


def normalize_url(url: str) -> str:
    return url.strip().split("?", 1)[0].rstrip("/").lower()


def extract_brochure_date(url: str) -> datetime | None:
    clean_url = url.strip().split("?", 1)[0]
    match = BROCHURE_RE.search(clean_url)
    if not match:
        return None
    date_match = DATE_RE.search(match.group(1).lower())
    if not date_match:
        return None
    try:
        return datetime(int(date_match.group(3)), MONTHS[date_match.group(2)], int(date_match.group(1)))
    except ValueError:
        return None


def filter_recent_urls(
    urls: Iterable[str],
    max_age_days: int = 21,
    allow_future_days: int = 21,
    allow_undated: bool = True,
    reference_time: datetime | None = None,
) -> tuple[list[str], dict[str, int]]:
    now = reference_time or datetime.now()
    cutoff = now - timedelta(days=max_age_days)
    upper_bound = now + timedelta(days=allow_future_days)

    dated_by_url: dict[str, tuple[str, datetime]] = {}
    undated_by_url: dict[str, str] = {}
    stats = {"total": 0, "kept_dated": 0, "kept_undated": 0, "dropped_date": 0, "dropped_undated": 0}

    for raw_url in urls:
        url = raw_url.strip().split("?", 1)[0].rstrip("/")
        if not url:
            continue
        stats["total"] += 1
        norm = normalize_url(url)
        brochure_date = extract_brochure_date(url)

        if brochure_date is None:
            if allow_undated:
                undated_by_url.setdefault(norm, url)
            else:
                stats["dropped_undated"] += 1
            continue

        if not (cutoff <= brochure_date <= upper_bound):
            stats["dropped_date"] += 1
            continue

        dated_by_url[norm] = (url, brochure_date)

    ordered_dated = [url for url, _ in sorted(dated_by_url.values(), key=lambda item: item[1], reverse=True)]
    ordered_undated = [url for norm, url in undated_by_url.items() if norm not in dated_by_url]

    stats["kept_dated"] = len(ordered_dated)
    stats["kept_undated"] = len(ordered_undated)
    return ordered_dated + ordered_undated, stats


def load_url_list(path: Path) -> list[str]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    items = data.get("urls", []) if isinstance(data, dict) else data if isinstance(data, list) else []
    return [str(u).strip() for u in items if str(u).strip()]


def load_seen_urls(path: Path = DEFAULT_SEEN_PATH, history_path: Path = DEFAULT_HISTORY_PATH) -> set[str]:
    seen: set[str] = set()
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            items = data.get("urls", data.get("seen", [])) if isinstance(data, dict) else data if isinstance(data, list) else []
            seen.update(norm for u in items if (norm := normalize_url(str(u))))
        except Exception:
            pass
    if history_path.exists():
        try:
            history_data = json.loads(history_path.read_text(encoding="utf-8"))
            if isinstance(history_data, list):
                seen.update(
                    norm for item in history_data
                    if isinstance(item, dict) and item.get("url") and (norm := normalize_url(str(item["url"])))
                )
        except Exception:
            pass
    return seen


def fetch_akakce_urls(timeout: int = 25) -> list[str]:
    try:
        resp = requests.get(AKAKCE_URL, headers=HEADERS, timeout=timeout)
        resp.raise_for_status()
        if not resp.encoding or resp.encoding.lower() in ("iso-8859-1", "latin-1"):
            resp.encoding = resp.apparent_encoding or "utf-8"
    except Exception as exc:
        print(f"[AVCI] Canlı çekme hatası: {exc}")
        return []

    soup = BeautifulSoup(resp.text, "html.parser")
    candidates = [a["href"].strip() for a in soup.find_all("a", href=True) if "/brosurler/" in a["href"]]
    candidates.extend(RAW_URL_RE.findall(resp.text.replace("\\/", "/")))

    urls: list[str] = []
    seen_norm: set[str] = set()
    for raw in candidates:
        full_url = urljoin(AKAKCE_URL, raw).split("?", 1)[0].rstrip("/")
        norm = normalize_url(full_url)
        if norm not in seen_norm:
            seen_norm.add(norm)
            urls.append(full_url)
    return urls


def should_keep_existing_job(
    job_path: Path,
    seen_urls: set[str],
    fresh_norm_set: set[str],
    require_in_fresh: bool = False,
) -> bool:
    if not job_path.exists():
        return False
    try:
        data = json.loads(job_path.read_text(encoding="utf-8"))
    except Exception:
        return False
    if not isinstance(data, dict):
        return False

    existing_url = normalize_url(str(data.get("url") or ""))
    if not existing_url or existing_url in seen_urls:
        return False
    if require_in_fresh and existing_url not in fresh_norm_set:
        return False

    selected_at = data.get("selected_at")
    if selected_at:
        try:
            age = datetime.now() - datetime.fromisoformat(str(selected_at))
            if age > timedelta(hours=MAX_JOB_AGE_HOURS):
                return False
        except Exception:
            pass
    return True


def write_current_job(urls: list[str], seen_urls: set[str], job_path: Path = DEFAULT_JOB_PATH) -> None:
    if not urls:
        return
    fresh_norm_set = {normalize_url(u) for u in urls}
    if should_keep_existing_job(job_path, seen_urls, fresh_norm_set, require_in_fresh=False):
        print("[AVCI] Mevcut current_job.json henüz paylaşılmamış, korundu.")
        return

    next_url = urls[0]
    match = BROCHURE_RE.search(next_url)
    slug = match.group(1) if match else next_url.rstrip("/").split("/")[-1]
    brochure_id = match.group(2) if match else ""
    dt = extract_brochure_date(next_url)

    job_payload = {
        "url": next_url,
        "slug": slug,
        "brochure_id": brochure_id,
        "date": dt.strftime("%Y-%m-%d") if dt else None,
        "selected_at": datetime.now().isoformat(timespec="seconds"),
    }
    job_path.write_text(json.dumps(job_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run(
    queue_path: Path = DEFAULT_QUEUE_PATH,
    output_path: Path = DEFAULT_QUEUE_PATH,
    max_age_days: int = 21,
    allow_future_days: int = 21,
    allow_undated: bool = True,
    seen_path: Path = DEFAULT_SEEN_PATH,
    history_path: Path = DEFAULT_HISTORY_PATH,
    job_path: Path = DEFAULT_JOB_PATH,
) -> list[str]:
    live_urls = fetch_akakce_urls()
    source_urls = live_urls if live_urls else load_url_list(queue_path)

    recent_urls, date_stats = filter_recent_urls(
        source_urls,
        max_age_days=max_age_days,
        allow_future_days=allow_future_days,
        allow_undated=allow_undated,
    )
    seen_urls = load_seen_urls(seen_path, history_path=history_path)
    fresh_urls = [u for u in recent_urls if normalize_url(u) not in seen_urls]

    payload = {
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "source": "live" if live_urls else "queue_fallback",
        "stats": date_stats,
        "urls": fresh_urls,
    }
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    write_current_job(fresh_urls, seen_urls=seen_urls, job_path=job_path)

    print(
        f"[AVCI] Canlı: {len(live_urls)} | Güncel: {len(recent_urls)} "
        f"(tarihli:{date_stats['kept_dated']}, tarihsiz:{date_stats['kept_undated']}, "
        f"elenen:{date_stats['dropped_date']}) | Yeni kuyruk: {len(fresh_urls)}"
    )
    for item in fresh_urls[:15]:
        print(item)
    return fresh_urls


if __name__ == "__main__":
    src = Path(sys.argv[1]) if len(sys.argv) >= 2 else DEFAULT_QUEUE_PATH
    dst = Path(sys.argv[2]) if len(sys.argv) >= 3 else src
    days = int(sys.argv[3]) if len(sys.argv) >= 4 else 21
    run(queue_path=src, output_path=dst, max_age_days=days, allow_future_days=days)
