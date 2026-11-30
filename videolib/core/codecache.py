"""番号缓存：以番号为键，缓存标题 / 演员 / 厂牌 / 摘要 / 标签 / 海报。

和原来的 enrich_cache.json 相比：
- 能按来源、状态、时间来查，能统计命中率；
- 人工编辑打 manual 标记，后续自动抓取永不覆盖；
- 抓取失败也记一条 miss，7 天内不再重试，免得每轮都卡在网络超时上；
- 一条缓存可一次性回填到所有同番号的文件（分段/多版本）。

表结构见 db.SCHEMA 的 code_cache。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from datetime import datetime, timedelta

from . import db

COVER_DIR = os.path.join(db.CACHE_DIR, "covers")
MISS_TTL_DAYS = 7                      # 查不到的番号，7 天内不重复联网
FIELDS = ("title", "summary", "actresses", "studio", "tags", "release_date", "cover")
PLAIN = ("title", "summary", "studio", "release_date")


# ---------------------------------------------------------------- 基础
def norm(code) -> str:
    return (code or "").strip().upper().replace("_", "-")


def _split(s) -> list[str]:
    return [x.strip() for x in re.split(r"[/|,、]+", s or "") if x.strip()]


def _join(v) -> str:
    if isinstance(v, (list, tuple, set)):
        return "/".join(str(x).strip() for x in v if str(x).strip())
    return str(v or "").strip()


def _entry(r) -> dict:
    return {
        "code": r["code"],
        "title": r["title"] or "",
        "summary": r["summary"] or "",
        "actresses": _split(r["actresses"]),
        "studio": r["studio"] or "",
        "tags": _split(r["tags"]),
        "release_date": r["release_date"] or "",
        "cover": r["cover"] or "",
        "source": r["source"] or "",
        "status": r["status"] or "ok",
        "manual": bool(r["manual"]),
        "hits": r["hits"] or 0,
        "rating": r["rating"] or 0,
        "fav": bool(r["fav"]),
        "fetched_at": r["fetched_at"] or "",
        "updated_at": r["updated_at"] or "",
    }


# ---------------------------------------------------------------- 标题 / 摘要
# 抓回来的标题常常是「番号 - 一大段英文描述 - 演员名」，整串塞在标题列里既
# 显示不下、又和番号/演员字段重复。这里拆成短标题 + 摘要：
#   NGOD-302 - My beautiful aunt came to Tokyo ... again. Kitano Mina
#   → title   "My beautiful aunt came to Tokyo from the countryside"
#     summary 完整描述（去掉番号与演员）
_STOP_TAIL = {"of", "to", "from", "for", "in", "on", "at", "with", "by", "and", "or",
              "but", "that", "which", "who", "when", "while", "as", "into", "about",
              "over", "under", "after", "before", "the", "a", "an", "my", "her", "his"}
_TITLE_MAX = 56


def _strip_code_prefix(code: str, title: str) -> str:
    c = norm(code)
    if not c:
        return title.strip()
    parts = c.split("-", 1)
    frag = re.escape(parts[0]) + r"[\s\-_]*" + (re.escape(parts[1]) if len(parts) > 1 else "")
    t = re.sub(r"^\s*" + frag + r"\s*[-–—:：]\s*", "", title or "", flags=re.I)
    return (t or title or "").strip()


def _strip_actor_tail(t: str, actors) -> str:
    """标题末尾的演员名和 actresses 字段重复；顺序可能被英译颠倒，两种都比。"""
    low = t.lower()
    for a in actors or []:
        toks = [w for w in str(a).split() if w]
        if not toks:
            continue
        for cand in (" ".join(toks), " ".join(reversed(toks)), str(a)):
            if low.endswith(cand.lower()):
                t = t[: -len(cand)].rstrip(" -–—·:,")
                low = t.lower()
                break
    return t


def _cut_words(s: str, limit: int = _TITLE_MAX) -> str:
    out: list[str] = []
    for w in s.split():
        if len(" ".join(out + [w])) > limit:
            break
        out.append(w)
    while len(out) > 2 and out[-1].lower().strip(",.") in _STOP_TAIL:
        out.pop()
    return " ".join(out) if out else s[:limit]


def split_title(code: str, title: str, actresses=()) -> tuple[str, str]:
    """把抓取标题拆成 (短标题, 长描述)。描述为空表示原标题本来就够短。"""
    raw = (title or "").strip()
    if not raw:
        return "", ""
    t = _strip_code_prefix(code, raw)
    t = _strip_actor_tail(t, actresses)
    t = re.sub(r"\s{2,}", " ", t).strip(" -–—·:,")
    if not t:
        return raw, ""

    # A - B：第一段是短语，后面才是描述
    if " - " in t:
        head, rest = t.split(" - ", 1)
        if 2 <= len(head) <= 80 and len(rest) > 20:
            return head.strip(" -–—·:,"), t

    if len(t) <= 48 or t == raw:
        return t, ""

    seg = re.split(r"(?<=[.!?。！？])\s+|[,;，；]\s+", t, maxsplit=1)[0].strip()
    if len(seg) > _TITLE_MAX:
        seg = _cut_words(seg)
    seg = seg.strip(" ,.;:，。；")
    if not seg:
        return t[:_TITLE_MAX], t
    return seg, t


def usable(e: dict | None) -> bool:
    """够不够用来填库——至少要有演员或标题。只有厂牌的不算。"""
    return bool(e and e["status"] == "ok" and (e["actresses"] or e["title"]))


def miss_fresh(e: dict | None) -> bool:
    """近期已确认查不到，不必再联网。"""
    if not e or e["status"] != "miss" or not e["updated_at"]:
        return False
    try:
        t = datetime.strptime(e["updated_at"], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return False
    return datetime.now() - t < timedelta(days=MISS_TTL_DAYS)


# ---------------------------------------------------------------- 读写
def get(con, code: str) -> dict | None:
    r = con.execute("SELECT * FROM code_cache WHERE code=?", (norm(code),)).fetchone()
    return _entry(r) if r else None


def put(con, code: str, fields: dict, source: str = "manual",
        manual: bool = False, status: str = "ok") -> dict:
    """写一条缓存。

    自动来源（source != manual）只补空缺字段，绝不覆盖已有内容；
    人工来源整条覆盖，并置 manual=1 永久锁定。
    """
    code = norm(code)
    if not code:
        return {}
    row = con.execute("SELECT * FROM code_cache WHERE code=?", (code,)).fetchone()
    vals = {k: _join(fields.get(k)) for k in FIELDS}
    if not manual and vals["title"]:
        tt, ss = split_title(code, vals["title"], _split(vals["actresses"]))
        vals["title"] = tt
        vals["summary"] = vals["summary"] or ss
    now = db.now()

    if row and row["manual"] and not manual:
        return _entry(row)

    if row is None:
        con.execute(
            """INSERT INTO code_cache(code,title,summary,actresses,studio,tags,release_date,
                                      cover,source,status,manual,hits,fetched_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,0,?,?)""",
            (code, vals["title"], vals["summary"], vals["actresses"], vals["studio"],
             vals["tags"], vals["release_date"], vals["cover"], source, status,
             1 if manual else 0, now if status == "ok" else None, now))
    elif manual:
        con.execute(
            """UPDATE code_cache SET title=?,summary=?,actresses=?,studio=?,tags=?,
                      release_date=?,cover=?,source='manual',status='ok',manual=1,
                      fetched_at=?,updated_at=? WHERE code=?""",
            (vals["title"], vals["summary"], vals["actresses"], vals["studio"], vals["tags"],
             vals["release_date"], vals["cover"], now, now, code))
    else:
        con.execute(
            """UPDATE code_cache SET
                 title        = COALESCE(NULLIF(?, ''), title),
                 summary      = COALESCE(NULLIF(?, ''), summary),
                 actresses    = COALESCE(NULLIF(?, ''), actresses),
                 studio       = COALESCE(NULLIF(?, ''), studio),
                 tags         = COALESCE(NULLIF(?, ''), tags),
                 release_date = COALESCE(NULLIF(?, ''), release_date),
                 cover        = COALESCE(NULLIF(?, ''), cover),
                 source=?, status=?, fetched_at=?, updated_at=?
               WHERE code=?""",
            (vals["title"], vals["summary"], vals["actresses"], vals["studio"], vals["tags"],
             vals["release_date"], vals["cover"], source, status, now, now, code))
    _fix_status(con, code)
    return _entry(con.execute("SELECT * FROM code_cache WHERE code=?", (code,)).fetchone())


def mark_miss(con, code: str, source: str = "javcode") -> None:
    code = norm(code)
    if not code:
        return
    row = con.execute("SELECT code,title,actresses FROM code_cache WHERE code=?", (code,)).fetchone()
    if row is None:
        con.execute("INSERT INTO code_cache(code,source,status,manual,updated_at) "
                    "VALUES(?,?,'miss',0,?)", (code, source, db.now()))
    elif not (row["actresses"] or row["title"]):
        con.execute("UPDATE code_cache SET status='miss', source=?, updated_at=? WHERE code=?",
                    (source, db.now(), code))


def set_studio(con, code: str, studio: str) -> None:
    """厂牌来自核对表，量很大。只补字段，不动来源/时间/状态。"""
    code = norm(code)
    studio = (studio or "").strip()
    if not code or not studio:
        return
    row = con.execute("SELECT studio FROM code_cache WHERE code=?", (code,)).fetchone()
    if row is None:
        con.execute("INSERT INTO code_cache(code,studio,source,status,manual,updated_at) "
                    "VALUES(?,?, 'csv-studio', 'partial', 0, ?)", (code, studio, db.now()))
    elif not row["studio"]:
        con.execute("UPDATE code_cache SET studio=? WHERE code=?", (studio, code))


def _fix_status(con, code: str) -> None:
    """没标题也没演员的条目标成 partial，别混进「已缓存」。"""
    row = con.execute("SELECT title,actresses,status FROM code_cache WHERE code=?",
                      (code,)).fetchone()
    if row and row["status"] == "ok" and not (row["title"] or row["actresses"]):
        con.execute("UPDATE code_cache SET status='partial' WHERE code=?", (code,))


def normalize(con) -> int:
    """把「有记录但没标题没演员」的条目从 ok 降级为 partial。改完即提交。"""
    cur = con.execute("""UPDATE code_cache SET status='partial'
                         WHERE status='ok' AND COALESCE(title,'')='' AND COALESCE(actresses,'')=''""")
    con.commit()
    return cur.rowcount


def resync_titles(con) -> int:
    """把历史条目里「番号 + 长描述 + 演员」的标题重新拆成短标题 + 摘要，
    并同步到该番号下所有视频的 meta。人工条目（manual=1）不动。改完即提交。"""
    rows = con.execute(
        """SELECT code,title,actresses,summary FROM code_cache
           WHERE manual=0 AND status='ok' AND COALESCE(title,'')<>''""").fetchall()
    n = 0
    touched = []
    for r in rows:
        tt, ss = split_title(r["code"], r["title"], _split(r["actresses"]))
        if tt == r["title"] and not ss:
            continue
        summary = r["summary"] or ss
        con.execute("UPDATE code_cache SET title=?, summary=? WHERE code=?",
                    (tt, summary, r["code"]))
        n += 1
        touched.append((r["code"], tt, summary))

    for code, tt, ss in touched:
        vids = [x[0] for x in con.execute("SELECT id FROM video WHERE code=?", (code,))]
        for vid in vids:
            ov = {x[0] for x in con.execute("SELECT field FROM override WHERE video_id=?", (vid,))}
            if "title" in ov:
                continue
            con.execute("""UPDATE meta SET title=?,
                             summary=CASE WHEN COALESCE(summary,'')='' THEN ? ELSE summary END
                           WHERE video_id=?""", (tt, ss, vid))
            # meta 行可能还不存在（只抓到了缓存没回填）
            con.execute("""INSERT INTO meta(video_id,title,summary,source,confidence,fetched_at)
                           SELECT ?,?,?, 'codecache', 0.9, ?
                           WHERE NOT EXISTS(SELECT 1 FROM meta WHERE video_id=?)""",
                        (vid, tt, ss, db.now(), vid))
    con.commit()
    return n


def bump(con, code: str) -> None:
    con.execute("UPDATE code_cache SET hits=COALESCE(hits,0)+1 WHERE code=?", (norm(code),))


def set_rating(con, code: str, rating: int) -> None:
    """给番号打分（1-5 整星，0 清除）。"""
    code = norm(code)
    rating = max(0, min(5, int(rating or 0)))
    row = con.execute("SELECT code FROM code_cache WHERE code=?", (code,)).fetchone()
    if row is None:
        con.execute("INSERT INTO code_cache(code,rating,source,status,manual,updated_at) "
                    "VALUES(?,?,'manual','partial',1,?)", (code, rating, db.now()))
    else:
        con.execute("UPDATE code_cache SET rating=?, updated_at=? WHERE code=?",
                    (rating, db.now(), code))


def set_fav(con, code: str, fav: bool) -> None:
    code = norm(code)
    row = con.execute("SELECT code FROM code_cache WHERE code=?", (code,)).fetchone()
    if row is None:
        con.execute("INSERT INTO code_cache(code,fav,source,status,manual,updated_at) "
                    "VALUES(?,?,'manual','partial',1,?)", (code, 1 if fav else 0, db.now()))
    else:
        con.execute("UPDATE code_cache SET fav=?, updated_at=? WHERE code=?",
                    (1 if fav else 0, db.now(), code))


def delete(con, code: str) -> bool:
    cur = con.execute("DELETE FROM code_cache WHERE code=?", (norm(code),))
    return cur.rowcount > 0


# ---------------------------------------------------------------- 海报
def store_cover(code: str, src: str) -> str:
    """把本地图片收进缓存目录，返回相对 data/cache 的路径；远程 URL 原样返回。"""
    src = (src or "").strip().strip('"')
    if not src:
        return ""
    if src.startswith(("http://", "https://")):
        return src
    if not os.path.isfile(src):
        return ""
    h = hashlib.md5(norm(code).encode()).hexdigest()
    ext = os.path.splitext(src)[1].lower() or ".jpg"
    if ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        ext = ".jpg"
    os.makedirs(COVER_DIR, exist_ok=True)
    dst = os.path.join(COVER_DIR, h + ext)
    try:
        if os.path.abspath(src) != os.path.abspath(dst):
            shutil.copyfile(src, dst)
    except OSError:
        return ""
    return "covers/" + h + ext


def cover_path(e: dict) -> str:
    p = (e or {}).get("cover") or ""
    if not p or p.startswith(("http://", "https://")):
        return ""
    f = os.path.join(db.CACHE_DIR, p.replace("/", os.sep))
    return f if os.path.isfile(f) else ""


# ---------------------------------------------------------------- 回填
def apply_to_videos(con, code: str) -> int:
    """把缓存条目写回该番号下的所有视频（meta / 演员 / 标签 / 海报）。

    单条视频上的人工 override（改标题、改演员）优先，不回灌。
    """
    code = norm(code)
    e = get(con, code)
    if not e or e["status"] != "ok":
        return 0
    vids = [r[0] for r in con.execute("SELECT id FROM video WHERE code=?", (code,))]
    if not vids:
        return 0

    cover = e["cover"]
    if cover and not cover.startswith(("http://", "https://")):
        cover = cover if os.path.isfile(cover_path(e)) else ""
    e = {**e, "cover": cover}

    for vid in vids:
        ov = {r[0] for r in con.execute("SELECT field FROM override WHERE video_id=?", (vid,))}
        have = con.execute("SELECT title,summary,studio,release_date,cover FROM meta WHERE video_id=?",
                           (vid,)).fetchone()
        cur = {k: ((have[k] if have else "") or "")
               for k in ("title", "summary", "studio", "release_date", "cover")}

        def pick(k: str) -> str:
            """人工条目以缓存为准（可清空）；自动条目只补空缺。海报一律不清。"""
            new = (e[k] or "").strip()
            if k == "title" and "title" in ov:
                return cur["title"]
            if k == "cover":
                return new or cur["cover"]
            return (new if e["manual"] else (new or cur[k]))

        con.execute(
            """INSERT INTO meta(video_id,title,summary,studio,release_date,cover,source,
                                confidence,fetched_at)
               VALUES(?,?,?,?,?,?,?,?,?)
               ON CONFLICT(video_id) DO UPDATE SET
                 title=excluded.title, summary=excluded.summary, studio=excluded.studio,
                 release_date=excluded.release_date, cover=excluded.cover,
                 source=excluded.source, confidence=excluded.confidence""",
            (vid, pick("title"), pick("summary"), pick("studio"), pick("release_date"),
             pick("cover"), "codecache", 0.95 if e["manual"] else 0.9, db.now()))

        if e["actresses"] and "actors" not in ov:
            con.execute("DELETE FROM video_actor WHERE video_id=? AND source<>'manual'", (vid,))
            for nm in e["actresses"]:
                con.execute("INSERT OR IGNORE INTO actor(name) VALUES(?)", (nm,))
                aid = con.execute("SELECT id FROM actor WHERE name=?", (nm,)).fetchone()[0]
                con.execute("INSERT OR IGNORE INTO video_actor(video_id,actor_id,source,confidence) "
                            "VALUES(?,?,?,?)", (vid, aid, "codecache", 0.95 if e["manual"] else 0.9))

        if e["manual"]:
            con.execute("""DELETE FROM video_tag WHERE video_id=? AND tag_id IN
                           (SELECT id FROM tag WHERE kind='auto')""", (vid,))
        for tg in e["tags"]:
            con.execute("INSERT OR IGNORE INTO tag(name,kind) VALUES(?,'auto')", (tg,))
            tid = con.execute("SELECT id FROM tag WHERE name=?", (tg,)).fetchone()[0]
            con.execute("INSERT OR IGNORE INTO video_tag(video_id,tag_id) VALUES(?,?)", (vid, tid))
    return len(vids)


# ---------------------------------------------------------------- 查询
def list_codes(con, q: str = "", status: str = "", manual: str = "",
               fav: str = "", rated: str = "", sort: str = "updated", page: int = 1, size: int = 50) -> dict:
    where, args = ["1=1"], []
    if q:
        like = f"%{q}%"
        where.append("(cc.code LIKE ? OR cc.title LIKE ? OR cc.actresses LIKE ?)")
        args += [like, like, like]
    if status == "ok":
        where.append("cc.status='ok'")
    elif status == "partial":
        where.append("cc.status='partial'")
    elif status == "miss":
        where.append("cc.status='miss'")
    if manual == "1":
        where.append("cc.manual=1")
    elif manual == "0":
        where.append("(cc.manual=0 OR cc.manual IS NULL)")
    if fav == "1":
        where.append("cc.fav=1")
    if rated == "1":
        where.append("cc.rating>0")

    sort_map = {
        "updated": """cc.manual DESC,
                      CASE cc.status WHEN 'ok' THEN 0 WHEN 'partial' THEN 1 ELSE 2 END,
                      cc.updated_at DESC""",
        "code": "cc.code ASC",
        "hits": "cc.hits DESC, cc.updated_at DESC",
        "rating": "cc.rating DESC, cc.updated_at DESC",
    }
    order = sort_map.get(sort, sort_map["updated"])
    where_sql = " AND ".join(where)
    total = con.execute(f"SELECT COUNT(*) FROM code_cache cc WHERE {where_sql}", args).fetchone()[0]

    page = max(1, page)
    size = min(200, max(1, size))
    rows = con.execute(
        f"""SELECT cc.*, (SELECT COUNT(*) FROM video v WHERE v.code=cc.code) AS videos
            FROM code_cache cc WHERE {where_sql}
            ORDER BY {order} LIMIT ? OFFSET ?""", args + [size, (page - 1) * size]).fetchall()
    items = []
    for r in rows:
        it = _entry(r)
        it["videos"] = r["videos"]
        it["has_cover"] = bool(cover_path(it))
        items.append(it)
    return {"total": total, "page": page, "size": size, "items": items}


def stats(con) -> dict:
    one = lambda s, *a: con.execute(s, a).fetchone()[0]  # noqa: E731
    total_codes = one("SELECT COUNT(DISTINCT code) FROM video WHERE code IS NOT NULL AND code<>''")
    return {
        "cached": one("SELECT COUNT(*) FROM code_cache WHERE status='ok'"),
        "partial": one("SELECT COUNT(*) FROM code_cache WHERE status='partial'"),
        "manual": one("SELECT COUNT(*) FROM code_cache WHERE manual=1"),
        "miss": one("SELECT COUNT(*) FROM code_cache WHERE status='miss'"),
        "total_codes": total_codes,
        "uncached": one("""SELECT COUNT(DISTINCT v.code) FROM video v
                           WHERE v.code IS NOT NULL AND v.code<>''
                             AND NOT EXISTS(SELECT 1 FROM code_cache cc
                                            WHERE cc.code=v.code AND cc.status='ok')"""),
        "hits": one("SELECT COALESCE(SUM(hits),0) FROM code_cache"),
        "videos_with_code": one("SELECT COUNT(*) FROM video WHERE code IS NOT NULL AND code<>''"),
        "rated": one("SELECT COUNT(*) FROM code_cache WHERE rating>0"),
        "fav": one("SELECT COUNT(*) FROM code_cache WHERE fav=1"),
    }


def missing_video_ids(con, limit: int = 0) -> list[int]:
    """库里还有、但没有完整资料（标题/演员）的番号对应的视频 id。"""
    rows = con.execute(
        """SELECT v.id FROM video v
           WHERE v.code IS NOT NULL AND v.code<>''
             AND NOT EXISTS(SELECT 1 FROM code_cache cc
                            WHERE cc.code=v.code AND cc.status='ok')
           ORDER BY v.id""").fetchall()
    ids = [r[0] for r in rows]
    return ids[:limit] if limit else ids


# ---------------------------------------------------------------- 迁移
def ensure_migrated(con) -> int:
    """把旧的 enrich_cache.json 迁进表里，迁完改名留档。"""
    p = os.path.join(db.DATA_DIR, "enrich_cache.json")
    if not os.path.exists(p):
        return 0
    n = 0
    try:
        with open(p, encoding="utf-8") as f:
            old = json.load(f)
        for code, v in (old or {}).items():
            code = norm(code)
            if not code or not isinstance(v, dict):
                continue
            if con.execute("SELECT 1 FROM code_cache WHERE code=?", (code,)).fetchone():
                continue
            put(con, code, v, source=v.get("source") or "javcode", manual=False)
            n += 1
        con.commit()
    except Exception:  # noqa: BLE001  迁移失败不影响主流程
        return n
    try:
        os.replace(p, p + ".migrated")
    except OSError:
        pass
    return n
