# -*- coding: utf-8 -*-
"""扫描引擎：从 WorkBuddy / 千问办公 / 百度搭子(DuMate) / DSH / 豆包PC 及自定义目录中提取任务。

统一输出 Task 字典：
  id, app, title, title_src, path, exists, status, created, updated,
  files, size, notes
status:
  active            会话存在，目录存在
  deleted_residual  对话已删除，但磁盘残留（重点清理对象）
  orphan            目录存在但库里找不到对应会话（未登记残留）
  archived          已归档
"""
import sys
import hashlib
import json
import os
import re
import sqlite3
import functools
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

try:
    import zstandard  # DSH 会话为 .zstd 压缩
    HAS_ZSTD = True
except ImportError:
    HAS_ZSTD = False

HOME = Path.home()
LOCAL = os.environ.get("LOCALAPPDATA", str(HOME / "AppData/Local"))
ROAMING = os.environ.get("APPDATA", str(HOME / "AppData/Roaming"))

APPS = ["workbuddy", "qwenwork", "dumate", "dsh", "doubao", "custom"]
APP_NAMES = {
    "workbuddy": "WorkBuddy",
    "qwenwork": "千问办公",
    "dumate": "百度搭子",
    "dsh": "DSH",
    "doubao": "豆包PC",
    "custom": "自定义目录",
}


def _tid(app, path):
    return hashlib.sha1(f"{app}|{os.path.normcase(path)}".encode()).hexdigest()[:16]


def _ts(v, unit="ms"):
    """时间戳转秒。"""
    if v is None:
        return None
    try:
        v = float(v)
        if unit == "ms" or v > 1e11:
            v /= 1000.0
        return v
    except (TypeError, ValueError):
        return None


def _norm(p):
    if not p:
        return ""
    p = str(p).strip().strip('"')
    p = p.replace("/", "\\")
    return p


def _dir_stats(path, max_files=50000):
    """目录体积/文件数，容错。"""
    total = 0
    count = 0
    stack = [path]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            total += e.stat(follow_symlinks=False).st_size
                            count += 1
                            if count >= max_files:
                                return total, count
                    except OSError:
                        continue
        except OSError:
            continue
    return total, count


def _ro_conn(p):
    return sqlite3.connect(f"file:{Path(p).as_posix()}?mode=ro", uri=True, timeout=5)


# ---------------------------------------------------------------- 标题启发式
_MD = re.compile(r"^#{1,3}\s+(.+)$", re.M)
_HTML_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)


def guess_title_from_dir(path, mtime=None):
    """从任务目录内容猜标题：md 一级标题 / html <title> / 特征文件名。"""
    p = Path(path)
    try:
        entries = [e for e in p.iterdir() if not e.name.startswith(".")]
    except OSError:
        return None, "none"
    files = [e for e in entries if e.is_file()]
    files.sort(key=lambda e: e.stat().st_mtime, reverse=True)
    for f in files[:8]:
        suf = f.suffix.lower()
        try:
            if suf == ".md":
                head = f.read_text(encoding="utf-8", errors="ignore")[:4000]
                m = _MD.search(head)
                if m:
                    return m.group(1).strip()[:60], "md"
            elif suf in (".html", ".htm"):
                head = f.read_text(encoding="utf-8", errors="ignore")[:20000]
                m = _HTML_TITLE.search(head)
                if m:
                    t = re.sub(r"\s+", " ", m.group(1)).strip()
                    if t:
                        return t[:60], "html"
        except OSError:
            continue
    for f in files:
        if f.suffix.lower() in (".md", ".html", ".docx", ".xlsx", ".pptx", ".pdf", ".py", ".zip"):
            return f.stem[:60], "file"
    dirs = [e for e in entries if e.is_dir()]
    if dirs:
        dirs.sort(key=lambda e: e.stat().st_mtime, reverse=True)
        return dirs[0].name[:60], "subdir"
    return None, "none"


