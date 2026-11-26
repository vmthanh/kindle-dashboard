#!/usr/bin/env python3
"""Vẽ dashboard lịch + todo cho Kindle Paperwhite 11th gen (1236x1648, xám).

Dữ liệu thật (dùng trong GitHub Actions):
    GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, GOOGLE_REFRESH_TOKEN  (biến môi trường)
    python render.py --out _site/dashboard.png

Xem trước bằng dữ liệu mẫu:
    python render.py --sample sample.json --out preview.png
"""
from __future__ import annotations

import argparse
import json
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFont

# ---------------------------------------------------------------- cấu hình
# Điểm ảnh thật của màn Kindle. Mặc định Paperwhite 11th gen (PW5) 1236x1648.
# PW6 (12th gen, 2024) = 1264x1680 · PW4 (10th gen) = 1072x1448 → đặt DASH_W / DASH_H trong update.yml
PW = int(os.environ.get("DASH_W") or 1236)
PH = int(os.environ.get("DASH_H") or 1648)
# Phóng to toàn bộ bố cục (chữ + khoảng cách). 1.0 = cỡ gốc, 1.3 = to hơn 30%.
SCALE = float(os.environ.get("DASH_SCALE", "1.3"))
W, H = round(PW / SCALE), round(PH / SCALE)   # kích thước "logic" dùng khi bố trí
TZ = ZoneInfo(os.environ.get("DASH_TZ", "Asia/Ho_Chi_Minh"))
# Bỏ qua các lịch có tên trong danh sách này (phân tách bằng dấu phẩy)
# Bố cục (biến DASH_LAYOUT): lich = ngày + thời tiết ở đầu (mặc định) · claude = bỏ đầu trang, mục Claude to ở trên cùng
TITLE = os.environ.get("DASH_TITLE") or "Claude"   # tiêu đề bố cục "claude"
LAYOUT = (os.environ.get("DASH_LAYOUT") or "lich").strip().lower()
SKIP_CALENDARS = {s.strip() for s in os.environ.get("DASH_SKIP_CALENDARS", "").split(",") if s.strip()}

FONT_DIR = Path(__file__).parent / "fonts"
BLACK, DARK, MID, LIGHT, PALE, WHITE = 0, 60, 120, 180, 225, 255
MARGIN = round(72 / SCALE ** 0.5)   # lề tăng ít hơn chữ để không phí chỗ

THU = ["Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật"]


def font(weight: str, size: int) -> ImageFont.FreeTypeFont:
    for p in (FONT_DIR / f"Inter-{weight}.otf",
              Path(f"/usr/share/fonts/truetype/dejavu/DejaVuSans{'-Bold' if weight in ('Bold', 'SemiBold') else ''}.ttf")):
        if p.exists():
            return ImageFont.truetype(str(p), round(size * SCALE))
    return ImageFont.load_default(round(size * SCALE))


class ScaledDraw:
    """Vẽ theo toạ độ logic, tự nhân SCALE sang điểm ảnh thật (chữ vẫn nét căng)."""

    def __init__(self, img):
        self._img = img
        self._d = ImageDraw.Draw(img)

    @staticmethod
    def _xy(v):
        if isinstance(v, (list, tuple)) and v and isinstance(v[0], (list, tuple)):
            return [(x * SCALE, y * SCALE) for x, y in v]
        return [c * SCALE for c in v]

    @staticmethod
    def _kw(kw):
        for k in ("width", "radius"):
            if k in kw:
                kw[k] = max(1, round(kw[k] * SCALE))
        return kw

    def textlength(self, text, font):
        return self._d.textlength(text, font=font) / SCALE

    def text(self, xy, text, **kw):
        self._d.text((xy[0] * SCALE, xy[1] * SCALE), text, **kw)

    def line(self, xy, **kw):
        self._d.line(self._xy(xy), **self._kw(kw))

    def polygon(self, xy, **kw):
        self._d.polygon(self._xy(xy), **self._kw(kw))

    def ellipse(self, xy, **kw):
        self._d.ellipse(self._xy(xy), **self._kw(kw))

    def rounded_rectangle(self, xy, **kw):
        self._d.rounded_rectangle(self._xy(xy), **self._kw(kw))


# ---------------------------------------------------------------- dữ liệu
@dataclass
class Event:
    title: str
    start: datetime | None  # None = cả ngày
    end: datetime | None
    location: str = ""
    calendar: str = ""

    @property
    def all_day(self) -> bool:
        return self.start is None


@dataclass
class Task:
    title: str
    due: date | None
    list_name: str = ""
    notes: str = ""


def _google_session():
    import requests

    r = requests.post("https://oauth2.googleapis.com/token", data={
        "client_id": os.environ["GOOGLE_CLIENT_ID"],
        "client_secret": os.environ["GOOGLE_CLIENT_SECRET"],
        "refresh_token": os.environ["GOOGLE_REFRESH_TOKEN"],
        "grant_type": "refresh_token",
    }, timeout=30)
    r.raise_for_status()
    s = requests.Session()
    s.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
    return s


def _get_all(s, url, params=None):
    params = dict(params or {})
    while True:
        r = s.get(url, params=params, timeout=30)
        r.raise_for_status()
        data = r.json()
        yield from data.get("items", [])
        if not data.get("nextPageToken"):
            return
        params["pageToken"] = data["nextPageToken"]


def fetch_google(today: date) -> tuple[list[Event], list[Task]]:
    s = _google_session()
    t0 = datetime.combine(today, time.min, TZ)
    t1 = t0 + timedelta(days=2)

    events: list[Event] = []
    for cal in _get_all(s, "https://www.googleapis.com/calendar/v3/users/me/calendarList"):
        name = cal.get("summaryOverride") or cal.get("summary", "")
        if name in SKIP_CALENDARS or cal.get("selected") is False:
            continue
        for e in _get_all(s, f"https://www.googleapis.com/calendar/v3/calendars/{cal['id']}/events", {
            "timeMin": t0.isoformat(), "timeMax": t1.isoformat(),
            "singleEvents": "true", "orderBy": "startTime", "maxResults": 100,
        }):
            if e.get("status") == "cancelled":
                continue
            if any(a.get("self") and a.get("responseStatus") == "declined" for a in e.get("attendees", [])):
                continue
            st, en = e.get("start", {}), e.get("end", {})
            if "dateTime" in st:
                start = datetime.fromisoformat(st["dateTime"]).astimezone(TZ)
                end = datetime.fromisoformat(en["dateTime"]).astimezone(TZ)
                events.append(Event(e.get("summary", "(Không tiêu đề)"), start, end, e.get("location", ""), name))
            else:
                d0, d1 = date.fromisoformat(st["date"]), date.fromisoformat(en["date"])
                # mỗi ngày của sự kiện cả ngày -> ghi lại ngày bắt đầu bằng end=None, start=None
                for i in range((d1 - d0).days):
                    d = d0 + timedelta(days=i)
                    if today <= d <= today + timedelta(days=1):
                        ev = Event(e.get("summary", "(Không tiêu đề)"), None, None, e.get("location", ""), name)
                        ev.__dict__["day"] = d
                        events.append(ev)

    return events, []   # phần việc cần làm đã bỏ


