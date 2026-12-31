from __future__ import annotations

import html
import io
import json
import os
import re
import sys
from datetime import datetime
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageDraw, ImageFont

CURRENT_JOB_FILE = "current_job.json"
QUEUE_FILE = "queue.json"
OUTPUT_DIR = "output_media"
CUSTOM_LOGO_PATH = "logo.png"

POST_SIZE = (1080, 1350)
STORY_SIZE = (1080, 1920)
MAX_STORY_PAGES = 5
BG_COLOR = (255, 255, 255)

MIN_BROCHURE_SIDE = 230
MAX_CANDIDATES_TO_TRY = 250
MAX_PAGES_TO_DOWNLOAD = 10
MIN_PAGES_FOR_PUBLISH = 4

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
}

BAD_TOKENS = (
    "sprite",
    "icon",
    "logo",
    "avatar",
    "banner-ad",
    "favicon",
    "preloader",
    "/firma/",
)
IMG_EXT_RE = re.compile(r"^(https?://.+?\.(?:jpe?g|png|webp))", re.IGNORECASE)


def write_json_atomic(path: str, payload: object) -> None:
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp_path, path)


def read_json_safe(path: str, default: object) -> object:
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as exc:
        print(f"[TASARIM] JSON okunamadı ({path}): {exc}")
        return default


def advance_queue_on_empty_job(failed_url: str) -> None:
    """Boş/düşük çözünürlüklü broşürde takılı kalmamak için kuyruğu ilerletir."""
    queue = read_json_safe(QUEUE_FILE, None)
    now_iso = datetime.now().isoformat(timespec="seconds")
    norm_failed = (failed_url or "").strip().rstrip("/").lower()

    if isinstance(queue, dict) and isinstance(queue.get("urls"), list):
        urls = [u for u in queue["urls"] if str(u).strip().rstrip("/").lower() != norm_failed]
        if urls:
            next_url = urls.pop(0)
            queue["urls"] = urls
            write_json_atomic(QUEUE_FILE, queue)
            write_json_atomic(CURRENT_JOB_FILE, {"url": next_url, "selected_at": now_iso})
            print(f"[TASARIM] Kuyruk ilerletildi -> yeni iş: {next_url}")
            return
    elif isinstance(queue, list) and queue:
        filtered = []
        for item in queue:
            u = item.get("url", "") if isinstance(item, dict) else str(item)
            if u.strip().rstrip("/").lower() != norm_failed:
                filtered.append(item)
        if filtered:
            next_job = filtered.pop(0)
            write_json_atomic(QUEUE_FILE, filtered)
            if isinstance(next_job, dict):
                next_job.setdefault("selected_at", now_iso)
                write_json_atomic(CURRENT_JOB_FILE, next_job)
                print(f"[TASARIM] Kuyruk ilerletildi -> yeni iş: {next_job.get('url', '')}")
            else:
                write_json_atomic(CURRENT_JOB_FILE, {"url": str(next_job), "selected_at": now_iso})
                print(f"[TASARIM] Kuyruk ilerletildi -> yeni iş: {next_job}")
            return

    print("[TASARIM] Kuyrukta ilerletilecek başka broşür bulunamadı.")


def fix_mojibake(text: str) -> str:
    if not text:
        return ""
    cleaned = str(text).strip()
    if any(ch in cleaned for ch in ("Ã", "Ä", "Å", "Â")):
        try:
            candidate = cleaned.encode("latin-1").decode("utf-8")
            if candidate:
                cleaned = candidate
        except Exception:
            pass
    return re.sub(r"\s+", " ", cleaned).strip()


def clean_image_url(raw: str, page_url: str) -> str:
    if not raw:
        return ""
    s = html.unescape(str(raw)).replace("\\/", "/").strip()
    if s.startswith("//"):
        s = "https:" + s
    u = urljoin(page_url, s).split("?", 1)[0]
    m = IMG_EXT_RE.match(u)
    return m.group(1) if m else u


def is_candidate_brochure_url(url: str) -> bool:
    low = url.lower()
    if not low.startswith(("http://", "https://")):
        return False
    if any(bad in low for bad in BAD_TOKENS):
        return False
    if any(ch in low for ch in ('"', "{", "}", "&quot;")):
        return False
    return bool(re.search(r"\.(?:jpe?g|png|webp)(?:$|[?#])", low))


def rank_brochure_candidates(urls: list[str]) -> list[str]:
    """Broşür klasöründeki tam boy ve sayfa sıralı görselleri öne alır."""

    def score(u: str) -> tuple[int, int, str]:
        low = u.lower()
        is_brosur = 0 if "/brosur/" in low else 1
        is_thumb = (
            1
            if any(k in low for k in ("thumb", "small", "236", "mini", "_s."))
            else 0
        )
        m = re.search(r"_(\d+)\.(?:jpe?g|png|webp)(?:$|[?#])", low)
        page_no = int(m.group(1)) if m else 9999
        return (is_brosur, is_thumb, f"{page_no:04d}_{low}")

    return sorted(dict.fromkeys(urls), key=score)


