import copy
import math
import re
from . import providers
from .config import CHAT_MODEL, FPS
from .planner import duration, match, span, window
from .timecode import NUM, number


def parse(text):
    text = text.strip()
    result = {"op": None, "query": text, "keep_audio": None, "range": None, "clip": None, "seconds": None}
    if re.search("换|替|replace", text, re.I):
        result["op"] = "replace"
        chunks = re.split(r"换成|替换为|替换成|换为|改用|replace with", text, maxsplit=1, flags=re.I)
        result["query"] = re.split("[，。；,;\\n]", chunks[-1])[0].strip()
    elif re.search("配乐|音乐|BGM", text, re.I) and re.search("关掉|去掉|关闭|不要|静音", text):
        result["op"] = "music_off"
    elif re.search("配乐|音乐|BGM", text, re.I) and re.search("小|低|轻", text):
        result["op"] = "music_down"
    elif re.search("静音|去掉原声|关闭原声", text):
        result["op"] = "mute"
    elif re.search("缩短|剪短|剪掉.{0,6}秒|截短", text):
        result["op"] = "shorten"
    elif re.search("删除|删掉|移除", text):
        result["op"] = "delete"
    if re.search(r"只换画面|(?:保留|沿用|留下).{0,5}(?:原声|解说|旁白)|(?:原声|解说|旁白).{0,4}(?:留|不变|照旧|别动)", text):
        result["keep_audio"] = True
    if re.search(r"换原声|用新.{0,3}原声|保留新镜头.{0,3}声音", text):
        result["keep_audio"] = False
    r = re.search(rf"(?:第\s*)?({NUM})\s*秒?\s*(?:到|至|[-~～–])\s*(?:第\s*)?({NUM})\s*秒", text)
    if r:
        result["range"] = [number(r[1]), number(r[2])]
    n = re.search(rf"第\s*({NUM})\s*(?:个镜头|段|个片段|个画面)", text)
    if n:
        result["clip"] = int(number(n[1]))
    t = re.search(rf"(?:缩短|剪短|截短|剪掉)\s*({NUM})\s*秒", text)
    if t:
        result["seconds"] = number(t[1])
    return result


def resolve(tl, body):
    instruction = str(body.get("instruction", "")).strip()[:1200]
    parsed = parse(instruction)
    warning = None
    if CHAT_MODEL and instruction:
        try:
            model = providers.interpret(instruction, [{"n": n + 1, "name": c["label"]} for n, c in enumerate(tl["clips"])])
            if isinstance(model, dict):
                if isinstance(model.get("query"), str) and model["query"] and parsed["query"] == instruction:
                    parsed["query"] = model["query"][:240]
                if parsed["op"] is None and model.get("op") in ("replace", "shorten", "delete", "mute", "music_off", "music_down"):
                    parsed["op"] = model["op"]
                if parsed["keep_audio"] is None and type(model.get("keep_audio")) is bool:
                    parsed["keep_audio"] = model["keep_audio"]
                if parsed["seconds"] is None and type(model.get("seconds")) in (float, int) and math.isfinite(model["seconds"]):
                    parsed["seconds"] = model["seconds"]
                if parsed["clip"] is None and not body.get("clip") and type(model.get("clip")) is int:
                    parsed["clip"] = model["clip"]
                bounds = model.get("range")
                if (parsed["range"] is None and re.search("秒|分|时刻", instruction)
                    and isinstance(bounds, list) and len(bounds) == 2
                    and all(type(x) in (float, int) and math.isfinite(x) for x in bounds)):
                    parsed["range"] = bounds
        except Exception as err:
            warning = f"语言接口不可用（{type(err).__name__}），已使用本地指令解析"
    op = body.get("operation") or parsed["op"]
    if not op and body.get("candidate"):
        op = "replace"
    if op not in {"replace", "shorten", "delete", "mute", "music_off", "music_down"}:
        raise ValueError("请写明替换、缩短、删除、原声静音或调低配乐，也可以直接选择编辑操作")
    total = duration(tl)
    if body.get("range") is not None or parsed["range"] is not None:
        bounds = body["range"] if body.get("range") is not None else parsed["range"]
        if not isinstance(bounds, list) or len(bounds) != 2:
            raise ValueError("请输入起止秒数")
        a, b = [round(float(x) * FPS) for x in bounds]
    else:
        ix = parsed["clip"]
        if ix is None:
            selected = body.get("clip")
            ix = next((n + 1 for n, c in enumerate(tl["clips"]) if c["id"] == selected), None)
        all_music = op.startswith("music") and (ix is None or re.search("全片|整片|整首|全程|整条|整支|整个视频|所有镜头|全局", instruction))
        if all_music:
            a, b = 0, total
        else:
            if type(ix) is not int or not 1 <= ix <= len(tl["clips"]):
                raise ValueError("请点击要修改的镜头，或指出第几段及起止秒数")
            a = sum(c["frames"] for c in tl["clips"][:ix - 1])
            b = a + tl["clips"][ix - 1]["frames"]
    if not 0 <= a < b <= total:
        raise ValueError("修改范围超出成片时长")
    keep = body.get("keep_audio")
    return op, a, b, str(parsed["query"]), bool(parsed["keep_audio"] if keep is None else keep), float(body.get("seconds") or parsed["seconds"] or 1), warning