def parse_payload(data: dict, today: date) -> tuple[list[Event], list[Task]]:
    """Đọc JSON từ Google Apps Script (apps_script.gs)."""
    events: list[Event] = []
    for e in data.get("events", []):
        name = e.get("calendar", "")
        if name in SKIP_CALENDARS:
            continue
        if e.get("allDay"):
            d0 = date.fromisoformat(e["startDate"])
            d1 = date.fromisoformat(e.get("endDate") or e["startDate"])
            if d1 <= d0:
                d1 = d0 + timedelta(days=1)
            d = d0
            while d < d1:
                if today <= d <= today + timedelta(days=1):
                    ev = Event(e["title"], None, None, e.get("location", ""), name)
                    ev.__dict__["day"] = d
                    events.append(ev)
                d += timedelta(days=1)
        else:
            start = datetime.fromisoformat(e["start"].replace("Z", "+00:00")).astimezone(TZ)
            end = datetime.fromisoformat(e["end"].replace("Z", "+00:00")).astimezone(TZ)
            events.append(Event(e["title"], start, end, e.get("location", ""), name))
    tasks = [Task(t["title"], date.fromisoformat(t["due"]) if t.get("due") else None,
                  t.get("list", ""), t.get("notes", "")) for t in data.get("tasks", [])]
    return events, tasks


def fetch_appscript(url: str, today: date) -> tuple[list[Event], list[Task]]:
    import requests

    r = requests.get(url, timeout=60)
    r.raise_for_status()
    data = r.json()
    if "error" in data:
        raise SystemExit(f"Apps Script báo lỗi: {data['error']} (kiểm tra token trong DATA_URL)")
    global CLAUDE_USAGE
    CLAUDE_USAGE = data.get("claude")
    if CLAUDE_USAGE:
        fb = _find_fable(CLAUDE_USAGE)
        print("Fable:", f"{fb.get('utilization')}%" if fb else "không thấy trong số liệu")
    return parse_payload(data, today)


# ---------------------------------------------------------------- email + chi phí API
API_USAGE: dict | None = None   # {"Claude API": {"cost", "tokens", "error"}, "OpenAI API": {...}}


def _sum_tokens(row: dict, keys) -> int:
    n = 0
    for k in keys:
        v = row.get(k)
        if isinstance(v, dict):
            n += sum(x for x in v.values() if isinstance(x, (int, float)))
        elif isinstance(v, (int, float)):
            n += v
    return int(n)


def _paged(s, url, params, page_param="page") -> list[dict]:
    """Gom mọi bucket của API báo cáo (Anthropic & OpenAI đều dùng has_more + next_page)."""
    out, params = [], dict(params)
    for _ in range(10):
        r = s.get(url, params=params, timeout=30)
        r.raise_for_status()
        j = r.json()
        out.extend(j.get("data") or [])
        if not j.get("has_more") or not j.get("next_page"):
            break
        params[page_param] = j["next_page"]
    return out


def fetch_anthropic(key: str, month0: datetime, day0: datetime) -> dict:
    import requests
    s = requests.Session()
    s.headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
    base = "https://api.anthropic.com/v1/organizations"
    res: dict = {"cost": None, "tokens": None, "error": None}
    try:
        buckets = _paged(s, f"{base}/cost_report", {"starting_at": month0.strftime("%Y-%m-%dT%H:%M:%SZ"), "limit": 31})
        total = sum(float(r.get("amount") or 0) for b in buckets for r in b.get("results") or [])
        # Tài liệu Anthropic ghi amount là chuỗi số thập phân. Nếu số hiện ra gấp 100 lần
        # so với trang Billing trên console thì đặt ANTHROPIC_AMOUNT_IN_CENTS = "0".
        if os.environ.get("ANTHROPIC_AMOUNT_IN_CENTS", "1") == "1":
            total /= 100
        res["cost"] = total
        buckets = _paged(s, f"{base}/usage_report/messages", {
            "starting_at": day0.strftime("%Y-%m-%dT%H:%M:%SZ"), "bucket_width": "1d", "limit": 1})
        res["tokens"] = sum(_sum_tokens(r, ("uncached_input_tokens", "cache_read_input_tokens",
                                            "cache_creation", "output_tokens"))
                            for b in buckets for r in b.get("results") or [])
    except Exception as e:   # không để lỗi API làm hỏng cả dashboard
        res["error"] = str(e)[:120]
        print("Anthropic:", res["error"])
    return res


def fetch_openai(key: str, month0: datetime, day0: datetime) -> dict:
    import requests
    s = requests.Session()
    s.headers.update({"Authorization": f"Bearer {key}"})
    base = "https://api.openai.com/v1/organization"
    res: dict = {"cost": None, "tokens": None, "error": None}
    try:
        buckets = _paged(s, f"{base}/costs", {"start_time": int(month0.timestamp()), "bucket_width": "1d", "limit": 31})
        res["cost"] = sum(float(((r.get("amount") or {}).get("value")) or 0)
                          for b in buckets for r in b.get("results") or [])
        buckets = _paged(s, f"{base}/usage/completions", {
            "start_time": int(day0.timestamp()), "bucket_width": "1d", "limit": 1})
        res["tokens"] = sum(_sum_tokens(r, ("input_tokens", "output_tokens"))
                            for b in buckets for r in b.get("results") or [])
    except Exception as e:
        res["error"] = str(e)[:120]
        print("OpenAI:", res["error"])
    return res


def fetch_api_usage(now: datetime) -> dict | None:
    """Chi phí tháng này + token hôm nay. Cả hai API tính ngày theo UTC (7:00 sáng giờ VN)."""
    utc = now.astimezone(ZoneInfo("UTC"))
    day0 = utc.replace(hour=0, minute=0, second=0, microsecond=0)
    month0 = day0.replace(day=1)
    out = {}
    if os.environ.get("ANTHROPIC_ADMIN_KEY"):
        out["Claude API"] = fetch_anthropic(os.environ["ANTHROPIC_ADMIN_KEY"], month0, day0)
    if os.environ.get("OPENAI_ADMIN_KEY"):
        out["OpenAI API"] = fetch_openai(os.environ["OPENAI_ADMIN_KEY"], month0, day0)
    return out or None


def _short(n: int | None) -> str:
    if n is None:
        return "--"
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if n >= div:
            return f"{n / div:.1f}".rstrip("0").rstrip(".") + suf
    return str(n)


def draw_api(d, y: int) -> int:
    """Khối gọn: chi phí API tháng này (Claude / OpenAI) + token hôm nay. Trả về y mới."""
    if not API_USAGE:
        return y
    f_lab, f_big, f_cap = font("Bold", 24), font("Bold", 30), font("Regular", 22)
    items = list(API_USAGE.items())
    gap = 40
    col_w = (W - 2 * MARGIN - gap * (len(items) - 1)) / len(items)
    for i, (name, v) in enumerate(items):
        x0 = MARGIN + i * (col_w + gap)
        d.text((x0, y + 4), name.upper(), font=f_lab, fill=BLACK)
        cost = "lỗi" if v.get("error") else ("--" if v.get("cost") is None else f"${v['cost']:,.2f}")
        d.text((x0 + col_w - d.textlength(cost, font=f_big), y - 2), cost, font=f_big, fill=BLACK)
        cap = "kiểm tra admin key" if v.get("error") else f"tháng này · {_short(v.get('tokens'))} token hôm nay"
        d.text((x0, y + 42), fit(d, cap, f_cap, col_w), font=f_cap, fill=MID)
    y += 80
    d.line([(MARGIN, y), (W - MARGIN, y)], fill=PALE, width=2)
    return y + 28


# ---------------------------------------------------------------- ảnh đẹp ngẫu nhiên
# DASH_IMAGE_SOURCE: picsum (ảnh chụp, mặc định) · artic (tranh cổ điển, Art Institute of Chicago)
#                    · apod (ảnh thiên văn NASA) · unsplash (cần UNSPLASH_ACCESS_KEY)
#                    · nhiều nguồn cách nhau dấu phẩy, ví dụ "picsum,artic,apod" = mỗi lượt đổi ảnh chọn 1 nguồn
#                    · none = tắt ảnh
# DASH_IMAGE_QUERY: chủ đề cho artic / unsplash (vd "landscape", "mountain", "ocean")
# DASH_IMAGE_CHANGE_MIN: bao nhiêu phút đổi ảnh mới một lần (mặc định 60)
PHOTO: tuple | None = None   # (PIL.Image, chú thích)
UA = {"User-Agent": "kindle-dashboard (github.com)"}


