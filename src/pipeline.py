"""ตัวคุมงานหลัก: คิดเรื่อง -> พากย์ -> วาดภาพ -> ตัดต่อ -> อัปโหลด"""
import argparse
import json
import shutil
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import config, state, status
from .steps import animate, images, render, script, subtitles, thumbnail, voice


def _slug() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def _build_clips(scenes: list[dict], stills: list[Path], durations: list[float],
                 cfg: dict, work: Path,
                 ready: dict[int, Path] | None = None) -> tuple[list[Path], dict]:
    """ทำคลิปของแต่ละฉาก พยายามให้ขยับทุกฉาก ฉากไหนไม่ได้ก็ใช้กล้องเคลื่อนบนภาพนิ่งแทน

    ไล่ทำจากฉากสำคัญที่สุดก่อน เพื่อว่าถ้าโควต้าหมดกลางทาง ฉากที่เสียไปจะเป็นฉากที่
    คนดูสังเกตน้อยที่สุด ไม่ใช่ฉากฮุกหรือฉากหักมุม
    """
    clips: list[Path | None] = [None] * len(scenes)
    for index, clip in (ready or {}).items():
        clips[index] = clip   # ฉากที่ได้วิดีโอจริงมาแล้ว ไม่ต้องทำอะไรเพิ่ม

    if not cfg["animation"]["enabled"]:
        order: list[int] = []
    else:
        order = sorted(range(len(scenes)),
                       key=lambda i: -int(scenes[i].get("importance", 3)))[
                           : cfg["animation"]["max_shots_per_run"]]

    animator = animate.Animator({**cfg, "_work": str(work)})
    shots = [
        animate.Shot(
            image=stills[i],
            prompt=scenes[i].get("motion") or scenes[i]["image_prompt"],
            seconds=durations[i],
        )
        for i in order
    ]
    raws = [work / f"raw_{i:02d}.mp4" for i in order]

    if shots:
        winners = animator.animate_all(shots, raws)
        for index, raw, backend in zip(order, raws, winners):
            if not backend or not raw.exists():
                continue
            clip = work / f"clip_{index:02d}.mp4"
            render.conform(raw, durations[index], clip, cfg, work)
            clips[index] = clip
            print(f"      ฉาก {index + 1} ขยับแล้ว ({backend})")

    for index, clip in enumerate(clips):
        if clip is None:
            fallback = work / f"clip_{index:02d}.mp4"
            move = render.CAMERA_MOVES[index % len(render.CAMERA_MOVES)]
            render.ken_burns(stills[index], durations[index], fallback, cfg, move=move)
            clips[index] = fallback

    animated = sum(animator.used.values())
    print(f"      สรุป: ขยับ {animated}/{len(scenes)} ฉาก ({animator.summary()})")
    return [c for c in clips if c], {"animated": animated,
                                     "scenes": len(scenes),
                                     "backends": dict(animator.used)}


class PoorTopic(RuntimeError):
    """หัวข้อที่หาภาพไม่พอ คลิปจะเต็มไปด้วยภาพซ้ำหรือฉากเปล่า เปลี่ยนเรื่องดีกว่าลงคลิปจืด ๆ"""


class TooLong(RuntimeError):
    """บทยาวเกินเพดาน — แก้ได้ด้วยการเขียนใหม่ให้สั้นลง ไม่ใช่ความผิดพลาดถาวร"""

    def __init__(self, message: str, seconds: float):
        super().__init__(message)
        self.seconds = seconds


