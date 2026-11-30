"""文件名解析：番号 / 版本 / 分段 / 标题 / 标签 / 目录语义。

所有规则都基于大量真实文件名验证过，避免只对个别样本生效的特例。
纯函数，无 IO，便于单测。
"""
from __future__ import annotations

import os
import re

# ---------------------------------------------------------------- 番号
# 主模式：可选数字前缀（259LUXU-1856）+ 2~7 位字母前缀 + 2~7 位序号
CODE_RE = re.compile(r"(?<![A-Za-z])(\d{0,3})([A-Za-z]{2,7})-(\d{2,7})(?![0-9])")
FC2_RE = re.compile(r"fc2[-_ ]?(?:ppv[-_ ]?)?(\d{6,8})", re.I)
# 无横线的紧凑写法：ABP123 / SSIS001（要求全大写，降低误判）
COMPACT_RE = re.compile(r"(?<![A-Za-z0-9])([A-Z]{2,6})(\d{3})(?![0-9A-Za-z])")

JUNK_PREFIX = {
    "MP4", "AVI", "MKV", "WMV", "MOV", "RMVB", "FLV", "WEBM", "TS", "M4V",
    "HD", "FHD", "UHD", "SD", "WEB", "DL", "BLURAY", "BD", "DVD", "DVDIP",
    "X264", "X265", "H264", "H265", "HEVC", "AVC", "AAC", "AC3", "DTS",
    "CD", "PART", "VOL", "DISC", "EP", "S", "E", "V", "VER", "NO",
    "HDR", "SDR", "FPS", "GB", "MB", "KB", "P", "I", "K",
}

# 版本/清晰度标记 → 归一化标签
VERSION_TOKENS = [
    (r"(?i)\b(4k|2160p|uhd)\b", "4K"),
    (r"(?i)\b(1080p|fhd)\b", "1080P"),
    (r"(?i)\b(720p|hd)\b", "720P"),
    (r"(?i)(无码|無碼|無修正|uncensored|leak|流出)", "无码/流出"),
    (r"(?i)(中文字幕|中字|字幕|chinese[-_ ]?sub|\bch\b|_ch\b|-c\b)", "中文字幕"),
    (r"(?i)\b(hd|hdrip|web[-_ ]?dl|bluray|bd)\b", "HD源"),
    (r"(?i)\b(60fps)\b", "60FPS"),
    (r"(?i)\b(合集|精选|总集|collection)\b", "合集"),
]

TAG_RULES = [
    ("中文字幕", r"(中文字幕|中字|字幕|chinese[-_ ]?sub|_ch\b|\bch\b)"),
    ("无码/流出", r"(无码|無碼|無修正|uncensored|leak|流出)"),
    ("4K", r"(?i)(\b4k\b|2160p|uhd)"),
    ("60FPS", r"(?i)60fps"),
    ("素人", r"(素人|amateur)"),
    ("单体作品", r"(单体|單體|single)"),
    ("合集", r"(合集|精选|总集|collection)"),
    ("剪辑", r"(剪辑|剪輯|cut|highlight)"),
    ("PMV", r"(?i)\bpmv\b"),
    ("自拍", r"(自拍|偷拍|国产)"),
    ("直播", r"(直播|live)"),
    ("VR", r"(?i)\bvr\b"),
]

# 目录语义：目录名关键字 → 标签（顺序即优先级）
DIR_RULES = [
    ("自拍/国产", r"(自拍|偷拍|国产|传媒|探花|网红|直播|91porn|短视频|360摄像)"),
    ("欧美", r"(欧美|西洋|western|euro|usa)"),
    ("日本", r"(日本|AV收藏|\bJP\b|JAV)"),
    ("合集", r"(合集|PMV|精选|Hanson|狮子座)"),
]

# 文件名末尾的噪声后缀（会干扰分段识别）
TAIL_NOISE_RE = re.compile(r"(?i)[\s_\-]*(?:v{2,}|vv+|无广告|更多资源|高清版|完整版|修)[\s_\-]*$")

# 需要从标题里剔除的广告/噪声词
NOISE_RE = re.compile(
    r"(?i)(www\.[a-z0-9.\-]+|https?://\S+|\.(com|net|vip|cc|xyz)\b|"
    r"加群|微信|薇信|电报|telegram|飞机|扣扣|QQ群|"
    r"2048|1024|sehuatang|bt搜索|磁力|下载|高清|完整版|未删减|"
    r"\bvv+\b|无广告|更多资源|扫码)"
)

SEP_RE = re.compile(r"[\[\]\(\)【】《》{}<>_\-—~·|/\\,，。;；:!！?？\"'“”‘’\s]+")

CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]")


def _valid_code(prefix: str, num: str, rest: str) -> bool:
    if prefix.upper() in JUNK_PREFIX:
        return False
    if len(num) < 2:
        return False
    # 番号后紧跟 2 个以上字母 → 多半是随机串
    if re.match(r"^[A-Za-z]{2,}", rest or ""):
        return False
    # 纯数字前缀不能是年份
    if prefix.isdigit() and len(prefix) == 4 and prefix.startswith("20"):
        return False
    return True


