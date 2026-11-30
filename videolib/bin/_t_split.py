import sys, sqlite3
sys.path.insert(0, ".")
from core.codecache import split_title

c = sqlite3.connect("data/library.db")
c.row_factory = sqlite3.Row
rows = c.execute("SELECT code,title,actresses FROM code_cache "
                 "WHERE COALESCE(title,'')<>'' AND manual=0").fetchall()
print("样本", len(rows))
for r in rows:
    actors = [x for x in (r["actresses"] or "").replace("|", "/").split("/") if x.strip()]
    t, s = split_title(r["code"], r["title"], actors)
    print("=" * 70)
    print("code   ", r["code"])
    print("原     ", r["title"][:120])
    print("标题   ", t)
    print("摘要   ", (s[:100] + "…") if len(s) > 100 else (s or "(空)"))

print("\n" + "=" * 70)
print("边界用例")
for code, title, act in [
    ("SSIS-001", "SSIS-001 中文字幕 4K", []),
    ("ABP-123", "ABP-123 - 短标题", []),
    ("X-1", "完全无关的标题", []),
    ("Y-2", "", []),
]:
    print(code, "->", split_title(code, title, act))
