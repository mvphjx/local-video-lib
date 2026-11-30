"""媒体信息探测。

策略（由快到慢）：
1. mp4/mov/m4v —— 直接解析 ISO-BMFF 容器，纯 Python，毫秒级，不启进程
2. 其余容器（mkv/avi/ts/wmv/flv/rmvb）—— 调 ffmpeg 读 stderr
3. 都失败 —— 标记 broken，仍然入库

ffmpeg 缺失时功能降级（无缩略图、非 mp4 无时长），不影响主流程。
"""
from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
import sys
from functools import lru_cache

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN_DIR = os.path.join(BASE_DIR, "bin")

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

FFMPEG_CANDIDATES = [
    os.path.join(BIN_DIR, "ffmpeg.exe"),
    r"C:\Program Files (x86)\FormatFactory\ffmpeg.exe",
    r"C:\Program Files\ffmpeg\bin\ffmpeg.exe",
]

_MP4_CODECS = {
    "avc1": "h264", "avc3": "h264", "hvc1": "hevc", "hev1": "hevc",
    "av01": "av1", "vp09": "vp9", "vp08": "vp8", "mp4v": "mpeg4",
    "ap4h": "prores", "apcn": "prores",
    "mp4a": "aac", "ac-3": "ac3", "ec-3": "eac3", "alac": "alac",
    "opus": "opus", "Opus": "opus", "dtsc": "dts", "twos": "pcm",
    "sowt": "pcm", "lpcm": "pcm", ".mp3": "mp3",
}


def longpath(p: str) -> str:
    """Windows 超长路径前缀（本机实测须用正斜杠形式）。"""
    p = os.path.abspath(p)
    if sys.platform == "win32" and len(p) > 240:
        return "//?/" + p.replace("\\", "/")
    return p


@lru_cache(maxsize=1)
def ffmpeg() -> str | None:
    env = os.environ.get("VLIB_FFMPEG")
    cands = ([env] if env else []) + FFMPEG_CANDIDATES
    cands.append(shutil.which("ffmpeg"))
    # WPS 插件目录里附带的小体积 ffmpeg 作为兜底
    cands += glob.glob(os.path.expanduser(
        r"~\AppData\Roaming\kingsoft\wps\addons\pool\win-i386\*\videoconvertcompress\ffmpeg.exe"))
    for c in cands:
        if not c or not os.path.exists(c):
            continue
        try:
            r = subprocess.run([c, "-version"], capture_output=True, timeout=10,
                               creationflags=CREATE_NO_WINDOW)
            if r.returncode == 0:
                return c
        except Exception:
            continue
    return None


# ---------------------------------------------------------------- ISO-BMFF
def _iter_boxes(buf: bytes, start: int, end: int):
    pos = start
    while pos + 8 <= end:
        size = int.from_bytes(buf[pos:pos + 4], "big")
        typ = buf[pos + 4:pos + 8].decode("latin-1", "replace")
        hlen = 8
        if size == 1:
            if pos + 16 > end:
                break
            size = int.from_bytes(buf[pos + 8:pos + 16], "big")
            hlen = 16
        elif size == 0:
            size = end - pos
        if size < hlen or pos + size > end:
            break
        yield typ, pos + hlen, pos + size
        pos += size


def _find_moov(f) -> tuple[int, int] | None:
    f.seek(0, os.SEEK_END)
    total = f.tell()
    pos = 0
    while pos + 8 <= total:
        f.seek(pos)
        hdr = f.read(8)
        if len(hdr) < 8:
            break
        size = int.from_bytes(hdr[:4], "big")
        typ = hdr[4:8].decode("latin-1", "replace")
        hlen = 8
        if size == 1:
            size = int.from_bytes(f.read(8), "big")
            hlen = 16
        elif size == 0:
            size = total - pos
        if size < hlen:
            break
        if typ == "moov":
            return pos + hlen, pos + size
        pos += size
    return None


def parse_mp4(path: str) -> dict | None:
    """直接解析容器头，拿时长/分辨率/编码。失败返回 None。"""
    try:
        f = open(longpath(path), "rb")
    except OSError:
        return None
    with f:
        found = _find_moov(f)
        if not found:
            return None
        start, end = found
        if end - start > 80 * 1024 * 1024:
            return None
        f.seek(start)
        buf = f.read(end - start)

    timescale = duration = 0
    width = height = 0
    vcodec = acodec = ""
    has_sub = False
    fps = 0.0

    for typ, s, e in _iter_boxes(buf, 0, len(buf)):
        if typ == "mvhd":
            ver = buf[s]
            if ver == 1:
                timescale = int.from_bytes(buf[s + 20:s + 24], "big")
                duration = int.from_bytes(buf[s + 24:s + 32], "big")
            else:
                timescale = int.from_bytes(buf[s + 12:s + 16], "big")
                duration = int.from_bytes(buf[s + 16:s + 20], "big")
        elif typ == "trak":
            _h = ""
            _w = _hgt = 0
            _codec = ""
            for t2, s2, e2 in _iter_boxes(buf, s, e):
                if t2 == "tkhd":
                    if e2 - s2 >= 8:
                        _w = int.from_bytes(buf[e2 - 8:e2 - 4], "big") >> 16
                        _hgt = int.from_bytes(buf[e2 - 4:e2], "big") >> 16
                elif t2 == "mdia":
                    for t3, s3, e3 in _iter_boxes(buf, s2, e2):
                        if t3 == "hdlr" and e3 - s3 >= 12:
                            _h = buf[s3 + 8:s3 + 12].decode("latin-1", "replace")
                        elif t3 == "minf":
                            for t4, s4, e4 in _iter_boxes(buf, s3, e3):
                                if t4 == "stbl":
                                    for t5, s5, e5 in _iter_boxes(buf, s4, e4):
                                        if t5 == "stsd" and e5 - s5 >= 16:
                                            _codec = buf[s5 + 12:s5 + 16].decode("latin-1", "replace")
            if _h == "vide" and not vcodec:
                width, height, vcodec = _w, _hgt, _codec
            elif _h == "soun" and not acodec:
                acodec = _codec
            elif _h == "subt" or _h == "sbtl":
                has_sub = True

    if not duration or not timescale:
        return None
    dur = duration / timescale
    if dur <= 0:
        return None
    size = os.path.getsize(longpath(path))
    return {
        "duration": round(dur, 3),
        "width": width,
        "height": height,
        "fps": fps,
        "vcodec": _MP4_CODECS.get(vcodec, vcodec.lower() if vcodec else ""),
        "acodec": _MP4_CODECS.get(acodec, acodec.lower() if acodec else ""),
        "vbitrate": int(size * 8 / dur / 1000) if dur else 0,
        "abitrate": 0,
        "has_sub": int(has_sub),
        "container": os.path.splitext(path)[1].lstrip(".").lower(),
        "probe_src": "mp4-native",
    }