# ---------------------------------------------------------------- 用户目录保护
# 各软件"自家管理"的工作区根：任务目录落在这些根下 → 视为软件产物，可清理；
# 落在这些根之外（如 D:\dev\我的项目）→ 极可能是用户自有项目，危险！标 external 保护。
# 注意：很多用户会把软件工作区挪到其他盘（如 E:\WorkBuddy），这里自动扫描所有盘根目录，
# 并允许通过 config.json 的 managed_roots_extra 手工追加自家根。
MANAGED_ROOTS = {
    "workbuddy": [str(HOME / "WorkBuddy"), str(HOME / ".workbuddy")],
    "qwenwork": [str(HOME / ".qwenworkcn"),
                 str(Path(ROAMING) / "QwenWorkCN" / "workspace")],
    "dumate": [str(HOME / ".qianfan"), str(HOME / ".dumate")],
    "dsh": [str(HOME / ".dsh"), str(HOME / "Documents" / "deepseek-harness")],
    "doubao": [str(HOME / "Doubao")],
    "custom": [],
}

# 各软件常见的"盘根工作区"文件夹名（用户自行迁移工作区时的探测线索）
_DRIVE_ROOT_NAMES = {
    "workbuddy": ["WorkBuddy"],
    "qwenwork": ["qwenwork", "QwenWork"],
    "dumate": ["dumate", "Dumate"],
}


@functools.lru_cache(maxsize=1)
def _drive_roots():
    """扫描所有盘符根目录下的已知工作区文件夹（如 E:\\WorkBuddy），自动纳入自家根。"""
    out = {}
    if not sys.platform.startswith("win"):
        return out
    for d in "DEFGHIJKLMNOP":
        try:
            if not os.path.isdir(d + ":\\"):
                continue
        except OSError:
            continue
        for app, names in _DRIVE_ROOT_NAMES.items():
            for n in names:
                p = f"{d}:\\{n}"
                if os.path.isdir(p):
                    out.setdefault(app, []).append(p)
    return out


# server 启动/扫描时从 config.json 注入：{"workbuddy": ["D:\\WorkBuddy"], ...}
EXTRA_ROOTS = {}


def all_managed_roots(app):
    roots = list(MANAGED_ROOTS.get(app, []))
    roots += _drive_roots().get(app, [])
    roots += EXTRA_ROOTS.get(app, [])
    return roots


def is_external(app, path):
    """判断任务路径是否在软件自家管理目录之外（= 疑似用户自有项目）。"""
    if app == "custom":
        return True  # 用户主动指定的目录本来就默认要提醒
    p = os.path.normcase(_norm(path))
    for root in all_managed_roots(app):
        r = os.path.normcase(root)
        if p == r or p.startswith(r.rstrip("\\") + "\\"):
            return False
    return True


# ---------------------------------------------------------------- WorkBuddy
def scan_workbuddy(report):
    db = Path(ROAMING).parent.parent / ".workbuddy" / "workbuddy.db"
    if not db.exists():
        db = HOME / ".workbuddy" / "workbuddy.db"
    if not db.exists():
        return [], ["未找到 WorkBuddy 数据库"]
    tasks, notes = [], []
    try:
        conn = _ro_conn(db)
        rows = conn.execute(
            "select cwd, title, custom_title, created_at, updated_at, deleted_at from sessions "
            "where cwd is not null and cwd != ''"
        ).fetchall()
        conn.close()
    except sqlite3.Error as e:
        return [], [f"WorkBuddy 数据库读取失败: {e}"]

    known_paths = set()
    for cwd, title, ctitle, c, u, d in rows:
        cwd = _norm(cwd)
        if not cwd:
            continue
        known_paths.add(os.path.normcase(cwd))
        exists = os.path.isdir(cwd)
        t = (ctitle or title)
        if d:
            status = "deleted_residual" if exists else "gone"
        else:
            status = "active" if exists else "archived"
        if status == "gone":
            continue
        tasks.append({
            "id": _tid("workbuddy", cwd), "app": "workbuddy",
            "title": t or "", "title_src": "db" if t else "none",
            "path": cwd, "exists": exists, "status": status,
            "created": _ts(c), "updated": _ts(u),
            "notes": "对话已删除" if d else "",
        })
    # 孤儿目录：扫描已知工作区根下、但不在库里的日期目录
    roots = set()
    for tp in known_paths:
        parent = os.path.dirname(tp.rstrip("\\"))
        if parent:
            roots.add(parent)
    for root in roots:
        try:
            for e in os.scandir(root):
                if not e.is_dir(follow_symlinks=False):
                    continue
                if os.path.normcase(e.path) in known_paths:
                    continue
                # 只收编"像任务目录"的（日期/时间命名或含产物文件）
                if re.match(r"^\d{4}-\d{2}-\d{2}", e.name) or re.match(r"^[\d-]{10,}$", e.name):
                    tasks.append({
                        "id": _tid("workbuddy", e.path), "app": "workbuddy",
                        "title": "", "title_src": "none",
                        "path": e.path, "exists": True, "status": "orphan",
                        "created": e.stat().st_ctime, "updated": e.stat().st_mtime,
                        "notes": "不在会话库中的残留目录",
                    })
        except OSError:
            continue
    notes.append(f"共匹配 {len(rows)} 条会话记录")
    return tasks, notes