def _get_image(url: str, **kw):
    import io
    import requests
    r = requests.get(url, timeout=40, headers=UA, **kw)
    r.raise_for_status()
    return Image.open(io.BytesIO(r.content)).convert("RGB"), r


def _photo_picsum(rng, w, h, query):
    import requests
    seed = rng.randrange(10 ** 9)
    img, r = _get_image(f"https://picsum.photos/seed/{seed}/{w}/{h}")
    pid = r.headers.get("picsum-id")
    if not pid:
        m = re.search(r"/id/(\d+)/", r.url)
        pid = m.group(1) if m else None
    author = ""
    if pid:
        try:
            author = requests.get(f"https://picsum.photos/id/{pid}/info", timeout=15, headers=UA).json().get("author", "")
        except Exception:
            pass
    return img, (f"Ảnh: {author} · Unsplash qua Picsum" if author else "Ảnh: Lorem Picsum")


def _photo_artic(rng, w, h, query):
    import requests
    base = "https://api.artic.edu/api/v1/artworks/search"
    params = {"q": query or "landscape", "query[term][is_public_domain]": "true",
              "fields": "id,title,artist_title,date_display,image_id", "limit": 1}
    total = requests.get(base, params={**params, "page": 1}, timeout=30, headers=UA).json()["pagination"]["total"]
    total = max(1, min(total, 1000))   # API chỉ cho phân trang trong 10.000 kết quả đầu
    for _ in range(5):
        item = requests.get(base, params={**params, "page": rng.randint(1, total)}, timeout=30, headers=UA).json()["data"][0]
        if item.get("image_id"):
            img, _r = _get_image(f"https://www.artic.edu/iiif/2/{item['image_id']}/full/843,/0/default.jpg")
            who = ", ".join(x for x in (item.get("artist_title"), item.get("date_display")) if x)
            return img, f"{item.get('title', '')}" + (f" — {who}" if who else "") + " · Art Institute of Chicago"
    raise RuntimeError("artic: không tìm được tranh có ảnh")


def _photo_apod(rng, w, h, query):
    import requests
    key = os.environ.get("NASA_API_KEY") or "DEMO_KEY"
    first, last = date(2000, 1, 1), datetime.now(TZ).date() - timedelta(days=1)
    for _ in range(6):   # một số ngày là video → thử ngày khác
        day = first + timedelta(days=rng.randrange((last - first).days))
        j = requests.get("https://api.nasa.gov/planetary/apod", params={"api_key": key, "date": day.isoformat()},
                         timeout=30, headers=UA).json()
        if j.get("media_type") == "image" and j.get("url"):
            img, _r = _get_image(j["url"])
            credit = (j.get("copyright") or "NASA").replace("\n", " ").strip()
            return img, f"{j.get('title', '')} — {credit} · NASA APOD {day:%d/%m/%Y}"
    raise RuntimeError("apod: không gặp ngày nào có ảnh")


def _photo_unsplash(rng, w, h, query):
    import requests
    key = os.environ.get("UNSPLASH_ACCESS_KEY")
    if not key:
        raise RuntimeError("unsplash: thiếu secret UNSPLASH_ACCESS_KEY")
    hdr = {**UA, "Authorization": f"Client-ID {key}", "Accept-Version": "v1"}
    params = {"orientation": "landscape" if w >= h else "portrait", "content_filter": "high"}
    if query:
        params["query"] = query
    j = requests.get("https://api.unsplash.com/photos/random", params=params, headers=hdr, timeout=30).json()
    img, _r = _get_image(j["urls"]["raw"], params={"w": w, "h": h, "fit": "crop", "fm": "jpg", "q": 80})
    try:   # Unsplash yêu cầu báo lượt tải về khi dùng ảnh
        requests.get(j["links"]["download_location"], headers=hdr, timeout=15)
    except Exception:
        pass
    return img, f"Ảnh: {j['user']['name']} · Unsplash"


PHOTO_SOURCES = {"picsum": _photo_picsum, "artic": _photo_artic, "apod": _photo_apod, "unsplash": _photo_unsplash}


def fetch_photo(now: datetime) -> tuple | None:
    """Lấy 1 ảnh đẹp. Cùng một khung giờ (DASH_IMAGE_CHANGE_MIN) luôn ra cùng ảnh, để ảnh không đổi mỗi 15 phút."""
    import random
    srcs = [x.strip().lower() for x in os.environ.get("DASH_IMAGE_SOURCE", "picsum").split(",") if x.strip()]
    if not srcs or srcs == ["none"]:
        return None
    every = max(15, int(os.environ.get("DASH_IMAGE_CHANGE_MIN") or 60))
    rng = random.Random(int(now.timestamp()) // (every * 60))
    query = os.environ.get("DASH_IMAGE_QUERY", "").strip()
    first = srcs[rng.randrange(len(srcs))]
    for name in [first] + [x for x in srcs if x != first] + (["picsum"] if "picsum" not in srcs else []):
        fn = PHOTO_SOURCES.get(name)
        if not fn:
            print("Nguồn ảnh không hợp lệ:", name)
            continue
        try:
            img, cap = fn(rng, PW, round(PH * 0.45), query)
            print("Đã lấy ảnh:", cap)
            return img, cap
        except Exception as e:
            print(f"Lấy ảnh từ {name} lỗi: {str(e)[:120]}")
    return None


def _eink(img: Image.Image, w: int, h: int) -> Image.Image:
    """Cắt vừa khung, chuyển xám, tăng tương phản, dither về 16 mức xám của màn e-ink."""
    from PIL import ImageOps
    g = ImageOps.fit(img, (w, h), method=Image.LANCZOS).convert("L")
    g = ImageOps.autocontrast(g, cutoff=1)
    pal = Image.new("P", (1, 1))
    pal.putpalette([v for i in range(16) for v in (i * 17,) * 3] + [0] * (768 - 48))
    return g.convert("RGB").quantize(palette=pal, dither=Image.Dither.FLOYDSTEINBERG).convert("L")


def draw_photo(img: Image.Image, d, y0: float, y1: float) -> None:
    """Dán ảnh vào vùng [y0, y1] (toạ độ logic), bo góc, chú thích nhỏ phía dưới."""
    if not PHOTO:
        return
    photo, cap = PHOTO
    cap_h = 36
    x0p, y0p = round(MARGIN * SCALE), round(y0 * SCALE)
    x1p, y1p = round((W - MARGIN) * SCALE), round((y1 - cap_h) * SCALE)
    if y1p - y0p < 80:
        return
    pic = _eink(photo, x1p - x0p, y1p - y0p)
    mask = Image.new("L", pic.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, pic.size[0] - 1, pic.size[1] - 1], radius=round(18 * SCALE), fill=255)
    img.paste(pic, (x0p, y0p), mask)
    fc = font("Regular", 22)
    d.text((MARGIN, y1 - cap_h + 8), fit(d, cap, fc, W - 2 * MARGIN), font=fc, fill=MID)


# ---------------------------------------------------------------- mức dùng Claude
CLAUDE_USAGE: dict | None = None   # {"five_hour": {"utilization", "resets_at"}, "seven_day": {...}, "fetched_at"}
THU_NGAN = ["T2", "T3", "T4", "T5", "T6", "T7", "CN"]


