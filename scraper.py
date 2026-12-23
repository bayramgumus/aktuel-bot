import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable

BROCHURE_RE = re.compile(r"/brosurler/([a-z0-9-]+)-(\d+)/?$")
DATE_RE = re.compile(
    r"-(\d{1,2})-(ocak|subat|mart|nisan|mayis|haziran|temmuz|agustos|eylul|ekim|kasim|aralik)-(\d{4})-"
)

MONTHS = {
    "ocak": 1,
    "subat": 2,
    "mart": 3,
    "nisan": 4,
    "mayis": 5,
    "haziran": 6,
    "temmuz": 7,
    "agustos": 8,
    "eylul": 9,
    "ekim": 10,
    "kasim": 11,
    "aralik": 12,
}


def extract_brochure_date(url: str) -> datetime | None:
    """URL'deki broşür ID'sini ve tarih bilgisini doğrular."""
    clean_url = url.strip().split("?", 1)[0]
    match = BROCHURE_RE.search(clean_url)
    if not match:
        return None

    slug = match.group(1)
    date_match = DATE_RE.search(slug)
    if not date_match:
        return None

    day = int(date_match.group(1))
    month = MONTHS[date_match.group(2)]
    year = int(date_match.group(3))

    try:
        return datetime(year, month, day)
    except ValueError:
        return None


def filter_recent_urls(
    urls: Iterable[str],
    max_age_days: int = 10,
    allow_future_days: int = 3,
    reference_time: datetime | None = None,
) -> list[str]:
    """Tarihsiz ana sayfa linklerini ve eski broşürleri eleyip güncel olanları sıralar."""
    now = reference_time or datetime.now()
    cutoff = now - timedelta(days=max_age_days)
    upper_bound = now + timedelta(days=allow_future_days)

    latest_by_url: dict[str, datetime] = {}
    for raw_url in urls:
        url = raw_url.strip()
        if not url:
            continue
        brochure_date = extract_brochure_date(url)
        if brochure_date is None:
            continue
        if cutoff <= brochure_date <= upper_bound:
            latest_by_url[url] = brochure_date

    ordered = sorted(latest_by_url.items(), key=lambda item: item[1], reverse=True)
    return [url for url, _ in ordered]


def save_filtered_urls(
    input_json: str | Path,
    output_json: str | Path | None = None,
    max_age_days: int = 10,
) -> list[str]:
    """JSON dosyasındaki URL listesini temizleyip (isteğe bağlı) üzerine yazar."""
    input_path = Path(input_json)
    data = json.loads(input_path.read_text(encoding="utf-8"))

    raw_urls = data.get("urls", []) if isinstance(data, dict) else data
    filtered = filter_recent_urls(raw_urls, max_age_days=max_age_days)

    target_path = Path(output_json) if output_json else input_path
    payload = {"urls": filtered} if isinstance(data, dict) else filtered
    target_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return filtered


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        raise SystemExit("Kullanım: python scraper.py <urls.json> [cikti.json] [max_age_days]")

    src = sys.argv[1]
    dst = sys.argv[2] if len(sys.argv) >= 3 else None
    days = int(sys.argv[3]) if len(sys.argv) >= 4 else 10

    result = save_filtered_urls(src, dst, max_age_days=days)
    print(f"Güncel broşür sayısı: {len(result)}")
    for item in result[:15]:
        print(item)