# ---------------------------------------------------------------- 千问办公
def scan_qwenwork(report):
    db = Path(ROAMING) / "QwenWorkCN" / "data" / "agents.db"
    if not db.exists():
        return [], ["未找到 千问办公 数据库"]
    tasks, notes = [], []
    try:
        conn = _ro_conn(db)
        cols = [c[1] for c in conn.execute("pragma table_info(chats)")]
        sel = ["name", "worktree_path", "created_at", "updated_at"]
        for extra in ("archived_at", "deleted_at", "output_directory"):
            if extra in cols:
                sel.append(extra)
        rows = conn.execute(f"select {', '.join(sel)} from chats").fetchall()
        conn.close()
    except sqlite3.Error as e:
        return [], [f"千问办公数据库读取失败: {e}"]
    known = set()
    for r in rows:
        name, wtp, c, u = r[0], r[1], r[2], r[3]
        arch = r[4] if len(r) > 4 else None
        dele = r[5] if len(r) > 5 else None
        outdir = r[6] if len(r) > 6 else None
        path = _norm(wtp or outdir)
        if not path:
            continue
        known.add(os.path.normcase(path))
        exists = os.path.isdir(path)
        if dele or arch:
            status = "deleted_residual" if (dele and exists) else "archived"
        else:
            status = "active" if exists else "archived"
        tasks.append({
            "id": _tid("qwenwork", path), "app": "qwenwork",
            "title": name or "", "title_src": "db" if name else "none",
            "path": path, "exists": exists, "status": status,
            "created": _ts(c), "updated": _ts(u),
            "notes": "已归档" if (arch and not dele) else "",
        })
    # 已知根下的孤儿日期目录
    roots = {os.path.dirname(p.rstrip("\\")) for p in known}
    for root in roots:
        if not os.path.isdir(root):
            continue
        try:
            for e in os.scandir(root):
                if not e.is_dir(follow_symlinks=False):
                    continue
                if os.path.normcase(e.path) in known:
                    continue
                if re.match(r"^\d{4}-\d{2}-\d{2}$", e.name):
                    # 千问是 日期/随机id 两级，收编第二级
                    for sub in os.scandir(e.path):
                        if sub.is_dir(follow_symlinks=False) and os.path.normcase(sub.path) not in known:
                            tasks.append({
                                "id": _tid("qwenwork", sub.path), "app": "qwenwork",
                                "title": "", "title_src": "none",
                                "path": sub.path, "exists": True, "status": "orphan",
                                "created": sub.stat().st_ctime, "updated": sub.stat().st_mtime,
                                "notes": "不在会话库中的残留目录",
                            })
        except OSError:
            continue
    notes.append(f"共匹配 {len(rows)} 条会话记录")
    return tasks, notes