def find_code(name: str) -> tuple[str | None, str | None, str | None]:
    """返回 (展示番号, series_key, 命中片段)。"""
    stem = os.path.splitext(name)[0]

    m = FC2_RE.search(stem)
    if m:
        num = m.group(1)
        return f"FC2-PPV-{num}", f"FC2PPV{num}", m.group(0)

    for m in CODE_RE.finditer(stem):
        p1, p2, num = m.group(1), m.group(2), m.group(3)
        rest = stem[m.end():m.end() + 4]
        prefix = (p1 + p2).upper()
        if not _valid_code(prefix, num, rest):
            continue
        key = prefix + num.lstrip("0")
        return f"{prefix}-{num}", key, m.group(0)

    m = COMPACT_RE.search(stem)
    if m:
        prefix, num = m.group(1).upper(), m.group(2)
        if prefix not in JUNK_PREFIX:
            return f"{prefix}-{num}", prefix + num.lstrip("0"), m.group(0)

    return None, None, None


def find_part(name: str) -> int:
    stem = os.path.splitext(name)[0]
    for _ in range(3):
        new = TAIL_NOISE_RE.sub("", stem)
        if new == stem:
            break
        stem = new.strip()
    pats = [
        r"[_\-\s](\d{1,2})\s*$",          # ..._2 / ...-2
        r"\((\d{1,2})\)\s*$",             # ...(2)
        r"(?i)(?:cd|part|vol|disc)[\s_\-]?(\d{1,2})",
        r"第\s*(\d{1,2})\s*[集部]",
    ]
    for p in pats:
        m = re.search(p, stem)
        if m:
            try:
                n = int(m.group(1))
            except ValueError:
                continue
            if 1 <= n <= 20:
                return n
    return 1


def version_tag(name: str) -> str:
    hits = [label for pat, label in VERSION_TOKENS if re.search(pat, name)]
    seen, out = set(), []
    for h in hits:
        if h not in seen:
            seen.add(h)
            out.append(h)
    return "/".join(out)


def dir_tag(rel_path: str) -> str:
    p = rel_path.replace("\\", "/")
    if "/" not in p:
        return ""
    head = p.split("/")[0]
    for label, pat in DIR_RULES:
        if re.search(pat, head, re.I):
            return label
    return "其他"


def tags_of(name: str, rel_path: str = "") -> list[str]:
    out = []
    for label, pat in TAG_RULES:
        if re.search(pat, name):
            out.append(label)
    dt = dir_tag(rel_path) if rel_path else ""
    if dt and dt != "其他" and dt not in out:
        out.append(dt)
    return out


def clean_title(name: str, code_frag: str | None = None) -> str:
    """从文件名里剥出可读标题（去番号、去广告、去分辨率标记）。"""
    stem = os.path.splitext(name)[0]
    s = stem
    if code_frag:
        s = s.replace(code_frag, " ")
    s = NOISE_RE.sub(" ", s)
    for pat, _ in VERSION_TOKENS:
        s = re.sub(pat, " ", s)
    s = re.sub(r"(?i)\b(1080p|720p|2160p|4k|x264|x265|h264|h265|hevc|aac|mp4|mkv)\b", " ", s)
    s = SEP_RE.sub(" ", s)
    s = re.sub(r"\s{2,}", " ", s).strip(" -_·")
    # 去掉纯数字/单字符片段
    parts = [p for p in s.split(" ") if len(p) > 1 or CJK_RE.match(p)]
    s = " ".join(parts).strip()
    return s[:120]


def parse(name: str, rel_path: str = "") -> dict:
    code, series, frag = find_code(name)
    title = clean_title(name, frag)
    if not title:
        title = code or os.path.splitext(name)[0][:40]
    return {
        "code": code,
        "series_key": series,
        "part_no": find_part(name),
        "version_tag": version_tag(name),
        "dir_tag": dir_tag(rel_path),
        "parsed_title": title,
        "tags": tags_of(name, rel_path),
    }


if __name__ == "__main__":
    tests = [
        "ABF-306 颜值 温泉 赵航 vvv.mp4",
        "259LUXU-1856 颜值.mp4",
        "483SGK-006 大胸痴女御姐  小娴.mp4",
        "FC2-PPV-1234567 素人.mp4",
        "DASS-652  风骚女同事 娇小可爱 赵航.mp4",
        "IDBD-998  颜值长腿大胸合集_3  vv.mp4",
        "SSIS-001-C 中文字幕 4K.mp4",
        "随机文件 uXyU-61yYPodlg.mp4",
        "SMBD-101 无码合集_6.mp4",
    ]
    for t in tests:
        print(t, "->", parse(t, "AV收藏202611/" + t))
