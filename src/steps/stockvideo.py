"""หาคลิปวิดีโอจริงจาก Pixabay มาใช้แทนภาพนิ่งในฉากที่หาได้

คลิปสายความรู้ที่คนดูนิ่งนานใช้ภาพเคลื่อนไหวจริงเกือบทุกช็อต
ภาพนิ่งซูมช้า ๆ ทั้งคลิปดูเป็นสไลด์ คนเลื่อนผ่านภายในไม่กี่วินาที

คลิปทุกตัวต้องผ่านการให้ AI ดูภาพตัวอย่างแบบเดียวกับภาพนิ่งก่อน
คลังวิดีโอส่วนใหญ่เป็นภาพทั่วไป (ทะเล ป่า เมือง) ถ้าเรื่องพูดถึงสถานที่เฉพาะ
AI จะไม่รับ แล้วฉากนั้นกลับไปใช้ภาพถ่ายจริงของสถานที่นั้นแทน ซึ่งถูกต้องกว่า
"""

import subprocess
from pathlib import Path

import requests

from ..config import secret
from .stock import UA, _vision_pick, compose_filter

API = "https://pixabay.com/api/videos/"


def available() -> bool:
    return bool(secret("PIXABAY_API_KEY", required=False))


def _search(query: str) -> list[dict]:
    # Pixabay รับคีย์ทาง query string เท่านั้น ห้ามพิมพ์ URL หรือ error ดิบที่มี URL ลง log
    r = requests.get(API, params={"key": secret("PIXABAY_API_KEY"), "q": query[:100],
                                  "per_page": 12, "safesearch": "true"},
                     timeout=30, headers={"User-Agent": UA})
    if r.status_code != 200:
        raise RuntimeError(f"Pixabay {r.status_code}")
    hits = []
    for item in r.json().get("hits", []):
        files = item.get("videos") or {}
        # medium ราว 1280-1920 กว้าง พอสำหรับจอตั้งที่ถูกครอปอยู่แล้ว และไฟล์ไม่ใหญ่เกิน
        pick = files.get("medium") or files.get("large") or files.get("small") or {}
        if not pick.get("url"):
            continue
        hits.append({
            "url": pick["url"],
            "thumb": pick.get("thumbnail") or (files.get("tiny") or {}).get("thumbnail"),
            "title": item.get("tags") or query,
            "author": item.get("user") or "Pixabay",
            "license": "Pixabay License",
            "source": item.get("pageURL") or "https://pixabay.com",
            "duration": item.get("duration") or 0,
            "via": "Pixabay video",
        })
    return hits


def _generic_terms(query: str) -> list[str]:
    """คำค้นแบบทั่วไปสำหรับ B-roll ตัดชื่อเฉพาะที่มักอยู่ต้นวลีออกทีละคำ

    คลังวิดีโอแทบไม่มีชื่อสถานที่ แต่มีฉากแบบเดียวกันเยอะ
    "Abraham Lake frozen bubbles" ค้นแล้วว่าง แต่ "frozen bubbles" เจอหลายตัว
    """
    words = query.split()
    out = []
    for i in range(1, len(words)):
        tail = " ".join(words[i:])
        if tail not in out:
            out.append(tail)
    return out[:3]


def fetch(query: str, seconds: float, out_clip: Path, out_still: Path, cfg: dict,
          used: set[str], context: str = "", subject: str = "",
          lenient: bool = False) -> dict | None:
    """คืนเครดิตถ้าได้คลิปที่ตรงเรื่อง หรือ None ให้คนเรียกไปใช้ภาพนิ่งแทน

    ไม่โยน error ออกไป เพราะวิดีโอเป็นของเสริม หาไม่ได้ก็ยังทำคลิปได้ตามปกติ
    """
    if lenient:
        terms = _generic_terms(query)
    else:
        terms = [query] + ([subject] if subject and subject.lower() != query.lower() else [])
    for term in terms:
        try:
            hits = [h for h in _search(term)
                    if h["url"] not in used and h["duration"] >= seconds and h["thumb"]]
        except Exception as exc:  # noqa: BLE001
            print(f"      ค้นวิดีโอไม่ได้: {str(exc)[:60]}")
            return None
        if not hits:
            continue
        try:
            pick = _vision_pick(hits[:6], term, context, cfg, lenient=lenient)
        except RuntimeError:
            return None   # ตรวจไม่ได้ก็ไม่เสี่ยงใช้คลิปที่ไม่มีใครดู
        if pick < 0:
            continue
        hit = hits[pick]
        try:
            _render(hit["url"], seconds, out_clip, out_still, cfg)
            if _brightness(out_still) < MIN_BRIGHTNESS:
                raise RuntimeError("วิดีโอมืดเกินไป บนมือถือจะเห็นเป็นจอดำ")
        except Exception as exc:  # noqa: BLE001
            print(f"      ใช้วิดีโอไม่ได้: {str(exc)[:80]}")
            continue
        used.add(hit["url"])
        print(f"      ได้วิดีโอ: {hit['title'][:50]}")
        return hit
    return None


MIN_BRIGHTNESS = 35     # จาก 255


def _brightness(image: Path) -> int:
    """ความสว่างเฉลี่ยของภาพ ย่อเหลือพิกเซลเดียวแล้วอ่านค่า"""
    return subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(image), "-vf", "scale=1:1:flags=area,format=gray",
                           "-f", "rawvideo", "-"], capture_output=True, check=True).stdout[0]


def _render(url: str, seconds: float, out_clip: Path, out_still: Path, cfg: dict) -> None:
    width, height, fps = cfg["video"]["width"], cfg["video"]["height"], cfg["video"]["fps"]
    raw = out_clip.with_suffix(".src.mp4")
    data = requests.get(url, timeout=120, headers={"User-Agent": UA})
    data.raise_for_status()
    raw.write_bytes(data.content)
    aspect = cfg["images"].get("fill_aspect", 4 / 3)
    # วนซ้ำถ้าคลิปสั้นกว่าฉาก แล้วจัดวางแบบเดียวกับภาพนิ่ง ช็อตต่อกันจะได้ไม่กระโดด
    result = subprocess.run(
        ["ffmpeg", "-y", "-stream_loop", "-1", "-i", str(raw), "-t", f"{seconds:.3f}",
         "-filter_complex", compose_filter(width, height, aspect) + f",fps={fps},setsar=1",
         "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
         "-pix_fmt", "yuv420p", str(out_clip)],
        capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(result.stderr[-300:])
    # ภาพนิ่งหนึ่งเฟรมไว้ทำปกและฉากปิด ซึ่งยังใช้ภาพนิ่งอยู่
    subprocess.run(["ffmpeg", "-y", "-ss", "0.5", "-i", str(out_clip), "-frames:v", "1",
                    "-q:v", "2", str(out_still)], capture_output=True, check=True)
    raw.unlink(missing_ok=True)