# ---------------------------------------------------------------- 百度搭子 DuMate
def scan_dumate(report):
    base = Path(ROAMING) / "qianfan-desktop-app" / "qianfan_desk_xdg"
    if not base.exists():
        return [], ["未找到 百度搭子 数据目录"]
    tasks, notes = [], []
    known = set()
    for udir in sorted(base.iterdir()):
        if not udir.is_dir():
            continue
        db = udir / "data" / "opencode" / "opencode.db"
        if not db.exists():
            continue
        try:
            conn = _ro_conn(db)
            rows = conn.execute(
                "select title, directory, time_created, time_updated, time_deleted from session"
            ).fetchall()
            conn.close()
        except sqlite3.Error as e:
            notes.append(f"搭子数据库读取失败({udir.name[:8]}): {e}")
            continue
        for title, directory, c, u, d in rows:
            path = _norm(directory)
            if not path:
                continue
            known.add(os.path.normcase(path))
            exists = os.path.isdir(path)
            if d:
                status = "deleted_residual" if exists else "gone"
            else:
                status = "active" if exists else "archived"
            if status == "gone":
                continue
            tasks.append({
                "id": _tid("dumate", path), "app": "dumate",
                "title": title or "", "title_src": "db" if title else "none",
                "path": path, "exists": exists, "status": status,
                "created": _ts(c), "updated": _ts(u),
                "notes": "对话已删除" if d else "",
            })
    # 回收站注册表
    reg = HOME / ".dumate" / "trash" / "registry.json"
    if reg.exists():
        try:
            data = json.loads(reg.read_text(encoding="utf-8"))
            for w in data.get("workspaces", []):
                path = _norm(w.get("path"))
                if path and os.path.isdir(path) and os.path.normcase(path) not in known:
                    known.add(os.path.normcase(path))
                    tasks.append({
                        "id": _tid("dumate", path), "app": "dumate",
                        "title": "", "title_src": "none",
                        "path": path, "exists": True, "status": "deleted_residual",
                        "created": None, "updated": _ts(w.get("usedAt")),
                        "notes": "搭子回收站登记的残留目录",
                    })
        except (OSError, json.JSONDecodeError):
            pass
    # workspace/sessions 下的 new-chat 孤儿目录
    ws = HOME / ".qianfan" / "workspace" / "sessions"
    if ws.is_dir():
        for udir in sorted(ws.iterdir()):
            if not udir.is_dir():
                continue
            for dday in sorted(udir.iterdir()):
                if not (dday.is_dir() and re.match(r"^\d{4}-\d{2}-\d{2}$", dday.name)):
                    continue
                for chat in dday.iterdir():
                    np = os.path.normcase(str(chat))
                    if chat.is_dir(follow_symlinks=False) and np not in known:
                        known.add(np)
                        tasks.append({
                            "id": _tid("dumate", str(chat)), "app": "dumate",
                            "title": "", "title_src": "none",
                            "path": _norm(chat), "exists": True, "status": "orphan",
                            "created": chat.stat().st_ctime, "updated": chat.stat().st_mtime,
                            "notes": "搭子工作区未登记的 new-chat 目录",
                        })
    notes.append(f"搭子会话记录扫描完成，残留/孤儿 {sum(1 for t in tasks if t['status'] in ('deleted_residual', 'orphan'))} 条")
    return tasks, notes


# ---------------------------------------------------------------- DSH
def _dsh_title_from_jsonl(zstd_path):
    """从 session.v4.jsonl.zstd 提取 title 与 cwd/时间。"""
    if not HAS_ZSTD:
        return {}
    try:
        raw = open(zstd_path, "rb").read()
        with zstandard.ZstdDecompressor().stream_reader(__import__("io").BytesIO(raw)) as r:
            text = r.read().decode("utf-8", errors="replace")
    except Exception:
        return {}
    info = {}
    title = None
    for line in text.splitlines():
        if '"type":"session"' in line or '"type": "session"' in line:
            try:
                o = json.loads(line)
                info["cwd"] = _norm(o.get("cwd"))
                info["created"] = _ts(o.get("createdAt"))
            except json.JSONDecodeError:
                pass
        elif '"type":"session/title"' in line or '"type": "session/title"' in line:
            try:
                o = json.loads(line)
                t = (o.get("data") or {}).get("title")
                if t:
                    title = t
                    info["updated"] = _ts(o.get("time"))
            except json.JSONDecodeError:
                pass
    if not title:
        # 兜底：第一条 user/message 的文本前 40 字
        for line in text.splitlines():
            if '"type":"user/message"' in line:
                try:
                    o = json.loads(line)
                    for c in (o.get("data") or {}).get("content", []):
                        tx = (c.get("text") or "").strip()
                        if tx and not tx.startswith("<system"):
                            title = tx[:40].replace("\n", " ")
                            break
                except json.JSONDecodeError:
                    pass
                if title:
                    break
    info["title"] = title
    return info