def make_video(cfg: dict, work: Path, story: dict | None = None) -> tuple[Path, dict, dict]:
    work.mkdir(parents=True, exist_ok=True)

    is_news = cfg.get("format") == "ainews"
    if story is None and is_news:
        from .steps import news
        print("[1/6] หาข่าว AI ล่าสุด...")
        story = news.generate(cfg)
    elif story is None:
        print("[1/6] ให้ Gemini คิดเรื่อง...")
        story = script.generate(cfg, state.recent_premises() + cfg.get("_avoid_extra", []))
    else:
        print("[1/6] ใช้เรื่องจากไฟล์ที่กำหนดมา (ข้าม Gemini)")
    print(f"      เรื่อง: {story['title']}")

    print("[2/6] พากย์เสียงทีละฉาก...")
    voice_parts: list[Path] = []
    scene_lines: list[dict] = []
    offset = 0.0
    scene_durations: list[float] = []

    # พากย์ทั้งคลิปรวดเดียวด้วยเสียงเดียวกัน ไม่ใช่เลือกตัวพากย์ทีละฉาก
    # ไม่งั้นฉากที่ตัวหลักล้มจะได้เสียงคนละคน แล้วคลิปจะสลับเสียงกลางเรื่อง
    narrations = [s["narration"] for s in story["scenes"]]

    # ประโยคปิดของช่อง พากย์รวมไปกับฉากอื่นเพื่อให้เป็นเสียงเดียวกัน
    closing = (cfg.get("brand") or {}).get("closing_line", "").strip()
    if closing:
        narrations.append(closing)

    parts = [work / f"voice_{i:02d}.mp3" for i in range(len(narrations))]
    spoken_all = voice.speak_all(narrations, parts, cfg)
    voice_backend = spoken_all[0]["backend"]

    for index, scene in enumerate(story["scenes"]):
        part = parts[index]
        spoken = spoken_all[index]
        seconds = render.duration_of(part)

        if spoken["granularity"] == "word":
            lines = subtitles.group_words(
                spoken["segments"], cfg["subtitles"]["max_chars_per_line"],
                source=scene["narration"],
            )
        else:
            # ตัวสำรองบอกแค่เวลาเริ่มจบของแต่ละวรรค ต้องซอยเป็นบรรทัดเองไม่งั้นล้นจอ
            lines = subtitles.from_phrases(
                spoken["segments"], cfg["subtitles"]["max_chars_per_line"])

        for line in lines:
            scene_lines.append({**line,
                                "start": line["start"] + offset,
                                "end": line["end"] + offset})

        voice_parts.append(part)
        scene_durations.append(seconds)
        offset += seconds

    # ฉากปิดต้องนับรวมในเพดานความยาวด้วย ไม่งั้นเรื่องที่ยาวพอดีจะทะลุเพดาน
    # หลังต่อฉากปิดโดยไม่มีอะไรจับได้
    outro_seconds = render.duration_of(parts[-1]) if closing else 0.0
    total = sum(scene_durations) + outro_seconds
    print(f"      ความยาวรวม {total:.1f} วินาที"
          + (f" (เรื่อง {total - outro_seconds:.1f} + ปิดท้าย {outro_seconds:.1f})"
             if closing else ""))
    if total > cfg["video"]["hard_max_seconds"]:
        raise TooLong(
            f"ยาวเกิน ({total:.1f}s > {cfg['video']['hard_max_seconds']}s)", total)

    if is_news:
        return _finish_news(story, scene_durations, voice_parts, scene_lines, voice_backend, cfg, work)

    scenes = story["scenes"]

    # ช่องที่เล่าเรื่องจริงใช้ภาพที่ AI วาดไม่ได้ เพราะเป็นการสร้างภาพปลอม
    # ของสิ่งที่มีอยู่จริง จึงไปหาภาพจากคลังเสรีแทนแล้วเก็บเครดิตไว้ใส่คำอธิบาย
    from_stock = cfg["images"].get("source") == "stock"
    print("[3/6] " + ("หาภาพประกอบจากคลังเสรี..." if from_stock else "สร้างภาพประกอบ..."))

    stills: list[Path] = []
    credits: list[dict] = []
    used_urls: set[str] = set()
    approved: list[dict] = []
    seed = int(time.time())
    ready: dict[int, Path] = {}
    weak = 0   # ฉากที่ต้องใช้ภาพซ้ำหรือพื้นเรียบ
    from .steps import stockvideo
    use_video = from_stock and cfg["images"].get("video", False) and stockvideo.available()
    allowed_weak = len(scenes) * cfg["images"].get("max_weak_ratio", 1.0)

    # ช่องที่ห้ามภาพซ้ำ ฉากปิดใช้ภาพของฉากสุดท้ายซ้ำไม่ได้ จึงยืดฉากสุดท้ายให้ยาวถึงจบคลิปแทน
    hold_last = bool(closing) and from_stock and not cfg["images"].get("allow_reuse", True)
    if hold_last:
        scene_durations = [*scene_durations[:-1], scene_durations[-1] + outro_seconds]

    for index, scene in enumerate(scenes):
        image_path = work / f"scene_{index:02d}.jpg"
        context = f"{story['title']} — {story.get('premise', '')} — ฉากนี้: {scene['narration']}"
        if use_video:
            clip_path = work / f"clip_{index:02d}.mp4"
            hit = stockvideo.fetch(scene["image_prompt"], scene_durations[index], clip_path,
                                   image_path, cfg, used_urls, context=context,
                                   subject=story.get("subject_query", ""))
            if hit:
                credits.append(hit)
                ready[index] = clip_path
                stills.append(image_path)
                print(f"      ฉาก {index + 1}/{len(scenes)} (วิดีโอ)")
                continue
        if from_stock:
            from .steps import stock
            hit = stock.fetch(scene["image_prompt"], image_path, cfg, used_urls,
                              context=context, approved=approved,
                              subject=story.get("subject_query", ""), reuse=False)
            if hit is None:
                # ไม่มีภาพใหม่ของสถานที่นี้แล้ว ลองวิดีโอทั่วไปที่เป็นฉากแบบเดียวกันก่อนใช้ภาพซ้ำ
                clip_path = work / f"clip_{index:02d}.mp4"
                hit = (stockvideo.fetch(scene["image_prompt"], scene_durations[index], clip_path,
                                        image_path, cfg, used_urls, context=context, lenient=True)
                       if use_video else None)
                if hit:
                    credits.append(hit)
                    ready[index] = clip_path
                    stills.append(image_path)
                    print(f"      ฉาก {index + 1}/{len(scenes)} (วิดีโอประกอบ)")
                    continue
                # ภาพประกอบทั่วไปจากคลังภาพ ใช้ได้แม้ไม่มีคีย์วิดีโอ คลังภาพมีฉากทั่วไปเยอะมาก
                hit = stock.fetch(scene["image_prompt"], image_path, cfg, used_urls,
                                  context=context, approved=approved, reuse=False, lenient=True)
                if hit is None:
                    hit = stock.fallback(scene["image_prompt"], image_path, cfg, approved)
                else:
                    print(f"      ฉาก {index + 1}: ใช้ภาพประกอบทั่วไป")
            credits.append(hit)
            weak += 1 if (hit.get("reused") or hit.get("via") == "card") else 0
            if hit.get("via") == "card" and index == 0:
                weak += len(scenes)   # ฉากเปิดว่างเปล่า คนเลื่อนทิ้งทันที
        else:
            prompt = images.build_prompt(
                scene["image_prompt"], story["character_sheet"], cfg["images"]["style"],
                has_main_character=scene.get("has_main_character", True),
            )
            images.fetch(prompt, image_path, cfg, seed=seed + index)
        stills.append(image_path)
        print(f"      ภาพ {index + 1}/{len(scenes)}")
        # รู้ทันทีว่าไม่ผ่านก็เปลี่ยนเรื่องเลย หาภาพฉากที่เหลือต่อไปก็ทิ้งอยู่ดี
        if from_stock and weak > allowed_weak:
            raise PoorTopic(f"เรื่อง '{story['title']}' หาภาพไม่พอ (ติดที่ฉาก {index + 1}/{len(scenes)})")

    if credits:
        from .steps import stock
        story["image_credits"] = stock.credit_lines(credits)

    print("[4/6] ทำให้ภาพขยับ...")
    clips, anim_stats = _build_clips(scenes, stills, scene_durations, cfg, work, ready)
    anim_stats["video_shots"] = len(ready)

    if closing:
        outro_spoken = spoken_all[-1]
        outro_path = parts[-1]

        lines = (subtitles.group_words(
                     outro_spoken["segments"], cfg["subtitles"]["max_chars_per_line"],
                     source=closing)
                 if outro_spoken["granularity"] == "word"
                 else subtitles.from_phrases(
                     outro_spoken["segments"], cfg["subtitles"]["max_chars_per_line"]))
        for line in lines:
            scene_lines.append({**line,
                                "start": line["start"] + offset,
                                "end": line["end"] + offset})

        if not hold_last:
            outro_clip = work / f"clip_{len(scenes):02d}.mp4"
            # ใช้ภาพฉากสุดท้ายซ้ำ ซูมออกช้า ๆ ให้รู้สึกว่าเรื่องจบลง
            render.ken_burns(stills[-1], outro_seconds, outro_clip, cfg, move="out")
            clips.append(outro_clip)
        voice_parts.append(outro_path)
        print(f"      ต่อฉากปิดของช่อง ({outro_seconds:.1f} วินาที)")

    print("[5/6] ตัดต่อ...")
    subs_path = work / "subs.ass"
    subtitles.write_ass(scene_lines, subs_path, cfg, hook=story.get("thumbnail_text", ""))

    silent = work / "silent.mp4"
    voice_track = work / "voice.m4a"
    render.concat(voice_parts, voice_track, work, reencode=True)
    sfx = None
    if cfg["video"].get("transitions"):
        cuts = render.join_with_transitions(clips, silent, cfg)
        sfx = work / "sfx.wav"
        try:
            render.whoosh_track(cuts, render.duration_of(silent), sfx)
        except Exception as exc:  # noqa: BLE001 - ไม่มีเสียงวูบก็ยังปล่อยคลิปได้
            print(f"      ทำเสียงประกอบไม่สำเร็จ: {str(exc)[:100]}")
            sfx = None
    else:
        render.concat(clips, silent, work)

    final = work / "final.mp4"
    render.finalize(silent, voice_track, subs_path, final, cfg, sfx=sfx)
    print(f"      ได้ไฟล์ {final.name} ({final.stat().st_size / 1_000_000:.1f} MB)")

    if cfg["upload"].get("thumbnail"):
        try:
            # ใช้ภาพฉากแรกเพราะเป็นฉากฮุก ซึ่งเป็นภาพที่ตั้งใจให้สะดุดตาที่สุดอยู่แล้ว
            cover = thumbnail.make(stills[0], story["thumbnail_text"],
                                   work / "cover.jpg", work)
            cfg["_thumbnail"] = str(cover)
            print(f"      ทำปกคลิปแล้ว: \"{story['thumbnail_text']}\"")
        except Exception as exc:  # noqa: BLE001 - ไม่มีปกก็ยังปล่อยคลิปได้
            print(f"      ทำปกไม่สำเร็จ: {str(exc)[:130]}")

    anim_stats["voice"] = voice_backend
    return final, story, anim_stats


