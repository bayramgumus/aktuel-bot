import hashlib
import io
import json
import os
import re
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageDraw, ImageFont

CURRENT_JOB_FILE = "current_job.json"
OUTPUT_DIR = "output_media"
CUSTOM_LOGO_PATH = "logo.png"

POST_SIZE = (1080, 1350)    # 4:5 Dikey Post
STORY_SIZE = (1080, 1920)   # 9:16 Hikaye
MAX_STORY_PAGES = 5         # Hikayeye basılacak azami sayfa sayısı

BG_COLOR = (255, 255, 255)    # Beyaz zemin

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": "https://www.akakce.com/",
}

KNOWN_MARKETS = [
    "a101", "bim", "sok", "şok", "migros", "carrefoursa", "tarim-kredi",
    "tarım kredi", "hakmar", "macrocenter", "metro", "gratis", "watsons",
    "rossmann", "koctas", "koçtaş", "ikea", "teknosa", "mediamarkt", "vatan",
]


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


def extract_market_key(page_url, title=""):
    path = urlparse(page_url or "").path.lower()
    slug = path.rstrip("/").split("/")[-1]
    haystack = f"{slug} {fix_mojibake(title).lower()}"
    for m in KNOWN_MARKETS:
        norm_m = m.replace("ş", "s").replace("ı", "i").replace("ç", "c")
        norm_h = haystack.replace("ş", "s").replace("ı", "i").replace("ç", "c")
        if re.search(rf"(^|[^a-z0-9]){re.escape(norm_m)}([^a-z0-9]|$)", norm_h):
            return norm_m
    return ""


def is_same_brochure_url(img_url, page_url, market_key):
    low = img_url.lower()
    if any(bad in low for bad in ("sprite", "icon", "logo", "avatar", "banner-ad")):
        return False

    page_path = urlparse(page_url or "").path.strip("/")
    slug = page_path.split("/")[-1].lower() if page_path else ""
    slug_tokens = [t for t in re.split(r"[-_/]+", slug) if len(t) >= 4 and not t.isdigit()]

    # Broşür dizininde market adı varsa farklı market URL'lerini ele
    if market_key:
        norm_low = low.replace("ş", "s").replace("ı", "i").replace("ç", "c")
        for m in KNOWN_MARKETS:
            norm_m = m.replace("ş", "s").replace("ı", "i").replace("ç", "c")
            if norm_m != market_key and re.search(rf"(^|[^a-z0-9]){re.escape(norm_m)}([^a-z0-9]|$)", norm_low):
                # Kendi slug'ında da geçiyorsa (ör. bim-aktuel) atlama
                if not any(norm_m in tok for tok in slug_tokens):
                    return False
    return True


def extract_page_images_and_title(page_url):
    """current_job.json'da images yoksa broşür sayfasından başlık ve görselleri çeker."""
    try:
        resp = requests.get(page_url, headers=HEADERS, timeout=25)
        resp.raise_for_status()
        if not resp.encoding or resp.encoding.lower() in ("iso-8859-1", "latin-1"):
            resp.encoding = resp.apparent_encoding or "utf-8"
    except Exception as e:
        print(f"[UYARI] Broşür sayfası açılamadı ({page_url}): {e}")
        return "", []

    soup = BeautifulSoup(resp.text, "html.parser")
    page_title = ""
    if soup.title and soup.title.string:
        page_title = soup.title.string.strip()

    og_title = soup.find("meta", property="og:title")
    if og_title and og_title.get("content"):
        page_title = og_title["content"].strip()

    market_key = extract_market_key(page_url, page_title)

    urls = []
    seen = set()

    def add_url(raw):
        if not raw:
            return
        u = urljoin(page_url, str(raw).strip()).split("?", 1)[0]
        if u in seen:
            return
        if not ("/_bro/" in u or u.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))):
            return
        if not is_same_brochure_url(u, page_url, market_key):
            return
        seen.add(u)
        urls.append(u)

    og_img = soup.find("meta", property="og:image")
    if og_img and og_img.get("content"):
        add_url(og_img["content"])

    # Önce ana broşür/galeri alanına odaklan; yoksa tüm img'lere düş
    main_container = (
        soup.select_one("[class*='bro'], [class*='gallery'], [class*='slider'], main")
        or soup
    )
    for img in main_container.find_all("img"):
        for attr in ("data-src", "data-lazy", "data-original", "src"):
            val = img.get(attr)
            if val and not val.startswith("data:"):
                add_url(val)

    if not urls:
        for match in re.findall(r"https?://[^\"'\s<>]+/_bro/[^\"'\s<>]+", resp.text):
            add_url(match)

    return page_title, urls


