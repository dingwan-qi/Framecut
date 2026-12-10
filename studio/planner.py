import math
import re
import unicodedata
from . import providers
from .config import CHAT_MODEL, FPS, MAX_FRAMES
from .store import uid
from .timecode import NUM, number

THEMES = {
    "demo": "屏幕 界面 功能 演示 录屏 操作 输入 结果 输出 检索 列表 screen result demo",
    "event": "活动 舞台 演出 掌声 谢幕 展台 观众 现场 试用 人群 performance stage live",
    "interview": "采访 访谈 口播 观点 原因 解释 讲话 语音 原话 conclusion interview voice",
    "vlog": "旅行 日常 夜市 碰杯 咖啡 朋友 笑声 人物 出发 自然 生活 travel walk",
}
ALIASES = {"录屏": "screen UI interface screenrecord", "结果": "result output complete export",
           "观众": "audience crowd", "试用": "demo hands-on", "碰杯": "cheers toast 杯子",
           "舞台": "stage live", "掌声": "applause", "片尾": "ending 结尾 收尾", "界面": "screen UI interface"}

TIME_RANGE = re.compile(
    rf"(?<![\d.])(?:第\s*)?([\-−]?{NUM})\s*秒?\s*(?:到|至|[-~–—−])\s*(?:第\s*)?([\-−]?{NUM})\s*秒"
)
TIMED_ALIASES = {
    "倒豆": "咖啡豆 落入 下落 倾斜 悬在 悬空",
    "冲咖啡": "手冲 注水 水流 水柱 滤杯 咖啡粉",
    "成品": "咖啡杯 蒸汽 热气 成品 成果 完成品",
}


def tokens(text):
    text = str(text).lower()
    words = set(re.findall(r"[a-z0-9]{2,}", text))
    for part in re.findall(r"[\u4e00-\u9fff]+", text):
        words.update(part[i:i + 2] for i in range(len(part) - 1))
        if len(part) == 1:
            words.add(part)
    return words


def match(query, text):
    expanded = query + " " + " ".join(v for k, v in ALIASES.items() if k in query)
    return len(tokens(expanded) & tokens(text))


def choose_scene(goal, selected, evidence=""):
    if selected in THEMES:
        return selected
    scores = {s: 3 * match(goal, words) + match(evidence, words) for s, words in THEMES.items()}
    return max(scores, key=scores.get) if any(scores.values()) else "vlog"


def sample_at(asset, frame):
    samples = asset["analysis"].get("samples", [])
    return min(samples, key=lambda s: abs(s["at"] - frame)) if samples else {}