def extract_page_images_and_title(page_url: str) -> tuple[str, list[str]]:
    try:
        resp = requests.get(
            page_url,
            headers={**HEADERS, "Referer": page_url},
            timeout=25,
        )
        resp.raise_for_status()
        if not resp.encoding or resp.encoding.lower() in ("iso-8859-1", "latin-1"):
            resp.encoding = resp.apparent_encoding or "utf-8"
    except Exception as exc:
        print(f"[UYARI] Broşür sayfası açılamadı ({page_url}): {exc}")
        return "", []

    soup = BeautifulSoup(resp.text, "html.parser")
    og_title = soup.find("meta", property="og:title")
    page_title = (og_title.get("content") if og_title else "") or (
        soup.title.string if (soup.title and soup.title.string) else ""
    )

    candidates: list[str] = []
    seen: set[str] = set()

    def add_url(raw: str) -> None:
        u = clean_image_url(raw, page_url)
        if u and u not in seen and is_candidate_brochure_url(u):
            seen.add(u)
            candidates.append(u)

    for img in soup.find_all("img"):
        for attr in ("data-src", "data-lazy", "data-original", "src"):
            val = img.get(attr)
            if val and not str(val).startswith("data:"):
                add_url(str(val))
        srcset = img.get("srcset") or img.get("data-srcset")
        if srcset:
            for part in str(srcset).split(","):
                token = part.strip().split(" ")[0]
                if token:
                    add_url(token)

    unescaped = html.unescape(resp.text).replace("\\/", "/")
    for match in re.findall(
        r"https?://[^\"'\s<>\\]+\.(?:jpe?g|png|webp)",
        unescaped,
        re.IGNORECASE,
    ):
        add_url(match)

    ordered = rank_brochure_candidates(candidates)
    print(f"[TASARIM] Adaylar -> raw: {len(candidates)} | ordered: {len(ordered)}")
    return fix_mojibake(page_title), ordered


def dhash(img: Image.Image, hash_size: int = 8) -> int:
    gray = img.convert("L").resize((hash_size + 1, hash_size), Image.Resampling.LANCZOS)
    px = list(gray.getdata())
    bits = []
    for r in range(hash_size):
        row = px[r * (hash_size + 1) : (r + 1) * (hash_size + 1)]
        bits.extend(1 if row[c] > row[c + 1] else 0 for c in range(hash_size))
    return int("".join(str(b) for b in bits), 2)


def is_duplicate_dhash(img: Image.Image, seen_hashes: list[int], max_dist: int = 1) -> bool:
    h = dhash(img)
    for prev in seen_hashes:
        if (h ^ prev).bit_count() <= max_dist:
            return True
    seen_hashes.append(h)
    return False


def download_image(url: str, referer: str) -> Image.Image:
    resp = requests.get(url, headers={**HEADERS, "Referer": referer}, timeout=20)
    ctype = resp.headers.get("Content-Type", "")
    if resp.status_code != 200 or not resp.content or "text/html" in ctype.lower():
        raise RuntimeError(f"HTTP {resp.status_code} ({ctype}) len={len(resp.content)}")
    img = Image.open(io.BytesIO(resp.content)).convert("RGB")
    if img.width < MIN_BROCHURE_SIDE or img.height < MIN_BROCHURE_SIDE:
        raise ValueError(f"Düşük çözünürlük ({img.width}x{img.height})")
    return img


def get_font(size: int, bold: bool = False):
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
        if bold
        else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "arialbd.ttf" if bold else "arial.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def draw_corner_brand_badge(canvas: Image.Image, is_story: bool = False) -> None:
    w, h = canvas.size
    if os.path.exists(CUSTOM_LOGO_PATH):
        try:
            logo = Image.open(CUSTOM_LOGO_PATH).convert("RGBA")
            max_w, max_h = (165, 90) if is_story else (145, 80)
            ratio = min(max_w / logo.width, max_h / logo.height)
            logo = logo.resize(
                (max(1, int(logo.width * ratio)), max(1, int(logo.height * ratio))),
                Image.Resampling.LANCZOS,
            )
            pad_x, pad_y = 12, (20 if is_story else 12)
            overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
            overlay.paste(
                logo,
                (max(0, w - logo.width - pad_x), max(0, h - logo.height - pad_y)),
                logo,
            )
            merged = Image.alpha_composite(canvas.convert("RGBA"), overlay)
            canvas.paste(merged.convert("RGB"), (0, 0))
            return
        except Exception as exc:
            print(f"[UYARI] Logo yüklenemedi: {exc}")

    overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    font = get_font(22 if is_story else 20, bold=True)
    label = "Aktüel"
    bbox = odraw.textbbox((0, 0), label, font=font)
    px, py = 16, 9
    box_w = (bbox[2] - bbox[0]) + px * 2
    box_h = (bbox[3] - bbox[1]) + py * 2
    x1, y1 = w - 12 - box_w, h - (20 if is_story else 12) - box_h
    odraw.rounded_rectangle(
        [x1, y1, x1 + box_w, y1 + box_h],
        radius=14,
        fill=(15, 23, 42, 215),
    )
    odraw.text((x1 + px, y1 + py - 2), label, font=font, fill=(255, 255, 255, 245))
    merged = Image.alpha_composite(canvas.convert("RGBA"), overlay)
    canvas.paste(merged.convert("RGB"), (0, 0))


