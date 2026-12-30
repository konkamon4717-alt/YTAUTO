"""วาดกราฟิกข่าวเป็นวิดีโอ โดยให้ Chrome แสดงหน้า HTML แล้วถ่ายทีละเฟรม

ข่าว AI ไม่มีภาพถ่ายเสรีที่ตรงเรื่อง และภาพจากเว็บข่าวติดลิขสิทธิ์ กราฟิกที่วาดเอง
จึงถูกกฎกว่า ไม่ต้องพึ่งคลังภาพ และไม่มีทางได้ภาพซ้ำหรือภาพผิดเรื่อง

ใช้ Chrome เพราะจัดวางสระและตัดคำไทยถูกต้อง ซึ่ง drawtext ของ FFmpeg ทำไม่ได้
"""
import subprocess
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from ..config import ASSETS

PAGE = ASSETS / "newsreel.html"
WORKERS = 4      # เครื่องของ GitHub มีสี่คอร์ มากกว่านี้แย่งกันเองจนช้าลง


def _browser(play):
    # เครื่องของ GitHub มี Chrome มาให้แล้ว ไม่ต้องดาวน์โหลดเบราว์เซอร์เพิ่มทุกรอบ
    errors = []
    for channel in ("chrome", "msedge", None):
        try:
            return play.chromium.launch(channel=channel)
        except Exception as exc:  # noqa: BLE001 - ไม่มีตัวนี้ก็ลองตัวถัดไป
            errors.append(str(exc).splitlines()[0][:80])
    raise RuntimeError("เปิดเบราว์เซอร์ไม่ได้: " + " | ".join(errors))


def _shoot(data: dict, first: int, last: int, out_path: str, size: tuple[int, int, int]) -> list[str]:
    """ถ่ายเฟรม first ถึง last แล้วเข้ารหัสเป็นไฟล์ท่อนหนึ่ง คืนหัวข้อที่ข้อความล้นจอ"""
    from playwright.sync_api import sync_playwright

    width, height, fps = size
    with sync_playwright() as play:
        browser = _browser(play)
        page = browser.new_page(viewport={"width": width, "height": height})
        page.goto(PAGE.as_uri())
        page.evaluate("document.fonts.load('800 80px Thai', 'กขค').then(() => document.fonts.ready).then(() => 1)")
        overflow = page.evaluate("(d) => setup(d)", data)
        encoder = subprocess.Popen(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "image2pipe", "-c:v", "mjpeg",
             "-framerate", str(fps), "-i", "-", "-vf", "scale=out_range=tv,setsar=1",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-pix_fmt", "yuv420p",
             "-r", str(fps), out_path],
            stdin=subprocess.PIPE)
        for frame in range(first, last):
            page.evaluate("(t) => seek(t)", frame / fps)
            encoder.stdin.write(page.screenshot(type="jpeg", quality=93))
        encoder.stdin.close()
        browser.close()
        if encoder.wait() != 0:
            raise RuntimeError("เข้ารหัสกราฟิกข่าวไม่สำเร็จ")
    return overflow


def render(story: dict, durations: list[float], out_path: Path, cfg: dict, work: Path) -> list[float]:
    """วาดทั้งคลิป คืนเวลาที่เปลี่ยนฉากไว้ใส่เสียงวูบ"""
    from .render import concat

    size = (cfg["video"]["width"], cfg["video"]["height"], cfg["video"]["fps"])
    starts = [sum(durations[:i]) for i in range(len(durations))]
    data = {
        "channel": cfg["channel"]["name"],
        "source": story["source_label"],
        "scenes": [{**scene, "start": start, "length": length}
                   for scene, start, length in zip(story["scenes"], starts, durations)],
    }
    total = round(sum(durations) * size[2])
    edges = [total * n // WORKERS for n in range(WORKERS + 1)]
    parts = [work / f"reel_{n}.mp4" for n in range(WORKERS)]
    with ProcessPoolExecutor(WORKERS) as pool:
        jobs = [pool.submit(_shoot, data, edges[n], edges[n + 1], str(parts[n]), size)
                for n in range(WORKERS)]
        overflow = [job.result() for job in jobs][0]
    if overflow:
        raise RuntimeError(f"ข้อความล้นจอ: {overflow}")
    concat(parts, out_path, work)
    return starts[1:]