# ---------------------------------------------------------------- ffmpeg
_RE_DUR = re.compile(r"Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)")
_RE_BR = re.compile(r"bitrate:\s*(\d+)\s*kb/s")
_RE_VID = re.compile(r"Stream #\S+.*?: Video:\s*(\w+)")
_RE_RES = re.compile(r"(\d{2,5})x(\d{2,5})")
_RE_FPS = re.compile(r"([\d.]+)\s*fps")
_RE_AUD = re.compile(r"Stream #\S+.*?: Audio:\s*([A-Za-z0-9_\-]+)")
_RE_HZ = re.compile(r"(\d+)\s*Hz")
_RE_ABR = re.compile(r"Audio:.*?(\d+)\s*kb/s")


def parse_ffmpeg(path: str, exe: str) -> dict | None:
    try:
        r = subprocess.run(
            [exe, "-hide_banner", "-i", longpath(path)],
            capture_output=True, timeout=40, creationflags=CREATE_NO_WINDOW,
        )
    except Exception:
        return None
    text = (r.stderr or b"").decode("utf-8", "replace")
    if "Input #0" not in text:
        return None

    dur = 0.0
    m = _RE_DUR.search(text)
    if m:
        dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))

    overall = 0
    m = _RE_BR.search(text)
    if m:
        overall = int(m.group(1))

    width = height = 0
    vcodec = acodec = ""
    fps = 0.0
    has_sub = 0
    for line in text.splitlines():
        ls = line.strip()
        if "Video:" in ls and not vcodec:
            m = _RE_VID.search(ls)
            if m:
                vcodec = m.group(1).lower()
            m = _RE_RES.search(ls)
            if m:
                width, height = int(m.group(1)), int(m.group(2))
            m = _RE_FPS.search(ls)
            if m:
                try:
                    fps = float(m.group(1))
                except ValueError:
                    pass
        elif "Audio:" in ls and not acodec:
            m = _RE_AUD.search(ls)
            if m:
                acodec = m.group(1).lower()
        elif "Subtitle:" in ls:
            has_sub = 1

    if not dur:
        return None
    try:
        size = os.path.getsize(longpath(path))
    except OSError:
        size = 0
    return {
        "duration": round(dur, 3),
        "width": width,
        "height": height,
        "fps": round(fps, 2),
        "vcodec": vcodec,
        "acodec": acodec,
        "vbitrate": overall or (int(size * 8 / dur / 1000) if dur else 0),
        "abitrate": 0,
        "has_sub": has_sub,
        "container": os.path.splitext(path)[1].lstrip(".").lower(),
        "probe_src": "ffmpeg",
    }


def probe(path: str) -> dict:
    ext = os.path.splitext(path)[1].lower()
    if ext in (".mp4", ".m4v", ".mov"):
        info = parse_mp4(path)
        if info:
            return info
    exe = ffmpeg()
    if exe:
        info = parse_ffmpeg(path, exe)
        if info:
            return info
    if ext not in (".mp4", ".m4v", ".mov"):
        info = parse_mp4(path)
        if info:
            return info
    return {
        "duration": 0, "width": 0, "height": 0, "fps": 0,
        "vcodec": "", "acodec": "", "vbitrate": 0, "abitrate": 0,
        "has_sub": 0, "container": ext.lstrip("."), "probe_src": "none",
    }


# ---------------------------------------------------------------- 缩略图
def make_thumb(path: str, out_path: str, duration: float = 0.0, width: int = 480) -> bool:
    exe = ffmpeg()
    if not exe:
        return False
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    at = 0.0
    if duration and duration > 6:
        at = min(max(duration * 0.25, 3.0), duration - 2.0)
    vf = f"scale={width}:-2"
    base = [exe, "-hide_banner", "-loglevel", "error", "-y"]
    for ss in ([at] + ([0.0] if at else [])):
        cmd = base + (["-ss", f"{ss:.2f}"] if ss else []) + [
            "-i", longpath(path), "-frames:v", "1", "-vf", vf,
            "-q:v", "4", out_path,
        ]
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=60,
                               creationflags=CREATE_NO_WINDOW)
            if r.returncode == 0 and os.path.exists(out_path) and os.path.getsize(out_path) > 512:
                return True
        except Exception:
            continue
    return False


if __name__ == "__main__":
    import sys
    print("ffmpeg:", ffmpeg())
    for p in sys.argv[1:]:
        print(p, probe(p))