def compose_clean_canvas(
    brochure_img: Image.Image,
    size: tuple[int, int],
    is_story: bool = False,
) -> Image.Image:
    w, h = size
    canvas = Image.new("RGB", (w, h), BG_COLOR)
    ratio = min(w / brochure_img.width, h / brochure_img.height)
    fitted = brochure_img.resize(
        (max(1, int(brochure_img.width * ratio)), max(1, int(brochure_img.height * ratio))),
        Image.Resampling.LANCZOS,
    )
    canvas.paste(fitted, ((w - fitted.width) // 2, (h - fitted.height) // 2))
    draw_corner_brand_badge(canvas, is_story=is_story)
    return canvas


def run_design_factory() -> None:
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    for fname in os.listdir(OUTPUT_DIR):
        fpath = os.path.join(OUTPUT_DIR, fname)
        if os.path.isfile(fpath):
            os.remove(fpath)

    manifest_path = os.path.join(OUTPUT_DIR, "manifest.json")

    if not os.path.exists(CURRENT_JOB_FILE):
        print("[TASARIM] current_job.json bulunamadı; manifest empty yazıldı.")
        write_json_atomic(
            manifest_path,
            {
                "status": "empty",
                "title": "",
                "url": "",
                "posts": [],
                "stories": [],
                "story": "",
            },
        )
        sys.exit(0)

    job = read_json_safe(CURRENT_JOB_FILE, {})
    if not isinstance(job, dict):
        job = {}

    page_url = (job.get("url") or "").strip()
    title, candidates = extract_page_images_and_title(page_url) if page_url else ("", [])

    downloaded: list[Image.Image] = []
    seen_hashes: list[int] = []
    skipped_low_res = 0
    skipped_dup = 0
    skipped_err = 0

    for img_url in candidates[:MAX_CANDIDATES_TO_TRY]:
        try:
            img = download_image(img_url, page_url)
            if is_duplicate_dhash(img, seen_hashes, max_dist=1):
                skipped_dup += 1
                continue
            downloaded.append(img)
            if len(downloaded) >= MAX_PAGES_TO_DOWNLOAD:
                break
        except ValueError as exc:
            skipped_low_res += 1
            print(f"[UYARI] Düşük çözünürlük ({img_url}): {exc}")
        except Exception as exc:
            skipped_err += 1
            print(f"[UYARI] Görsel atlandı ({img_url}): {exc}")

    print(
        f"[TASARIM] İndirilen: {len(downloaded)} | "
        f"Düşük çözünürlük: {skipped_low_res} | "
        f"Mükerrer: {skipped_dup} | Hata: {skipped_err}"
    )

    if not downloaded:
        write_json_atomic(
            manifest_path,
            {
                "status": "empty",
                "title": title or job.get("slug", ""),
                "url": page_url,
                "posts": [],
                "stories": [],
                "story": "",
            },
        )
        advance_queue_on_empty_job(page_url)
        sys.exit(0)

    post_paths = []
    for idx, img in enumerate(downloaded, start=1):
        out_path = os.path.join(OUTPUT_DIR, f"post_{idx}.jpg")
        compose_clean_canvas(img, POST_SIZE, is_story=False).save(
            out_path, "JPEG", quality=95, subsampling=0, optimize=True
        )
        post_paths.append(out_path)

    story_paths = []
    for idx, img in enumerate(downloaded[:MAX_STORY_PAGES], start=1):
        story_path = os.path.join(OUTPUT_DIR, f"story_{idx}.jpg")
        compose_clean_canvas(img, STORY_SIZE, is_story=True).save(
            story_path, "JPEG", quality=95, subsampling=0, optimize=True
        )
        story_paths.append(story_path)

    status = "ready" if len(downloaded) >= MIN_PAGES_FOR_PUBLISH else "incomplete"
    write_json_atomic(
        manifest_path,
        {
            "status": status,
            "title": title or job.get("slug", ""),
            "url": page_url,
            "posts": post_paths,
            "stories": story_paths,
            "story": story_paths[0] if story_paths else "",
        },
    )

    if status == "incomplete":
        advance_queue_on_empty_job(page_url)

    print(
        f"[TASARIM] Durum: {status} | "
        f"{len(post_paths)} post, {len(story_paths)} hikaye oluşturuldu."
    )


if __name__ == "__main__":
    run_design_factory()
