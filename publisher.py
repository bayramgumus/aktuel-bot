import hashlib
import json
import os
import re
import time
from urllib.parse import quote

import requests

MANIFEST_FILE = os.path.join("output_media", "manifest.json")
OUTPUT_DIR = "output_media"
CURRENT_JOB_FILE = "current_job.json"
QUEUE_FILE = "queue.json"
HISTORY_FILE = "posted_history.json"

GRAPH_API_VERSION = "v21.0"
FACEBOOK_GRAPH_BASE_URL = f"https://graph.facebook.com/{GRAPH_API_VERSION}"
INSTAGRAM_GRAPH_BASE_URL = f"https://graph.instagram.com/{GRAPH_API_VERSION}"
STORY_PUBLISH_DELAY_SEC = 8

BASE_DISCOVERY_TAGS = [
    "#aktüelürünler",
    "#aktüelkatalog",
    "#aktüel",
    "#indirimliürünler",
    "#haftanınhırsatları",
    "#indirim",
    "#kampanya",
    "#alışverişrehberi",
    "#fırsatürünleri",
    "#evihityaçları",
]

ROTATING_GROWTH_TAGS = [
    "#keşfet",
    "#keşfetteyiz",
    "#indirimavcısı",
    "#fırsatavcısı",
    "#ekonomikalışveriş",
    "#güncelbroşür",
    "#haftalıkaktüel",
    "#bütçedostu",
    "#akıllıalışveriş",
    "#katalog",
]

MARKET_KEYWORDS = {
    "a101": "#a101",
    "bim": "#bim",
    "şok": "#şokmarket",
    "sok": "#şokmarket",
    "migros": "#migros",
    "carrefoursa": "#carrefoursa",
    "tarım kredi": "#tarımkredi",
    "hakmar": "#hakmar",
    "macrocenter": "#macrocenter",
    "metro": "#metromarket",
    "gratis": "#gratis",
    "watsons": "#watsons",
    "rossmann": "#rossmann",
    "koçtaş": "#koçtaş",
    "ikea": "#ikea",
    "teknosa": "#teknosa",
    "mediamarkt": "#mediamarkt",
    "vatan": "#vatanbilgisayar",
}

CATEGORY_KEYWORDS = {
    "tv": ["#televizyon", "#elektronik"],
    "led": ["#televizyon", "#elektronik"],
    "telefon": ["#telefon", "#teknoloji"],
    "buzdolabı": ["#beyazeşya", "#mutfak"],
    "çamaşır": ["#beyazeşya"],
    "bulaşık": ["#beyazeşya"],
    "klima": ["#iklimlendirme", "#beyazeşya"],
    "süpürge": ["#elektrikli ev aletleri"],
    "kahve": ["#kahveseverler", "#mutfak"],
    "peynir": ["#kahvaltılık", "#gıda"],
    "zeytin": ["#kahvaltılık", "#gıda"],
    "temizlik": ["#temizlikürünleri"],
    "bebek": ["#annebebek"],
    "oyuncak": ["#çocuk", "#oyuncak"],
    "giyim": ["#moda", "#giyim"],
    "kozmetik": ["#kozmetik", "#bakım"],
}