def _reset_label(iso: str | None, now: datetime) -> str:
    if not iso:
        return ""
    try:
        t = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(TZ)
    except ValueError:
        return ""
    if t.date() == now.date():
        return f"đặt lại {t:%H:%M}"
    return f"đặt lại {THU_NGAN[t.weekday()]} {t:%H:%M}"


def draw_claude(d, y: int, usage: dict, now: datetime) -> int:
    """Hai thanh: phiên 5 giờ + giới hạn tuần. Trả về y mới."""
    f_lab, f_pct, f_small = font("Bold", 24), font("Bold", 30), font("Regular", 22)
    d.text((MARGIN, y), "CLAUDE", font=f_lab, fill=BLACK)
    fetched = usage.get("fetched_at")
    if fetched:
        try:
            ft = datetime.fromisoformat(fetched.replace("Z", "+00:00")).astimezone(TZ)
            age = (now - ft).total_seconds() / 3600
            if age > 2:
                note = f"số liệu cũ, lúc {ft:%H:%M %d/%m}"
                d.text((W - MARGIN - d.textlength(note, font=f_small), y + 2), note, font=f_small, fill=MID)
        except ValueError:
            pass
    y += 38
    gap = 40
    col_w = (W - 2 * MARGIN - gap) / 2
    for i, (key, name) in enumerate((("five_hour", "Phiên hiện tại"), ("seven_day", "Tuần này"))):
        x0 = MARGIN + i * (col_w + gap)
        v = (usage.get(key) or {})
        pct = v.get("utilization")
        pct_txt = "--" if pct is None else f"{round(pct)}%"
        d.text((x0, y), name, font=font("Medium", 24), fill=DARK)
        d.text((x0 + col_w - d.textlength(pct_txt, font=f_pct), y - 4), pct_txt, font=f_pct, fill=BLACK)
        by = y + 38
        d.rounded_rectangle([x0, by, x0 + col_w, by + 16], radius=8, outline=BLACK, width=2)
        if pct:
            fill_w = max(16, col_w * min(pct, 100) / 100)
            d.rounded_rectangle([x0, by, x0 + fill_w, by + 16], radius=8, fill=BLACK)
        d.text((x0, by + 24), _reset_label(v.get("resets_at"), now), font=f_small, fill=MID)
    return y + 92