def candidates(assets, query, wanted, exclude=None):
    found = []
    for asset in assets.values():
        if asset["kind"] != "video" or asset["status"] != "ready":
            continue
        end = asset["info"]["frames"]
        starts = {0}
        starts.update(s["at"] for s in asset["analysis"].get("samples", []))
        starts.update(c["start"] for c in asset["cues"] if c["start"] < end)
        for start in sorted(starts):
            if start >= end:
                continue
            # A hit near the end may need a short lead-in to fill the target interval.
            left = max(0, min(start, end - wanted))
            c = window(asset, left, min(end, left + wanted))
            focal = next((s for s in asset["analysis"].get("samples", []) if s["at"] == start), {})
            local = match(query, c["text"])
            focused = match(query, focal.get("description", "") + " " + focal.get("ocr", ""))
            score = local * 3 + focused + .2 * c["motion"]
            if exclude and asset["id"] == exclude["video"] and abs(left - exclude["vin"]) < FPS:
                score -= 1
            found.append({"asset": asset["id"], "start": left, "available": end - left, "name": asset["name"],
                          "thumb": c["thumb"], "reason": c["text"][:190], "score": round(score, 3)})
    found.sort(key=lambda c: -c["score"])
    picked = []
    for c in found:
        if all(v["asset"] != c["asset"] or abs(v["start"] - c["start"]) >= max(12, wanted // 2) for v in picked):
            picked.append(c)
        if len(picked) >= 8:
            break
    return picked


def change(tl, assets, body):
    op, a, b, query, keep, seconds, warning = resolve(tl, body)
    out = copy.deepcopy(tl)
    if warning:
        out.setdefault("warnings", []).append(warning)
    total = duration(tl)
    length = b - a
    old = span(tl["clips"], a, b)
    before, after = span(tl["clips"], 0, a), span(tl["clips"], b, total)
    affected = length
    if op == "replace":
        choice = body.get("candidate")
        if choice is None:
            picks = candidates(assets, query, length, old[0])
            # An uncertain choice is reviewable; the timeline is not silently changed.
            if not picks or picks[0]["score"] < 2 or (len(picks) > 1 and picks[0]["score"] - picks[1]["score"] < 1.1):
                return {"needs_choice": True, "choices": picks, "query": query, "range": [a / FPS, b / FPS],
                        "keep_audio": keep, "notice": "请确认替换画面，可预览候选或补充场记"}
            choice = picks[0]
        asset = assets.get(choice.get("asset"))
        if not asset or asset["kind"] != "video" or asset["status"] != "ready":
            raise ValueError("替换素材不属于此项目或尚未就绪")
        first = int(choice["start"])
        if not 0 <= first < asset["info"]["frames"]:
            raise ValueError("替换素材时间无效")
        avail = asset["info"]["frames"] - first
        used = min(length, avail)
        policy = body.get("short_policy", "ask")
        if used < length and policy not in ("shorten", "keep_tail"):
            return {"needs_length": True, "candidate": choice, "range": [a / FPS, b / FPS], "keep_audio": keep,
                    "available": used / FPS, "needed": length / FPS, "notice": "替换素材不足，可缩短成片或保留原段尾部补齐"}
        middle = span(tl["clips"], a, a + used)
        pos = first
        for c in middle:
            c.update(video=asset["id"], vin=pos, label=asset["name"])
            if not keep:
                c.update(audio=asset["id"] if asset["info"]["has_audio"] else None, ain=pos)
            pos += c["frames"]
        if used < length and policy == "keep_tail":
            middle += span(tl["clips"], a + used, b)
        affected = sum(c["frames"] for c in middle)
        out["clips"] = before + middle + after
    elif op == "shorten":
        cut = round(seconds * FPS)
        if not 0 < cut < length:
            raise ValueError("缩短时长须小于选中区域")
        out["clips"] = before + span(tl["clips"], a, b - cut) + after
        affected = length - cut
    elif op == "delete":
        if not before and not after:
            raise ValueError("成片至少要保留一个镜头")
        out["clips"] = before + after
        affected = 0
    elif op == "mute":
        for c in old:
            c["audio"] = None
        out["clips"] = before + old + after
    elif op.startswith("music"):
        if length == total:
            if op == "music_off":
                out["music"] = "none"
            else:
                out["gain"] = round(out["gain"] * .55, 3)
        else:
            for c in old:
                c["music_level"] = 0. if op == "music_off" else round(c.get("music_level", 1.) * .55, 3)
            out["clips"] = before + old + after
    return {"timeline": out, "scope": [max(0, a - 2 * FPS), min(duration(out), a + affected + 2 * FPS)], "operation": op}