def fix_mojibake(text: str) -> str:
    if not text:
        return ""
    cleaned = text.strip()
    if any(ch in cleaned for ch in ("Ã", "Ä", "Å", "Â")):
        try:
            candidate = cleaned.encode("latin-1").decode("utf-8")
            if candidate:
                cleaned = candidate
        except Exception:
            pass
    cleaned = re.sub(r"\s*\|\s*Akakçe.*$", "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"\s+Akt[üu]?el?\s*$", "", cleaned, flags=re.IGNORECASE).strip()
    return cleaned


def get_env_config():
    ig_user_id = (os.getenv("IG_USER_ID") or "").strip()
    ig_access_token = (os.getenv("IG_ACCESS_TOKEN") or "").strip().strip('"').strip("'")
    if ig_access_token.lower().startswith("bearer "):
        ig_access_token = ig_access_token[7:].strip()

    preferred_host = (os.getenv("IG_GRAPH_HOST") or "auto").strip().lower()
    repo = (os.getenv("GITHUB_REPOSITORY") or "").strip()
    branch = (os.getenv("GITHUB_REF_NAME") or "main").strip()
    raw_base_url = (os.getenv("PUBLIC_MEDIA_BASE_URL") or "").strip().rstrip("/")

    if not raw_base_url and repo:
        raw_base_url = f"https://raw.githubusercontent.com/{repo}/refs/heads/{branch}"

    return {
        "ig_user_id": ig_user_id,
        "ig_access_token": ig_access_token,
        "preferred_host": preferred_host,
        "media_base_url": raw_base_url,
    }


def to_public_media_url(local_path, media_base_url):
    normalized = local_path.replace("\\", "/").lstrip("./")
    encoded_path = "/".join(quote(part) for part in normalized.split("/"))
    return f"{media_base_url}/{encoded_path}"


def sanitize_hashtag(tag):
    clean = re.sub(r"[^\wçğıöşüÇĞİÖŞÜ]", "", tag.lstrip("#").lower())
    return f"#{clean}" if len(clean) >= 2 else ""


def build_growth_hashtags(title, duration=""):
    text = f"{title} {duration}".lower()
    tags = []
    seen = set()

    def add_tag(t):
        s = sanitize_hashtag(t)
        if s and s not in seen:
            seen.add(s)
            tags.append(s)

    for kw, htag in MARKET_KEYWORDS.items():
        if re.search(rf"\b{re.escape(kw)}\b", text):
            add_tag(htag)

    for kw, cat_tags in CATEGORY_KEYWORDS.items():
        if kw in text:
            for ct in cat_tags:
                add_tag(ct)

    digest = hashlib.md5(f"{title}|{duration}".encode("utf-8")).hexdigest()
    seed = int(digest[:8], 16)

    rotated_base = BASE_DISCOVERY_TAGS.copy()
    shift_base = seed % len(rotated_base)
    rotated_base = rotated_base[shift_base:] + rotated_base[:shift_base]
    for bt in rotated_base[:6]:
        add_tag(bt)

    rotated_growth = ROTATING_GROWTH_TAGS.copy()
    shift_growth = (seed // 7) % len(rotated_growth)
    rotated_growth = rotated_growth[shift_growth:] + rotated_growth[:shift_growth]
    for gt in rotated_growth[:4]:
        add_tag(gt)

    return " ".join(tags[:14])


def build_post_caption(title, duration="", url=""):
    clean_title = fix_mojibake(title) or "Güncel Aktüel Broşür"
    clean_duration = fix_mojibake(duration)
    lines = [f"✨ {clean_title}"]
    if clean_duration:
        lines.append(f"🗓️ Geçerlilik: {clean_duration}")
    lines.append("")
    lines.append("Fırsatları kaçırmamak için kaydet 📌, ihtiyacın olanı paylaş 🔁")
    lines.append("Güncel katalog ve yeni broşürler için sayfamızı takip et 👇")

    hashtags = build_growth_hashtags(clean_title, clean_duration)
    if hashtags:
        lines.append("")
        lines.append(hashtags)

    caption = "\n".join(lines).strip()
    return caption[:2200]


def find_linked_instagram_account_id(base_url, access_token):
    try:
        resp = requests.get(
            f"{base_url}/me/accounts",
            params={
                "fields": "id,name,instagram_business_account{id,username}",
                "access_token": access_token,
            },
            timeout=25,
        )
        data = resp.json() if resp.content else {}
        if not resp.ok or "error" in data:
            return ""
        for page in data.get("data") or []:
            ig_acc = page.get("instagram_business_account") or {}
            ig_id = str(ig_acc.get("id") or "").strip()
            if ig_id:
                ig_user = ig_acc.get("username") or ""
                page_name = page.get("name") or ""
                print(
                    f"[IG TESPİT] Sayfa: {page_name or '-'} | "
                    f"IG Kullanıcı: {ig_user or '-'} | IG ID: {ig_id}"
                )
                return ig_id
    except Exception as exc:
        print(f"[IG TESPİT] /me/accounts kontrolü atlandı: {exc}")
    return ""


def resolve_graph_target(ig_user_id, access_token, preferred_host="auto"):
    candidates = []
    if preferred_host in ("instagram", "ig"):
        candidates = [("instagram", INSTAGRAM_GRAPH_BASE_URL)]
    elif preferred_host in ("facebook", "fb"):
        candidates = [("facebook", FACEBOOK_GRAPH_BASE_URL)]
    else:
        candidates = [
            ("instagram", INSTAGRAM_GRAPH_BASE_URL),
            ("facebook", FACEBOOK_GRAPH_BASE_URL),
        ]

    for host_name, base_url in candidates:
        try:
            fields = "id,user_id,username" if host_name == "instagram" else "id,name"
            resp = requests.get(
                f"{base_url}/me",
                params={"fields": fields, "access_token": access_token},
                timeout=20,
            )
            data = resp.json() if resp.content else {}
            if resp.ok and "error" not in data:
                me_id = str(data.get("user_id") or data.get("id") or "").strip()
                label = data.get("username") or data.get("name") or ""
                print(
                    f"[API TESPİT] Host: {host_name} ({base_url}) | "
                    f"/me: {label or '-'} | ID: {me_id}"
                )

                if host_name == "instagram" and me_id:
                    return base_url, me_id

                linked_ig_id = find_linked_instagram_account_id(base_url, access_token)
                if linked_ig_id:
                    if ig_user_id and ig_user_id != linked_ig_id:
                        print(
                            f"[UYARI] IG_USER_ID ({ig_user_id}) bağlı IG ID'si "
                            f"({linked_ig_id}) ile farklı; {linked_ig_id} kullanılıyor."
                        )
                    return base_url, linked_ig_id

                if ig_user_id:
                    print(
                        f"[UYARI] /me System User döndü; üzerine yazılmadı, "
                        f"Secret'taki IG_USER_ID ({ig_user_id}) kullanılıyor."
                    )
                    return base_url, ig_user_id
            else:
                print(f"[API TESPİT] {host_name} /me hatası: {data}")
        except Exception as exc:
            print(f"[API TESPİT] {host_name} kontrolü atlandı: {exc}")

    fallback_base = (
        INSTAGRAM_GRAPH_BASE_URL
        if preferred_host in ("instagram", "ig")
        else FACEBOOK_GRAPH_BASE_URL
    )
    print(f"[API TESPİT] /me yanıt vermedi; varsayılan {fallback_base} kullanılıyor.")
    return fallback_base, ig_user_id


def api_post(base_url, endpoint, params):
    url = f"{base_url}/{endpoint.lstrip('/')}"
    resp = requests.post(url, data=params, timeout=45)
    data = resp.json() if resp.content else {}
    if not resp.ok or "error" in data:
        raise RuntimeError(f"Instagram API hatası ({url}): {data}")
    return data


def api_get(base_url, endpoint, params):
    url = f"{base_url}/{endpoint.lstrip('/')}"
    resp = requests.get(url, params=params, timeout=30)
    data = resp.json() if resp.content else {}
    if not resp.ok or "error" in data:
        raise RuntimeError(f"Instagram API GET hatası ({url}): {data}")
    return data


def wait_until_container_ready(base_url, creation_id, access_token, max_attempts=15, delay=5):
    saw_status = False
    for _ in range(max_attempts):
        status = api_get(
            base_url,
            creation_id,
            {"fields": "status_code,status", "access_token": access_token},
        )
        code = (status.get("status_code") or "").upper()
        if code in ("FINISHED", "PUBLISHED"):
            return
        if code in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Medya konteyneri hataya düştü ({creation_id}): {status}")
        if code:
            saw_status = True
        time.sleep(delay)
    if not saw_status:
        time.sleep(delay)


def publish_single_photo(base_url, ig_user_id, access_token, image_url, caption):
    container = api_post(
        base_url,
        f"{ig_user_id}/media",
        {
            "image_url": image_url,
            "caption": caption,
            "access_token": access_token,
        },
    )
    creation_id = container["id"]
    wait_until_container_ready(base_url, creation_id, access_token)

    published = api_post(
        base_url,
        f"{ig_user_id}/media_publish",
        {
            "creation_id": creation_id,
            "access_token": access_token,
        },
    )
    return published.get("id")


def publish_carousel(base_url, ig_user_id, access_token, image_urls, caption):
    child_ids = []
    for img_url in image_urls[:10]:
        child = api_post(
            base_url,
            f"{ig_user_id}/media",
            {
                "image_url": img_url,
                "is_carousel_item": "true",
                "access_token": access_token,
            },
        )
        child_id = child["id"]
        wait_until_container_ready(base_url, child_id, access_token)
        child_ids.append(child_id)

    carousel = api_post(
        base_url,
        f"{ig_user_id}/media",
        {
            "media_type": "CAROUSEL",
            "children": ",".join(child_ids),
            "caption": caption,
            "access_token": access_token,
        },
    )
    carousel_id = carousel["id"]
    wait_until_container_ready(base_url, carousel_id, access_token)

    published = api_post(
        base_url,
        f"{ig_user_id}/media_publish",
        {
            "creation_id": carousel_id,
            "access_token": access_token,
        },
    )
    return published.get("id")


def publish_story(base_url, ig_user_id, access_token, story_url):
    container = api_post(
        base_url,
        f"{ig_user_id}/media",
        {
            "image_url": story_url,
            "media_type": "STORIES",
            "access_token": access_token,
        },
    )
    story_id = container["id"]
    wait_until_container_ready(base_url, story_id, access_token)

    last_err = None
    for attempt in range(1, 4):
        try:
            published = api_post(
                base_url,
                f"{ig_user_id}/media_publish",
                {
                    "creation_id": story_id,
                    "access_token": access_token,
                },
            )
            return published.get("id")
        except RuntimeError as exc:
            last_err = exc
            msg = str(exc)
            if "2207006" in msg or "Medya bulunamadı" in msg or "does not exist" in msg:
                time.sleep(6 * attempt)
                continue
            raise
    raise last_err


def make_job_fingerprint(job_or_manifest):
    if not isinstance(job_or_manifest, dict):
        return ""
    url = (job_or_manifest.get("url") or "").strip().lower()
    title = fix_mojibake(job_or_manifest.get("title") or "").lower()
    images = job_or_manifest.get("images") or []
    first_img = str(images[0]).strip().lower() if images else ""
    raw_key = f"{url}|{title}|{first_img}"
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def load_posted_history():
    if not os.path.exists(HISTORY_FILE):
        return []
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def record_job_as_posted(job_or_manifest):
    fp = make_job_fingerprint(job_or_manifest)
    if not fp:
        return
    history = load_posted_history()
    existing_fps = {
        item.get("fingerprint")
        for item in history
        if isinstance(item, dict) and item.get("fingerprint")
    }
    if fp in existing_fps:
        return
    clean_title = fix_mojibake(job_or_manifest.get("title", ""))
    history.append({
        "fingerprint": fp,
        "title": clean_title,
        "url": job_or_manifest.get("url", ""),
        "posted_at": int(time.time()),
    })
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history[-500:], f, ensure_ascii=False, indent=2)
    print(f"[GEÇMİŞ] Paylaşılan iş kaydedildi: {clean_title or 'Broşür'}")


def advance_queue_after_success():
    if os.path.exists(CURRENT_JOB_FILE):
        os.remove(CURRENT_JOB_FILE)

    if os.path.exists(OUTPUT_DIR):
        for fname in os.listdir(OUTPUT_DIR):
            fpath = os.path.join(OUTPUT_DIR, fname)
            if os.path.isfile(fpath):
                os.remove(fpath)

    if os.path.exists(QUEUE_FILE):
        with open(QUEUE_FILE, "r", encoding="utf-8") as f:
            queue = json.load(f)

        if isinstance(queue, dict) and isinstance(queue.get("urls"), list) and queue["urls"]:
            next_url = queue["urls"].pop(0)
            next_job = {"url": next_url}
            with open(CURRENT_JOB_FILE, "w", encoding="utf-8") as f:
                json.dump(next_job, f, ensure_ascii=False, indent=2)
            with open(QUEUE_FILE, "w", encoding="utf-8") as f:
                json.dump(queue, f, ensure_ascii=False, indent=2)
            print(f"[KUYRUK] Sıradaki iş yüklendi: {next_url}")
        elif isinstance(queue, list) and queue:
            next_job = queue.pop(0)
            with open(CURRENT_JOB_FILE, "w", encoding="utf-8") as f:
                json.dump(next_job, f, ensure_ascii=False, indent=2)
            with open(QUEUE_FILE, "w", encoding="utf-8") as f:
                json.dump(queue, f, ensure_ascii=False, indent=2)
            print(f"[KUYRUK] Sıradaki iş yüklendi: {next_job.get('title', 'Broşür')}")


def get_story_files(manifest):
    raw_stories = manifest.get("stories")
    if isinstance(raw_stories, list) and raw_stories:
        return [p for p in raw_stories if p and os.path.exists(p)]

    single_story = manifest.get("story")
    if single_story and os.path.exists(single_story):
        return [single_story]

    return []


def load_current_job():
    if not os.path.exists(CURRENT_JOB_FILE):
        return {}
    try:
        with open(CURRENT_JOB_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def run_publisher():
    if not os.path.exists(MANIFEST_FILE):
        print("[YAYINCI] 'output_media/manifest.json' bulunamadı; paylaşım atlandı.")
        return

    with open(MANIFEST_FILE, "r", encoding="utf-8") as f:
        manifest = json.load(f)

    post_files = [p for p in (manifest.get("posts") or []) if os.path.exists(p)]
    story_files = get_story_files(manifest)

    if not post_files and not story_files:
        print("[YAYINCI] Paylaşılacak görsel bulunamadı.")
        return

    job = load_current_job()
    fp = make_job_fingerprint(job or manifest)
    history = load_posted_history()
    posted_fps = {
        item.get("fingerprint")
        for item in history
        if isinstance(item, dict) and item.get("fingerprint")
    }
    if fp and fp in posted_fps:
        print(f"[YAYINCI] Bu broşür daha önce paylaşılmış, atlanıyor: {job.get('title', 'Broşür')}")
        advance_queue_after_success()
        return

    cfg = get_env_config()
    if not cfg["ig_user_id"] or not cfg["ig_access_token"]:
        raise RuntimeError("[YAYINCI] IG_USER_ID veya IG_ACCESS_TOKEN tanımlı değil.")
    if not cfg["media_base_url"]:
        raise RuntimeError("[YAYINCI] Medya taban URL'si (media_base_url) oluşturulamadı.")

    base_url, active_ig_user_id = resolve_graph_target(
        cfg["ig_user_id"],
        cfg["ig_access_token"],
        cfg["preferred_host"],
    )

    title = fix_mojibake(job.get("title") or manifest.get("title") or "Güncel Aktüel Broşür")
    duration = fix_mojibake(job.get("duration") or manifest.get("duration") or "")
    url = (job.get("url") or manifest.get("url") or "").strip()
    caption = build_post_caption(title, duration, url)

    post_urls = [to_public_media_url(p, cfg["media_base_url"]) for p in post_files]
    story_urls = [to_public_media_url(s, cfg["media_base_url"]) for s in story_files]

    if post_urls:
        if len(post_urls) == 1:
            media_id = publish_single_photo(
                base_url,
                active_ig_user_id,
                cfg["ig_access_token"],
                post_urls[0],
                caption,
            )
            print(f"[YAYINCI] Tekli gönderi paylaşıldı. ID: {media_id}")
        else:
            media_id = publish_carousel(
                base_url,
                active_ig_user_id,
                cfg["ig_access_token"],
                post_urls,
                caption,
            )
            print(f"[YAYINCI] Carousel gönderi ({len(post_urls)} görsel) paylaşıldı. ID: {media_id}")

    for idx, s_url in enumerate(story_urls, start=1):
        if idx > 1 or post_urls:
            time.sleep(STORY_PUBLISH_DELAY_SEC)
        try:
            story_id = publish_story(
                base_url,
                active_ig_user_id,
                cfg["ig_access_token"],
                s_url,
            )
            print(f"[YAYINCI] Hikaye {idx}/{len(story_urls)} paylaşıldı. ID: {story_id}")
        except RuntimeError as exc:
            msg = str(exc)
            if "2207006" in msg or "Medya bulunamadı" in msg or "does not exist" in msg:
                print(f"[UYARI] Hikaye {idx}/{len(story_urls)} atlandı ({msg})")
                continue
            raise

    record_job_as_posted(job or manifest)
    advance_queue_after_success()
    print("[YAYINCI] Yayın ve kuyruk güncelleme işlemi başarıyla tamamlandı.")


if __name__ == "__main__":
    run_publisher()