def scan_dsh(report):
    root = HOME / ".dsh" / "sessions"
    if not root.is_dir():
        return [], ["未找到 DSH 会话目录"]
    tasks, notes = [], []
    if not HAS_ZSTD:
        notes.append("⚠ 未安装 zstandard，DSH 会话标题无法解析（pip install zstandard）")
    for wsdir in sorted(root.iterdir()):
        if not wsdir.is_dir():
            continue
        for sess in sorted(wsdir.iterdir()):
            if not sess.is_dir():
                continue
            zf = sess / "session.v4.jsonl.zstd"
            if not zf.exists():
                continue
            info = _dsh_title_from_jsonl(zf)
            cwd = info.get("cwd") or ""
            tasks.append({
                "id": _tid("dsh", str(sess)), "app": "dsh",
                "title": info.get("title") or "", "title_src": "jsonl" if info.get("title") else "none",
                "path": str(sess), "exists": True,
                "status": "active",  # DSH 无删除标记，目录即历史
                "created": info.get("created") or zf.stat().st_ctime,
                "updated": info.get("updated") or zf.stat().st_mtime,
                "notes": f"工作区: {cwd}" if cwd else "",
            })
    # DSH 任务产物工作区
    wsroot = HOME / "Documents" / "deepseek-harness"
    if wsroot.is_dir():
        for e in sorted(wsroot.iterdir()):
            if e.is_dir(follow_symlinks=False):
                tasks.append({
                    "id": _tid("dsh-ws", str(e)), "app": "dsh",
                    "title": e.name, "title_src": "dir",
                    "path": _norm(e), "exists": True, "status": "active",
                    "created": e.stat().st_ctime, "updated": e.stat().st_mtime,
                    "notes": "DSH 工作区（会话产物）",
                })
    notes.append(f"DSH 会话 {len(tasks)} 个")
    return tasks, notes


# ---------------------------------------------------------------- 豆包 PC
def scan_doubao(report):
    root = HOME / "Doubao" / "chats"
    if not root.is_dir():
        return [], ["未找到 豆包 本地聊天目录（C:\\Users\\<你>\\Doubao\\chats）"]
    tasks, notes = [], []
    for dday in sorted(root.iterdir()):
        if not (dday.is_dir() and re.match(r"^\d{4}-\d{2}-\d{2}$", dday.name)):
            continue
        for chat in sorted(dday.iterdir()):
            if not chat.is_dir(follow_symlinks=False):
                continue
            title, src = guess_title_from_dir(str(chat))
            generic = not title or re.match(r"^new-chat(-\d+)?$", title, re.I)
            tasks.append({
                "id": _tid("doubao", str(chat)), "app": "doubao",
                "title": "" if generic else title,
                "title_src": "none" if generic else src,
                "path": _norm(chat), "exists": True, "status": "active",
                "created": chat.stat().st_ctime, "updated": chat.stat().st_mtime,
                "notes": "豆包标题存于云端，此处为本地目录+启发式标题" if generic else "",
            })
    notes.append(f"豆包任务目录 {len(tasks)} 个")
    return tasks, notes


# ---------------------------------------------------------------- 自定义目录
def scan_custom(dirs, report):
    tasks, notes = [], []
    for d in dirs:
        d = _norm(d)
        if not d or not os.path.isdir(d):
            notes.append(f"自定义目录不存在: {d}")
            continue
        entries = []
        try:
            entries = [e for e in os.scandir(d) if e.is_dir(follow_symlinks=False)
                       and not e.name.startswith((".", "$"))]
        except OSError as e:
            notes.append(f"无法读取 {d}: {e}")
            continue
        if not entries:
            title, src = guess_title_from_dir(d)
            tasks.append({
                "id": _tid("custom", d), "app": "custom",
                "title": title or Path(d).name, "title_src": src or "dir",
                "path": d, "exists": True, "status": "active",
                "created": os.path.getctime(d), "updated": os.path.getmtime(d),
                "notes": "整目录作为一个任务",
            })
            continue
        for e in sorted(entries, key=lambda x: x.path):
            title, src = guess_title_from_dir(e.path)
            tasks.append({
                "id": _tid("custom", e.path), "app": "custom",
                "title": title or e.name, "title_src": src or "dir",
                "path": _norm(e.path), "exists": True, "status": "active",
                "created": e.stat().st_ctime, "updated": e.stat().st_mtime,
                "notes": f"来自自定义目录: {d}",
            })
    return tasks, notes