def _finish_news(story: dict, durations: list[float], voice_parts: list[Path],
                 lines: list[dict], voice_backend: str, cfg: dict,
                 work: Path) -> tuple[Path, dict, dict]:
    """ครึ่งหลังของคลิปข่าว วาดกราฟิกเองทั้งคลิปแทนการหาภาพ"""
    from .steps import newsreel

    print("[3/6] วาดกราฟิกข่าว...")
    silent = work / "silent.mp4"
    cuts = newsreel.render(story, durations, silent, cfg, work)

    print("[5/6] ตัดต่อ...")
    subs_path, voice_track, sfx = work / "subs.ass", work / "voice.m4a", work / "sfx.wav"
    subtitles.write_ass(lines, subs_path, cfg)
    render.concat(voice_parts, voice_track, work, reencode=True)
    render.whoosh_track(cuts, render.duration_of(silent), sfx)
    final = work / "final.mp4"
    render.finalize(silent, voice_track, subs_path, final, cfg, sfx=sfx)
    print(f"      ได้ไฟล์ {final.name} ({final.stat().st_size / 1_000_000:.1f} MB)")

    if cfg["upload"].get("thumbnail"):
        # ฉากแรกเป็นพาดหัวใหญ่อยู่แล้ว ใช้เป็นปกได้เลยไม่ต้องซ้อนข้อความอีกชั้น
        cover = work / "cover.jpg"
        render.still(silent, min(1.6, durations[0] * 0.8), cover)
        cfg["_thumbnail"] = str(cover)
    return final, story, {"format": "ainews", "scenes": len(durations), "voice": voice_backend}


