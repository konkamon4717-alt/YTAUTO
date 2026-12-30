"""แปลงจังหวะคำจาก edge-tts เป็นไฟล์ซับ .ass"""

HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BackColour, Bold, Italic, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Main,{font},{size},{primary},{outline_colour},&H64000000,1,0,{border},{outline},{shadow},{align},80,80,{margin_v},1
Style: Hook,{font},{hook_size},&H0000E5FF,&H00000000,&H64000000,1,0,1,{outline},3,8,70,70,330,1
Style: Mark,{font},44,&H00FFFFFF,&H00000000,&H64000000,1,0,1,3,0,7,60,60,90,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, Effect, Text
"""


def _timestamp(seconds: float) -> str:
    seconds = max(seconds, 0)
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{int(hours)}:{int(minutes):02d}:{secs:05.2f}"


PAUSE_GAP = 0.22        # ช่องว่างระหว่างคำที่ถือว่าเป็นการเว้นวรรค
OVERFLOW_SLACK = 1.2    # ยอมให้บรรทัดยาวเกินเพดานได้กี่เท่า ก่อนตัดสินใจหักบรรทัด


def _as_line(words: list[dict]) -> dict:
    return {
        "start": words[0]["start"],
        "end": words[-1]["end"],
        "text": "".join(w["text"] for w in words).strip(),
        # เวลาของแต่ละคำนับจากต้นบรรทัด คนเรียกเลื่อนทั้งบรรทัดได้โดยไม่ต้องแก้ทีละคำ
        "words": [(w["text"], w["start"] - words[0]["start"]) for w in words],
    }


def _space_starts(words: list[dict], source: str) -> set[int]:
    """หาว่าคำไหนอยู่หลังช่องว่างในบทต้นฉบับ

    TTS ไทยเว้นจังหวะสั้นมากจนวัดจากเวลาไม่ค่อยได้ผล แต่ช่องว่างที่คนเขียนใส่ไว้
    คือตำแหน่งแบ่งวรรคที่ตั้งใจจริง ๆ เลยใช้อันนั้นเป็นหลัก
    """
    starts: set[int] = set()
    cursor = 0
    for index, word in enumerate(words):
        found = source.find(word["text"], cursor)
        if found == -1:
            continue
        if found > 0 and source[found - 1].isspace():
            starts.add(index)
        cursor = found + len(word["text"])
    return starts


def _split_into_phrases(words: list[dict], source: str | None = None) -> list[list[dict]]:
    """ตัดเป็นวรรคตามช่องว่างในบท และตามจังหวะที่คนพากย์หยุด"""
    breaks = _space_starts(words, source) if source else set()

    phrases: list[list[dict]] = []
    current: list[dict] = []
    for index, word in enumerate(words):
        gap = word["start"] - current[-1]["end"] if current else 0.0
        if current and (index in breaks or gap >= PAUSE_GAP):
            phrases.append(current)
            current = []
        current.append(word)
    if current:
        phrases.append(current)
    return phrases


def _wrap_phrase(phrase: list[dict], max_chars: int) -> list[list[dict]]:
    """ซอยวรรคยาวให้พอดีจอ โดยเกลี่ยให้ทุกบรรทัดยาวใกล้เคียงกัน

    ถ้าไล่เติมจนเต็ม max_chars ไปเรื่อย ๆ บรรทัดสุดท้ายมักเหลือคำเดียวโดด ๆ
    การหารความยาวรวมด้วยจำนวนบรรทัดก่อนแล้วค่อยเติมทำให้ไม่มีเศษแบบนั้น
    """
    total = sum(len(w["text"]) for w in phrase)
    # ยอมให้ล้นได้เล็กน้อย ดีกว่าหักวรรคสั้น ๆ ออกเป็นสองบรรทัดครึ่ง ๆ กลาง ๆ
    if total <= max_chars * OVERFLOW_SLACK:
        return [phrase]

    line_count = -(-total // max_chars)  # ปัดขึ้น
    target = total / line_count

    chunks: list[list[dict]] = []
    current: list[dict] = []
    length = 0
    for word in phrase:
        remaining = line_count - len(chunks)
        # กันไม่ให้บรรทัดท้าย ๆ ว่างเปล่าเมื่อคำที่เหลือน้อยกว่าจำนวนบรรทัด
        if current and length >= target and remaining > 1 and len(phrase) - len(current) > 0:
            chunks.append(current)
            current, length = [], 0
        current.append(word)
        length += len(word["text"])
    if current:
        chunks.append(current)
    return chunks


def group_words(words: list[dict], max_chars: int, source: str | None = None) -> list[dict]:
    """รวมคำเป็นบรรทัดซับ

    ภาษาไทยเขียนติดกันไม่มีช่องว่าง การตัดตามวรรคและจังหวะพูดจึงอ่านง่ายกว่านับตัวอักษรล้วน ๆ
    ส่ง source เป็นบทต้นฉบับเข้ามาด้วยจะได้ผลดีที่สุด
    """
    lines: list[dict] = []
    for phrase in _split_into_phrases(words, source):
        for chunk in _wrap_phrase(phrase, max_chars):
            if chunk:
                lines.append(_as_line(chunk))
    return [line for line in lines if line["text"]]


# ---------- โหมดสำรอง: มีแค่เวลาเริ่มจบของทั้งวรรค ----------

def _words(text: str) -> list[str]:
    """แบ่งข้อความไทยเป็นคำ

    ภาษาไทยไม่มีช่องว่างระหว่างคำ การเดาจุดตัดจากจำนวนตัวอักษรจึงตัดกลางคำ
    ได้ง่ายมาก เคยได้ "ไม่อ" ท้ายบรรทัดแล้ว "ยู่" ขึ้นบรรทัดใหม่ ซึ่งอ่านสะดุด

    pythainlp รู้ขอบเขตคำจริง ถ้าไม่มีก็ถอยไปซอยตามตัวอักษรแทน
    เพราะซับที่ตัดคำไม่สวยยังดีกว่าคลิปที่ไม่มีซับ
    """
    try:
        from pythainlp.tokenize import word_tokenize
    except ImportError:
        return [text[i:i + 6] for i in range(0, len(text), 6)]

    # ช่องว่างในบทคือจังหวะหยุดที่คนเขียนตั้งใจไว้ ทิ้งไปแล้วประโยคจะติดกันหมด
    # เอาไปต่อท้ายคำก่อนหน้าแทน จะได้ยังเป็นจุดตัดบรรทัดที่ดีอยู่
    out: list[str] = []
    for token in word_tokenize(text, engine="newmm"):
        if token.strip():
            out.append(token)
        elif out:
            out[-1] += " "
    return out


def _chunks(text: str, max_chars: int) -> list[str]:
    """ซอยข้อความให้พอดีจอ โดยเกลี่ยให้ทุกบรรทัดยาวใกล้เคียงกัน

    คำนวณจำนวนบรรทัดก่อนแล้วค่อยเกลี่ย ไม่ใช่เติมจนเต็มแล้วขึ้นบรรทัดใหม่
    เพราะวิธีหลังทำให้บรรทัดสุดท้ายเหลือคำเดียวโดด ๆ อยู่ไม่ถึงครึ่งวินาที
    """
    text = text.strip()
    if len(text) <= max_chars * OVERFLOW_SLACK:
        return [text]

    words = _words(text)
    count = max(1, min(-(-len(text) // max_chars), len(words)))

    lines, rest = [], list(words)
    for remaining in range(count, 0, -1):
        if remaining == 1:
            lines.append("".join(rest))
            break
        target = sum(len(w) for w in rest) / remaining
        taken, length = [], 0
        while rest and (not taken or length + len(rest[0]) / 2 <= target):
            taken.append(rest.pop(0))
            length += len(taken[-1])
        lines.append("".join(taken))
    return [line.strip() for line in lines if line.strip()]


def from_phrases(segments: list[dict], max_chars: int) -> list[dict]:
    """ทำบรรทัดซับจากวรรคที่รู้แค่เวลาเริ่มกับจบ

    ตัวพากย์สำรองไม่บอกจังหวะรายคำ ให้มาแค่ว่าแต่ละวรรคเริ่มและจบเมื่อไหร่
    ถ้าเอาทั้งวรรคเป็นบรรทัดเดียวจะยาวล้นจอเวลาวรรคนั้นยาว

    จึงซอยเป็นบรรทัดแล้วเกลี่ยเวลาตามจำนวนตัวอักษร ซึ่งเป็นการประมาณ
    แต่แม่นพอ เพราะวรรคหนึ่งยาวแค่ไม่กี่วินาทีและคนพูดด้วยจังหวะใกล้เคียงกัน
    ภายในวรรคเดียว คลาดเคลื่อนระดับเศษส่วนวินาทีซึ่งตาไม่ทันอยู่แล้ว
    """
    lines: list[dict] = []
    for seg in segments:
        pieces = _chunks(seg["text"], max_chars)
        total = sum(len(p) for p in pieces) or 1
        span = seg["end"] - seg["start"]
        at = seg["start"]
        for piece in pieces:
            width = span * len(piece) / total
            # เกลี่ยเวลารายคำแบบเดียวกัน ซับจะได้เปลี่ยนสีตามเสียงแม้ใช้ตัวพากย์สำรอง
            words, done = [], 0
            for word in _words(piece):
                words.append((word, width * done / len(piece)))
                done += len(word)
            lines.append({"text": piece, "start": at, "end": at + width, "words": words})
            at += width
    return [line for line in lines if line["text"]]


# ตัวหนังสือโตจาก 70% เป็นเต็มขนาดใน 0.11 วินาที ดูเหมือนคำเด้งขึ้นตามเสียง
POP = r"{\fscx70\fscy70\t(0,110,\fscx100\fscy100)}"


SPOKEN = r"{\1c&H0AD6FF&}"     # เหลืองของช่อง (ASS เรียงสีเป็น BGR)
UNSPOKEN = r"{\1c&HFFFFFF&}"


def _word_events(line: dict, end: float) -> list[tuple[float, float, str]]:
    """แตกบรรทัดเป็นช่วงตามคำที่กำลังพูด คำนั้นเป็นสีเหลือง สายตาจะตามเสียงโดยไม่ต้องอ่านเอง"""
    words = line.get("words") or []
    if len(words) < 2:
        return [(line["start"], end, POP + line["text"])]
    marks = [line["start"] + at for _, at in words] + [end]
    marks[0] = line["start"]
    out = []
    for i in range(len(words)):
        if marks[i + 1] - marks[i] < 0.02:
            continue
        text = "".join((SPOKEN if j == i else UNSPOKEN) + word for j, (word, _) in enumerate(words))
        # เด้งเฉพาะตอนบรรทัดขึ้นใหม่ ถ้าเด้งทุกคำทั้งบรรทัดจะสั่น
        out.append((marks[i], marks[i + 1], (POP if not out else "") + text))
    return out


def write_ass(lines: list[dict], out_path, cfg: dict, hook: str = "") -> None:
    """เขียนไฟล์ซับ

    โหมด pop ของช่องรอบรู้ทำซับแบบคลิปสายความรู้ที่คนดูชินตา
    คำสั้นตัวใหญ่กลางจอเด้งตามเสียง ไม่ใช่บรรทัดยาวที่ขอบล่าง
    hook คือข้อความใหญ่ช่วงต้นคลิป บอกคนเลื่อนผ่านว่าคลิปนี้เรื่องอะไรภายในวินาทีแรก
    """
    sub = cfg["subtitles"]
    pop = sub.get("style") == "pop"
    body = HEADER.format(
        align=5 if pop and sub.get("position") != "lower" else 2,
        hook_size=round(sub["font_size"] * 1.15),
        width=cfg["video"]["width"],
        height=cfg["video"]["height"],
        font=sub["font"],
        size=sub["font_size"],
        primary=sub["primary_color"],
        outline_colour=sub["outline_color"],
        outline=sub["outline"],
        # 3 = แถบทึบรองหลังตัวหนังสือ โดย outline กลายเป็นระยะขอบของแถบ
        border=3 if sub.get("box") else 1,
        shadow=0 if sub.get("box") else 2,
        margin_v=sub["margin_v"],
    )

    events = []
    for index, line in enumerate(lines):
        # กันซับบรรทัดถัดไปทับบรรทัดก่อนหน้าเวลาช่องว่างระหว่างคำสั้นมาก
        end = line["end"]
        if index + 1 < len(lines):
            end = min(end + 0.25, lines[index + 1]["start"])
        end = max(end, line["start"] + 0.3)
        text = line["text"].replace("\n", " ")
        # ลำดับ field ต้องตรงกับ Format: Layer,Start,End,Style,Name,MarginL,MarginR,Effect,Text
        # ใส่เกินมาหนึ่งช่องเมื่อไหร่ ค่าที่เกินจะไหลไปโผล่เป็นตัวอักษรหน้าซับ
        pieces = _word_events(line, end) if pop else [(line["start"], end, text)]
        events += [f"Dialogue: 0,{_timestamp(a)},{_timestamp(b)},Main,,0,0,,{piece}"
                   for a, b, piece in pieces]

    if hook and sub.get("hook"):
        # อยู่บนสุดของจอ ไม่ชนซับกลางจอ และหายไปก่อนเนื้อเรื่องจริงจังเริ่ม
        events.append(f"Dialogue: 1,{_timestamp(0)},{_timestamp(2.2)},Hook,,0,0,,"
                      + r"{\fad(0,250)}" + POP + hook.replace("\n", " "))
    if sub.get("watermark"):
        last = max((line["end"] for line in lines), default=60) + 5
        events.append(f"Dialogue: 2,{_timestamp(0)},{_timestamp(last)},Mark,,0,0,,"
                      + r"{\alpha&H40&}" + sub["watermark"])

    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(body + "\n".join(events) + "\n")
