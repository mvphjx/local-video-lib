# javcode — 番号查女优的小工具

纯标准库，无需 pip 安装。

```bash
python javcode.py --code ABF-306                # 单条查询
python javcode.py --code stars-678 --json       # JSON 输出
python javcode.py --csv ../../番号汇总.csv --out ../../演员核对.csv
python javcode.py --csv ../../番号汇总.csv --offline   # 只用 seed/缓存
python javcode.py --code ABF-306 --dump raw.html       # 存原始 HTML 排查
```

## 文件

| 文件 | 作用 |
|---|---|
| `javcode.py` | 主程序：番号规范化 → 多源抓取 → 缓存 → CSV |
| `seed.txt` | 已人工核对的番号\|女优，离线也能查（`#` 开头为注释） |
| `decorate.py` | 给 `番号汇总.csv` 补「文件名中的演员」列 |
| `../../.cache/javcode_cache.json` | 联网查询结果缓存，自动生成（`JAVCODE_CACHE` 可改位置） |

## 数据源与顺序

1. `javfacts.com/en/videos/{content_id}` — 页面小，含 Cast
2. `seesaawiki.jp/av_name/d/{番号，- 写作 %2d}` — 素人系最全
3. `javdb.com/search?q={番号}&f=all` — 兜底

`content_id` 规则：前缀小写 + 序号补零到 5 位；SOD 系额外尝试 `1` 前缀（`1stars00678`）；
后缀 `-UC/-C/_CH/_FHD` 会被丢弃。

查询顺序：人工核对过的 `seed.txt` → 本地缓存 → 联网三源。命中即写缓存，7 天内不再重查。

## 注意

工具需要能直连外网。若在受限网络里跑，会看到
`SSL handshake timed out` / `HTTP 403` / `Tunnel connection failed: 502`，
这属于网络限制，不是代码问题 —— 换网络，或浏览器手动核对后写进 `seed.txt`，
后续用 `--offline` 就能跑。