def run_once(cfg: dict, upload_enabled: bool, story: dict | None = None) -> dict:
    work = config.work_dir() / _slug()
    started = time.time()

    try:
        # บทยาวเกินไม่ใช่ความผิดพลาดถาวร แค่ขอใหม่ให้สั้นลงก็จบ
        # ของเดิมทิ้งทั้งรอบทันที วันนั้นจึงไม่มีคลิปเลยทั้งที่เนื้อหาไม่มีอะไรผิด
        # ยิ่งตัวพากย์สำรองพูดช้ากว่าตัวหลัก โอกาสชนเพดานยิ่งสูง
        attempt_cfg = cfg
        for attempt in range(LENGTH_RETRIES):
            try:
                final, story, anim_stats = make_video(attempt_cfg, work, story)
                break
            except PoorTopic as exc:
                if attempt == LENGTH_RETRIES - 1 or story is not None:
                    raise
                print(f"      {exc} — เปลี่ยนเรื่องใหม่")
                avoid = attempt_cfg.get("_avoid_extra", []) + [str(exc).split("'")[1]]
                # รอบสุดท้ายยอมรับเรื่องที่ได้ ดีกว่าไม่มีคลิปเลยทั้งวัน
                last = attempt == LENGTH_RETRIES - 2
                attempt_cfg = {**attempt_cfg, "_avoid_extra": avoid,
                               "images": {**attempt_cfg["images"],
                                          **({"max_weak_ratio": 1.0} if last else {})}}
            except TooLong as exc:
                if attempt == LENGTH_RETRIES - 1 or story is not None:
                    raise
                shrink = cfg["video"]["hard_max_seconds"] / exc.seconds * 0.85
                attempt_cfg = {**attempt_cfg, "video": {
                    **cfg["video"],
                    "target_seconds": max(20, round(
                        attempt_cfg["video"]["target_seconds"] * shrink)),
                }}
                if cfg.get("news"):
                    attempt_cfg["news"] = {**attempt_cfg["news"], "max_chars": round(
                        attempt_cfg["news"]["max_chars"] * shrink)}
                print(f"      {exc} — ขอใหม่ให้สั้นลงเหลือเป้า "
                      f"{attempt_cfg['video']['target_seconds']} วินาที")

        video_id = None
        if upload_enabled:
            print("[6/6] อัปโหลดขึ้น YouTube...")
            from .steps import upload as uploader
            video_id = uploader.upload(final, story, cfg)
            print(f"      https://youtube.com/watch?v={video_id}")
        else:
            print("[6/6] ข้ามการอัปโหลด (โหมดทดลอง)")

        entry = {
            "ok": True,
            "title": story["title"],
            "premise": story["premise"],
            "subject_query": story.get("subject_query", ""),
            "category": story.get("category", ""),
            "source_urls": story.get("source_urls", []),
            "video_id": video_id,
            "seconds": round(time.time() - started),
            "writer": story.get("_writer"),
            **anim_stats,
        }
        state.record(story["premise"], entry)
        return entry

    except Exception as exc:  # noqa: BLE001 - ต้องจับทุกอย่างเพื่อบันทึกสถานะ
        traceback.print_exc()
        return {
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}"[:400],
            "seconds": round(time.time() - started),
        }
    finally:
        if work.exists() and not _keep_work():
            shutil.rmtree(work, ignore_errors=True)