def window(asset, start, end):
    samples = [s for s in asset["analysis"].get("samples", []) if start <= s["at"] < end]
    if not samples:
        samples = [sample_at(asset, (start + end) // 2)]
    cues = [c["text"] for c in asset["cues"] if c["start"] < end and c["end"] > start]
    visual = " ".join(" ".join([s.get("description", ""), s.get("ocr", "")]).strip() for s in samples)
    text = " ".join([asset["name"], asset["note"], *cues, visual]).strip()
    base = samples[len(samples) // 2]
    return {"video": asset["id"], "start": start, "end": end, "name": asset["name"],
            "text": text[:1300], "thumb": base.get("thumb"), "hash": base.get("hash", "0"),
            "motion": max(s.get("motion", 0) for s in samples), "energy": max(s.get("energy", 0) for s in samples),
            "contrast": base.get("contrast", 0), "speech": bool(cues),
            "caption": (cues[0] if cues else base.get("description") or asset["note"] or asset["name"])[:60]}


def windows(asset, size, speech=False):
    end = asset["info"]["frames"]
    speech_spans = []
    if speech:
        for cue in sorted(asset["cues"], key=lambda c: c["start"]):
            left, right = max(0, cue["start"] - 3), min(end, cue["end"] + 5)
            if right <= left:
                continue
            if speech_spans:
                a, b = speech_spans[-1]
                if left <= b or (left - b <= FPS // 3 and right - a <= size):
                    speech_spans[-1] = (a, max(b, right))
                    continue
            speech_spans.append((left, right))
    start = 0
    for left, right in [*speech_spans, (end, end)]:
        while start < left:
            stop = min(left, start + size)
            if left - stop < FPS:
                stop = left
            yield window(asset, start, stop)
            start = stop
        if left < right:
            yield window(asset, left, right)
        start = right


def clip(asset, start, count, label):
    return {"id": uid(), "video": asset["id"], "vin": start,
            "audio": asset["id"] if asset["info"]["has_audio"] else None, "ain": start,
            "frames": count, "label": label, "fit": "contain"}


def duration(timeline):
    return sum(c["frames"] for c in timeline["clips"])


def timed_ranges(goal, target):
    """Read output timecodes. Leave intervals between requests available for automatic fill."""
    goal = unicodedata.normalize("NFKC", goal)
    ranges = list(TIME_RANGE.finditer(goal))
    segments = []
    for i, bounds in enumerate(ranges):
        end_of_clause = ranges[i + 1].start() if i + 1 < len(ranges) else len(goal)
        query = goal[bounds.end():end_of_clause].strip(" \t\r\n:、,。;")
        times = [(-1 if value[0] in "-−" else number(value)) for value in bounds.groups()]
        if not 0 <= times[0] < times[1] or times[1] > MAX_FRAMES / FPS:
            raise ValueError("剪辑目标中的起止时间无效，请核对时间范围")
        start, end = (round(seconds * FPS) for seconds in times)
        if not 0 <= start < end <= target:
            raise ValueError("剪辑目标中的起止时间无效或超过成片时长，请核对时间范围和时长")
        segments.append({"start": start, "end": end, "query": query})
    segments.sort(key=lambda segment: segment["start"])
    if any(a["end"] > b["start"] for a, b in zip(segments, segments[1:])):
        raise ValueError("剪辑目标中的时间段重叠，请核对起止秒数")
    return segments


def settings(body):
    scene = body.get("scene", "auto")
    if scene not in {"auto", *THEMES}:
        raise ValueError("未知的剪辑场景")
    aspect = body.get("aspect", "9:16")
    if aspect not in ("9:16", "16:9", "1:1"):
        raise ValueError("不支持的画幅")
    goal = str(body.get("goal", ""))[:1200]
    frames = min(MAX_FRAMES, max(FPS, round(float(body.get("seconds", 40)) * FPS)))
    timed_ranges(goal, frames)
    return {"scene": scene, "goal": goal, "frames": frames,
            "aspect": aspect, "music": str(body.get("music", "pulse")), "captions": bool(body.get("captions", True))}


def beat_grid(music, assets, target):
    if music == "none":
        return []
    if music in ("pulse", "drift"):
        bpm = 120 if music == "pulse" else 96
        return [round(i * 60 * FPS / bpm) for i in range(1, math.ceil(target * bpm / (60 * FPS)) + 1)]
    if music not in assets or assets[music]["kind"] != "music":
        raise ValueError("选择的配乐不属于这个项目")
    a = assets[music]
    beats = a["analysis"].get("beats", [])
    length = a["info"]["frames"]
    return [offset + b for offset in range(0, target, length) for b in beats if offset + b <= target]


def editorial_anchors(items, scene, goal, target):
    """Resolve requested narrative positions against evidence in the available footage."""
    if scene not in ("demo", "event", "vlog") or target < 3 * FPS:
        return [], 0, None
    wants_open = bool(re.search("开场|开头|片头", goal))
    wants_end = bool(re.search("结果|片尾|结尾|收尾|谢幕|最后", goal)) or scene == "demo"
    hold = re.search(rf"(?:结果页?|输出|片尾|结尾|谢幕).{{0,14}}?(?:至少|停留|保留|展示|留足|留|显示)\s*(?:至少)?\s*({NUM})\s*秒", goal)
    required = max(FPS, round(number(hold[1]) * FPS)) if hold else FPS
    selected = []

    def select(role, words):
        def quality(c):
            evidence = match(words, c["text"])
            # Preference for an establishing shot near the start and spoken context when scores tie.
            return (evidence, c["speech"], -c["start"]) if evidence else (0, False, 0)
        pool = [c for c in items if all(old["index"] != c["index"] for _, old in selected)]
        if role == "end" and hold:
            long_enough = [c for c in pool if c["end"] - c["start"] >= required and quality(c)[0]]
            pool = long_enough or pool
        if pool:
            best = max(pool, key=quality)
            if quality(best)[0]:
                selected.append((role, best))

    if wants_open:
        select("open", "开场 片头 开头 opening introduction")
    if wants_end:
        words = "谢幕 告别 片尾 closing applause" if "谢幕" in goal else "最终结果 结果页 输出 final result output 片尾"
        select("end", words)
    if scene == "demo" and re.search("操作|交互|演示|试用", goal) and target >= 6 * FPS:
        select("middle", "交互 操作 试用 录屏 控制 controls interface")
    ending = next((c for role, c in selected if role == "end"), None)
    warning = None
    if hold and (not ending or min(target, ending["end"] - ending["start"]) < required):
        warning = "素材索引或可用时长不足以满足片尾停留要求，请在预览中核对"
    return selected, min(required, target), warning


def timed_candidates(videos, query, length):
    expanded = query + " " + " ".join(value for key, value in TIMED_ALIASES.items() if key in query)
    ranked = []
    for asset in videos:
        stop = asset["info"]["frames"]
        if stop <= 0:
            continue
        count = min(stop, length)
        samples = asset["analysis"].get("samples", [])
        starts = {0, stop - count}
        points = [sample["at"] for sample in samples] + [cue["start"] for cue in asset["cues"]]
        for point in points:
            starts.add(max(0, min(point, stop - count)))
        metadata = match(expanded, asset["name"] + " " + asset["note"])
        for start in sorted(starts):
            item = window(asset, start, start + count)
            descriptions = [s.get("description", "") + " " + s.get("ocr", "")
                            for s in samples if start <= s["at"] < start + count]
            scores = [match(expanded, description) for description in descriptions if description.strip()]
            # Repeated action evidence across the excerpt is stronger than one incidental hit.
            visual = sum(scores) / len(scores) if scores else 0
            speech = max((match(expanded, cue["text"]) for cue in asset["cues"]
                          if cue["start"] < start + count and cue["end"] > start), default=0)
            item["relevance"] = metadata + visual + speech
            ranked.append(item)
    return sorted(ranked, key=lambda item: (
        item["relevance"], item["end"] - item["start"], item["contrast"]
    ), reverse=True)


def plan_timed(assets, videos, opts, scene, segments):
    target = opts["frames"]
    warnings = []
    unmatched = []
    pools = [timed_candidates(videos, segment["query"], segment["end"] - segment["start"])
             for segment in segments]
    choices = {}
    if CHAT_MODEL:
        try:
            choices = providers.order_timed_windows(segments, pools)
        except Exception as err:
            warnings.append(f"语言模型未完成（{type(err).__name__}），已使用本地规划")

    clips = []

    def fill(pool, length, label, preferred=()):
        # Use distinct source frames within this section, and trim only its last excerpt.
        ranked = dict.fromkeys([*preferred, *range(len(pool))])
        selected = []
        used = {}
        for index in ranked:
            item = pool[index]
            spans = [(item["start"], item["end"])]
            for lo, hi in used.get(item["video"], []):
                spans = [(x, y) for a, b in spans for x, y in
                         ((a, min(b, lo)), (max(a, hi), b)) if x < y]
            for start, end in spans:
                count = min(length, end - start)
                clips.append(clip(assets[item["video"]], start, count, label or item["caption"]))
                selected.append((index, count))
                used.setdefault(item["video"], []).append((start, start + count))
                length -= count
                if not length:
                    return selected
        raise ValueError("素材不足，无法填满指定的剪辑时间段")

    at = 0
    previous_query = ""

    def fill_gap(end):
        length = end - at
        last = clips[-1] if clips else None
        if last and last["vin"] + last["frames"] + length <= assets[last["video"]]["info"]["frames"]:
            clips.append(clip(assets[last["video"]], last["vin"] + last["frames"], length, "自动补齐"))
        else:
            fill(timed_candidates(videos, previous_query, length), length, "自动补齐")
        warnings.append(f"{at / FPS:g}–{end / FPS:g} 秒未指定内容，已自动补齐")

    for i, (segment, pool) in enumerate(zip(segments, pools)):
        start, end, query = segment["start"], segment["end"], segment["query"]
        if start > at:
            fill_gap(start)
        preferred = choices.get(i, ())
        selected = fill(pool, end - start, query, preferred)
        cursor = start
        for index, count in selected:
            matched = index in preferred if i in choices else pool[index]["relevance"] > 0
            if query and not matched:
                if unmatched and unmatched[-1]["end"] == cursor and unmatched[-1]["query"] == query:
                    unmatched[-1]["end"] = cursor + count
                else:
                    unmatched.append({"start": cursor, "end": cursor + count, "query": query})
            cursor += count
        at, previous_query = end, query
    if at < target:
        fill_gap(target)
    for section in unmatched:
        warnings.append(f"{section['start'] / FPS:g}–{section['end'] / FPS:g} 秒没有找到明确匹配「{section['query']}」的素材，请核对预览")
    return {"clips": clips, "aspect": opts["aspect"], "music": opts["music"], "gain": .22,
            "captions": opts["captions"], "scene": scene, "goal": opts["goal"], "warnings": warnings,
            "unmatched": unmatched}


def plan(assets, opts):
    videos = [a for a in assets.values() if a["kind"] == "video" and a["status"] == "ready"]
    if not videos:
        raise ValueError("请先添加视频并等待素材分析完成")
    goal = opts["goal"]
    evidence = []
    for a in videos:
        evidence.extend([a["name"], a["note"]])
        evidence.extend(cue["text"] for cue in a["cues"][:20])
        evidence.extend(s.get("description", "") + " " + s.get("ocr", "") for s in a["analysis"].get("samples", []))
    scene = choose_scene(goal, opts["scene"], " ".join(evidence))
    segments = timed_ranges(goal, opts["frames"])
    if segments:
        return plan_timed(assets, videos, opts, scene, segments)
    target = min(opts["frames"], sum(a["info"]["frames"] for a in videos))
    chunk = (7 if scene in ("demo", "interview") else 4) * FPS
    items = [c for a in videos for c in windows(a, chunk, scene == "interview")]
    for idx, c in enumerate(items):
        c["index"] = idx
        c["score"] = (match(goal, c["text"]) * 2 + min(4, match(THEMES[scene], c["text"])) * 0.6
                      + c["contrast"] + min(c["motion"], .5) + (1.8 if scene == "interview" and c["speech"] else 0)
                      + (min(c["energy"], .25) if scene == "event" else 0))
    items.sort(key=lambda c: -c["score"])
    warnings = []
    order = {}
    model_checked = False
    if CHAT_MODEL:
        try:
            ranked = providers.order_windows(goal, scene, items)
            model_checked = True
            order = {items[i]["index"]: j for j, i in enumerate(ranked)}
            for first, c in enumerate(items):
                if c["index"] in order:
                    c["score"] += 7 / (1 + order[c["index"]] * .15)
        except Exception as err:
            warnings.append(f"语言模型未完成（{type(err).__name__}），已使用本地规划")
    # Reward different sources and suppress repeated-looking shots as the cut grows.
    anchors, end_hold, anchor_warning = editorial_anchors(items, scene, goal, target)
    if anchor_warning:
        warnings.append(anchor_warning)
    chosen = [c for _, c in anchors]
    source_counts = {}
    hashes = []
    for c in chosen:
        source_counts[c["video"]] = source_counts.get(c["video"], 0) + 1
        hashes.append(int(c["hash"], 16))
    anchored = {c["index"]: role for role, c in anchors}
    remaining = [c for c in items if c["index"] not in anchored]
    total = sum(c["end"] - c["start"] for c in chosen)
    while total < target and remaining:
        def priority(c):
            h = int(c["hash"], 16)
            similar = any((h ^ other).bit_count() < 7 for other in hashes)
            return c["score"] - source_counts.get(c["video"], 0) * 1.2 - (1.6 if similar else 0)
        best = max(remaining, key=priority)
        remaining.remove(best)
        chosen.append(best)
        total += best["end"] - best["start"]
        source_counts[best["video"]] = source_counts.get(best["video"], 0) + 1
        hashes.append(int(best["hash"], 16))
    if order:
        chosen.sort(key=lambda c: (order.get(c["index"], 10000 + c["index"]), c["index"]))
    else:
        chosen.sort(key=lambda c: c["index"])
    positions = {"open": 0, "middle": 1, "end": 2}
    chosen.sort(key=lambda c: positions.get(anchored.get(c["index"]), 1))
    # Budget time for each chosen shot, including explicit hold time at the ending.
    floor = min(FPS, target // len(chosen))
    minimum = [min(c["end"] - c["start"], floor) for c in chosen]
    if anchors and anchored.get(chosen[-1]["index"]) == "end":
        minimum[-1] = min(end_hold, chosen[-1]["end"] - chosen[-1]["start"], target - sum(minimum[:-1]))
    beats = beat_grid(opts["music"], assets, target)
    clips = []
    elapsed = 0
    available = total
    reserved = sum(minimum)
    for i, c in enumerate(chosen):
        capacity = c["end"] - c["start"]
        available -= capacity
        reserved -= minimum[i]
        need = target - elapsed
        if not need:
            break
        # Reserve the capacity of following shots. Beat alignment never invents frames.
        min_take = max(1, need - available)
        take = min(capacity, need - reserved)
        if beats and take < need and not c["speech"]:
            nearby = [b - elapsed for b in beats if min_take <= b - elapsed <= take and take - (b - elapsed) <= .28 * FPS]
            if nearby:
                take = max(nearby)
        if take <= 0:
            continue
        asset = assets[c["video"]]
        start = c["start"]
        if scene == "interview" and take < capacity:
            # Move a constrained excerpt into a sentence break if the source provides one.
            cues = asset["cues"]
            def clear_edge(t):
                return all(not (cue["start"] < t < cue["end"]) for cue in cues)
            starts = [start] + [cue["start"] for cue in cues if start <= cue["start"] <= c["end"] - take]
            aligned = next((x for x in starts if clear_edge(x) and clear_edge(x + take)), None)
            if aligned is not None:
                start = aligned
            elif c["speech"] and "目标时长限制了完整原话，请试听句子边界" not in warnings:
                warnings.append("目标时长限制了完整原话，请试听句子边界")
        clips.append(clip(asset, start, take, c["caption"]))
        elapsed += take
    if opts["frames"] > target:
        warnings.append("素材可用时长较短，成片按实际素材时长生成")
    unmatched = []
    if goal.strip() and not order and (model_checked or not any(match(goal, c["text"]) for c in items)):
        unmatched.append({"start": 0, "end": elapsed, "query": goal})
        warnings.append("没有找到明确匹配剪辑目标的素材，请核对预览")
    return {"clips": clips, "aspect": opts["aspect"], "music": opts["music"], "gain": .22,
            "captions": opts["captions"], "scene": scene, "goal": goal, "warnings": warnings,
            "unmatched": unmatched}


def span(clips, start, end):
    parts, at = [], 0
    for c in clips:
        a, b = max(start, at), min(end, at + c["frames"])
        if b > a:
            item = dict(c)
            delta = a - at
            item.update(vin=c["vin"] + delta, ain=c["ain"] + delta, frames=b - a)
            if a != at or b != at + c["frames"]:
                item["id"] = uid()
            parts.append(item)
        at += c["frames"]
    return parts


def validate(timeline, assets):
    if not 1 <= duration(timeline) <= MAX_FRAMES or not timeline["clips"]:
        raise ValueError("成片时长超出可用范围")
    if len(timeline["clips"]) > 200 or timeline["aspect"] not in ("9:16", "16:9", "1:1"):
        raise ValueError("时间线参数无效")
    for c in timeline["clips"]:
        if c["frames"] <= 0 or c["fit"] not in ("contain", "cover"):
            raise ValueError("无效镜头")
        for field, offset in (("video", "vin"), ("audio", "ain")):
            if field == "audio" and c[field] is None:
                continue
            a = assets.get(c[field])
            if not a or a["kind"] != "video" or c[offset] < 0 or c[offset] + c["frames"] > a["info"]["frames"]:
                raise ValueError("镜头或原声超出原片范围")
    beat_grid(timeline["music"], assets, duration(timeline))

