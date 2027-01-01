import os, re, json, time, random, threading, html, urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
import requests

TOKEN = os.environ["BOT_TOKEN"]
API = f"https://api.telegram.org/bot{TOKEN}"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}
PER = 6
state = {}  # chat_id -> (query, offset)

CATS = [["权威头像", "压迫感头像", "黑白头像"], ["动漫头像", "二次元日漫头像", "情侣头像"], ["黑色系头像", "忧郁头像", "萌系头像"], ["ins高级头像", "男生头像", "女生头像"], ["动漫壁纸", "风景壁纸", "随机壁纸"]]
KB = {"keyboard": [[{"text": c} for c in row] for row in CATS], "resize_keyboard": True}
HELP = ("你好！点下面分类，或发关键词我就直接给你搜图：\n"
        "• 直接发：搜头像，比如「猫咪」「情侣」\n"
        "• 壁纸 关键词：搜壁纸，比如「壁纸 星空」\n"
        "• /random 随机来一组壁纸\n"
        "每组下面有「换一批」按钮。")

def bing(q, first):
    r = requests.get("https://www.bing.com/images/async", headers=UA, timeout=20,
                     params={"q": q, "first": first, "count": 35, "mmasync": 1, "adlt": "strict"})
    urls = re.findall(r'murl&quot;:&quot;(.*?)&quot;', r.text)
    seen, out = set(), []
    for u in urls:
        u = html.unescape(u)
        if u not in seen:
            seen.add(u); out.append(u)
    return out

def duitang(q, start):
    try:
        r = requests.get("https://www.duitang.com/napi/blog/list/by_search/", headers=UA, timeout=15,
                         params={"kw": q, "start": start, "limit": 24})
        out = []
        for x in r.json().get("data", {}).get("object_list", []):
            ph = x.get("photo") or {}
            w, h = ph.get("width") or 0, ph.get("height") or 0
            if not ph.get("path") or min(w, h) < 400:
                continue
            if "头像" in q and not (0.8 < w / max(h, 1) < 1.25):
                continue  # 头像只要方图
            out.append(ph["path"])
        return out
    except Exception:
        return []

def wallhaven_random():
    r = requests.get("https://wallhaven.cc/api/v1/search", timeout=20,
                     params={"purity": "100", "sorting": "random", "atleast": "1080x1920"})
    return [d["path"] for d in r.json().get("data", [])]

from io import BytesIO
from PIL import Image

def clean(b):
    # 裁掉底部和右侧边缘，去掉常见的角落水印
    im = Image.open(BytesIO(b)).convert("RGB")
    w, h = im.size
    im = im.crop((0, 0, w, int(h * 0.92)))  # 去底部水印
    if abs(w - h) < w * 0.25:  # 方图居中裁回正方形，顺带切掉右下角
        nh = im.size[1]; left = (w - nh) // 2 + max(0, (w - nh) // 4)
        im = im.crop((left, 0, left + nh, nh))
    o = BytesIO(); im.save(o, "JPEG", quality=92); return o.getvalue()

def fetch(u):
    try:
        r = requests.get(u, headers=UA, timeout=12)
        ct = r.headers.get("content-type", "")
        if r.ok and ct.startswith("image") and 5000 < len(r.content) < 9_000_000 and "gif" not in ct:
            return clean(r.content)
    except Exception:
        pass
    return None

from concurrent.futures import ThreadPoolExecutor
POOL = ThreadPoolExecutor(16)

def send_group(chat, urls, caption):
    files, media = {}, []
    blobs = list(POOL.map(fetch, urls[:PER * 2]))
    for b in blobs:
        if len(media) >= PER: break
        if not b: continue
        k = f"p{len(media)}"
        files[k] = (k + ".jpg", b)
        media.append({"type": "photo", "media": f"attach://{k}"})
    if not media:
        return False
    media[0]["caption"] = caption
    requests.post(f"{API}/sendMediaGroup", data={"chat_id": chat, "media": json.dumps(media)}, files=files, timeout=60)
    return True

def more_button(chat):
    requests.post(f"{API}/sendMessage", json={"chat_id": chat, "text": "还想要？",
        "reply_markup": {"inline_keyboard": [[{"text": "🔄 换一批", "callback_data": "more"}]]}}, timeout=20)

def search(chat, q, offset):
    name = "随机壁纸" if q == "__random__" else q
    tip = requests.post(f"{API}/sendMessage", json={"chat_id": chat, "text": f"🔍 正在搜索「{name}」，马上就好…"}, timeout=10).json()
    tip_id = tip.get("result", {}).get("message_id")
    requests.post(f"{API}/sendChatAction", json={"chat_id": chat, "action": "upload_photo"}, timeout=10)
    if q == "__random__":
        urls = wallhaven_random(); random.shuffle(urls)
    else:
        urls = []
        for st in (offset, offset + 24, offset + 48):
            urls += duitang(q, st)
            if len(urls) >= PER * 2: break
    ok = send_group(chat, urls, f"✨ {name}")
    if tip_id:
        requests.post(f"{API}/deleteMessage", json={"chat_id": chat, "message_id": tip_id}, timeout=10)
    if ok:
        state[chat] = (q, offset + 72 if q != "__random__" else 0)
        more_button(chat)
    else:
        requests.post(f"{API}/sendMessage", json={"chat_id": chat, "text": "没搜到，换个词试试～"}, timeout=20)

def handle(u):
    if "callback_query" in u:
        cq = u["callback_query"]; chat = cq["message"]["chat"]["id"]
        requests.post(f"{API}/answerCallbackQuery", json={"callback_query_id": cq["id"]}, timeout=10)
        if chat in state:
            q, off = state[chat]; search(chat, q, off)
        return
    m = u.get("message") or {}
    t = (m.get("text") or "").strip(); chat = m.get("chat", {}).get("id")
    if not t or not chat: return
    if t.startswith("/start") or t.startswith("/help"):
        requests.post(f"{API}/sendMessage", json={"chat_id": chat, "text": HELP, "reply_markup": KB}, timeout=20); return
    if t == "随机壁纸":
        search(chat, "__random__", 0); return
    if t.endswith("壁纸") and len(t) > 2:
        search(chat, t, 0); return
    if t.startswith("/random"):
        search(chat, "__random__", 0); return
    if t.startswith("壁纸"):
        kw = t[2:].strip() or "高清"
        search(chat, f"{kw}壁纸", 0); return
    kw = t.lstrip("/").strip()
    search(chat, kw if ("头像" in kw or "壁纸" in kw) else f"{kw}头像", 0)

def poll():
    off = 0
    while True:
        try:
            r = requests.get(f"{API}/getUpdates", params={"timeout": 50, "offset": off}, timeout=60).json()
            for u in r.get("result", []):
                off = u["update_id"] + 1
                threading.Thread(target=handle, args=(u,), daemon=True).start()
        except Exception as e:
            print("poll error", e); time.sleep(5)

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"ok")
    def log_message(self, *a): pass

if __name__ == "__main__":
    requests.post(f"{API}/deleteWebhook", timeout=20)
    requests.post(f"{API}/setMyCommands", json={"commands": [
        {"command": "start", "description": "使用说明"}, {"command": "random", "description": "随机壁纸"}]}, timeout=20)
    threading.Thread(target=lambda: HTTPServer(("0.0.0.0", int(os.environ.get("PORT", 8080))), H).serve_forever(), daemon=True).start()
    poll()
