import html
import io
import json
import os
import re
import sys
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageDraw, ImageFont

CURRENT_JOB_FILE = "current_job.json"
OUTPUT_DIR = "output_media"
CUSTOM_LOGO_PATH = "logo.png"

POST_SIZE = (1080, 1350)
STORY_SIZE = (1080, 1920)
MAX_STORY_PAGES = 5
BG_COLOR = (255, 255, 255)
MIN_BROCHURE_SIDE = 400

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

KNOWN_MARKETS = [
    "a101", "bim", "sok", "şok", "migros", "carrefoursa", "tarim-kredi",
    "tarım kredi", "hakmar", "macrocenter", "metro", "gratis", "watsons",
    "rossmann", "koctas", "koçtaş", "ikea", "teknosa", "mediamarkt", "vatan",
]

BAD_TOKENS = ("sprite", "icon", "logo", "avatar", "banner-ad", "favicon", "/m/w")
IMG_EXT_RE = re.compile(r"^(https?://.+?\.(?:jpe?g|png|webp))", re.IGNORECASE)
BROCHURE_URL_RE = re.compile(
    r"https?://(?:[a-z0-9.-]*akakce[a-z0-9.-]*/(?:_bro|brochure)/[a-z0-9/_-]+\.(?:jpe?g|png|webp))",
    re.IGNORECASE,
)


def normalize_tr(text):
    t = str(text or "").lower().replace("i̇", "i").replace("İ", "i")
    return (
        t.replace("ş", "s").replace("ı", "i").replace("ç", "c")
        .replace("ğ", "g").replace("ü", "u").replace("ö", "o")
    )


def fix_mojibake(text):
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
    return cleaned


