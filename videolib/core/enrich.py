"""富化层：番号 → 演员 / 标题 / 海报。

Provider 链（按命中概率与成本排序）：
  1. code_cache 人工条目  手动编辑过，永不被自动数据覆盖
  2. seed.txt        人工已核对结果，离线免费
  3. 演员核对.csv     上次批量核对结果
  4. code_cache 自动条目  上次抓取结果，命中即不再联网
  5. javcode         联网多源抓取（javfacts / seesaawiki / javdb），成功即写缓存
  6. 本地图片         同目录同名图或 poster/cover/folder
  7. 抽帧            已有缩略图即兜底，无需处理

任何一步失败都只记录、不中断。所有结果都落 code_cache，UI 里可查可改。
"""
from __future__ import annotations

import csv
import json
import os
import re
import subprocess
import sys
import threading
import time

from . import codecache as cc
from . import db

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(BASE)                      # tools/
PROJ = os.path.dirname(ROOT)                      # 工作目录
SEED = os.path.join(ROOT, "javcode", "seed.txt")


def _check_csv_path() -> str:
    """核对表位置：VLIB_CHECK_CSV > 仓库内 data/ > 仓库外旧路径。"""
    for p in (os.environ.get("VLIB_CHECK_CSV"),
              os.path.join(BASE, "data", "演员核对.csv"),
              os.path.join(PROJ, "演员核对.csv")):
        if p and os.path.exists(p):
            return p
    return os.path.join(BASE, "data", "演员核对.csv")


CSV_CHECK = _check_csv_path()
JAVCODE = os.path.join(ROOT, "javcode", "javcode.py")

STATE = {"running": False, "total": 0, "processed": 0, "hit": 0, "failed": 0,
         "current": "", "started_at": 0.0, "note": ""}
_lock = threading.Lock()


def snapshot() -> dict:
    with _lock:
        return dict(STATE)


def _set(**kw):
    with _lock:
        STATE.update(kw)


