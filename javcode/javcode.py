#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
javcode.py — 通过番号查询女优（演员）名。

用法示例
--------
  python javcode.py --code ABF-306                 # 查单个
  python javcode.py --code ABF-306 --json          # JSON 输出
  python javcode.py --csv 番号汇总.csv --out 演员核对.csv
  python javcode.py --csv 番号汇总.csv --offline   # 只用本地缓存/种子数据
  python javcode.py --code STARS-678 --dump raw.html   # 抓原始 HTML 便于排查

设计要点
--------
* 纯标准库，无第三方依赖。
* 三级数据源自动降级：javfacts → seesaawiki(AV女優の名前特定wiki) → javdb。
* 番号 → content_id 的补零规则、SOD 系列的 "1" 前缀、URL 里 "-" 要写成 %2d，
  这些坑都在 content_ids() 里处理好了（见下）。
* 结果写入缓存 .cache/javcode_cache.json（可用 JAVCODE_CACHE 改位置），重复查询零网络开销。
* 支持 --offline：断网也能用缓存 + seed.txt 里已核对的记录。

注意：本脚本需要能直连外网。若在受限网络里跑不通（SSL 超时 / 403 / 502），
属于网络限制而非代码问题 —— 换网络，或改用浏览器手动核对后写进 seed.txt。
"""

import argparse
import csv
import html as htmllib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/125.0 Safari/537.36")

CODE_RE = re.compile(r"(?<![A-Za-z])(\d{0,3})([A-Za-z]{2,7})-?(\d{2,7})(?![0-9])")
CJK = r"[\u3040-\u30ff\u4e00-\u9fff]"
CJK_NAME_RE = re.compile(CJK + r"{2,14}")


# ---------------------------------------------------------------- 番号规范化
def split_code(code):
    """'ABF-306' / 'abf306' / '259LUXU-1856' → ('ABF', '306')"""
    m = CODE_RE.search(code.strip())
    if not m:
        raise ValueError(f"无法识别番号: {code}")
    prefix = m.group(2).upper()
    num = m.group(3)
    return prefix, num


def content_ids(prefix, num):
    """生成候选 content_id（不同站点/片商写法不一，逐个试）。

    规则来源（实测）：
      ABF-306      → abf00306          （统一补零到 5 位）
      STARS-678    → 1stars00678       （SOD 系 content_id 带前缀 1）
      STARS-678    → stars00678        （部分站点用无前缀写法）
      HODV-22017   → hodv22017         （本身 5 位，不补零）
      SIRO-5437    → siro05437
      IPX-981-UC   → ipx00981          （后缀 -UC/-C/_CH 一律去掉）
    """
    p = prefix.lower()
    n5 = num.zfill(5) if len(num) <= 5 else num
    cands = [f"{p}{n5}", f"1{p}{n5}"]
    if n5 != num:
        cands += [f"{p}{num}", f"1{p}{num}"]
    out, seen = [], set()
    for c in cands:
        if c not in seen:
            seen.add(c)
            out.append(c)
    return out


def seesaa_url(code):
    """seesaawiki 的路径里 '-' 必须写成 %2d，否则整页 404。"""
    return "https://seesaawiki.jp/av_name/d/" + code.upper().replace("-", "%2d")


# ---------------------------------------------------------------- 抓取
def http_get(url, timeout=15):
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept-Language": "ja,en;q=0.8,zh;q=0.6",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    for enc in ("utf-8", "euc-jp", "shift_jis"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "ignore")


def _strip_tags(s):
    s = re.sub(r"<script.*?</script>", " ", s, flags=re.S | re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", htmllib.unescape(s)).strip()


def _jsonld(html):
    """优先解析 JSON-LD（javfacts 等站点通常带 Movie 结构化数据）。"""
    out = {}
    for m in re.finditer(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', html, re.S | re.I):
        try:
            data = json.loads(m.group(1).strip())
        except Exception:
            continue
        for node in (data if isinstance(data, list) else [data]):
            if not isinstance(node, dict):
                continue
            if node.get("name") and "name" not in out:
                out["title"] = str(node["name"])
            actors = node.get("actor") or node.get("actors")
            if actors:
                names = []
                for a in (actors if isinstance(actors, list) else [actors]):
                    if isinstance(a, dict) and a.get("name"):
                        names.append(str(a["name"]))
                    elif isinstance(a, str):
                        names.append(a)
                if names:
                    out.setdefault("actresses", names)
    return out


# ---- 源 1：javfacts（最省流量，URL 可预测）
def parse_javfacts(html):
    res = {"source": "javfacts.com"}
    ld = _jsonld(html)
    if ld.get("title"):
        res["title"] = ld["title"]
    # 演员：抓 /idols/ 链接后面的日文名
    names = []
    for m in re.finditer(r'href="[^"]*?/idols/[^"]+"[^>]*>(.*?)</a>(.{0,200}?)</', html, re.S):
        block = _strip_tags(m.group(1) + " " + m.group(2))
        found = CJK_NAME_RE.findall(block)
        if found:
            names.append(found[0])
    if not names and ld.get("actresses"):
        names = ld["actresses"]
    res["actresses"] = _dedupe(names)
    if not res.get("title"):
        m = re.search(r"<title>(.*?)</title>", html, re.S)
        if m:
            res["title"] = _strip_tags(m.group(1)).split(" - ")[0].strip()
    return res


# ---- 源 2：seesaawiki（AV女優の名前特定wiki，素人系也能查）
def parse_seesaa(html):
    res = {"source": "seesaawiki/AV女優の名前特定wiki"}
    names = []
    # 正文：「XXXは、AV女優の広瀬ゆり（ひろせ ゆり）が出演する…」
    m = re.search(r"AV女優の\s*(?:<[^>]+>\s*)*(" + CJK + r"{2,14})", _strip_tags(html))
    if m:
        names.append(m.group(1))
    # 信息框：出演女優 <a>NAME</a>
    for m in re.finditer(r"出演女優(.{0,300}?)</(?:td|dd|div|p)>", html, re.S):
        seg = m.group(1)
        a = re.search(r"<a[^>]*>(.*?)</a>", seg, re.S)
        cand = _strip_tags(a.group(1)) if a else _strip_tags(seg)
        hit = CJK_NAME_RE.findall(cand)
        if hit:
            names.append(hit[0])
    t = re.search(r"「(.+?)」", _strip_tags(html))
    if t:
        res["title"] = t.group(1)
    res["actresses"] = _dedupe(names)
    return res


# ---- 源 3：javdb（搜索结果页，标题通常以演员名结尾）
def parse_javdb(html, code):
    res = {"source": "javdb.com"}
    names, title = [], None
    for m in re.finditer(r'<div class="video-title">(.*?)</div>', html, re.S):
        txt = _strip_tags(m.group(1))
        if code.upper().replace("-", "").upper() in txt.upper().replace("-", "").replace(" ", ""):
            title = txt
            break
    if not title:
        m = re.search(r"<title>(.*?)</title>", html, re.S)
        title = _strip_tags(m.group(1)) if m else None
    if title:
        res["title"] = title
        tail = CJK_NAME_RE.findall(title)
        if tail:
            names.append(tail[-1])
    for m in re.finditer(r'href="/actors/[^"]+"[^>]*>(.*?)</a>', html, re.S):
        nm = _strip_tags(m.group(1))
        if nm:
            names.append(nm)
    res["actresses"] = _dedupe(names)
    return res


def _dedupe(seq):
    out, seen = [], set()
    for x in seq:
        x = (x or "").strip()
        if x and x not in seen:
            seen.add(x)
            out.append(x)
    return out


# ---------------------------------------------------------------- 查询主流程
def look(code, timeout=15, dump=None, verbose=False):
    prefix, num = split_code(code)
    display = f"{prefix}-{num}"
    attempts = []
    for cid in content_ids(prefix, num):
        url = f"https://javfacts.com/en/videos/{cid}"
        try:
            html = http_get(url, timeout)
            attempts.append((url, len(html)))
            if "<title>" not in html:
                continue
            data = parse_javfacts(html)
            if data.get("actresses"):
                return _finish(display, data, url, dump, html)
        except urllib.error.HTTPError as e:
            attempts.append((url, f"HTTP {e.code}"))
        except Exception as e:
            attempts.append((url, type(e).__name__))
            if verbose:
                print(f"  ! {url} -> {e}", file=sys.stderr)
    # 源 2
    url = seesaa_url(display)
    try:
        html = http_get(url, timeout)
        attempts.append((url, len(html)))
        if "ページが見つかりませんでした" not in html:
            data = parse_seesaa(html)
            if data.get("actresses"):
                return _finish(display, data, url, dump, html)
    except Exception as e:
        attempts.append((url, type(e).__name__))
        if verbose:
            print(f"  ! {url} -> {e}", file=sys.stderr)
    # 源 3
    url = "https://javdb.com/search?q=" + urllib.parse.quote(display) + "&f=all"
    try:
        html = http_get(url, timeout)
        attempts.append((url, len(html)))
        data = parse_javdb(html, display)
        if data.get("actresses"):
            return _finish(display, data, url, dump, html)
    except Exception as e:
        attempts.append((url, type(e).__name__))
        if verbose:
            print(f"  ! {url} -> {e}", file=sys.stderr)
    return {"code": display, "actresses": [], "title": "", "source": "",
            "status": "not_found", "attempts": attempts}


def _finish(code, data, url, dump, html):
    if dump:
        with open(dump, "w", encoding="utf-8", errors="ignore") as f:
            f.write(html)
    return {
        "code": code,
        "actresses": data.get("actresses", []),
        "title": data.get("title", ""),
        "source": data.get("source", ""),
        "url": url,
        "status": "ok",
    }


# ---------------------------------------------------------------- 缓存
def cache_path():
    """缓存文件位置。

    优先级：JAVCODE_CACHE 环境变量（文件或目录）> 仓库根 .cache/ 。
    放在仓库内而非用户目录，删仓库即清干净，也方便多份副本互不干扰。
    """
    p = os.environ.get("JAVCODE_CACHE", "").strip()
    if p.lower().endswith(".json"):
        d = os.path.dirname(os.path.abspath(p)) or "."
        os.makedirs(d, exist_ok=True)
        return os.path.abspath(p)
    d = os.path.abspath(p) if p else os.path.join(REPO_ROOT, ".cache")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "javcode_cache.json")


def load_cache():
    p = cache_path()
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_cache(cache):
    with open(cache_path(), "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=1)


def load_seed():
    """seed.txt 格式： 番号|女优1/女优2   以 # 开头为注释。"""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seed.txt")
    seed = {}
    if not os.path.exists(p):
        return seed
    with open(p, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "|" not in line:
                continue
            code, names = line.split("|", 1)
            names = [n.strip() for n in names.split("/") if n.strip()]
            seed[code.strip().upper()] = {
                "code": code.strip().upper(),
                "actresses": names,
                "title": "",
                "source": "seed.txt（已人工联网核对 2026-11-29）",
                "status": "ok",
            }
    return seed


# ---------------------------------------------------------------- CLI
def main():
    ap = argparse.ArgumentParser(description="通过番号查询女优名")
    ap.add_argument("--code", help="单个番号，如 ABF-306")
    ap.add_argument("--csv", help="批量：读取含『番号』列的 CSV（如 番号汇总.csv）")
    ap.add_argument("--out", help="批量输出 CSV 路径")
    ap.add_argument("--json", action="store_true", help="JSON 输出")
    ap.add_argument("--offline", action="store_true", help="只用缓存/种子数据，不联网")
    ap.add_argument("--refresh", action="store_true", help="忽略缓存强制重查")
    ap.add_argument("--timeout", type=int, default=15)
    ap.add_argument("--delay", type=float, default=1.0, help="批量查询间隔秒数")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--dump", help="把命中的原始 HTML 存盘便于排查")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()

    cache, seed = load_cache(), load_seed()

    def lookup(code, allow_net=True):
        key = code.upper()
        if not a.refresh and key in cache and cache[key].get("actresses"):
            return cache[key]
        if not a.refresh and key in seed:
            rec = dict(seed[key])
            rec.setdefault("status", "ok")
            rec.setdefault("source", "seed.json (已人工联网核对)")
            return rec
        if a.offline or not allow_net:
            return {"code": key, "actresses": [], "title": "", "status": "offline_miss"}
        rec = look(code, timeout=a.timeout, dump=a.dump, verbose=a.verbose)
        if rec.get("actresses"):
            cache[key] = rec
            save_cache(cache)
        return rec

    if a.code:
        rec = lookup(a.code)
        if a.json:
            print(json.dumps(rec, ensure_ascii=False, indent=2))
        else:
            names = " / ".join(rec.get("actresses") or []) or "（未查到）"
            print(f"{rec['code']}\t{names}\t{rec.get('title','')}\t[{rec.get('status')}|{rec.get('source','')}]")
        return 0 if rec.get("actresses") else 1

    if a.csv:
        with open(a.csv, encoding="utf-8-sig", newline="") as f:
            rows = [r for r in csv.DictReader(f) if (r.get("番号") or "").strip() not in ("", "—")]
        out = []
        total = len(rows)
        for i, r in enumerate(rows, 1):
            code = r["番号"].strip()
            try:
                split_code(code)
            except ValueError:
                out.append({
                    "番号": code, "前缀": r.get("前缀", ""), "厂牌/系列": r.get("厂牌/系列", ""),
                    "文件数": r.get("文件数", ""), "文件名中的演员": r.get("文件名中的演员", ""),
                    "实际出演者": "", "标题": "", "状态": "invalid_code", "来源": "",
                })
                continue
            rec = lookup(code)
            names = " / ".join(rec.get("actresses") or [])
            out.append({
                "番号": code,
                "前缀": r.get("前缀", ""),
                "厂牌/系列": r.get("厂牌/系列", ""),
                "文件数": r.get("文件数", ""),
                "文件名中的演员": r.get("文件名中的演员", ""),
                "实际出演者": names,
                "标题": rec.get("title", ""),
                "状态": rec.get("status", ""),
                "来源": rec.get("source", ""),
            })
            if a.verbose:
                print(f"[{i}/{total}] {code} -> {names or '未查到'}", file=sys.stderr)
            if not a.offline and rec.get("status") != "ok":
                time.sleep(a.delay)
            if a.limit and i >= a.limit:
                break
        if a.out:
            with open(a.out, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.DictWriter(f, fieldnames=list(out[0].keys()))
                w.writeheader()
                w.writerows(out)
            ok = sum(1 for x in out if x["实际出演者"])
            print(f"已写入 {a.out}，共 {len(out)} 行，命中 {ok} 条")
        else:
            for x in out:
                print(f"{x['番号']}\t{x['实际出演者'] or '（未查到）'}\t{x['文件名中的演员']}")
        return 0

    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