# ---------------------------------------------------------------- 缓存体检
def scan_caches(report=None):
    """扫描五款 AI 软件的缓存/派生数据。
    level: safe=可安全清理(自动重生成/纯残留) caution=谨慎(有代价可恢复) never=别碰(删了丢功能/数据)
    orphan: True = 对应任务/会话已删除，这是纯缓存残留
    """
    def rep(m):
        if report:
            report(m)

    items = []

    def add(app, label, path, level, note=""):
        p = str(path)
        if not p or not os.path.exists(p):
            return
        size, files = _dir_stats(p)
        items.append({
            "id": hashlib.sha1((app + os.path.normcase(p)).encode()).hexdigest()[:12],
            "app": app, "label": label, "path": p, "size": size, "files": files,
            "level": level, "orphan": False, "note": note,
            "mtime": os.path.getmtime(p),
        })

    # ---------------- WorkBuddy
    wb = HOME / ".workbuddy"
    if wb.is_dir():
        rep("体检 WorkBuddy 缓存 …")
        add("workbuddy", "运行日志", wb / "logs", "safe", "排障用，可随时删")
        add("workbuddy", "工具缓存", wb / "cache", "safe")
        add("workbuddy", "编辑器静态缓存", wb / "editor-sdk-static-cache", "safe", "下次打开自动重建")
        add("workbuddy", "文件修改历史", wb / "file-history", "caution", "历史对比/回溯依赖它，删后看不了旧版")
        add("workbuddy", "对话图片与附件", wb / "blobs", "never", "历史会话里的图片/文件都存这里，删了图裂")
        add("workbuddy", "已安装插件", wb / "plugins", "never", "删了需重新安装")
        add("workbuddy", "内置二进制/运行时", wb / "binaries", "never")
        # Temp 更新残留
        temp = Path(LOCAL) / "Temp"
        if temp.is_dir():
            try:
                for e in os.scandir(temp):
                    n = e.name.lower()
                    if n.startswith("workbuddy-update") or n.startswith("workbuddy-host-cli") or n.startswith("workbuddy-product-spill"):
                        add("workbuddy", f"临时残留 · {e.name[:44]}", e.path, "safe", "升级/会话临时目录，纯垃圾")
            except OSError:
                pass
        # projects 会话索引：任务目录已删 → 孤儿缓存
        proj = wb / "projects"
        db = wb / "workbuddy.db"
        if proj.is_dir() and db.exists():
            cwd_map = {}
            try:
                conn = _ro_conn(db)
                rows = conn.execute("select cwd, title, custom_title from sessions where cwd is not null").fetchall()
                conn.close()
                for cwd, title, ct in rows:
                    k = re.sub(r"[:/\\]+", "-", _norm(cwd))
                    cwd_map[k.lower()] = (_norm(cwd), ct or title or "")
            except sqlite3.Error:
                cwd_map = {}
            try:
                for e in os.scandir(proj):
                    if not e.is_dir(follow_symlinks=False):
                        continue
                    info = cwd_map.get(e.name.lower())
                    size, files = _dir_stats(e.path)
                    if info is None:
                        # 库里完全没有的索引目录
                        items.append({"id": hashlib.sha1(("wbp" + e.name).encode()).hexdigest()[:12],
                                      "app": "workbuddy", "label": f"会话索引 · {e.name[:40]}",
                                      "path": e.path, "size": size, "files": files,
                                      "level": "caution", "orphan": True,
                                      "task_path": "", "task_title": "",
                                      "note": "会话库中已无记录，疑似删剩索引", "mtime": e.stat().st_mtime})
                        continue
                    cwd, title = info
                    gone = not os.path.isdir(cwd)
                    items.append({"id": hashlib.sha1(("wbp" + e.name).encode()).hexdigest()[:12],
                                  "app": "workbuddy", "label": f"会话索引 · {(title or Path(cwd).name)[:36]}",
                                  "path": e.path, "size": size, "files": files,
                                  "level": "safe" if gone else "never",
                                  "orphan": gone,
                                  "task_path": cwd, "task_title": title,
                                  "note": "任务目录已删除，索引属纯残留" if gone else "会话还在，删后该历史会话可能无法打开",
                                  "mtime": e.stat().st_mtime})
            except OSError:
                pass

    # ---------------- 千问办公
    qw = Path(ROAMING) / "QwenWorkCN"
    if qw.is_dir():
        rep("体检 千问办公 缓存 …")
        add("qwenwork", "Electron缓存", qw / "Cache", "safe")
        add("qwenwork", "代码缓存", qw / "Code Cache", "safe")
        add("qwenwork", "运行日志", qw / "logs", "safe")
    qwd = HOME / ".qwenworkcn"
    if qwd.is_dir():
        add("qwenwork", "程序缓存", qwd / "cache", "safe")
        add("qwenwork", "运行日志", qwd / "logs", "safe")
        known = set()
        adb = qw / "data" / "agents.db"
        if adb.exists():
            try:
                conn = _ro_conn(adb)
                for (wp,) in conn.execute("select worktree_path from chats where worktree_path is not null"):
                    known.add(os.path.normcase(_norm(wp)))
                conn.close()
            except sqlite3.Error:
                pass
        ws = qwd / "workspace"
        if ws.is_dir() and known:
            def qcheck(d):
                ne = os.path.normcase(_norm(d))
                return any(k == ne or k.startswith(ne + "\\") or os.path.normcase(os.path.dirname(k)) == ne for k in known)
            try:
                for e in os.scandir(ws):
                    if not e.is_dir(follow_symlinks=False):
                        continue
                    if re.match(r"^\d{4}-\d{2}-\d{2}$", e.name):
                        for sub in os.scandir(e.path):
                            if sub.is_dir(follow_symlinks=False) and not qcheck(sub.path):
                                size, files = _dir_stats(sub.path)
                                items.append({"id": hashlib.sha1(("qwo" + sub.name).encode()).hexdigest()[:12],
                                              "app": "qwenwork", "label": f"工作区残留 · {sub.name}",
                                              "path": sub.path, "size": size, "files": files,
                                              "level": "safe", "orphan": True,
                                              "note": "会话库已无对应任务（可能已删除）", "mtime": sub.stat().st_mtime})
                    elif not qcheck(e.path):
                        size, files = _dir_stats(e.path)
                        items.append({"id": hashlib.sha1(("qwo" + e.name).encode()).hexdigest()[:12],
                                      "app": "qwenwork", "label": f"工作区残留 · {e.name}",
                                      "path": e.path, "size": size, "files": files,
                                      "level": "safe", "orphan": True,
                                      "note": "会话库已无对应任务（可能已删除）", "mtime": e.stat().st_mtime})
            except OSError:
                pass

    # ---------------- 百度搭子
    qf = Path(ROAMING) / "qianfan-desktop-app"
    if qf.is_dir():
        rep("体检 百度搭子 缓存 …")
        add("dumate", "Electron缓存", qf / "Cache", "safe")
        add("dumate", "代码缓存", qf / "Code Cache", "safe")
        add("dumate", "GPU缓存", qf / "GPUCache", "safe")
        add("dumate", "浏览器分区数据", qf / "Partitions", "caution", "内嵌浏览器登录态/缓存，删后需重新登录内置页")
        xdg = qf / "qianfan_desk_xdg"
        if xdg.is_dir():
            for ud in os.scandir(xdg):
                if not ud.is_dir(follow_symlinks=False):
                    continue
                add("dumate", f"账号缓存 · {ud.name[:8]}", ud.path + os.sep + "cache", "safe")
                oc = Path(ud.path) / "data" / "opencode"
                add("dumate", f"工具输出暂存 · {ud.name[:8]}", oc / "tool-output", "caution", "历史会话里长输出详情存这，删后不可回看详情")
                add("dumate", f"图片快照 · {ud.name[:8]}", oc / "read-image-snapshots", "safe", "读图缓存，可再生")
        add("dumate", "交付验证缓存", HOME / ".cache" / "dumate-deliverable-verify", "safe")
        add("dumate", "浏览器控制缓存", HOME / ".dumate" / "browser-control", "safe", "页面快照缓存，可再生")

    # ---------------- 豆包 PC
    du = Path(LOCAL) / "Doubao"
    if du.is_dir():
        rep("体检 豆包PC 缓存 …")
        add("doubao", "旧版更新包", du / "User Data" / "update", "safe", "已安装完的升级包残留")
        add("doubao", "Gecko组件缓存", du / "User Data" / "gecko_cache", "safe")
        add("doubao", "沙箱运行时", du / "User Data" / "sandbox_runtime", "caution", "AI执行环境，删后下次任务时重新下载(耗流量耗时)")
        add("doubao", "SDK存储", du / "User Data" / "sdk_storage", "caution")
        add("doubao", "aha组件", du / "User Data" / "aha", "caution")
        dft = du / "User Data" / "Default"
        add("doubao", "网页缓存", dft / "Cache", "safe", "需先退出豆包，否则部分文件占用删不掉")
        add("doubao", "代码缓存", dft / "Code Cache", "safe")
        add("doubao", "GPU缓存", dft / "GPUCache", "safe")
        add("doubao", "对话本地索引", dft / "IndexedDB", "never", "聊天列表/会话索引，删了历史记录可能异常")
        add("doubao", "沙箱临时环境", dft / "sandbox_envs_dir", "caution", "各对话的执行环境，任务可能还要用")

    # ---------------- DSH
    dsh = Path(ROAMING) / "@deepseek-ai" / "dsh-desktop"
    if dsh.is_dir():
        rep("体检 DSH 缓存 …")
        for sub, lab in [("Cache", "网页缓存"), ("Code Cache", "代码缓存"), ("GPUCache", "GPU缓存"),
                         ("ShaderCache", "着色器缓存"), ("GrShaderCache", "着色器缓存2"),
                         ("DawnGraphiteCache", "Dawn缓存"), ("DawnWebGPUCache", "Dawn缓存2")]:
            add("dsh", lab, dsh / sub, "safe", "需先退出 DSH")
        add("dsh", "日志", dsh / "logs", "safe")

    items.sort(key=lambda x: (x["app"], -x["size"]))
    return {"items": items, "scanned_at": time.time()}