def load_seed() -> dict:
    out = {}
    if os.path.exists(SEED):
        with open(SEED, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "|" not in line:
                    continue
                code, names = line.split("|", 1)
                out[code.strip().upper()] = {
                    "actresses": [x.strip() for x in names.split("/") if x.strip()],
                    "source": "seed",
                }
    return out


def load_csv() -> dict:
    out = {}
    if not os.path.exists(CSV_CHECK):
        return out
    try:
        with open(CSV_CHECK, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                code = (row.get("番号") or "").strip().upper()
                if not code:
                    continue
                names = [x.strip() for x in re.split(r"[/、]", row.get("实际出演者") or "") if x.strip()]
                if names:
                    out.setdefault(code, {"actresses": names, "source": "csv"})
    except Exception:
        pass
    return out


def load_studio() -> dict:
    """番号 → 厂牌/系列（来自人工核对表，覆盖率高且零成本）。"""
    out = {}
    if not os.path.exists(CSV_CHECK):
        return out
    try:
        with open(CSV_CHECK, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                code = (row.get("番号") or "").strip().upper()
                studio = (row.get("厂牌/系列") or "").strip()
                if code and studio:
                    out[code] = studio
    except Exception:
        pass
    return out


# ---------------------------------------------------------------- Provider
def via_javcode(code: str, timeout: int = 15) -> dict | None:
    if not os.path.exists(JAVCODE):
        return None
    try:
        r = subprocess.run(
            [sys.executable, JAVCODE, "--code", code, "--json"],
            capture_output=True, timeout=timeout,
            cwd=os.path.dirname(JAVCODE),
            creationflags=0x08000000 if sys.platform == "win32" else 0,
        )
    except Exception:
        return None
    txt = (r.stdout or b"").decode("utf-8", "replace").strip()
    if not txt:
        return None
    try:
        data = json.loads(txt[txt.index("{"):txt.rindex("}") + 1])
    except Exception:
        return None
    if data.get("status") in ("offline_miss", "miss") or not (data.get("actresses") or data.get("title")):
        return None
    return {
        "actresses": [a for a in (data.get("actresses") or []) if a],
        "title": data.get("title") or "",
        "source": "javcode:" + str(data.get("source") or ""),
    }


KANA_RE = re.compile(r"[\u3040-\u30ff]")
NAME_TOKEN_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]{2,8}")


def filename_names(path: str, known: set[str]) -> list[str]:
    """只接受"命中已知演员表"的精确匹配——宁可少，不可错。

    早期版本用"含假名即认为人名"的启发式，会把标题里的日文短语
    （如 イカせまる）误当演员，污染统计，已废弃。
    """
    stem = os.path.splitext(os.path.basename(path))[0]
    out = []
    for tok in NAME_TOKEN_RE.findall(stem):
        if tok in known:
            out.append(tok)
    seen, uniq = set(), []
    for n in out:
        if n not in seen:
            seen.add(n)
            uniq.append(n)
    return uniq[:3]


IMG_NAMES = ("poster", "cover", "folder", "fanart", "thumb")
IMG_EXT = (".jpg", ".jpeg", ".png", ".webp")


def local_poster(path: str) -> str | None:
    """同目录同名图 / 通用命名图。"""
    d = os.path.dirname(path)
    stem = os.path.splitext(os.path.basename(path))[0]
    cands = [os.path.join(d, stem + e) for e in IMG_EXT]
    cands += [os.path.join(d, n + e) for n in IMG_NAMES for e in IMG_EXT]
    for c in cands:
        try:
            if os.path.isfile(c) and os.path.getsize(c) > 2048:
                return c
        except OSError:
            continue
    return None


def store_poster(vid: int, code: str, src: str) -> str | None:
    """本地图片收进缓存目录；返回相对 data/cache 的路径。"""
    rel = cc.store_cover(code or str(vid), src)
    return rel or None


# ---------------------------------------------------------------- 写入
def apply_meta(con, vid: int, info: dict, cover_rel: str | None = None):
    names = info.get("actresses") or []
    src = info.get("source") or "enrich"
    for nm in names:
        nm = nm.strip()
        if not nm:
            continue
        con.execute("INSERT OR IGNORE INTO actor(name) VALUES(?)", (nm,))
        aid = con.execute("SELECT id FROM actor WHERE name=?", (nm,)).fetchone()[0]
        con.execute("INSERT OR IGNORE INTO video_actor(video_id,actor_id,source,confidence) "
                    "VALUES(?,?,?,?)", (vid, aid, src, 0.9))

    ov = {r[0] for r in con.execute("SELECT field FROM override WHERE video_id=?", (vid,))}
    title = "" if "title" in ov else (info.get("title") or "").strip()
    summary = info.get("summary") or ""
    studio = info.get("studio") or ""
    release = info.get("release_date") or ""
    cover_rel = cover_rel or info.get("cover") or ""
    if title or summary or studio or release or cover_rel:
        row = con.execute("SELECT video_id FROM meta WHERE video_id=?", (vid,)).fetchone()
        if row:
            con.execute("""UPDATE meta SET title=COALESCE(NULLIF(?, ''), title),
                           summary=COALESCE(NULLIF(?, ''), summary),
                           studio=COALESCE(NULLIF(?, ''), studio),
                           release_date=COALESCE(NULLIF(?, ''), release_date),
                           cover=COALESCE(?, cover), source=?, fetched_at=? WHERE video_id=?""",
                        (title, summary, studio, release, cover_rel, src, db.now(), vid))
        else:
            con.execute("""INSERT INTO meta(video_id,title,summary,studio,release_date,cover,
                                            source,confidence,fetched_at)
                           VALUES(?,?,?,?,?,?,?,?,?)""",
                        (vid, title, summary, studio, release, cover_rel, src, 0.9, db.now()))

    for tg in info.get("tags") or []:
        tg = tg.strip()
        if not tg:
            continue
        con.execute("INSERT OR IGNORE INTO tag(name,kind) VALUES(?,'auto')", (tg,))
        tid = con.execute("SELECT id FROM tag WHERE name=?", (tg,)).fetchone()[0]
        con.execute("INSERT OR IGNORE INTO video_tag(video_id,tag_id) VALUES(?,?)", (vid, tid))


def resolve(con, code: str, seed: dict, csvmap: dict,
            allow_net: bool) -> tuple[dict | None, bool]:
    """按优先级取番号资料；任何来源的结果都会回写缓存。

    返回 (资料, 是否真的走了网络)——网络失败要用它来计数熔断，
    缓存未命中不等于网络失败。
    """
    e = cc.get(con, code)

    # 1. 人工维护的缓存最优先
    if e and e["manual"]:
        cc.bump(con, code)
        return e, False

    # 2/3. 人工核对文件
    if code in seed:
        info = dict(seed[code])
        info.setdefault("source", "seed")
        cc.put(con, code, info, source="seed")
        return info, False
    if code in csvmap:
        info = dict(csvmap[code])
        info.setdefault("source", "csv")
        cc.put(con, code, info, source="csv")
        return info, False

    # 4. 自动缓存命中即不联网
    if cc.usable(e):
        cc.bump(con, code)
        return e, False
    if cc.miss_fresh(e):
        return None, False
    if not allow_net:
        return (e if cc.usable(e) else None), False

    # 5. 联网抓取
    data = via_javcode(code)
    if data:
        return cc.put(con, code, data, source=data.get("source") or "javcode"), True
    cc.mark_miss(con, code, "javcode")
    return None, True


def run(scope: str = "codes", video_ids: list[int] | None = None,
        only_missing: bool = True, providers=None, limit: int = 0):
    con = db.get()
    cc.ensure_migrated(con)
    _set(running=True, total=0, processed=0, hit=0, failed=0, current="",
         started_at=time.time())

    if video_ids:
        marks = ",".join("?" * len(video_ids))
        rows = con.execute(
            f"SELECT id, code, path FROM video WHERE id IN ({marks})", video_ids).fetchall()
    elif scope == "all":
        rows = con.execute("SELECT id, code, path FROM video").fetchall()
    else:
        rows = con.execute(
            "SELECT id, code, path FROM video WHERE code IS NOT NULL AND code<>''").fetchall()

    if only_missing:
        have = {r[0] for r in con.execute("SELECT DISTINCT video_id FROM video_actor")}
        rows = [r for r in rows if r["id"] not in have]
    if limit:
        rows = rows[:limit]

    seed = load_seed()
    csvmap = load_csv()
    known = set(seed) | {n for v in seed.values() for n in v.get("actresses", [])}
    known |= {n for v in csvmap.values() for n in v.get("actresses", [])}
    studios = load_studio()
    for code, studio in studios.items():
        cc.set_studio(con, code, studio)
        rows_m = con.execute("SELECT id FROM video WHERE code=?", (code,)).fetchall()
        for rr in rows_m:
            con.execute("""INSERT INTO meta(video_id,studio,source,confidence,fetched_at)
                           VALUES(?,?, 'studio-csv', 1, ?)
                           ON CONFLICT(video_id) DO UPDATE SET
                             studio=COALESCE(NULLIF(meta.studio,''), excluded.studio)""",
                        (rr[0], studio, db.now()))
    con.commit()
    for r in con.execute("SELECT name FROM actor"):
        known.add(r[0])
    allow_net = os.environ.get("VLIB_OFFLINE", "") != "1"
    net_fail = 0
    net_budget = 60.0
    net_start = 0.0
    _set(total=len(rows))

    codes_done: dict[str, dict | None] = {}
    processed = hit = failed = 0
    try:
        for r in rows:
            vid, code, path = r["id"], (r["code"] or "").upper(), r["path"]
            _set(current=code or os.path.basename(path))
            info = None
            cover = None

            if code:
                if code in codes_done:
                    info = codes_done[code]
                else:
                    if allow_net and not net_start:
                        net_start = time.time()
                    if allow_net and net_start and time.time() - net_start > net_budget:
                        allow_net = False
                        _set(note="网络源超时，本轮改用本地数据（seed/核对表/厂牌库）")
                    info, net_tried = resolve(con, code, seed, csvmap, allow_net=allow_net)
                    if net_tried:
                        if info:
                            net_fail = 0
                        else:
                            net_fail += 1
                            if net_fail >= 5:
                                allow_net = False   # 连续失败即熔断，避免整轮卡在网络
                    codes_done[code] = info if info else False
                    time.sleep(0.05)
                if info is False:
                    info = None

            if not (info and info.get("actresses")):
                names = filename_names(path, known)
                if names:
                    info = dict(info or {})
                    info["actresses"] = names
                    info["source"] = "filename"
                    info.setdefault("confidence", 0.45)

            img = local_poster(path)
            if img:
                cover = store_poster(vid, code or str(vid), img)

            if info or cover:
                apply_meta(con, vid, info or {}, cover)
                hit += 1
            else:
                failed += 1
            processed += 1
            if processed % 10 == 0:
                con.commit()
                _set(processed=processed, hit=hit, failed=failed)
        con.commit()
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        _set(current="错误: " + str(e)[:80])
    finally:
        _set(running=False, processed=processed, hit=hit, failed=failed)
        # 统计缓存
        try:
            with db.connect() as c2:
                c2.execute("UPDATE actor SET alias=NULL WHERE alias IS NULL")
        except Exception:
            pass
    return snapshot()


if __name__ == "__main__":
    print(run(limit=int(sys.argv[1]) if len(sys.argv) > 1 else 0))
