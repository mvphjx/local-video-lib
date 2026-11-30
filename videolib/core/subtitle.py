"""指定视频 → 中文（可双语）字幕。

链路：PyAV 解 16k 单声道音频 → faster-whisper 批量推理（字级时间戳）
      → 按标点/停顿/长度切成字幕条 → 有道批量翻译 → 落 SRT + 入库。

设计取舍：
- 不用 ffmpeg 抽音轨：PyAV 直接读容器，少一个外部依赖，也不受本机 ffmpeg 版本影响。
- 用 BatchedInferencePipeline：medium 在 16 核 CPU 上 11x 实时，
  非批量只有 2x——一小时的片子 6 分钟 vs 28 分钟，差别太大。
- 翻译走“整批多行”请求：逐条请求会被限流（实测连发 8 次就报错），
  合批后一次 15 行，且命中缓存不再请求。
- 原视频全程只读；SRT 默认落在 data/subtitles/，要放到视频同目录需用户显式点一次。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request

from . import db

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SUB_DIR = os.path.join(db.DATA_DIR, "subtitles")
MODEL_DIR = os.path.join(BASE_DIR, "models")

# 模型镜像：huggingface.co 在本机不通，hf-mirror 可用（实测 4.5MB/s）
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")

MODELS = {
    "turbo": {
        "repo": "deepdml/faster-whisper-large-v3-turbo-ct2",
        "label": "large-v3-turbo",
        "note": "推荐 · 精度最高",
        "size_hint": "1.6GB",
    },
    "medium": {
        "repo": "Systran/faster-whisper-medium",
        "label": "medium",
        "note": "快速 · 精度一般",
        "size_hint": "1.5GB",
    },
    "small": {
        "repo": "Systran/faster-whisper-small",
        "label": "small",
        "note": "最快 · 质量低",
        "size_hint": "461MB",
    },
}
DEFAULT_MODEL = "turbo"

SAMPLE_RATE = 16000
STATE = {
    "running": False, "video_id": 0, "name": "", "phase": "idle", "progress": 0.0,
    "message": "", "model": "", "lang": "", "cues": 0, "started_at": 0.0,
    "elapsed": 0.0, "eta": 0.0, "error": "", "result": None,
}
_CANCEL = threading.Event()
_LOCK = threading.Lock()
_MODEL_CACHE: dict[str, object] = {}

# 常见的 whisper 幻觉片段（片头片尾字幕、频道口播）
_HALLU = re.compile(
    r"^(ご視聴|ご清聴|チャンネル登録|高評価|字幕(作成|by)|"
    r"thanks?\s*for\s*watching|subscribe|http|www\.|"
    r"[wｗ]{2,}$|[a-z]{1,2}$)", re.I)
_PUNCT_END = "。．！？!?…、，,"
_SOFT_END = ("て", "で", "が", "を", "に", "は", "と", "も", "ね", "よ", "から", "けど", "ので")


def _set(**kw) -> None:
    with _LOCK:
        STATE.update(kw)


def snapshot() -> dict:
    with _LOCK:
        d = dict(STATE)
    if d["running"] and d["started_at"]:
        d["elapsed"] = round(time.time() - d["started_at"], 1)
    return d


def cancel() -> None:
    _CANCEL.set()
    if STATE["running"]:
        _set(message="正在停止…")


# ---------------------------------------------------------------- 模型
def model_path(key: str) -> str:
    m = MODELS.get(key) or MODELS[DEFAULT_MODEL]
    return os.path.join(MODEL_DIR, m["repo"].split("/")[-1])


def model_status() -> list[dict]:
    out = []
    for key, m in MODELS.items():
        p = model_path(key)
        size = 0
        f = os.path.join(p, "model.bin")
        if os.path.exists(f):
            size = os.path.getsize(f)
        out.append({"key": key, "label": m["label"], "note": m["note"],
                    "installed": size > 0, "size_mb": round(size / 2 ** 20),
                    "size_hint": m.get("size_hint", ""),
                    "default": key == DEFAULT_MODEL})
    return out


def _dir_mb(p: str) -> int:
    total = 0
    for root, _dirs, files in os.walk(p):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return round(total / 2 ** 20)


def _watch_download(p: str, label: str, hint: str, stop: threading.Event) -> None:
    """大模型下载没有回调，靠轮询目录体积给个「已下载多少」的反馈。"""
    while not stop.wait(2.0):
        mb = _dir_mb(p)
        if mb:
            _set(message=f"正在下载 {label} 模型 · {mb}MB / {hint}…")


def ensure_model(key: str) -> str:
    """缺模型则从镜像拉取，边下边报进度。"""
    p = model_path(key)
    if os.path.exists(os.path.join(p, "model.bin")):
        return p
    from huggingface_hub import snapshot_download
    m = MODELS.get(key) or MODELS[DEFAULT_MODEL]
    repo = m["repo"]
    hint = m.get("size_hint", "")
    _set(phase="model",
         message=f"首次使用，正在下载 {m['label']} 模型（{hint}，只需一次）…")
    os.makedirs(MODEL_DIR, exist_ok=True)
    stop = threading.Event()
    watcher = threading.Thread(target=_watch_download, args=(p, m["label"], hint, stop),
                               daemon=True)
    watcher.start()
    try:
        snapshot_download(repo, local_dir=p, allow_patterns=[
            "config.json", "model.bin", "tokenizer.json", "vocabulary.txt",
            "vocabulary.json", "preprocessor_config.json"])
    finally:
        stop.set()
    return p


def _load(key: str):
    if key in _MODEL_CACHE:
        return _MODEL_CACHE[key]
    from faster_whisper import WhisperModel
    p = ensure_model(key)
    _set(phase="load", message="加载语音模型…")
    threads = max(4, min(16, (os.cpu_count() or 8)))
    m = WhisperModel(p, device="cpu", compute_type="int8", cpu_threads=threads)
    _MODEL_CACHE[key] = m
    return m


# ---------------------------------------------------------------- 音频
def decode_audio(path: str):
    """解成 16k 单声道 float32，直接喂给 whisper，省掉临时文件。"""
    import av
    import numpy as np

    chunks = []
    with av.open(path) as container:
        if not container.streams.audio:
            raise ValueError("该文件没有音频轨")
        stream = max(container.streams.audio, key=lambda s: s.bit_rate or 0)
        resampler = av.AudioResampler(format="flt", layout="mono", rate=SAMPLE_RATE)
        for frame in container.decode(stream):
            for f in resampler.resample(frame):
                chunks.append(f.to_ndarray().reshape(-1))
        for f in resampler.resample(None):
            chunks.append(f.to_ndarray().reshape(-1))
    if not chunks:
        raise ValueError("音频解码为空")
    return np.concatenate(chunks).astype("float32")


def _detect_language(model, audio) -> str:
    """自动判语种，但不盲信：音乐/喘息为主的片子常被判成韩语、印尼语。

    置信度低于 0.6 时回落到日语——本库 95% 以上是日语片，误判代价远大于猜错。
    """
    import numpy as np
    head = audio[: SAMPLE_RATE * 30] if len(audio) > SAMPLE_RATE * 30 else audio
    if len(head) < SAMPLE_RATE:
        return "ja"
    _set(message="识别语种…")
    _, info = model.transcribe(head.astype(np.float32), beam_size=1, vad_filter=False)
    lang = info.language or "ja"
    prob = getattr(info, "language_probability", 0) or 0
    if prob < 0.6:
        return "ja"
    return lang


def transcribe_parallel(model, audio, lang: str, workers: int = 6,
                        block_sec: float = 180.0, overlap: float = 2.0):
    """把音轨切块并行转写。

    为什么不用 faster-whisper 自带的 BatchedInferencePipeline：
    实测它的字级时间戳会把整段词堆到一处（一段 8 句台词全挤在最后 30 秒），
    字幕时间轴会错位；分块并行则每块仍是 whisper 原生分段，时间轴准确，
    16 核上开 6 块速度接近批量推理。
    返回 (segments, 总时长)，segment 为 (start, end, text, words)。
    """
    import numpy as np

    total = len(audio) / SAMPLE_RATE
    if total <= block_sec * 1.5:
        blocks = [(0.0, total)]
    else:
        n = max(2, min(workers, int(round(total / block_sec))))
        step = total / n
        blocks = []
        for i in range(n):
            s = max(0.0, i * step - (overlap if i else 0))
            e = min(total, (i + 1) * step + (overlap if i < n - 1 else 0))
            blocks.append((s, e))

    out: list[tuple] = []
    done = [0]
    lock = threading.Lock()

    def work(bi, s, e):
        if _CANCEL.is_set():
            return
        seg_audio = audio[int(s * SAMPLE_RATE): int(e * SAMPLE_RATE)]
        try:
            segs, _ = model.transcribe(
                seg_audio, language=lang, beam_size=1, vad_filter=True,
                word_timestamps=True, condition_on_previous_text=False,
                no_speech_threshold=0.55, compression_ratio_threshold=2.4)
            local = []
            for sg in segs:
                if _CANCEL.is_set():
                    return
                # 块边缘的重叠区只保留一半，避免同一句话被算两次
                if s > 0 and sg.end + s < s + overlap / 2:
                    continue
                words = [(w.start + s, w.end + s, w.word) for w in (sg.words or [])]
                local.append((sg.start + s, sg.end + s, sg.text, words,
                              getattr(sg, "no_speech_prob", 0) or 0,
                              getattr(sg, "avg_logprob", 0) or 0))
            with lock:
                out.extend(local)
                done[0] += 1
                _set(progress=round(10 + 68 * done[0] / len(blocks), 1),
                     message=f"转写中 {done[0]}/{len(blocks)} 段")
        except Exception:  # noqa: BLE001
            with lock:
                done[0] += 1

    threads = [threading.Thread(target=work, args=(i, s, e), daemon=True)
               for i, (s, e) in enumerate(blocks)]
    for t in threads:
        t.start()
    while any(t.is_alive() for t in threads):
        if _CANCEL.is_set():
            break
        time.sleep(0.2)
    if _CANCEL.is_set():
        raise _Canceled()
    out.sort(key=lambda x: x[0])
    return out, total



# ---------------------------------------------------------------- 切条
class _W:
    __slots__ = ("start", "end", "word")

    def __init__(self, s, e, w):
        self.start, self.end, self.word = s, e, w


class _Seg:
    __slots__ = ("start", "end", "text", "words")

    def __init__(self, s, e, t, words):
        self.start, self.end, self.text, self.words = s, e, t, words


def build_cues(segments, total: float, max_chars: int = 24,
               max_dur: float = 8.0, gap_break: float = 0.7) -> list[dict]:
    """把字级结果切成一条条字幕：标点断、停顿断、超长断。

    停顿判断用「上一词结束 → 本词开始」的间隔，而不是单词自身的时长：
    长段连续语音里 whisper 会把整段塞进一个 segment，只有词间间隙才可靠。
    """
    cues: list[dict] = []
    buf: list = []          # [(start, end, word)]
    cur_start = 0.0
    prev_end = 0.0

    def flush():
        nonlocal buf
        if not buf:
            return
        text = "".join(w for _, _, w in buf).strip()
        start, end = buf[0][0], buf[-1][1]
        buf = []
        text = re.sub(r"\s+", " ", text).strip(" 　")
        if not text or not re.search(r"[\w\u3040-\u30ff\u4e00-\u9fff]", text):
            return
        if _HALLU.match(text) or len(text) < 2:
            return
        # 停留过久的字幕会赖在屏幕上盖住画面，按阅读速度收紧
        cap = max(2.0, len(text) / 3.5)
        if end - start > cap * 1.6:
            end = start + cap
        if end - start < 0.35:
            end = start + 0.9
        cues.append({"s": round(start, 3), "e": round(end, 3), "src": text})

    for seg in segments:
        if _CANCEL.is_set():
            raise _Canceled()
        if isinstance(seg, tuple):          # (start, end, text, [(s,e,w)], nsp, logp)
            _s, _e, _t, _ws = seg[:4]
            nsp = seg[4] if len(seg) > 4 else 0
            logp = seg[5] if len(seg) > 5 else 0
            # 音乐/喘息段常被硬翻成一句莫名其妙的台词，按置信度先掐掉
            if nsp > 0.72 or logp < -1.5:
                continue
            seg = _Seg(_s, _e, _t, [_W(a, b, c) for a, b, c in _ws])
        words = list(seg.words or [])
        if not words:
            txt = (seg.text or "").strip()
            if txt and not _HALLU.match(txt) and len(txt) >= 2:
                cues.append({"s": round(seg.start, 3), "e": round(seg.end, 3), "src": txt})
            continue
        for w in words:
            text = (w.word or "").strip()
            if not text:
                continue
            if buf and w.start - prev_end > gap_break:
                flush()                       # 明显停顿 → 另起一条
            if not buf:
                cur_start = w.start
            buf.append((w.start, w.end, text))
            joined = "".join(x[2] for x in buf)
            dur = w.end - cur_start
            prev_end = w.end
            # 日语音频常常一个字幕标点都没有，硬按字数切会把句子劈成两半；
            # 先让它在助词/接续处断，实在没有才按字数断。
            soft = len(joined) >= max_chars * 0.7 and text.endswith(_SOFT_END)
            if (text.endswith(tuple(_PUNCT_END)) or len(joined) >= max_chars
                    or dur >= max_dur or soft):
                flush()
        if buf and (seg.end - cur_start) > max_dur:
            flush()
    flush()

    # 时间轴纠偏：单调、不越界、不长到离谱
    out: list[dict] = []
    for c in cues:
        s = max(0.0, min(c["s"], total))
        e = max(s + 0.4, min(c["e"], total if total else c["e"]))
        if out and s < out[-1]["e"] - 0.05:
            s = out[-1]["e"]
            e = max(s + 0.4, e)
        if out and c["src"] == out[-1]["src"] and s - out[-1]["e"] < 0.5:
            continue                     # 连续重复的同一句，丢掉
        out.append({"s": round(s, 3), "e": round(e, 3), "src": c["src"]})

    # 四五个字的碎句（「うん」「そう」）单独翻译必然翻丢，先并到相邻句子里
    merged: list[dict] = []
    i = 0
    while i < len(out):
        c = out[i]
        nxt = out[i + 1] if i + 1 < len(out) else None
        if (nxt and len(c["src"]) <= 4
                and nxt["s"] - c["e"] < 1.2
                and len(c["src"]) + len(nxt["src"]) <= 26):
            merged.append({"s": c["s"], "e": nxt["e"], "src": c["src"] + nxt["src"]})
            i += 2
            continue
        merged.append(c)
        i += 1
    return merged


# ---------------------------------------------------------------- 翻译
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
_TR_URL = "https://aidemo.youdao.com/trans?q={q}&from={src}&to=zh-CHS"
_TR_LOCK = threading.Lock()
_LAST_CALL = [0.0]
_MIN_INTERVAL = 1.8          # 实测连发超过这个频率会返回 411「请求频率过快」


def _tr_once(text: str, src: str) -> str | None:
    """单次请求，自带节流与退避；失败返回 None，绝不抛异常打断整轮。"""
    for attempt in range(3):
        with _TR_LOCK:
            wait = _MIN_INTERVAL - (time.time() - _LAST_CALL[0])
            if wait > 0:
                time.sleep(wait)
            _LAST_CALL[0] = time.time()
        url = _TR_URL.format(q=urllib.parse.quote(text), src=src)
        req = urllib.request.Request(url, headers={"User-Agent": _UA})
        try:
            with urllib.request.urlopen(req, timeout=15) as f:
                d = json.loads(f.read().decode("utf-8"))
        except Exception:
            time.sleep(1.5)
            continue
        code = d.get("errorCode")
        if code == 0:
            return "".join(d.get("translation") or []) or None
        if code == 411:            # 限流：退避后重试
            time.sleep(4 * (attempt + 1))
            continue
        return None
    return None


def _cache_get(con, texts: list[str], lang: str) -> dict[str, str]:
    hit: dict[str, str] = {}
    for i in range(0, len(texts), 400):
        part = texts[i:i + 400]
        q = ",".join("?" * len(part))
        for r in con.execute(
                f"SELECT src,dst FROM tr_cache WHERE lang=? AND src IN ({q})",
                [lang] + part):
            hit[r["src"]] = r["dst"]
    return hit


# ---- 本地机器翻译（NLLB-200 distilled，CTranslate2 int8）
# 优先 1.3B（更准），没下就退回 600M（更小更快）；两个都只有几千条词的差异级。
MT_VARIANTS = [
    ("nllb-1.3b-ct2-int8", "JustFrederik/nllb-200-distilled-1.3B-ct2-int8"),
    ("nllb-600m-ct2-int8", "JustFrederik/nllb-200-distilled-600M-ct2-int8"),
]
MT_DIR = os.path.join(MODEL_DIR, MT_VARIANTS[0][0])
MT_REPO = MT_VARIANTS[0][1]
MT_LANG = {"ja": "jpn_Jpan", "en": "eng_Latn", "ko": "kor_Hang", "zh": "zho_Hans",
           "ru": "rus_Cyrl", "fr": "fra_Latn", "de": "deu_Latn", "es": "spa_Latn"}
_MT: list = []
_MT_LOCK = threading.Lock()


def _mt_dir() -> str:
    for name, _ in MT_VARIANTS:
        if os.path.exists(os.path.join(MODEL_DIR, name, "model.bin")):
            return os.path.join(MODEL_DIR, name)
    return MT_DIR


def mt_available() -> bool:
    return os.path.exists(os.path.join(_mt_dir(), "model.bin"))


def ensure_mt() -> None:
    if mt_available():
        return
    from huggingface_hub import snapshot_download
    _set(phase="mt", message="首次使用，下载本地翻译模型（约 600MB，只需一次）…")
    os.makedirs(MODEL_DIR, exist_ok=True)
    snapshot_download(MT_REPO, local_dir=MT_DIR)


def _mt_available() -> bool:
    if mt_available():
        return True
    try:
        ensure_mt()
        return mt_available()
    except Exception:  # noqa: BLE001
        return False


def _mt():
    if _MT:
        return _MT[0], _MT[1]
    with _MT_LOCK:
        if _MT:
            return _MT[0], _MT[1]
        import ctranslate2
        import sentencepiece as spm
        ensure_mt()
        _set(message="加载翻译模型…")
        d = _mt_dir()
        # inter_threads 必须为 1：>1 时批量翻译偶发把 target_prefix 串到别的句子上，
        # 输出会整句退回日文（实测同一批三次两种结果）。并行度靠 intra_threads。
        tr = ctranslate2.Translator(d, device="cpu", compute_type="int8",
                                    inter_threads=1, intra_threads=10)
        sp = spm.SentencePieceProcessor(
            model_file=os.path.join(d, "sentencepiece.bpe.model"))
        _MT.extend([tr, sp])
        return tr, sp


def _mt_translate(texts: list[str], lang: str) -> list[str]:
    tr, sp = _mt()
    tgt = "zho_Hans"                     # 目标固定中文简体
    src_tag = MT_LANG.get(lang, "jpn_Jpan")
    # 两个都不能省：
    # 1) 句首补源语言标记，否则模型不知道在翻什么语言，短句会被原样抄回来；
    # 2) 句尾补 </s>，这个 ct2 转换的 config 是 add_source_eos=false，
    #    不补的话解码器会一直吐语言标记（实测 "yue_Hant yue_Hant ..."）。
    toks = [[src_tag] + sp.encode(t, out_type=str) + ["</s>"] for t in texts]
    res = tr.translate_batch(
        toks, target_prefix=[[tgt]] * len(toks), beam_size=3,
        max_batch_size=32, batch_type="examples",
        max_decoding_length=128, replace_unknowns=True)
    out = []
    for r in res:
        hyp = r.hypotheses[0] if r.hypotheses else []
        if hyp and hyp[0] == tgt:
            hyp = hyp[1:]
        out.append(sp.decode(hyp).strip())
    return out


def translate_cues(cues: list[dict], lang: str, on_progress=None) -> tuple[int, bool]:
    """翻译成中文，返回 (命中条数, 是否全部成功)。

    顺序：本地 NLLB（离线、不限量、一条 0.1 秒级）→ 有道公开接口（会限流）。
    公开接口实测连发 5–8 次就返回 411 并封几分钟，只适合当兜底。
    """
    con = db.get()
    texts = list(dict.fromkeys(c["src"] for c in cues))
    cache = _cache_get(con, texts, lang)
    miss = [t for t in texts if t not in cache]
    ok = True

    if miss and _mt_available():
        step = 48
        for i in range(0, len(miss), step):
            if _CANCEL.is_set():
                raise _Canceled()
            chunk = miss[i:i + step]
            try:
                outs = _mt_translate(chunk, lang)
            except Exception:  # noqa: BLE001
                outs, ok = [], False
            for s, d in zip(chunk, outs):
                if d:
                    cache[s] = d
                    con.execute("INSERT OR REPLACE INTO tr_cache(lang,src,dst) VALUES(?,?,?)",
                                (lang, s, d))
            con.commit()
            if on_progress:
                on_progress(min(1.0, (i + len(chunk)) / len(miss)))
    elif miss:
        ok = _translate_net(miss, lang, cache, con, on_progress)

    for c in cues:
        c["dst"] = cache.get(c["src"], "")
    return sum(1 for c in cues if c.get("dst")), ok


def _translate_net(miss: list[str], lang: str, cache: dict, con, on_progress=None) -> bool:
    """有道公开接口：整批多行 + 节流 + 退避，失败保留原文。"""
    src_label = {"ja": "ja", "en": "en"}.get(lang, "auto")
    batches, batch = [], []
    for t in miss:
        if sum(len(x) for x in batch) + len(t) > 900 or len(batch) >= 20:
            batches.append(batch)
            batch = []
        batch.append(t)
    if batch:
        batches.append(batch)

    ok = True
    total = max(1, len(batches))
    for bi, lines in enumerate(batches):
        if _CANCEL.is_set():
            raise _Canceled()
        res = _tr_once("\n".join(lines), src_label)
        got = res.split("\n") if res else []
        if len(got) == len(lines) and all(x.strip() for x in got):
            for s, d in zip(lines, got):
                cache[s] = d.strip()
                con.execute("INSERT OR REPLACE INTO tr_cache(lang,src,dst) VALUES(?,?,?)",
                            (lang, s, d.strip()))
            con.commit()
        else:
            for s in lines:
                if _CANCEL.is_set():
                    raise _Canceled()
                r = _tr_once(s, src_label)
                if r:
                    cache[s] = r.strip()
                    con.execute("INSERT OR REPLACE INTO tr_cache(lang,src,dst) VALUES(?,?,?)",
                                (lang, s, r.strip()))
                else:
                    ok = False
            con.commit()
        if on_progress:
            on_progress((bi + 1) / total)
    return ok


# ---------------------------------------------------------------- 输出
def _ts(sec: float) -> str:
    sec = max(0.0, sec)
    h = int(sec // 3600)
    m = int(sec % 3600 // 60)
    s = int(sec % 60)
    ms = int(round((sec - int(sec)) * 1000))
    if ms == 1000:
        ms, s = 0, s + 1
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_srt(cues: list[dict], out_path: str, bilingual: bool = True) -> str:
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    lines = []
    for i, c in enumerate(cues, 1):
        body = c["src"]
        if c.get("dst"):
            body = f"{c['src']}\n{c['dst']}" if bilingual else c["dst"]
        lines.append(f"{i}\n{_ts(c['s'])} --> {_ts(c['e'])}\n{body}\n")
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines))
    return out_path


def srt_path_for(video_id: int, name: str, model: str) -> str:
    stem = os.path.splitext(name)[0]
    stem = re.sub(r'[\\/:*?"<>|]', "_", stem)[:60]
    return os.path.join(SUB_DIR, f"{video_id}_{stem}.{model}.zh.srt")


# ---------------------------------------------------------------- 主流程
class _Canceled(Exception):
    pass


def run(video_id: int, model: str = DEFAULT_MODEL, bilingual: bool = True,
        lang: str = "auto") -> dict:
    con = db.get()
    r = con.execute("SELECT id,name,path,duration FROM video WHERE id=?", (video_id,)).fetchone()
    if not r:
        raise ValueError("视频不存在")
    path = r["path"]
    if not os.path.exists(path):
        raise ValueError("原文件已不存在")
    if model not in MODELS:
        model = DEFAULT_MODEL

    _CANCEL.clear()
    _set(running=True, video_id=video_id, name=r["name"], phase="load", progress=0,
         message="准备中…", model=model, lang="", cues=0, error="", result=None,
         started_at=time.time(), elapsed=0, eta=0)

    t0 = time.time()
    try:
        m = _load(model)
        _set(phase="decode", progress=4, message="解码音轨…")
        audio = decode_audio(path)
        dur = len(audio) / SAMPLE_RATE
        if dur < 1:
            raise ValueError("音轨过短")

        _set(phase="detect", progress=8, message="识别语种…")
        lang = (lang or "auto").lower()
        if lang in ("auto", ""):
            lang = _detect_language(m, audio)
        _set(lang=lang)

        _set(phase="asr", progress=10, message=f"转写中（{lang}）…")
        segs, total = transcribe_parallel(m, audio, lang)

        def wrapped():
            for s in segs:
                if _CANCEL.is_set():
                    raise _Canceled()
                yield s

        cues = build_cues(wrapped(), total)
        if not cues:
            raise ValueError("没有识别到人声，可能是纯音乐或静音")
        _set(cues=len(cues), progress=78)

        tr_ok = True
        if lang != "zh":
            _set(phase="translate", progress=80, message=f"翻译 {len(cues)} 条字幕…")
            _, tr_ok = translate_cues(
                cues, lang, on_progress=lambda p: _set(progress=round(80 + 15 * p, 1)))
        else:
            for c in cues:
                c["dst"] = ""

        _set(phase="write", progress=96, message="写入字幕文件…")
        out = srt_path_for(video_id, r["name"], model)
        write_srt(cues, out, bilingual and lang != "zh")

        con.execute("""INSERT INTO subtitle(video_id,model,src_lang,n_cues,cues_json,srt_path,
                       bilingual,created_at) VALUES(?,?,?,?,?,?,?,?)
                       ON CONFLICT(video_id,model) DO UPDATE SET
                         src_lang=excluded.src_lang, n_cues=excluded.n_cues,
                         cues_json=excluded.cues_json, srt_path=excluded.srt_path,
                         bilingual=excluded.bilingual, created_at=excluded.created_at""",
                    (video_id, model, lang, len(cues),
                     json.dumps(cues, ensure_ascii=False), out,
                     1 if bilingual else 0, db.now()))
        con.commit()

        result = {
            "video_id": video_id, "srt": out, "cues": len(cues), "lang": lang,
            "model": model, "translate_ok": tr_ok,
            "duration": round(dur, 1), "seconds": round(time.time() - t0, 1),
        }
        _set(running=False, phase="done", progress=100, result=result,
             message="完成" + ("" if tr_ok else "（部分句子翻译失败，已保留原文）"))
        return result

    except _Canceled:
        _set(running=False, phase="canceled", message="已取消")
        return {"canceled": True}
    except Exception as e:  # noqa: BLE001
        _set(running=False, phase="error", error=str(e), message=str(e))
        raise
    finally:
        with _LOCK:
            STATE["elapsed"] = round(time.time() - t0, 1)


# ---------------------------------------------------------------- 查询
def get(video_id: int) -> dict | None:
    con = db.get()
    r = con.execute("SELECT * FROM subtitle WHERE video_id=? ORDER BY created_at DESC LIMIT 1",
                    (video_id,)).fetchone()
    if not r:
        return None
    d = dict(r)
    try:
        d["cues"] = json.loads(d.pop("cues_json") or "[]")
    except Exception:
        d["cues"] = []
    d["exists"] = bool(d.get("srt_path")) and os.path.exists(d["srt_path"])
    return d


def copy_sidecar(video_id: int) -> str:
    """把 SRT 复制到视频同目录（同名 .zh.srt），播放器可直接加载。"""
    import shutil
    con = db.get()
    sub = get(video_id)
    if not sub or not sub.get("exists"):
        raise ValueError("还没有生成字幕")
    row = con.execute("SELECT path FROM video WHERE id=?", (video_id,)).fetchone()
    if not row:
        raise ValueError("视频不存在")
    video = row["path"]
    dst = os.path.join(os.path.dirname(video),
                       os.path.splitext(os.path.basename(video))[0] + ".zh.srt")
    shutil.copyfile(sub["srt_path"], dst)
    con.execute("UPDATE subtitle SET sidecar=? WHERE video_id=? AND model=?",
                (dst, video_id, sub["model"]))
    con.commit()
    return dst