def _remaining(iso: str | None, now: datetime) -> tuple[str, datetime | None]:
    """→ ("còn 2 giờ 05 phút", thời điểm đặt lại)"""
    if not iso:
        return "", None
    try:
        t = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(TZ)
    except ValueError:
        return "", None
    mins = max(0, int((t - now).total_seconds() // 60))
    days, rem = divmod(mins, 1440)
    hrs, m = divmod(rem, 60)
    if days:
        txt = f"còn {days} ngày {hrs} giờ"
    elif hrs:
        txt = f"còn {hrs} giờ {m:02d} phút"
    else:
        txt = f"còn {m} phút"
    return txt, t


def draw_claude_big(d, y: int, usage: dict | None, now: datetime) -> int:
    """Bố cục claude: Tuần này 1 khối rất to (số % gấp đôi) + hàng nhỏ Phiên 5 giờ | Fable."""
    # dòng tiêu đề: [logo.png nếu có trong repo] + TITLE
    x = MARGIN
    logo_path = next((p for p in Path(__file__).parent.iterdir() if p.name.lower() == "logo.png"), None)
    if logo_path:
        try:
            lg = Image.open(logo_path).convert("RGBA")
            lh = round(52 * SCALE)
            lg = lg.resize((max(1, round(lg.width * lh / lg.height)), lh), Image.LANCZOS)
            bg = Image.new("RGBA", lg.size, (255, 255, 255, 255))
            bg.alpha_composite(lg)
            d._img.paste(bg.convert("L"), (round(x * SCALE), round((y - 4) * SCALE)))
            x += lg.width / SCALE + 16
        except Exception as e:
            print("Không đọc được logo.png:", e)
    d.text((x, y + 22), TITLE, font=font("Bold", 42), fill=BLACK, anchor="lm")
    note, stale = "", False
    if usage and usage.get("fetched_at"):
        try:
            ft = datetime.fromisoformat(usage["fetched_at"].replace("Z", "+00:00")).astimezone(TZ)
            stale = (now - ft).total_seconds() > 7200
            note = (f"SỐ LIỆU CŨ · {ft:%H:%M %d/%m}" if stale else f"số liệu lúc {ft:%H:%M}")
        except ValueError:
            pass
    if note:
        fn = font("SemiBold" if stale else "Regular", 24)
        d.text((W - MARGIN - d.textlength(note, font=fn), y + 22), note, font=fn, fill=BLACK if stale else MID, anchor="lm")
    y += 12
    y += 48
    d.line([(MARGIN, y), (W - MARGIN, y)], fill=BLACK, width=6)
    y += 26
    if not usage:
        d.text((MARGIN, y), "Chưa có số liệu từ Mac mini.", font=font("Regular", 32), fill=MID)
        return y + 70

    week = usage.get("seven_day") or {}
    y = _claude_block(d, y, "Tuần này", week, now, timedelta(days=7), big=True)
    y += 4
    # hàng nhỏ 2 cột: Phiên 5 giờ | Fable
    gap = 44
    col_w = (W - 2 * MARGIN - gap) / 2
    fable = _find_fable(usage)
    _claude_mini(d, MARGIN, y, col_w, "Phiên 5 giờ", usage.get("five_hour") or {}, now)
    _claude_mini(d, MARGIN + col_w + gap, y, col_w, "Fable", fable, now,
                 empty="chưa có số liệu Fable")
    return y + 140


def _find_fable(usage: dict) -> dict | None:
    """Tìm mức dùng Fable. API đặt nó trong danh sách "limits" (kind weekly_scoped,
    scope.model.display_name = "Fable"); Apps Script gửi kèm bản thô trong trường "raw"."""
    key = os.environ.get("DASH_FABLE_KEY", "").strip()
    if key and isinstance(usage.get(key), dict):
        return usage[key]
    limits = usage.get("limits")
    if limits is None and usage.get("raw"):
        try:
            limits = json.loads(usage["raw"]).get("limits")
        except (ValueError, AttributeError):
            limits = None
    for lim in limits or []:
        if not isinstance(lim, dict):
            continue
        scope = lim.get("scope") or {}
        name = ((scope.get("model") or {}).get("display_name") or "") if isinstance(scope, dict) else ""
        if "fable" in name.lower():
            return {"utilization": lim.get("percent"), "resets_at": lim.get("resets_at")}
    for k, v in usage.items():
        if isinstance(v, dict) and ("fable" in k.lower() or "mythos" in k.lower()):
            return v
    return None


def _pct_text(d, x, y, pct, fp):
    """Vẽ số % với các chữ số rộng bằng nhau (thẳng cột). y = tâm dọc."""
    pct_txt = "--" if pct is None else f"{round(pct):02d}%"
    cell = max(d.textlength(c, font=fp) for c in "0123456789")
    for c in pct_txt:
        cw = d.textlength(c, font=fp)
        if c.isdigit():
            d.text((x + (cell - cw) / 2, y), c, font=fp, fill=BLACK, anchor="lm")
            x += cell
        else:
            d.text((x, y), c, font=fp, fill=BLACK, anchor="lm")
            x += cw
    return x


def _status(pct):
    return ("Thoải mái" if pct < 50 else "Vừa phải" if pct < 80
            else "Sắp chạm giới hạn" if pct < 100 else "Đã hết, chờ đặt lại")


def _claude_block(d, y, name, v, now, span, big=False):
    """Khối to: số % rất to (gấp đôi) bên trái; bên phải tên + trạng thái + đặt lại; dưới là thanh dày toàn chiều ngang."""
    pct = v.get("utilization")
    left, reset_at = _remaining(v.get("resets_at"), now)
    elapsed = min(max(1 - (reset_at - now) / span, 0), 1) if reset_at else None
    fp = font("Bold", 208)
    x_end = _pct_text(d, MARGIN - 8, y + 84, pct, fp)
    rx = x_end + 34
    d.text((rx, y + 14), name.upper(), font=font("Bold", 34), fill=BLACK)
    if pct is not None:
        status = _status(pct)
        fs = font("SemiBold", 32)
        if pct >= 80:   # cảnh báo: chữ trắng trên nền đen
            sw = d.textlength(status, font=fs)
            d.rounded_rectangle([rx, y + 60, rx + sw + 32, y + 106], radius=23, fill=BLACK)
            d.text((rx + 16, y + 83), status, font=fs, fill=WHITE, anchor="lm")
        else:
            d.text((rx, y + 83), status, font=fs, fill=DARK, anchor="lm")
    fi = font("Medium", 26)
    if reset_at:
        when = f"{reset_at:%H:%M}" if reset_at.date() == now.date() else f"{THU_NGAN[reset_at.weekday()]} {reset_at:%H:%M}"
        d.text((rx, y + 124), f"đặt lại {when}", font=fi, fill=DARK, anchor="lm")
        d.text((rx, y + 158), left, font=fi, fill=DARK, anchor="lm")
    y += 182
    # thanh dày toàn chiều ngang
    bx0, bx1 = MARGIN, W - MARGIN
    bar_w = bx1 - bx0
    bh = 50
    d.rounded_rectangle([bx0, y, bx1, y + bh], radius=bh // 2, outline=BLACK, width=5)
    for q in (0.25, 0.5, 0.75):
        x = bx0 + bar_w * q
        d.line([(x, y + 13), (x, y + bh - 13)], fill=LIGHT, width=3)
    if pct:
        fw = max(bh, bar_w * min(pct, 100) / 100)
        d.rounded_rectangle([bx0, y, bx0 + fw, y + bh], radius=bh // 2, fill=BLACK)
    ty = y + bh + 6
    if elapsed is not None:   # ▲ thời gian đã trôi: phần đen nằm trái ▲ = đang dùng chậm hơn thời gian
        mx = bx0 + bar_w * elapsed
        d.polygon([(mx, ty), (mx - 13, ty + 18), (mx + 13, ty + 18)], fill=BLACK)
        cap = f"đã trôi {round(elapsed * 100)}% thời gian"
        fc = font("Regular", 22)
        cw = d.textlength(cap, font=fc)
        cx = mx + 20 if mx + 20 + cw <= bx1 else mx - 20 - cw
        d.text((cx, ty - 1), cap, font=fc, fill=MID)
    return ty + 34


def _claude_mini(d, x0, y, w, name, v, now, empty=""):
    """Khối nhỏ trong 1 cột: tên + % · thanh mỏng · đặt lại."""
    v = v or {}
    pct = v.get("utilization")
    d.text((x0, y), name, font=font("SemiBold", 30), fill=DARK)
    fp = font("Bold", 44)
    pct_txt = "--" if pct is None else f"{round(pct)}%"
    d.text((x0 + w - d.textlength(pct_txt, font=fp), y - 8), pct_txt, font=fp, fill=BLACK)
    by, bh = y + 50, 22
    d.rounded_rectangle([x0, by, x0 + w, by + bh], radius=bh // 2, outline=BLACK, width=3)
    if pct:
        fw = max(bh, w * min(pct, 100) / 100)
        d.rounded_rectangle([x0, by, x0 + fw, by + bh], radius=bh // 2, fill=BLACK)
    left, reset_at = _remaining(v.get("resets_at"), now)
    if reset_at:
        when = f"{reset_at:%H:%M}" if reset_at.date() == now.date() else f"{THU_NGAN[reset_at.weekday()]} {reset_at:%H:%M}"
        cap = f"đặt lại {when} · {left}"
    else:
        cap = empty if pct is None else ""
    fc = font("Regular", 22)
    d.text((x0, by + bh + 10), fit(d, cap, fc, w), font=fc, fill=MID)


def load_sample(path: str, today: date) -> tuple[list[Event], list[Task]]:
    """Mẫu JSON: giờ dạng "HH:MM" tính theo hôm nay, "+1 HH:MM" là ngày mai; due là số ngày lệch."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))

    def parse(v):
        off = 0
        if v.startswith("+"):
            o, v = v.split(" ", 1)
            off = int(o)
        hh, mm = map(int, v.split(":"))
        return datetime.combine(today + timedelta(days=off), time(hh, mm), TZ)

    events = []
    for e in data.get("events", []):
        if "day" in e:
            ev = Event(e["title"], None, None, e.get("location", ""))
            ev.__dict__["day"] = today + timedelta(days=e["day"])
        else:
            ev = Event(e["title"], parse(e["start"]), parse(e["end"]), e.get("location", ""))
        events.append(ev)
    tasks = [Task(t["title"], today + timedelta(days=t["due"]) if t.get("due") is not None else None,
                  t.get("list", "")) for t in data.get("tasks", [])]
    return events, tasks


def event_day(e: Event) -> date:
    return e.__dict__.get("day") if e.all_day else e.start.date()


# ---------------------------------------------------------------- vẽ
def fit(d: ImageDraw.ImageDraw, text: str, f, max_w: int) -> str:
    if d.textlength(text, font=f) <= max_w:
        return text
    while text and d.textlength(text + "…", font=f) > max_w:
        text = text[:-1]
    return text.rstrip() + "…"


def wrap(d, text, f, max_w, max_lines=2):
    words, lines, cur = text.split(), [], ""
    for w in words:
        trial = (cur + " " + w).strip()
        if d.textlength(trial, font=f) <= max_w:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = fit(d, lines[-1] + " …", f, max_w)
    return [fit(d, l, f, max_w) for l in lines]


# ---------------------------------------------------------------- thời tiết
LAT = float(os.environ.get("DASH_LAT", "21.0285"))   # mặc định: Hà Nội — đặt DASH_LAT/DASH_LON cho thành phố của bạn
LON = float(os.environ.get("DASH_LON", "105.8542"))

WMO = {0: ("Trời quang", "sun"), 1: ("Nắng nhẹ", "sun"), 2: ("Có mây", "partly"), 3: ("Nhiều mây", "cloud"),
       45: ("Sương mù", "fog"), 48: ("Sương mù", "fog"), 51: ("Mưa phùn", "rain"), 53: ("Mưa phùn", "rain"),
       55: ("Mưa phùn", "rain"), 61: ("Mưa nhỏ", "rain"), 63: ("Mưa vừa", "rain"), 65: ("Mưa to", "rain"),
       80: ("Mưa rào", "rain"), 81: ("Mưa rào", "rain"), 82: ("Mưa rất to", "rain"),
       95: ("Dông", "storm"), 96: ("Dông, mưa đá", "storm"), 99: ("Dông, mưa đá", "storm")}


@dataclass
class Weather:
    temp: float
    code: int
    tmin: float
    tmax: float
    rain: int            # % khả năng mưa
    aqi: int | None = None

    @property
    def desc(self):
        return WMO.get(self.code, ("", "cloud"))[0]

    @property
    def icon(self):
        return WMO.get(self.code, ("", "cloud"))[1]


def fetch_weather() -> Weather | None:
    import requests
    try:
        r = requests.get("https://api.open-meteo.com/v1/forecast", params={
            "latitude": LAT, "longitude": LON, "timezone": str(TZ), "forecast_days": 1,
            "current": "temperature_2m,weather_code",
            "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,sunrise,sunset",
        }, timeout=20).json()
        w = Weather(r["current"]["temperature_2m"], r["current"]["weather_code"],
                    r["daily"]["temperature_2m_min"][0], r["daily"]["temperature_2m_max"][0],
                    r["daily"]["precipitation_probability_max"][0] or 0)
        try:   # giờ mặt trời mọc / lặn, dạng "2026-11-26T05:58"
            global SUN
            SUN = (r["daily"]["sunrise"][0][11:16], r["daily"]["sunset"][0][11:16])
        except Exception:
            pass
    except Exception as e:  # thời tiết lỗi thì vẫn vẽ phần còn lại
        print("Không lấy được thời tiết:", e)
        return None
    try:
        a = requests.get("https://air-quality-api.open-meteo.com/v1/air-quality", params={
            "latitude": LAT, "longitude": LON, "current": "us_aqi"}, timeout=20).json()
        w.aqi = round(a["current"]["us_aqi"])
    except Exception:
        pass
    return w


def aqi_label(v):
    for lim, name in ((50, "Tốt"), (100, "Trung bình"), (150, "Kém"), (200, "Xấu"), (300, "Rất xấu")):
        if v <= lim:
            return name
    return "Nguy hại"


def draw_icon(d, kind, cx, cy, s):
    """Icon thời tiết đơn giản, nét đen, hợp e-ink. s = bán kính cơ sở."""
    import math

    def sun(x, y, r):
        d.ellipse([x - r, y - r, x + r, y + r], outline=BLACK, width=6)
        for i in range(8):
            a = i * math.pi / 4
            d.line([(x + math.cos(a) * r * 1.45, y + math.sin(a) * r * 1.45),
                    (x + math.cos(a) * r * 1.9, y + math.sin(a) * r * 1.9)], fill=BLACK, width=6)

    def cloud(x, y, w, fill=WHITE):
        h = w * 0.55
        parts = [(x - w * .30, y + h * .05, w * .28), (x + w * .02, y - h * .25, w * .34), (x + w * .32, y + h * .08, w * .24)]
        for px, py, r in parts:  # viền
            d.ellipse([px - r - 6, py - r - 6, px + r + 6, py + r + 6], fill=BLACK)
        d.rounded_rectangle([x - w * .58 - 6, y - 6, x + w * .56 + 6, y + h * .45 + 6], radius=int(h * .3), fill=BLACK)
        for px, py, r in parts:
            d.ellipse([px - r, py - r, px + r, py + r], fill=fill)
        d.rounded_rectangle([x - w * .58, y, x + w * .56, y + h * .45], radius=int(h * .3), fill=fill)

    if kind == "sun":
        sun(cx, cy, s * .55)
    elif kind == "partly":
        sun(cx + s * .35, cy - s * .35, s * .42)
        cloud(cx - s * .1, cy + s * .1, s * 1.5)
    elif kind in ("cloud", "fog"):
        cloud(cx, cy - s * .1, s * 1.7)
        if kind == "fog":
            for i in range(3):
                d.line([(cx - s * .8, cy + s * .55 + i * 16), (cx + s * .8, cy + s * .55 + i * 16)], fill=BLACK, width=6)
    else:  # rain / storm
        cloud(cx, cy - s * .3, s * 1.7)
        if kind == "storm":
            d.polygon([(cx, cy + s * .25), (cx - s * .25, cy + s * .75), (cx, cy + s * .7),
                       (cx - s * .15, cy + s * 1.1), (cx + s * .3, cy + s * .55), (cx + s * .05, cy + s * .58)], fill=BLACK)
        else:
            for i in (-1, 0, 1):
                x = cx + i * s * .45
                d.line([(x + 8, cy + s * .35), (x - 8, cy + s * .8)], fill=BLACK, width=7)


# ---------------------------------------------------------------- mặt trời · GitHub · từ/câu nói mỗi ngày
SUN: tuple | None = None       # ("05:58", "17:21")
GITHUB: dict | None = None     # {"review": [{"repo","num","title"}], "mine": int, "issues": int}
DAILY: dict | None = None      # {"kind": "word", "word","phonetic","pos","definition"} hoặc {"kind": "quote", "text","author"}


QUOTES = [   # dự phòng khi ZenQuotes lỗi
    ("Simplicity is prerequisite for reliability.", "Edsger W. Dijkstra"),
    ("The best way out is always through.", "Robert Frost"),
    ("What we do every day matters more than what we do once in a while.", "Gretchen Rubin"),
    ("Make it work, make it right, make it fast.", "Kent Beck"),
    ("Well begun is half done.", "Aristotle"),
    ("Done is better than perfect.", "Sheryl Sandberg"),
    ("It always seems impossible until it's done.", "Nelson Mandela"),
    ("Slow is smooth, and smooth is fast.", "Navy SEAL saying"),
    ("The secret of getting ahead is getting started.", "Mark Twain"),
    ("Do the hard jobs first. The easy jobs will take care of themselves.", "Dale Carnegie"),
]


def fetch_quote(now: datetime) -> dict | None:
    """Câu nói trong ngày từ ZenQuotes (miễn phí, không cần key). Lỗi thì lấy câu dự phòng theo ngày.
    DASH_DAILY = "none" để tắt."""
    if os.environ.get("DASH_DAILY", "quote").lower() == "none":
        return None
    import requests
    try:
        j = requests.get("https://zenquotes.io/api/today", timeout=20, headers=UA).json()
        q, a = j[0]["q"].strip(), j[0]["a"].strip()
        if q and "too many requests" not in q.lower():
            return {"kind": "quote", "text": q, "author": f"{a} · ZenQuotes"}
    except Exception as e:
        print("Không lấy được câu nói:", str(e)[:120])
    q, a = QUOTES[now.toordinal() % len(QUOTES)]
    return {"kind": "quote", "text": q, "author": a}


def fetch_github() -> dict | None:
    """Cần secret GH_DASH_TOKEN (personal access token, chỉ quyền đọc). Không có thì bỏ qua khối GitHub."""
    token = os.environ.get("GH_DASH_TOKEN")
    if not token:
        return None
    import requests
    s = requests.Session()
    s.headers.update({"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                      "X-GitHub-Api-Version": "2022-11-28", **UA})

    def search(q, n):
        r = s.get("https://api.github.com/search/issues", params={"q": q, "per_page": n, "sort": "updated"}, timeout=30)
        r.raise_for_status()
        return r.json()

    try:
        rv = search("is:open is:pr review-requested:@me archived:false", 5)
        mine = search("is:open is:pr author:@me archived:false", 1)["total_count"]
        issues = search("is:open is:issue assignee:@me archived:false", 1)["total_count"]
        review = [{"repo": it["repository_url"].rsplit("/", 1)[-1], "num": it["number"], "title": it["title"]}
                  for it in rv.get("items", [])]
        return {"review": review, "review_total": rv.get("total_count", len(review)), "mine": mine, "issues": issues}
    except Exception as e:
        print("GitHub:", str(e)[:120])
        return {"error": True}


def wrap(d, text: str, f, max_w: float, max_lines: int) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if d.textlength(t, font=f) <= max_w:
            cur = t
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = fit(d, lines[-1] + " …", f, max_w)
    return lines


def ipa_font(size: int):
    """Inter thiếu vài ký tự phiên âm (ɪ, ʊ, ʒ…) → dùng DejaVu Sans, có sẵn trên máy chạy GitHub."""
    for path in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/Library/Fonts/Arial Unicode.ttf"):
        if os.path.exists(path):
            return ImageFont.truetype(path, round(size * SCALE))
    return font("Regular", size)


def draw_sun_icon(d, cx, cy, r):
    d.ellipse([cx - r * 0.45, cy - r * 0.45, cx + r * 0.45, cy + r * 0.45], outline=DARK, width=3)
    import math
    for k in range(8):
        a = k * math.pi / 4
        d.line([(cx + math.cos(a) * r * 0.65, cy + math.sin(a) * r * 0.65),
                (cx + math.cos(a) * r, cy + math.sin(a) * r)], fill=DARK, width=3)


def draw_github(d, y: int) -> int:
    """GITHUB: số PR chờ bạn review / PR của bạn đang mở / issue giao cho bạn + vài PR cần review."""
    if not GITHUB:
        return y
    if GITHUB.get("error"):
        return section_title(d, y, "GITHUB", "lỗi token, xem log Actions")
    rv = GITHUB.get("review") or []
    n_rv = GITHUB.get("review_total", len(rv))
    parts = [f"{n_rv} chờ review" if n_rv else "Không có PR chờ review"]
    if GITHUB.get("mine"):
        parts.append(f"{GITHUB['mine']} PR của bạn")
    if GITHUB.get("issues"):
        parts.append(f"{GITHUB['issues']} issue")
    y = section_title(d, y, "GITHUB", " · ".join(parts))
    f_num, f_t = font("Medium", 26), font("Regular", 28)
    num_w = 190
    for pr in rv[:int(os.environ.get('DASH_GITHUB_MAX') or 2)]:
        tag = f"{pr.get('repo', '')}#{pr.get('num', '')}"
        d.text((MARGIN, y + 2), fit(d, tag, f_num, num_w - 16), font=f_num, fill=MID)
        d.text((MARGIN + num_w, y), fit(d, pr.get("title", ""), f_t, W - 2 * MARGIN - num_w), font=f_t, fill=BLACK)
        y += 42
    return y + 22


def draw_daily(d, y: int) -> int:
    """Từ tiếng Anh mỗi ngày, hoặc câu nói mỗi ngày."""
    if not DAILY:
        return y
    if DAILY.get("kind") == "quote":
        f_q = font("Medium", 32)
        lines = wrap(d, f"“{DAILY.get('text', '')}”", f_q, W - 2 * MARGIN, 3)
        for ln in lines:
            d.text((MARGIN, y), ln, font=f_q, fill=BLACK)
            y += 42
        d.text((MARGIN, y + 2), f"— {DAILY.get('author', '')}", font=font("Regular", 26), fill=MID)
        return y + 56
    f_w, f_meta, f_def = font("Bold", 44), font("Regular", 26), font("Regular", 28)
    d.text((MARGIN, y), "TỪ HÔM NAY", font=font("Bold", 22), fill=MID)
    y += 30
    word = DAILY.get("word", "")
    d.text((MARGIN, y), word, font=f_w, fill=BLACK)
    meta = " · ".join(x for x in (DAILY.get("phonetic"), DAILY.get("pos")) if x)
    if meta:
        f_ipa = ipa_font(25)
        d.text((MARGIN + d.textlength(word, font=f_w) + 20, y + 16), meta, font=f_ipa, fill=MID)
    y += 56
    for ln in wrap(d, DAILY.get("definition", ""), f_def, W - 2 * MARGIN, 2):
        d.text((MARGIN, y), ln, font=f_def, fill=DARK)
        y += 38
    return y + 18


# ---------------------------------------------------------------- vẽ
def section_title(d, y, text, right=""):
    f = font("Bold", 28)
    d.text((MARGIN, y), text.upper(), font=f, fill=BLACK)
    if right:
        fr = font("Medium", 26)
        d.text((W - MARGIN - d.textlength(right, font=fr), y + 2), right, font=fr, fill=MID)
    d.line([(MARGIN, y + 44), (W - MARGIN, y + 44)], fill=BLACK, width=3)
    return y + 62


def hm(dt: datetime) -> str:
    return dt.strftime("%H:%M")


def render(events: list[Event], now: datetime, weather: Weather | None = None) -> Image.Image:
    from lunar import solar_to_lunar, year_name

    today, tomorrow = now.date(), now.date() + timedelta(days=1)
    img = Image.new("L", (PW, PH), WHITE)
    d = ScaledDraw(img)
    f_sub = font("Regular", 28)

    if LAYOUT == "claude":
        # ============ BỐ CỤC CLAUDE: không có đầu trang, Claude to ở trên cùng
        y = draw_claude_big(d, 40, CLAUDE_USAGE, now)
        d.line([(MARGIN, y - 20), (W - MARGIN, y - 20)], fill=PALE, width=2)
        y += 14
        y = draw_api(d, y)
    else:
        # ============ HEADER: ngày + âm lịch | thời tiết
        y = 56
        d.text((MARGIN, y), THU[today.weekday()], font=font("Bold", 88), fill=BLACK)
        d.text((MARGIN, y + 112), f"{today.day} tháng {today.month}, {today.year}", font=font("SemiBold", 38), fill=DARK)
        ld, lm, ly, leap = solar_to_lunar(today.day, today.month, today.year)
        lunar_txt = f"Âm lịch {ld}/{lm}{' nhuận' if leap else ''} · năm {year_name(ly)}"
        d.text((MARGIN, y + 164), lunar_txt, font=f_sub, fill=MID)

        if weather:
            right = W - MARGIN
            ft = font("Bold", 96)
            t = f"{round(weather.temp)}°"
            tw = d.textlength(t, font=ft)
            d.text((right - tw, y - 6), t, font=ft, fill=BLACK)
            draw_icon(d, weather.icon, int(right - tw - 85), y + 52, 62)
            l1 = f"{weather.desc} · {round(weather.tmin)}–{round(weather.tmax)}°"
            l2 = f"Mưa {weather.rain}%" + (f" · AQI {weather.aqi} {aqi_label(weather.aqi)}" if weather.aqi is not None else "")
            fw = font("Medium", 28)
            d.text((right - d.textlength(l1, font=fw), y + 124), l1, font=fw, fill=DARK)
            d.text((right - d.textlength(l2, font=f_sub), y + 164), l2, font=f_sub, fill=MID)
        y += 222
        d.line([(MARGIN, y), (W - MARGIN, y)], fill=BLACK, width=6)
        y += 32
        y = draw_api(d, y)

        # ============ MỨC DÙNG CLAUDE (nếu Mac mini có gửi số liệu)
        if CLAUDE_USAGE:
            y = draw_claude(d, y, CLAUDE_USAGE, now)
            d.line([(MARGIN, y), (W - MARGIN, y)], fill=PALE, width=2)
            y += 28

    ev_today = sorted([e for e in events if event_day(e) == today], key=lambda e: (not e.all_day, e.start or now))
    ev_tom = sorted([e for e in events if event_day(e) == tomorrow], key=lambda e: (not e.all_day, e.start or now))
    timed = [e for e in ev_today if not e.all_day]
    nxt = next((e for e in timed if e.end > now), None)

    # ============ THẺ "TIẾP THEO" (nền đen, nổi bật trên e-ink)
    if nxt:
        live = nxt.start <= now
        has_loc = bool(nxt.location)
        ch = 150 if has_loc else 118
        d.rounded_rectangle([MARGIN, y, W - MARGIN, y + ch], radius=18, fill=BLACK)
        label = ("ĐANG DIỄN RA" if live else "TIẾP THEO") + f" · {hm(nxt.start)}–{hm(nxt.end)}"
        d.text((MARGIN + 32, y + 18), label, font=font("SemiBold", 26), fill=PALE)
        d.text((MARGIN + 32, y + 52), fit(d, nxt.title, font("Bold", 44), W - 2 * MARGIN - 64),
               font=font("Bold", 44), fill=WHITE)
        if has_loc:
            d.text((MARGIN + 32, y + 106), fit(d, "@ " + nxt.location, f_sub, W - 2 * MARGIN - 64), font=f_sub, fill=PALE)
        y += ch + 34

    y = draw_github(d, y)

    # ---- tính trước khối dưới cùng (lịch hôm nay + ngày mai); ảnh lấp phần giữa
    footer_y = H - 64
    daily_h = 0
    if DAILY:   # đo chiều cao khối từ/câu nói bằng một bản vẽ nháp
        _tmp = ImageDraw.Draw(Image.new("L", (10, 10)))
        daily_h = draw_daily(_tmp, 0) + 8
    min_photo = 260 + daily_h if PHOTO else daily_h   # chừa chỗ cho ảnh + khối từ/câu nói
    cal_max, tom_max = (6, 3) if PHOTO else (12, 6)

    def _bottom_h(cm, tm):
        cr = min(len(ev_today), cm) or 1
        tr = min(len(ev_tom), tm) or 1
        return (62 + 46 * cr + (36 if len(ev_today) > cm else 0) + 26) + (62 + 44 * tr) + 16

    # thiếu chỗ cho ảnh → bớt dòng lịch (ngày mai trước, rồi hôm nay)
    # lịch hôm nay luôn giữ ít nhất 3 dòng; thiếu chỗ thì ảnh nhỏ lại (quá nhỏ thì ẩn ảnh)
    while footer_y - _bottom_h(cal_max, tom_max) - y < min_photo and (tom_max > 1 or cal_max > 3):
        if tom_max > 1:
            tom_max -= 1
        else:
            cal_max -= 1
    bottom_y = footer_y - _bottom_h(cal_max, tom_max)

    # ============ ẢNH ĐẸP NGẪU NHIÊN (khu vực chính)
    if PHOTO and bottom_y - 16 - daily_h - y >= 200:
        draw_photo(img, d, y, bottom_y - 16 - daily_h)
        if DAILY:
            draw_daily(d, bottom_y - daily_h)
    elif PHOTO and DAILY:   # không đủ chỗ cho ảnh: chỉ vẽ khối từ/câu nói
        draw_daily(d, bottom_y - daily_h)
    else:
        if DAILY:
            y = draw_daily(d, y)
        bottom_y = y   # không có ảnh: lịch dồn lên trên

    # ============ LỊCH HÔM NAY (gọn, ghim phía dưới)
    y = bottom_y
    y = section_title(d, y, "Lịch hôm nay", f"{len(ev_today)} sự kiện" if ev_today else "")
    time_w = 250
    f_ev, f_evb = font("Regular", 32), font("SemiBold", 32)
    if not ev_today:
        d.text((MARGIN, y), "Không có sự kiện nào.", font=f_ev, fill=MID)
        y += 46
    shown = list(ev_today)
    while len(shown) > cal_max:   # thiếu chỗ: bỏ sự kiện đã qua trước, rồi tới cuối danh sách
        past_i = next((k for k, x in enumerate(shown) if not x.all_day and x.end <= now), None)
        shown.pop(past_i if past_i is not None else -1)
    for i, e in enumerate(shown):
        past = (not e.all_day) and e.end <= now
        is_next = e is nxt
        col = LIGHT if past else BLACK
        tf = f_evb if is_next else f_ev
        when = "Cả ngày" if e.all_day else f"{hm(e.start)}–{hm(e.end)}"
        d.text((MARGIN, y), when, font=font("Medium", 28), fill=LIGHT if past else DARK)
        d.text((MARGIN + time_w, y - 2), fit(d, e.title, tf, W - 2 * MARGIN - time_w), font=tf, fill=col)
        if past:  # gạch ngang sự kiện đã qua
            tw = min(d.textlength(fit(d, e.title, tf, W - 2 * MARGIN - time_w), font=tf), W - 2 * MARGIN - time_w)
            d.line([(MARGIN + time_w, y + 20), (MARGIN + time_w + tw, y + 20)], fill=LIGHT, width=2)
        y += 46
    if len(ev_today) > len(shown):
        d.text((MARGIN, y), f"+ {len(ev_today) - len(shown)} sự kiện khác", font=f_sub, fill=MID)
        y += 36
    y += 26

    # ============ NGÀY MAI
    y = section_title(d, y, "Ngày mai · " + THU[tomorrow.weekday()],
                      f"{len(ev_tom)} sự kiện" if len(ev_tom) > tom_max else "")
    if not ev_tom:
        d.text((MARGIN, y), "Chưa có lịch.", font=f_ev, fill=MID)
    for e in ev_tom[:tom_max]:
        d.text((MARGIN, y), "Cả ngày" if e.all_day else hm(e.start), font=font("Medium", 28), fill=DARK)
        d.text((MARGIN + time_w, y - 2), fit(d, e.title, f_ev, W - 2 * MARGIN - time_w), font=f_ev, fill=DARK)
        y += 44

    # ============ FOOTER
    d.line([(MARGIN, footer_y), (W - MARGIN, footer_y)], fill=LIGHT, width=2)
    d.text((MARGIN, footer_y + 16), (f"{THU[today.weekday()]} {today.day}/{today.month} · " if LAYOUT == "claude" else "") + f"Cập nhật {now.strftime('%H:%M %d/%m')}", font=font("Regular", 24), fill=MID)
    if SUN:   # mặt trời mọc – lặn, góc phải chân trang
        st = f"{SUN[0]} – {SUN[1]}"
        fs = font("Medium", 26)
        sw = d.textlength(st, font=fs)
        d.text((W - MARGIN - sw, footer_y + 14), st, font=fs, fill=DARK)
        draw_sun_icon(d, W - MARGIN - sw - 24, footer_y + 31, 14)
    return img


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="_site/dashboard.png")
    ap.add_argument("--sample", help="file JSON dữ liệu mẫu (không gọi Google)")
    ap.add_argument("--layout", help="lich | claude (mặc định lấy từ DASH_LAYOUT)")
    ap.add_argument("--photo", help="dùng ảnh có sẵn thay vì tải ảnh ngẫu nhiên (để xem trước)")
    ap.add_argument("--now", help="giả lập thời điểm, vd 2026-11-03T10:30")
    args = ap.parse_args()

    global LAYOUT, CLAUDE_USAGE, API_USAGE, PHOTO, SUN, GITHUB, DAILY
    if args.layout:
        LAYOUT = args.layout.strip().lower()
    now = datetime.fromisoformat(args.now).replace(tzinfo=TZ) if args.now else datetime.now(TZ)
    if args.sample:
        events, tasks = load_sample(args.sample, now.date())
        sample = json.loads(Path(args.sample).read_text(encoding="utf-8"))
        w = sample.get("weather")
        weather = Weather(**w) if w else None
        CLAUDE_USAGE = sample.get("claude")
        API_USAGE = sample.get("api")
        SUN = tuple(sample["sun"]) if sample.get("sun") else None
        GITHUB, DAILY = sample.get("github"), sample.get("daily")
    else:
        if os.environ.get("DATA_URL"):
            events, tasks = fetch_appscript(os.environ["DATA_URL"], now.date())
        else:
            events, tasks = fetch_google(now.date())
        weather = fetch_weather()
        API_USAGE = fetch_api_usage(now)
        GITHUB = fetch_github()
        DAILY = fetch_quote(now)
    if args.photo:
        PHOTO = (Image.open(args.photo).convert("RGB"), "Ảnh mẫu")
    elif not args.sample:
        PHOTO = fetch_photo(now)
    img = render(events, now, weather)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, optimize=True)
    print(f"Đã lưu {out} ({len(events)} sự kiện, ảnh: {'có' if PHOTO else 'không'}, thời tiết: {'có' if weather else 'không'})")


if __name__ == "__main__":
    main()
