# 本地视频库工具集

一套跑在自己电脑上的本地视频库管理工具，纯 Python 标准库 + 原生 JS，**不需要 npm、不需要数据库服务、数据不出本机**。

```bash
git clone https://github.com/mvphjx/local-video-lib.git
cd local-video-lib/videolib
双击 启动.bat          # 或 python server.py
# 浏览器打开 http://127.0.0.1:8770
```

首次使用：左下「+ 添加文件夹」填一个绝对路径 → 点右上「扫描」→ 开始浏览。

---

## 仓库里有什么

| 目录 | 说明 |
|---|---|
| [`videolib/`](videolib/README.md) | **主项目**。扫描本地视频 → 抽参数/缩略图入库 → 浏览器里卡片、表格、看板三视图浏览统计，可补全厂牌/演员/海报，支持离线生成中日双语字幕 |
| [`javcode/`](javcode/README.md) | 小工具。批量查询番号对应的演员信息，多源抓取 + 本地缓存，可回填 CSV |
| `requirements-optional.txt` | 只有字幕功能需要的第三方包 |
| `.github/workflows/ci.yml` | 语法检查 + CLI 冒烟（Windows / Python 3.10 & 3.12） |

## videolib 能做什么

- **增量扫描**：按 `(路径, 大小, mtime)` 判定，第二次扫描秒级跳过；只清理库里的失效记录，**原文件永不移动、不改名、不删除**
- **技术参数**：mp4/mov/m4v 直接解析 ISO-BMFF 容器（不启进程，比 ffprobe 快约 20 倍），mkv/avi/ts 走 ffmpeg
- **缩略图**：ffmpeg 取 25% 处一帧，480px JPEG，按路径哈希缓存
- **番号解析**：`ABF-306`、`259LUXU-1856`、`FC2-PPV-1234567`、`SSIS-001-C`，自动识别分段 `_2/_3` 与版本标记
- **分类标签**：从目录名与文件名推断类型、语区、是否合集/中文字幕/无码/4K
- **去重归组**：同番号多文件归为「同系列」，详情页可互相跳转
- **富化**：厂牌、演员、海报，多来源按优先级链式命中，结果落本地缓存，可人工编辑且永不被自动结果覆盖
- **统计**：容量/分辨率/编码/演员/厂牌/时长分布/体积-时长散点/入库趋势/完整度
- **中文字幕**：本地语音识别 + 本地翻译，全程离线，输出中日双语 SRT

完整能力与边界见 [`videolib/README.md`](videolib/README.md)。

## 环境要求

- **Python 3.10+**（只用标准库，无需 `pip install`）
- **Windows**（启动脚本是 `.bat`；核心逻辑跨平台，Linux/macOS 可直接 `python server.py`）
- **ffmpeg**（可选）：mp4/mov/m4v 不需要；其它容器缺了也能跑，只是没时长和缩略图

ffmpeg 查找顺序：`VLIB_FFMPEG` 环境变量 → `videolib/bin/ffmpeg.exe` → FormatFactory 内置 → `PATH`。

> `videolib/bin/` 默认是空的，仓库不携带二进制。想彻底独立，把[官方静态包](https://www.gyan.dev/ffmpeg/builds/)的 `ffmpeg.exe` 放进去即可。

## 配置

没有配置文件，全部走环境变量：

| 变量 | 默认 | 作用 |
|---|---|---|
| `VLIB_FFMPEG` | 自动查找 | 指定 ffmpeg 可执行文件 |
| `VLIB_OFFLINE` | 未设置 | 设为 `1` 完全离线，不联网补全 |
| `VLIB_PYTHON` | 自动查找 | 启动脚本使用的 Python 解释器 |
| `VLIB_CHECK_CSV` | `videolib/data/演员核对.csv` | 可选的「番号 → 厂牌/演员」核对表 |
| `HF_ENDPOINT` | `https://hf-mirror.com` | 字幕模型的下载源 |
| `JAVCODE_CACHE` | `.cache/javcode_cache.json` | javcode 的查询缓存位置 |

端口用 `python server.py --port 8770` 或 `python cli.py serve --port 8770` 指定。

## 数据与隐私

- 索引库、缩略图、字幕、模型全部落在 `videolib/data/` 和 `videolib/models/`，这两个目录已在 `.gitignore` 中，**不会进仓库**
- 库是单文件 SQLite，换机器直接拷 `data/` 就能带着走（含所有打分、喜欢、人工修正）
- 所有网络请求只在「联网补全」和「下载模型」时发生，其余本地完成；`VLIB_OFFLINE=1` 可彻底关掉

## 文档

`videolib/` 下三份随代码维护的文档：

| 文档 | 内容 |
|---|---|
| `方案.md` | 架构、数据模型、关键取舍、实施状态 |
| `更新.md` | 按时间倒序的更新记录（网页顶栏「更新」直接读它） |
| `过程.md` | 阶段时间线、踩坑、验证结果、遗留问题 |

## 许可

[MIT](LICENSE)。`javcode` 只抓取公开可访问的页面，请自行控制频率并遵守目标站点的使用条款；仓库不包含任何媒体文件。
