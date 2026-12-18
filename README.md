# ai-workspace-rescuer

> 你的 AI 软件删掉对话之后，磁盘上留下了什么？扫给你看，认得出标题，敢放心删。

**English | 中文**

---

## English

Local AI desktop apps (ChatGPT-like clients, coding agents, office assistants) create a **workspace folder for every conversation**. When you delete the chat inside the app, the folder usually stays behind — named `2026-12-18-16-15-59`, impossible to recognize, silently eating gigabytes.

**ai-workspace-rescuer** is a zero-dependency local web tool that:

- 🔍 **Scans** the known workspace/storage locations of popular AI apps (WorkBuddy, Doubao PC, Baidu DuMate, Qwen Office, DSH — custom directories supported), and reconstructs a human-readable **task title** for every folder by reading the app's own session databases (SQLite, zstd JSONL), markdown notes, or characteristic files.
- 🧭 **Classifies** every directory: active task / deleted-chat residue / unregistered orphan / user-owned project.
- 🧹 **Caches physical exam**: inventories ~460 cache/derived-data locations across the supported apps, grades each one *safe / caution / never-touch* and explains **what actually breaks** if you clear it.
- 🔗 **Associates caches with tasks**: a cache whose task is gone is pure residue (👻). A cache whose task lives on is flagged *never touch*.
- 🛡 **Protects you from yourself**: directories outside the software's managed roots (your real projects!) are locked by default — batch delete always skips them, single delete needs explicit per-item unlock. Everything goes to the **Windows Recycle Bin**, never `rm -rf`.

Everything runs locally on `127.0.0.1`. No telemetry, no cloud, no third-party Python dependencies (standard library only; `zstandard` optionally improves one app's title extraction).

### Quick start (Windows)

```bat
git clone https://github.com/<you>/ai-workspace-rescuer.git
cd ai-workspace-rescuer
start.bat          # or: python server.py 8766
```

Open http://127.0.0.1:8766 — click **⚡ 一键扫描任务**, then **🧹 缓存体检**.

### Safety model

| Layer | What it does |
|---|---|
| Recycle Bin API | Deletes call `SHFileOperationW(FOF_ALLOWUNDO)` — recoverable |
| Managed-roots whitelist | Any path outside `<User>/WorkBuddy`, `<User>/.qianfan`, … is "external" |
| External lock | External items can't be batch-deleted at all; single-delete requires unlock + second confirm |
| Cache grading | `never`-grade caches (chat attachments, plugin stores) are rejected by the API even if you craft the request yourself |
| Selection mirror | `/api/selection` exports what you checked, for scripted review |

### Adding support for your AI app

Two files, ~30 minutes:

1. `scanner.py` → add `scan_<app>(report)` that yields `Task` dicts (see `scan_doubao` for the simplest example), register it in `APP_NAMES` / `SOURCES` / `MANAGED_ROOTS`.
2. `scanner.py::scan_caches()` → add the app's cache paths with `add(app, label, path, level, note)`.

PRs welcome for: other OSes (macOS/Linux paths), more Chinese AI desktop clients, and title extractors for new storage formats.

---

## 中文

### 它解决什么问题

本地 AI 桌面软件（豆包、百度搭子、千问办公、WorkBuddy、DSH……）**每个对话都会在磁盘上建一个工作目录**。你在软件里删掉对话，目录通常不会跟着删——剩下一堆日期命名的文件夹，认不出、不敢删、越积越多。等终于下决心批量清理时，又可能把 AI 恰好借用过的**你自己的真实项目**（几个 GB、没备份）一起送走。

本工具把这条路走通：**扫出来 → 认出标题 → 分类标注 → 缓存与任务关联 → 分级保护删除（系统回收站兜底）**。

### 功能一览

- **一键扫描**五个内置来源 + 任意自定义目录，从会话数据库（SQLite / zstd JSONL）、Markdown、特征文件名反推任务标题
- 状态分类：进行中 / 已删对话·残留 / 未登记残留 / 用户自有项目（🛡️ 自动保护）
- **缓存体检**：约 40 类 × 5 款软件的缓存点位，`✅可安全清理 / ⚠️谨慎 / ⛔别碰` 三级 + 每行「清理后果」说明
- **缓存↔任务关联**：任务已删除 → 缓存自动标 👻 残留（实测可白捡 0.5~5GB）；任务还活着 → 缓存标 ⛔ 防误删
- 勾选实时算体积；批量删除自动跳过保护目录；二次确认走自绘弹窗（内置 Webview 兼容）
- 备份（复制）、回收区（移动）、彻底删除（**送系统回收站**）三种处置方式

### 运行

```bash
# Windows, Python ≥ 3.10，零第三方依赖
python server.py 8766
# 浏览器打开 http://127.0.0.1:8766
```

可选：`pip install zstandard` 让 DSH 的会话标题也能解析。

### 为什么可信

- 代码量小（~2000 行），全本地运行，无任何网络请求
- 删除全部经 Windows 回收站 API，可还原
- 软件工作区之外的目录默认锁定（这是被一次真实的误删险情教出来的设计，见 `MANAGED_ROOTS`）
- ⛔ 级缓存在**服务端**硬拒绝，绕过前端也没用

### FAQ

**Q: 支持 macOS / Linux 吗？**
A: 目前路径规则只覆盖 Windows。欢迎 PR（`scanner.py` 里的 `HOME/LOCAL/ROAMING` 三个入口 + 各 app 的 `scan_*` 函数）。

**Q: 为什么有的任务没有标题？**
A: 标题来自对话数据库或目录内容。豆包 PC 不本地存对话文本，只能猜；数据库被清空过的历史会话也无法还原。

**Q: 删除会出性能问题吗？**
A: 批量删除合并为**单次**回收站 API 调用（10 个目录约 4s → 数百 ms），并写 `delete-perf.log` 可自查耗时分布。

### License

MIT