def _fetch_single_image(full_url):
    resp = requests.get(full_url, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    img = Image.open(io.BytesIO(resp.content)).convert("RGB")
    if img.width < 220 or img.height < 220:
        raise ValueError(f"Görsel çok küçük ({img.width}x{img.height}), atlandı.")
    return img


def download_image(url, base_url="https://www.akakce.com/brosurler/"):
    full_url = urljoin(base_url, url)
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
    new_w = max(1, int(brochure_img.width * ratio))
    new_h = max(1, int(brochure_img.height * ratio))
    return brochure_img.resize((new_w, new_h), Image.Resampling.LANCZOS)


def draw_corner_brand_badge(canvas, is_story=False):
    w, h = canvas.size

    if os.path.exists(CUSTOM_LOGO_PATH):
        try:
            logo = Image.open(CUSTOM_LOGO_PATH).convert("RGBA")
            max_logo_w = 165 if is_story else 145
            max_logo_h = 90 if is_story else 80
            ratio = min(max_logo_w / logo.width, max_logo_h / logo.height)
            logo = logo.resize(
                (max(1, int(logo.width * ratio)), max(1, int(logo.height * ratio))),
                Image.Resampling.LANCZOS,
            )
            pad_x = 12
            pad_y = 20 if is_story else 12
            pos_x = max(0, w - logo.width - pad_x)
            pos_y = max(0, h - logo.height - pad_y)

            overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
            overlay.paste(logo, (pos_x, pos_y), logo)
            merged = Image.alpha_composite(canvas.convert("RGBA"), overlay)
            canvas.paste(merged.convert("RGB"), (0, 0))
            return
        except Exception as e:
            print(f"[UYARI] Özel logo yüklenemedi, metin rozet kullanılacak: {e}")

    overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)

    font_size = 22 if is_story else 20
    font = get_font(font_size, bold=True)
    label = "Aktüel Kelebek"

    bbox = odraw.textbbox((0, 0), label, font=font)
    text_w = bbox[2] - bbox[0]
    text_h = bbox[3] - bbox[1]

    px = 16
    py = 9
    box_w = text_w + px * 2
    box_h = text_h + py * 2

    margin_right = 12
    margin_bottom = 20 if is_story else 12

    x1 = w - margin_right - box_w
    y1 = h - margin_bottom - box_h
    x2 = w - margin_right
    y2 = h - margin_bottom

    odraw.rounded_rectangle(
        [x1, y1, x2, y2],
        radius=14,
        fill=(15, 23, 42, 215),
        outline=(255, 255, 255, 70),
        width=1,
    )
    odraw.text((x1 + px, y1 + py - 2), label, font=font, fill=(255, 255, 255, 245))

    merged = Image.alpha_composite(canvas.convert("RGBA"), overlay)
    canvas.paste(merged.convert("RGB"), (0, 0))


def compose_clean_canvas(brochure_img, size, is_story=False):
    w, h = size
    canvas = Image.new("RGB", (w, h), BG_COLOR)
    fitted = fit_brochure_to_canvas(brochure_img, w, h, margin=0)
    paste_x = (w - fitted.width) // 2
    paste_y = (h - fitted.height) // 2
    canvas.paste(fitted, (paste_x, paste_y))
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

    filtered_images = []
    seen_urls = set()
    for u in raw_images:
        clean_u = str(u or "").strip()
        if not clean_u or clean_u in seen_urls:
            continue
        if not is_same_brochure_url(clean_u, page_url, market_key):
            continue
        seen_urls.add(clean_u)
        filtered_images.append(clean_u)

    downloaded = []
    seen_hashes = set()
    for img_url in filtered_images[:18]:
        try:
            img = download_image(img_url, page_url)
            thumb = img.resize((128, 128)).tobytes()
            digest = hashlib.sha256(thumb).hexdigest()
            if digest in seen_hashes:
                continue
            seen_hashes.add(digest)
            downloaded.append(img)
            if len(downloaded) >= 10:
                break
        except Exception as e:
            print(f"[UYARI] Görsel indirilemedi ({img_url}): {e}")

    if not downloaded:
        print("[TASARIM] İndirilebilir geçerli görsel bulunamadı; üretim atlandı.")
        return

    post_paths = []
    for idx, img in enumerate(downloaded, start=1):
        post_img = compose_clean_canvas(img, POST_SIZE, is_story=False)
        out_path = os.path.join(OUTPUT_DIR, f"post_{idx}.jpg")
        post_img.save(out_path, "JPEG", quality=95, subsampling=0, optimize=True)
        post_paths.append(out_path)

    story_paths = []
    for idx, img in enumerate(downloaded[:MAX_STORY_PAGES], start=1):
        story_img = compose_clean_canvas(img, STORY_SIZE, is_story=True)
        story_path = os.path.join(OUTPUT_DIR, f"story_{idx}.jpg")
        story_img.save(story_path, "JPEG", quality=95, subsampling=0, optimize=True)
        story_paths.append(story_path)

    manifest = {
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