def _published_today() -> bool:
    """วันนี้มีคลิปที่อัปขึ้นช่องสำเร็จแล้วหรือยัง (เทียบตามเวลาท้องถิ่น)

    ถามสองทางแล้วถือว่า "ลงแล้ว" ถ้าทางใดทางหนึ่งตอบว่าใช่

    ไฟล์ประวัติในเครื่องเร็วแต่ไม่แน่นอน เพราะมันจะมีผลก็ต่อเมื่อ commit
    กลับขึ้น repo สำเร็จ ซึ่งเคยล้มเงียบ ๆ แล้วรอบถัดมาในวันเดียวกันมองไม่เห็น
    ว่าเพิ่งลงไป จึงลงซ้ำ วันละสามคลิปเรื่องเดียวกัน

    ส่วนรายการบนยูทูปแน่นอนกว่าแต่ตามหลังหลายนาที จึงตอบ "ยังไม่ลง" ได้
    ทั้งที่เพิ่งลงไปเมื่อครู่ ใช้ตัวเดียวก็พลาดคนละแบบ ใช้คู่กันถึงจะครอบคลุม
    """
    today = datetime.now().date()

    for entry in state.load()["published"]:
        if not entry.get("ok") or not entry.get("video_id"):
            continue
        try:
            at = datetime.fromisoformat(entry["at"].replace("Z", "+00:00"))
        except (ValueError, KeyError):
            continue
        if at.astimezone().date() == today:
            return True

    try:
        from .steps import upload as uploader
        yt = uploader.client()
        channel = yt.channels().list(part="contentDetails", mine=True).execute()
        uploads = channel["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
        recent = yt.playlistItems().list(
            part="snippet", playlistId=uploads, maxResults=5).execute()
        for item in recent.get("items", []):
            at = datetime.fromisoformat(
                item["snippet"]["publishedAt"].replace("Z", "+00:00"))
            if at.astimezone().date() == today:
                return True
    except Exception as exc:  # noqa: BLE001 - ถามไม่ได้ก็ใช้คำตอบจากไฟล์ไปก่อน
        print(f"      เช็ครายการบนช่องไม่ได้ ({type(exc).__name__}) ใช้ประวัติในไฟล์แทน")

    return False


# ขอบทใหม่ได้สามครั้งก่อนยอมแพ้ แต่ละครั้งใช้เวลาไม่กี่สิบวินาที
# ถูกกว่าการเสียคลิปทั้งวันไปมาก
LENGTH_RETRIES = 4


def _format_today(cfg: dict) -> str | None:
    """วันนี้เป็นวันของรูปแบบพิเศษไหม นับวันตามเวลาไทย (0 = จันทร์)"""
    today = datetime.now(timezone(timedelta(hours=7))).weekday()
    for name, days in (cfg["run"].get("formats") or {}).items():
        if today in (days or []):
            return name
    return None


def _keep_work() -> bool:
    import os
    return os.environ.get("KEEP_WORK") == "1"


def main() -> int:
    parser = argparse.ArgumentParser(description="สร้างและอัปโหลดคลิปสั้นอัตโนมัติ")
    parser.add_argument("--channel", help="ช่องที่จะทำคลิปให้ (ดูรายชื่อในโฟลเดอร์ channels/)")
    parser.add_argument("--count", type=int, default=1, help="จำนวนคลิปในรอบนี้")
    parser.add_argument("--no-upload", action="store_true", help="สร้างอย่างเดียว ไม่อัปโหลด")
    parser.add_argument("--keep", action="store_true", help="ไม่ลบไฟล์ระหว่างทาง")
    parser.add_argument("--once-per-day", action="store_true",
                        help="ข้ามถ้าวันนี้อัปสำเร็จไปแล้ว ไว้ใช้กับตัวตั้งเวลา")
    parser.add_argument("--format", help="รูปแบบคลิปพิเศษของช่อง เช่น ainews (ไม่ใส่ = ตามวันที่ตั้งไว้)")
    parser.add_argument("--story", type=Path,
                        help="ใช้ไฟล์ JSON ที่มีอยู่แทนการเรียก Gemini (ไว้เทสต์หรือเรนเดอร์ซ้ำ)")
    args = parser.parse_args()
    config.use(args.channel)
    print(f"ช่อง: {config.channel()}")

    if args.keep:
        import os
        os.environ["KEEP_WORK"] = "1"

    cfg = config.load()
    fmt = args.format or _format_today(cfg)
    if fmt:
        print(f"รูปแบบ: {fmt}")
        cfg = config.load(fmt)

    # cron ของ GitHub เป็นแบบ best-effort บางรอบถูกข้าม บางรอบมาช้าเป็นชั่วโมง
    # การมีตัวกระตุ้นหลายตัวจึงปลอดภัยกว่า แต่ต้องกันไม่ให้ได้คลิปเกินโควตาวันละรอบ
    if args.once_per_day and _published_today():
        print("วันนี้อัปคลิปไปแล้ว — ข้ามรอบนี้")
        return 0

    canned = None
    if args.story:
        canned = json.loads(args.story.read_text(encoding="utf-8"))

    results = []

    for n in range(args.count):
        print(f"\n===== คลิปที่ {n + 1}/{args.count} =====")
        result = run_once(cfg, upload_enabled=not args.no_upload, story=canned)
        if not result["ok"] and fmt and not args.format:
            # วันข่าวแต่ไม่มีข่าวที่ผ่านการตรวจ ลงเรื่องปกติแทน ดีกว่าวันนั้นไม่มีคลิป
            print("      ทำคลิปข่าวไม่ได้ เปลี่ยนไปทำเรื่องปกติแทน")
            result = run_once(config.load(), upload_enabled=not args.no_upload)
        results.append(result)
        status.record_run(result)

    failed = [r for r in results if not r["ok"]]
    print(f"\nสรุป: สำเร็จ {len(results) - len(failed)}/{len(results)}")
    for result in failed:
        print(f"  ล้มเหลว: {result['error']}")

    # ล้มบางคลิปไม่ถือว่ารอบพัง แต่ล้มหมดถือว่าพัง จะได้เด้งเตือน
    return 1 if failed and len(failed) == len(results) else 0


if __name__ == "__main__":
    sys.exit(main())
