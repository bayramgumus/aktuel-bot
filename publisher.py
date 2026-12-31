import hashlib
import json
import os
import re
import time
from datetime import datetime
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
    "#aktüelürünler", "#aktüelkatalog", "#aktüel", "#indirimliürünler",
    "#haftanınfırsatları", "#indirim", "#kampanya", "#alışverişrehberi",
    "#fırsatürünleri", "#evihtiyaçları",
]

ROTATING_GROWTH_TAGS = [
    "#keşfet", "#keşfetteyiz", "#indirimavcısı", "#fırsatavcısı",
    "#ekonomikalışveriş", "#güncelbroşür", "#haftalıkaktüel", "#bütçedostu",
    "#akıllıalışveriş", "#katalog",
]

MARKET_KEYWORDS = {
    "a101": "#a101", "bim": "#bim", "şok": "#şokmarket", "sok": "#şokmarket",
    "migros": "#migros", "carrefoursa": "#carrefoursa", "tarım kredi": "#tarımkredi",
    "hakmar": "#hakmar", "macrocenter": "#macrocenter", "metro": "#metromarket",
    "gratis": "#gratis", "watsons": "#watsons", "rossmann": "#rossmann",
    "koçtaş": "#koçtaş", "ikea": "#ikea", "teknosa": "#teknosa",
    "mediamarkt": "#mediamarkt", "vatan": "#vatanbilgisayar",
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


def read_json_safe(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as exc:
        print(f"[YAYINCI] JSON okunamadı ({path}): {exc}")
        return default


def write_json_atomic(path, payload):
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp_path, path)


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

    allow_incomplete = (os.getenv("ALLOW_INCOMPLETE_PUBLISH") or "0").strip().lower() in (
        "1", "true", "yes"
    )

    return {
        "ig_user_id": ig_user_id,
        "ig_access_token": ig_access_token,
        "preferred_host": preferred_host,
        "media_base_url": raw_base_url,
        "allow_incomplete": allow_incomplete,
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
    tags, seen = [], set()

    def add_tag(t):
        s = sanitize_hashtag(t)
        if s and s not in seen:
            seen.add(s)
            tags.append(s)

    for kw, htag in MARKET_KEYWORDS.items():
        if re.search(rf"\b{re.escape(kw)}\b", text):
            add_tag(htag)

    for kw, cat_tags in CATEGORY_KEYWORDS.items():
        if re.search(rf"\b{re.escape(kw)}\b", text):
            for ct in cat_tags:
                add_tag(ct)

    digest = hashlib.md5(f"{title}|{duration}".encode("utf-8")).hexdigest()
    seed = int(digest[:8], 16)

    rotated_base = BASE_DISCOVERY_TAGS.copy()
    s1 = seed % len(rotated_base)
    for bt in (rotated_base[s1:] + rotated_base[:s1])[:6]:
        add_tag(bt)

    rotated_growth = ROTATING_GROWTH_TAGS.copy()
    s2 = (seed // 7) % len(rotated_growth)
    for gt in (rotated_growth[s2:] + rotated_growth[:s2])[:4]:
        add_tag(gt)

    return " ".join(tags[:14])


def build_post_caption(title, duration="", url=""):
    clean_title = fix_mojibake(title) or "Güncel Aktüel Broşür"
    clean_duration = fix_mojibake(duration)
    lines = [f"✨ {clean_title}"]
    if clean_duration:
        lines.append(f"🗓️ Geçerlilik: {clean_duration}")
    lines += [
        "",
        "Fırsatları kaçırmamak için kaydet 📌, ihtiyacın olanı paylaş 🔁",
        "Güncel katalog ve yeni broşürler için sayfamızı takip et 👇",
    ]
    hashtags = build_growth_hashtags(clean_title, clean_duration)
    if hashtags:
        lines += ["", hashtags]
    return "\n".join(lines).strip()[:2200]


def find_linked_instagram_account_id(base_url, access_token):
    try:
        resp = requests.get(
            f"{base_url}/me/accounts",
            params={"fields": "id,name,instagram_business_account{id,username}", "access_token": access_token},
            timeout=25,
        )
        data = resp.json() if resp.content else {}
        if not resp.ok or "error" in data:
            return ""
        for page in data.get("data") or []:
            ig_acc = page.get("instagram_business_account") or {}
            ig_id = str(ig_acc.get("id") or "").strip()
            if ig_id:
                print(f"[IG TESPİT] Sayfa: {page.get('name') or '-'} | IG: {ig_acc.get('username') or '-'} | ID: {ig_id}")
                return ig_id
    except Exception as exc:
        print(f"[IG TESPİT] /me/accounts atlandı: {exc}")
    return ""


def resolve_graph_target(ig_user_id, access_token, preferred_host="auto"):
    if preferred_host in ("instagram", "ig"):
        candidates = [("instagram", INSTAGRAM_GRAPH_BASE_URL)]
    elif preferred_host in ("facebook", "fb"):
        candidates = [("facebook", FACEBOOK_GRAPH_BASE_URL)]
    else:
        candidates = [("instagram", INSTAGRAM_GRAPH_BASE_URL), ("facebook", FACEBOOK_GRAPH_BASE_URL)]

    for host_name, base_url in candidates:
        try:
            fields = "id,user_id,username" if host_name == "instagram" else "id,name"
            resp = requests.get(f"{base_url}/me", params={"fields": fields, "access_token": access_token}, timeout=20)
            data = resp.json() if resp.content else {}
            if resp.ok and "error" not in data:
                me_id = str(data.get("user_id") or data.get("id") or "").strip()
                if host_name == "instagram":
                    return base_url, (ig_user_id or me_id)
                linked_ig_id = find_linked_instagram_account_id(base_url, access_token)
                return base_url, (linked_ig_id or ig_user_id or me_id)
        except Exception as exc:
            print(f"[API TESPİT] {host_name} atlandı: {exc}")

    fallback = INSTAGRAM_GRAPH_BASE_URL if preferred_host in ("instagram", "ig") else FACEBOOK_GRAPH_BASE_URL
    return fallback, ig_user_id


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


def wait_until_container_ready(base_url, creation_id, access_token, max_attempts=24, delay=5):
    saw_status = False
    for attempt in range(1, max_attempts + 1):
        status = api_get(base_url, creation_id, {"fields": "status_code,status", "access_token": access_token})
        code = (status.get("status_code") or "").upper()
        if code in ("FINISHED", "PUBLISHED"):
            return
        if code in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Medya konteyneri hataya düştü ({creation_id}): {status}")
        if code:
            saw_status = True
        if attempt < max_attempts:
            time.sleep(delay)
    if not saw_status:
        time.sleep(delay)


def publish_single_photo(base_url, ig_user_id, access_token, image_url, caption):
    container = api_post(base_url, f"{ig_user_id}/media", {"image_url": image_url, "caption": caption, "access_token": access_token})
    wait_until_container_ready(base_url, container["id"], access_token)
    published = api_post(base_url, f"{ig_user_id}/media_publish", {"creation_id": container["id"], "access_token": access_token})
    return published.get("id")


def publish_carousel(base_url, ig_user_id, access_token, image_urls, caption):
    child_ids = []
    for img_url in image_urls[:10]:
        try:
            child = api_post(
                base_url,
                f"{ig_user_id}/media",
                {"image_url": img_url, "is_carousel_item": "true", "access_token": access_token},
            )
            wait_until_container_ready(base_url, child["id"], access_token)
            child_ids.append(child["id"])
        except Exception as exc:
            print(f"[YAYINCI] Carousel sayfa atlandı ({img_url}): {exc}")

    if not child_ids:
        raise RuntimeError("Carousel için hazır sayfa konteyneri oluşmadı.")
    if len(child_ids) == 1:
        published = api_post(
            base_url,
            f"{ig_user_id}/media",
            {"image_url": image_urls[0], "caption": caption, "access_token": access_token},
        )
        wait_until_container_ready(base_url, published["id"], access_token)
        res = api_post(base_url, f"{ig_user_id}/media_publish", {"creation_id": published["id"], "access_token": access_token})
        return res.get("id")

    carousel = api_post(
        base_url,
        f"{ig_user_id}/media",
        {"media_type": "CAROUSEL", "children": ",".join(child_ids), "caption": caption, "access_token": access_token},
    )
    wait_until_container_ready(base_url, carousel["id"], access_token)
    published = api_post(base_url, f"{ig_user_id}/media_publish", {"creation_id": carousel["id"], "access_token": access_token})
    return published.get("id")


def publish_story(base_url, ig_user_id, access_token, story_url):
    container = api_post(base_url, f"{ig_user_id}/media", {"image_url": story_url, "media_type": "STORIES", "access_token": access_token})
    story_id = container["id"]
    wait_until_container_ready(base_url, story_id, access_token)

    last_err = None
    for attempt in range(1, 4):
        try:
            published = api_post(base_url, f"{ig_user_id}/media_publish", {"creation_id": story_id, "access_token": access_token})
            return published.get("id")
        except RuntimeError as exc:
            last_err = exc
            msg = str(exc)
            if "2207006" in msg or "Medya bulunamadı" in msg or "does not exist" in msg:
                print(f"[YAYINCI] Hikaye henüz hazır değil (deneme {attempt}/3), bekleniyor...")
                time.sleep(6 * attempt)
                continue
            raise
    raise last_err


def make_job_fingerprint(job, manifest=None):
    src = {**(manifest or {}), **(job or {})}
    url = re.sub(r"[?#].*$", "", str(src.get("url") or "").strip().rstrip("/").lower())
    return hashlib.sha256(url.encode("utf-8")).hexdigest() if url else ""


def load_posted_history():
    data = read_json_safe(HISTORY_FILE, [])
    return data if isinstance(data, list) else []


def record_job_as_posted(job, manifest=None):
    fp = make_job_fingerprint(job, manifest)
    if not fp:
        return
    history = load_posted_history()
    if fp in {item.get("fingerprint") for item in history if isinstance(item, dict)}:
        return
    src = {**(manifest or {}), **(job or {})}
    clean_title = fix_mojibake(src.get("title", ""))
    history.append({
        "fingerprint": fp,
        "title": clean_title,
        "url": src.get("url", ""),
        "posted_at": int(time.time()),
    })
    write_json_atomic(HISTORY_FILE, history[-500:])


def advance_queue_after_success():
    if os.path.exists(CURRENT_JOB_FILE):
        os.remove(CURRENT_JOB_FILE)
    if os.path.exists(OUTPUT_DIR):
        for fname in os.listdir(OUTPUT_DIR):
            fpath = os.path.join(OUTPUT_DIR, fname)
            if os.path.isfile(fpath):
                os.remove(fpath)

    queue = read_json_safe(QUEUE_FILE, None)
    now_iso = datetime.now().isoformat(timespec="seconds")
    if isinstance(queue, dict) and isinstance(queue.get("urls"), list) and queue["urls"]:
        next_url = queue["urls"].pop(0)
        write_json_atomic(CURRENT_JOB_FILE, {"url": next_url, "selected_at": now_iso})
        write_json_atomic(QUEUE_FILE, queue)
    elif isinstance(queue, list) and queue:
        next_job = queue.pop(0)
        if isinstance(next_job, dict):
            next_job.setdefault("selected_at", now_iso)
            write_json_atomic(CURRENT_JOB_FILE, next_job)
        else:
            write_json_atomic(CURRENT_JOB_FILE, {"url": str(next_job), "selected_at": now_iso})
        write_json_atomic(QUEUE_FILE, queue)


def get_story_files(manifest):
    raw_stories = manifest.get("stories")
    if isinstance(raw_stories, list) and raw_stories:
        return [p for p in raw_stories if p and os.path.exists(p)]
    single_story = manifest.get("story")
    return [single_story] if single_story and os.path.exists(single_story) else []


def load_current_job():
    data = read_json_safe(CURRENT_JOB_FILE, {})
    return data if isinstance(data, dict) else {}


def run_publisher():
    if not os.path.exists(MANIFEST_FILE):
        print("[YAYINCI] manifest.json yok; atlandı.")
        return

    manifest = read_json_safe(MANIFEST_FILE, {})
    if not isinstance(manifest, dict) or manifest.get("status") == "empty":
        print("[YAYINCI] manifest boş veya geçersiz; atlandı.")
        return

    cfg = get_env_config()
    status = str(manifest.get("status") or "").lower()
    if status != "ready" and not cfg["allow_incomplete"]:
        print(f"[YAYINCI] manifest durumu '{status}' (ready değil); eksik broşür yayını durduruldu.")
        return

    post_files = [p for p in (manifest.get("posts") or []) if os.path.exists(p)]
    story_files = get_story_files(manifest)
    if not post_files and not story_files:
        print("[YAYINCI] Görsel yok.")
        return

    job = load_current_job()
    fp = make_job_fingerprint(job, manifest)
    posted_fps = {item.get("fingerprint") for item in load_posted_history() if isinstance(item, dict)}
    if fp and fp in posted_fps:
        print("[YAYINCI] Zaten paylaşılmış, atlanıyor.")
        advance_queue_after_success()
        return

    if not cfg["ig_user_id"] or not cfg["ig_access_token"]:
        raise RuntimeError("IG_USER_ID veya IG_ACCESS_TOKEN eksik.")
    if not cfg["media_base_url"]:
        raise RuntimeError("media_base_url eksik.")

    base_url, active_ig_user_id = resolve_graph_target(cfg["ig_user_id"], cfg["ig_access_token"], cfg["preferred_host"])
    title = fix_mojibake(job.get("title") or manifest.get("title") or "Güncel Aktüel Broşür")
    duration = fix_mojibake(job.get("duration") or manifest.get("duration") or "")
    url = (job.get("url") or manifest.get("url") or "").strip()
    caption = build_post_caption(title, duration, url)

    post_urls = [to_public_media_url(p, cfg["media_base_url"]) for p in post_files]
    story_urls = [to_public_media_url(s, cfg["media_base_url"]) for s in story_files]

    post_published = False
    if post_urls:
        if len(post_urls) == 1:
            publish_single_photo(base_url, active_ig_user_id, cfg["ig_access_token"], post_urls[0], caption)
        else:
            publish_carousel(base_url, active_ig_user_id, cfg["ig_access_token"], post_urls, caption)
        post_published = True

    story_published = False
    for idx, s_url in enumerate(story_urls, start=1):
        if idx > 1 or post_urls:
            time.sleep(STORY_PUBLISH_DELAY_SEC)
        try:
            publish_story(base_url, active_ig_user_id, cfg["ig_access_token"], s_url)
            story_published = True
        except RuntimeError as exc:
            msg = str(exc)
            if "2207006" in msg or "Medya bulunamadı" in msg or "does not exist" in msg:
                print(f"[YAYINCI] Hikaye atlandı ({s_url}): {msg}")
                continue
            raise

    if post_published or story_published:
        record_job_as_posted(job, manifest)
        advance_queue_after_success()


if __name__ == "__main__":
    run_publisher()