def get_font(size, bold=False):
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "arialbd.ttf" if bold else "arial.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def clean_title(raw_title):
    text = fix_mojibake(raw_title)
    text = re.sub(r"\s*\|\s*Akakçe.*$", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s*Broşürleri?$", "", text, flags=re.IGNORECASE).strip()
    return text[:70] if text else "Güncel Aktüel Broşür"


def extract_brochure_id(page_url):
    m = re.search(r"-(\d+)/?(?:[?#].*)?$", str(page_url or ""))
    return m.group(1) if m else ""


def extract_market_key(page_url, title=""):
    path = urlparse(page_url or "").path.lower()
    slug = path.rstrip("/").split("/")[-1]
    haystack = normalize_tr(f"{slug} {fix_mojibake(title)}")
    for m in KNOWN_MARKETS:
        norm_m = normalize_tr(m)
        if re.search(rf"(^|[^a-z0-9]){re.escape(norm_m)}([^a-z0-9]|$)", haystack):
            return norm_m
    return ""


def clean_image_url(raw, page_url):
    if not raw:
        return ""
    s = html.unescape(str(raw)).replace("\\/", "/").strip()
    if s.startswith("//"):
        s = "https:" + s
    u = urljoin(page_url, s).split("?", 1)[0]
    m = IMG_EXT_RE.match(u)
    return m.group(1) if m else u


def _url_matches_brochure_id(low_url, brochure_id):
    if not brochure_id:
        return True
    patterns = [
        rf"/{re.escape(brochure_id)}/",
        rf"/{re.escape(brochure_id)}[_-]",
        rf"[_-]{re.escape(brochure_id)}[_.-]",
    ]
    return any(re.search(pat, low_url) for pat in patterns)


def is_same_brochure_url(img_url, page_url, market_key, brochure_id="", allow_loose=False):
    low = img_url.lower()
    if any(bad in low for bad in BAD_TOKENS):
        return False
    if "&quot;" in low or '"' in low or "{" in low or "}" in low:
        return False

    is_brochure_path = ("/_bro/" in low) or ("/brochure/" in low)
    if not is_brochure_path and not allow_loose:
        return False

    if brochure_id and is_brochure_path and not _url_matches_brochure_id(low, brochure_id):
        return False

    page_path = urlparse(page_url or "").path.strip("/")
    slug = page_path.split("/")[-1].lower() if page_path else ""
    slug_tokens = [t for t in re.split(r"[-_/]+", slug) if len(t) >= 4 and not t.isdigit()]

    if market_key:
        norm_low = normalize_tr(low)
        for m in KNOWN_MARKETS:
            norm_m = normalize_tr(m)
            if norm_m != market_key and re.search(rf"(^|[^a-z0-9]){re.escape(norm_m)}([^a-z0-9]|$)", norm_low):
                if not any(norm_m in tok for tok in slug_tokens):
                    return False

    return True


def _extract_json_brochure_images(unescaped_html, brochure_id):
    found = []
    # Astro / JSON icindeki brochureId ile eslesen veya ardışık sayfa görsellerini yakala
    for m in re.finditer(r"https?://[^\"'\s<>\\]+\.(?:jpe?g|png|webp)", unescaped_html, re.IGNORECASE):
        url = m.group(0)
        low = url.lower()
        if "/_bro/" in low or "/brochure/" in low:
            if not brochure_id or _url_matches_brochure_id(low, brochure_id):
                found.append(url)
    return found


def extract_page_images_and_title(page_url):
    try:
        resp = requests.get(page_url, headers=HEADERS, timeout=25)
        resp.raise_for_status()
        if not resp.encoding or resp.encoding.lower() in ("iso-8859-1", "latin-1"):
            resp.encoding = resp.apparent_encoding or "utf-8"
    except Exception as e:
        print(f"[UYARI] Broşür sayfası açılamadı ({page_url}): {e}")
        return "", []

    soup = BeautifulSoup(resp.text, "html.parser")
    page_title = soup.title.string.strip() if (soup.title and soup.title.string) else ""
    og_title = soup.find("meta", property="og:title")
    if og_title and og_title.get("content"):
        page_title = og_title["content"].strip()

    market_key = extract_market_key(page_url, page_title)
    brochure_id = extract_brochure_id(page_url)

    raw_candidates, seen_raw = [], set()
    unescaped = html.unescape(resp.text).replace("\\/", "/")

    for match in BROCHURE_URL_RE.findall(unescaped):
        u = clean_image_url(match, page_url)
        if u and u not in seen_raw:
            seen_raw.add(u)
            raw_candidates.append(u)

    for match in _extract_json_brochure_images(unescaped, brochure_id):
        u = clean_image_url(match, page_url)
        if u and u not in seen_raw:
            seen_raw.add(u)
            raw_candidates.append(u)

    main_container = soup.select_one("[class*='bro'], [class*='gallery'], [class*='slider'], main") or soup
    for img in main_container.find_all("img"):
        for attr in ("data-src", "data-lazy", "data-original", "src"):
            val = img.get(attr)
            if val and not val.startswith("data:"):
                u = clean_image_url(val, page_url)
                if u and u not in seen_raw:
                    seen_raw.add(u)
                    raw_candidates.append(u)

    strict_bro = [
        u for u in raw_candidates
        if is_same_brochure_url(u, page_url, market_key, brochure_id, allow_loose=False)
    ]

    if not strict_bro:
        strict_bro = [
            u for u in raw_candidates
            if is_same_brochure_url(u, page_url, market_key, "", allow_loose=True)
        ]
        mode = "loose_fallback"
    else:
        mode = "strict_id"

    print(
        f"[TASARIM] Adaylar -> raw: {len(raw_candidates)} | selected: {len(strict_bro)} | "
        f"mod: {mode} | id: {brochure_id or '-'}"
    )
    return page_title, strict_bro


def dhash(img, hash_size=8):
    gray = img.convert("L").resize((hash_size + 1, hash_size), Image.Resampling.LANCZOS)
    px = list(gray.getdata())
    bits = []
    for r in range(hash_size):
        row = px[r * (hash_size + 1):(r + 1) * (hash_size + 1)]
        bits.extend(1 if row[c] > row[c + 1] else 0 for c in range(hash_size))
    return int("".join(str(b) for b in bits), 2)


def is_duplicate_dhash(img, seen_hashes, max_dist=3):
    h = dhash(img)
    for prev in seen_hashes:
        if (h ^ prev).bit_count() <= max_dist:
            return True
    seen_hashes.append(h)
    return False


def _fetch_single_image(full_url):
    req_headers = dict(HEADERS)
    if "akakce.com" in full_url:
        req_headers["Referer"] = "https://www.akakce.com/aktuel/"
    resp = requests.get(full_url, headers=req_headers, timeout=20)
    ctype = resp.headers.get("Content-Type", "")
    if resp.status_code != 200:
        raise RuntimeError(f"HTTP {resp.status_code} ({ctype}) len={len(resp.content)}")
    if not resp.content:
        raise RuntimeError(f"Boş yanıt ({ctype})")
    if "text/html" in ctype.lower():
        raise RuntimeError(f"HTML döndü, görsel değil ({ctype})")

    img = Image.open(io.BytesIO(resp.content)).convert("RGB")
    if img.width < MIN_BROCHURE_SIDE or img.height < MIN_BROCHURE_SIDE:
        raise ValueError(f"Görsel düşük çözünürlüklü ({img.width}x{img.height}), atlandı.")
    return img


def download_image(url, base_url="https://www.akakce.com/brosurler/"):
    full_url = clean_image_url(url, base_url)
    if "/_bro/y/" in full_url:
        hq_url = full_url.replace("/_bro/y/", "/_bro/u/")
        try:
            return _fetch_single_image(hq_url)
        except Exception as e:
            print(f"[UYARI] Yüksek kaliteli sürüm alınamadı ({hq_url}), yedek deneniyor: {e}")
    return _fetch_single_image(full_url)


def fit_brochure_to_canvas(brochure_img, canvas_w, canvas_h, margin=0):
    avail_w = max(1, canvas_w - margin * 2)
    avail_h = max(1, canvas_h - margin * 2)
    ratio = min(avail_w / brochure_img.width, avail_h / brochure_img.height)
    return brochure_img.resize(
        (max(1, int(brochure_img.width * ratio)), max(1, int(brochure_img.height * ratio))),
        Image.Resampling.LANCZOS,
    )


def draw_corner_brand_badge(canvas, is_story=False):
    w, h = canvas.size

    if os.path.exists(CUSTOM_LOGO_PATH):
        try:
            logo = Image.open(CUSTOM_LOGO_PATH).convert("RGBA")
            max_logo_w, max_logo_h = (165, 90) if is_story else (145, 80)
            ratio = min(max_logo_w / logo.width, max_logo_h / logo.height)
            logo = logo.resize(
                (max(1, int(logo.width * ratio)), max(1, int(logo.height * ratio))),
                Image.Resampling.LANCZOS,
            )
            pad_x = 12
            pad_y = 20 if is_story else 12
            overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
            overlay.paste(logo, (max(0, w - logo.width - pad_x), max(0, h - logo.height - pad_y)), logo)
            merged = Image.alpha_composite(canvas.convert("RGBA"), overlay)
            canvas.paste(merged.convert("RGB"), (0, 0))
            return
        except Exception as e:
            print(f"[UYARI] Özel logo yüklenemedi, metin rozet kullanılacak: {e}")

    overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    font = get_font(22 if is_story else 20, bold=True)
    label = "Aktüel Kelebek"
    bbox = odraw.textbbox((0, 0), label, font=font)
    px, py = 16, 9
    box_w = (bbox[2] - bbox[0]) + px * 2
    box_h = (bbox[3] - bbox[1]) + py * 2
    margin_right = 12
    margin_bottom = 20 if is_story else 12
    x1, y1 = w - margin_right - box_w, h - margin_bottom - box_h
    x2, y2 = w - margin_right, h - margin_bottom

    odraw.rounded_rectangle([x1, y1, x2, y2], radius=14, fill=(15, 23, 42, 215), outline=(255, 255, 255, 70), width=1)
    odraw.text((x1 + px, y1 + py - 2), label, font=font, fill=(255, 255, 255, 245))
    merged = Image.alpha_composite(canvas.convert("RGBA"), overlay)
    canvas.paste(merged.convert("RGB"), (0, 0))


def compose_clean_canvas(brochure_img, size, is_story=False):
    w, h = size
    canvas = Image.new("RGB", (w, h), BG_COLOR)
    fitted = fit_brochure_to_canvas(brochure_img, w, h, margin=0)
    canvas.paste(fitted, ((w - fitted.width) // 2, (h - fitted.height) // 2))
    draw_corner_brand_badge(canvas, is_story=is_story)
    return canvas


def run_design_factory():
    if not os.path.exists(CURRENT_JOB_FILE):
        print("[TASARIM] İşlenecek 'current_job.json' bulunamadı.")
        return

    with open(CURRENT_JOB_FILE, "r", encoding="utf-8") as f:
        job = json.load(f)

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    for fname in os.listdir(OUTPUT_DIR):
        fpath = os.path.join(OUTPUT_DIR, fname)
        if os.path.isfile(fpath):
            os.remove(fpath)

    page_url = (job.get("url") or "https://www.akakce.com/brosurler/").strip()
    raw_title = job.get("title", "")
    duration = fix_mojibake(job.get("duration") or "").strip()
    raw_images = list(job.get("images") or [])

    if not raw_images and "/brosurler/" in page_url:
        scraped_title, scraped_images = extract_page_images_and_title(page_url)
        if not raw_title:
            raw_title = scraped_title or job.get("slug", "")
        raw_images = scraped_images

    title = clean_title(raw_title)
    market_key = extract_market_key(page_url, title)
    brochure_id = extract_brochure_id(page_url)

    filtered_images, seen_urls = [], set()
    for u in raw_images:
        clean_u = clean_image_url(u, page_url)
        if not clean_u or clean_u in seen_urls:
            continue
        if not is_same_brochure_url(clean_u, page_url, market_key, brochure_id, allow_loose=bool(raw_images)):
            continue
        seen_urls.add(clean_u)
        filtered_images.append(clean_u)

    downloaded, seen_hashes = [], []
    skipped = 0
    for img_url in filtered_images[:40]:
        try:
            img = download_image(img_url, page_url)
            if is_duplicate_dhash(img, seen_hashes):
                skipped += 1
                continue
            downloaded.append(img)
            if len(downloaded) >= 10:
                break
        except Exception as e:
            skipped += 1
            print(f"[UYARI] Görsel indirilemedi ({img_url}): {e}")

    print(f"[TASARIM] İndirilen: {len(downloaded)} | Atlanan: {skipped}")

    if not downloaded:
        manifest = {"status": "empty", "title": title, "duration": duration, "url": page_url, "posts": [], "stories": [], "story": ""}
        with open(os.path.join(OUTPUT_DIR, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)
        print("[TASARIM] İndirilebilir geçerli görsel bulunamadı; üretim atlandı.")
        sys.exit(1)

    post_paths = []
    for idx, img in enumerate(downloaded, start=1):
        out_path = os.path.join(OUTPUT_DIR, f"post_{idx}.jpg")
        compose_clean_canvas(img, POST_SIZE, is_story=False).save(out_path, "JPEG", quality=95, subsampling=0, optimize=True)
        post_paths.append(out_path)

    story_paths = []
    for idx, img in enumerate(downloaded[:MAX_STORY_PAGES], start=1):
        story_path = os.path.join(OUTPUT_DIR, f"story_{idx}.jpg")
        compose_clean_canvas(img, STORY_SIZE, is_story=True).save(story_path, "JPEG", quality=95, subsampling=0, optimize=True)
        story_paths.append(story_path)

    manifest = {
        "status": "ready",
        "title": title,
        "duration": duration,
        "url": page_url,
        "posts": post_paths,
        "stories": story_paths,
        "story": story_paths[0] if story_paths else "",
    }
    with open(os.path.join(OUTPUT_DIR, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)

    print(f"[TASARIM] Hazır! {len(post_paths)} post ve {len(story_paths)} hikaye görseli oluşturuldu.")


if __name__ == "__main__":
    run_design_factory()
