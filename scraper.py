import hashlib
import json
import os
import re
import time
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

QUEUE_FILE = "queue.json"
CURRENT_JOB_FILE = "current_job.json"
HISTORY_FILE = "posted_history.json"

AKAKCE_BROSURLER_URL = "https://www.akakce.com/brosurler/"
REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8",
}


def load_json_list(path):
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def load_json_dict(path):
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def make_job_fingerprint(job):
    if not isinstance(job, dict):
        return ""
    url = (job.get("url") or "").strip().lower()
    title = (job.get("title") or "").strip().lower()
    images = job.get("images") or []
    first_img = str(images[0]).strip().lower() if images else ""
    raw_key = f"{url}|{title}|{first_img}"
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def fetch_html(url, timeout=25):
    resp = requests.get(url, headers=REQUEST_HEADERS, timeout=timeout)
    resp.raise_for_status()
    resp.encoding = resp.apparent_encoding or "utf-8"
    return resp.text


def filter_brochure_images(image_urls):
    cleaned = []
    seen = set()
    for raw_url in image_urls:
        if not raw_url:
            continue
        u = raw_url.strip()
        if u.startswith("//"):
            u = "https:" + u
        if not u.startswith(("http://", "https://")):
            continue
        if re.search(r"/\d+x\d+\.(jpg|jpeg|png|webp)$", u, re.IGNORECASE):
            continue
        if u not in seen:
            seen.add(u)
            cleaned.append(u)
    return cleaned


def parse_brochure_detail(detail_url, fallback_title=""):
    html = fetch_html(detail_url)
    soup = BeautifulSoup(html, "html.parser")

    title_el = soup.find("h1")
    title = title_el.get_text(" ", strip=True) if title_el else fallback_title

    page_text = soup.get_text(" ", strip=True)
    duration_match = re.search(
        r"(\d{1,2}\s+[A-Za-zçğıöşüÇĞİÖŞÜ]+\s*[-–]\s*\d{1,2}\s+[A-Za-zçğıöşüÇĞİÖŞÜ]+(?:\s+\d{4})?)",
        page_text,
    )
    duration = duration_match.group(1).strip() if duration_match else ""

    raw_images = []
    for img in soup.find_all("img"):
        src = (
            img.get("data-src")
            or img.get("data-original")
            or img.get("src")
            or ""
        ).strip()
        if src:
            raw_images.append(urljoin(detail_url, src))

    images = filter_brochure_images(raw_images)
    return {
        "url": detail_url,
        "title": title or "Aktüel Broşür",
        "duration": duration,
        "images": images,
    }


def fetch_candidate_brochures(limit=5):
    html = fetch_html(AKAKCE_BROSURLER_URL)
    soup = BeautifulSoup(html, "html.parser")

    candidates = []
    seen_urls = set()
    for a in soup.find_all("a", href=True):
        href = urljoin(AKAKCE_BROSURLER_URL, a["href"].strip())
        if "/brosurler/" not in href or href.rstrip("/").endswith("/brosurler"):
            continue
        if href in seen_urls:
            continue
        seen_urls.add(href)
        link_text = a.get_text(" ", strip=True)
        candidates.append((href, link_text))
        if len(candidates) >= limit:
            break

    results = []
    for href, link_text in candidates:
        try:
            job = parse_brochure_detail(href, fallback_title=link_text)
            if job["images"]:
                results.append(job)
            time.sleep(1)
        except Exception as exc:
            print(f"[AVCI] Detay okunamadı ({href}): {exc}")
    return results


def run_scraper():
    history = load_json_list(HISTORY_FILE)
    posted_fps = {
        item.get("fingerprint")
        for item in history
        if isinstance(item, dict) and item.get("fingerprint")
    }

    queue = load_json_list(QUEUE_FILE)
    current_job = load_json_dict(CURRENT_JOB_FILE)

    known_fps = set(posted_fps)
    if current_job:
        cfp = make_job_fingerprint(current_job)
        if cfp:
            known_fps.add(cfp)
    for q_item in queue:
        qfp = make_job_fingerprint(q_item)
        if qfp:
            known_fps.add(qfp)

    try:
        found_jobs = fetch_candidate_brochures(limit=5)
    except Exception as exc:
        print(f"[AVCI] Liste sayfası alınamadı: {exc}")
        return

    added_count = 0
    for job in found_jobs:
        fp = make_job_fingerprint(job)
        if not fp or fp in known_fps:
            continue
        known_fps.add(fp)
        if not current_job and added_count == 0:
            current_job = job
            save_json(CURRENT_JOB_FILE, current_job)
            print(f"[AVCI] Aktif iş ayarlandı: {job['title']}")
        else:
            queue.append(job)
            added_count += 1
            print(f"[AVCI] Kuyruğa eklendi: {job['title']}")

    if added_count > 0 or not os.path.exists(QUEUE_FILE):
        save_json(QUEUE_FILE, queue)

    print(f"[AVCI] Tarama tamamlandı. Yeni eklenen iş sayısı: {added_count}")


if __name__ == "__main__":
    run_scraper()