def run_scan(sources, custom_dirs, progress_cb=None):
    """sources: app 名列表；progress_cb(stage_text, pct)"""
    def report(msg):
        if progress_cb:
            progress_cb(msg)

    all_tasks = []
    notes = []
    jobs = []
    if "workbuddy" in sources:
        jobs.append(("WorkBuddy", scan_workbuddy))
    if "qwenwork" in sources:
        jobs.append(("千问办公", scan_qwenwork))
    if "dumate" in sources:
        jobs.append(("百度搭子", scan_dumate))
    if "dsh" in sources:
        jobs.append(("DSH", scan_dsh))
    if "doubao" in sources:
        jobs.append(("豆包PC", scan_doubao))

    for i, (label, fn) in enumerate(jobs):
        report(f"正在扫描 {label} …")
        try:
            t, n = fn(report)
            all_tasks.extend(t)
            notes.extend([f"[{label}] {x}" for x in n])
        except Exception as e:
            notes.append(f"[{label}] 扫描异常: {e}")

    if custom_dirs:
        report("正在扫描自定义目录 …")
        try:
            t, n = scan_custom(custom_dirs, report)
            all_tasks.extend(t)
            notes.extend([f"[自定义] {x}" for x in n])
        except Exception as e:
            notes.append(f"[自定义] 扫描异常: {e}")

    # 去重（同路径同 app 保留信息更全的一条）
    seen = {}
    for t in all_tasks:
        key = (t["app"], os.path.normcase(t["path"]))
        old = seen.get(key)
        if old is None or (not t["title"] and old["title"]) or \
           (old["status"] == "active" and t["status"] in ("deleted_residual", "orphan")):
            if old and old["title"] and not t["title"]:
                t["title"], t["title_src"] = old["title"], old["title_src"]
            seen[key] = t
    all_tasks = list(seen.values())

    # 计算大小/文件数 + 补标题
    report("正在计算目录大小与提取标题 …")
    def enrich(t):
        if t["exists"]:
            size, files = _dir_stats(t["path"])
            t["size"] = size
            t["files"] = files
            if not t["title"]:
                title, src = guess_title_from_dir(t["path"])
                if title:
                    t["title"] = title
                    t["title_src"] = src + "+guess"
        else:
            t["size"] = 0
            t["files"] = 0
        if not t["title"]:
            t["title"] = Path(t["path"]).name
            t["title_src"] = t.get("title_src") or "fallback"
        return t

    with ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(enrich, all_tasks))

    # 保护判定：软件自家工作区之外的路径 = 疑似用户真实项目，禁止直接删除
    for t in all_tasks:
        t["external"] = is_external(t["app"], t["path"])
        # 用户自有项目特征：非托管目录 + 像正经工程（有 git / 代码 / 体积大）
        strong = False
        if t["external"] and t["exists"]:
            p = Path(t["path"])
            try:
                kids = {e.name.lower() for e in p.iterdir() if e.is_dir(follow_symlinks=False)}
            except OSError:
                kids = set()
            if ".git" in kids or "node_modules" in kids or "src" in kids or \
               t["size"] > 500 * 1024 * 1024:
                strong = True
        t["protected"] = t["external"]
        t["strong_project"] = strong
        if t["status"] in ("deleted_residual", "orphan") and t["external"]:
            # 关键：即使对话已删，只要落在软件工作区之外，也降级为"需手动确认"
            t["status"] = "user_project"

    all_tasks.sort(key=lambda t: (t["app"], -(t["updated"] or 0)))
    report("扫描完成")
    return {"tasks": all_tasks, "notes": notes, "scanned_at": time.time()}
