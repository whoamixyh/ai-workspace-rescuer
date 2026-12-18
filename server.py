# -*- coding: utf-8 -*-
"""AI 任务管家 - 本地服务
零依赖 Web 服务（仅标准库），提供扫描 / 备份 / 回收 API 与前端页面。
"""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from scanner import APP_NAMES, is_external, run_scan, scan_caches, _norm  # noqa: E402

BASE = Path(os.path.dirname(os.path.abspath(__file__)))
CONF_FILE = BASE / "config.json"
BACKUP_ROOT = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "AI任务备份"
QUARANTINE = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "AI任务回收区"

_lock = threading.Lock()
_state = {"scanning": False, "progress": "", "result": None, "error": None}

DEFAULT_CONF = {
    "sources": ["workbuddy", "qwenwork", "dumate", "dsh", "doubao"],
    "custom_dirs": [],
}


def load_conf():
    if CONF_FILE.exists():
        try:
            c = json.loads(CONF_FILE.read_text(encoding="utf-8"))
            c.setdefault("sources", DEFAULT_CONF["sources"])
            c.setdefault("custom_dirs", [])
            return c
        except json.JSONDecodeError:
            pass
    return dict(DEFAULT_CONF)


def save_conf(c):
    CONF_FILE.write_text(json.dumps(c, ensure_ascii=False, indent=2), encoding="utf-8")


def do_scan(sources, custom_dirs):
    with _lock:
        if _state["scanning"]:
            return False
        _state.update(scanning=True, progress="准备扫描…", error=None)

    def prog(msg):
        _state["progress"] = msg

    try:
        result = run_scan(sources, custom_dirs, prog)
        with _lock:
            _state["result"] = result
            _state["scanning"] = False
    except Exception as e:
        with _lock:
            _state["error"] = str(e)
            _state["scanning"] = False
    return True


def dir_size(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def backup_task(path, app, title):
    """复制任务目录到备份区，目录名 = 日期_应用_安全标题。"""
    src = Path(path)
    if not src.is_dir():
        return {"ok": False, "msg": "目录不存在"}
    safe = re_safe(title or src.name)
    stamp = time.strftime("%Y%m%d")
    dest = BACKUP_ROOT / app / f"{stamp}_{safe}"
    n = 1
    while dest.exists():
        n += 1
        dest = BACKUP_ROOT / app / f"{stamp}_{safe}_{n}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dest, ignore=shutil.ignore_patterns("node_modules", ".venv", "venv", "__pycache__"),
                    dirs_exist_ok=False)
    return {"ok": True, "dest": str(dest), "size": dir_size(str(dest))}


def re_safe(name):
    name = re_sub(name)
    return name or "task"


def re_sub(name):
    import re as _re
    s = _re.sub(r'[\\/:*?"<>|\r\n]', "_", str(name)).strip(" .")
    return s[:50]


def recycle_task(path):
    """移入回收区（不删除，可还原）。"""
    src = Path(path)
    if not src.is_dir():
        return {"ok": False, "msg": "目录不存在"}
    QUARANTINE.mkdir(parents=True, exist_ok=True)
    meta_f = QUARANTINE / "manifest.json"
    manifest = []
    if meta_f.exists():
        try:
            manifest = json.loads(meta_f.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            manifest = []
    dest = QUARANTINE / src.name
    n = 1
    while dest.exists():
        n += 1
        dest = QUARANTINE / f"{src.name}_{n}"
    shutil.move(str(src), str(dest))
    manifest.append({"origin": str(src), "dest": str(dest), "at": time.strftime("%Y-%m-%d %H:%M:%S")})
    meta_f.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "dest": str(dest)}


def delete_task(path):
    """删除目录：优先系统回收站（快、可还原、不受沙箱 rmtree 拦截）。"""
    src = Path(path)
    if not src.is_dir():
        return {"path": path, "ok": False, "msg": "目录不存在（可能已删除）"}
    try:
        from winrecycle import to_recycle
        code, _ = to_recycle([str(src)])
        if code == 0:
            return {"path": path, "ok": True, "mode": "recycle-bin"}
    except Exception:
        pass
    # 兜底：直接删除
    try:
        shutil.rmtree(src)
        return {"path": path, "ok": True, "mode": "rmtree"}
    except OSError as e:
        msg = f"删除失败: {e}"
        if isinstance(e, OSError) and (getattr(e, "winerror", 0) == 32 or "另一个程序" in str(e)):
            msg = "删除失败：目录内有文件正被占用（很可能是搭子还在运行/抓包会话未关）。请退出该 AI 软件后重试。"
        return {"path": path, "ok": False, "msg": msg}


def delete_batch(tasks, allow_external=False):
    """批量删除：一次性交给系统回收站 API（一次调用），失败项再逐个兜底。
    tasks: [{path, app}]。软件工作区之外的目录默认拒绝删除（用户自有项目保护）。
    返回带耗时(ms)的结果列表；性能日志写入 delete-perf.log。"""
    t_all = time.perf_counter()
    paths = []
    results = {}
    for item in tasks:
        p = item.get("path", "")
        if not allow_external and is_external(item.get("app", ""), p):
            results[p] = {"path": p, "ok": False, "blocked": True,
                          "msg": "受保护：该目录在软件工作区之外，疑似用户自有项目。请单独确认后再删。"}
            continue
        paths.append(p)
    existing = [p for p in paths if Path(p).is_dir()]
    for p in paths:
        if p not in existing:
            results[p] = {"path": p, "ok": False, "msg": "目录不存在（可能已删除）"}
    left = list(existing)
    if left:
        t0 = time.perf_counter()
        code = -1
        try:
            from winrecycle import to_recycle
            code, _ = to_recycle(left)
        except Exception as e:
            code = -999
            results["__batch_err__"] = str(e)
        batch_ms = int((time.perf_counter() - t0) * 1000)
        if code == 0:
            for p in left:
                results[p] = {"path": p, "ok": True, "mode": "recycle-bin-batch", "ms": batch_ms // len(left)}
        else:
            print(f"[delete] 批量回收返回 code={code}，转逐个兜底", flush=True)
            # 批量失败 → 并行逐个回收，rmtree 兜底
            from concurrent.futures import ThreadPoolExecutor
            t1 = time.perf_counter()
            def one(p):
                t = time.perf_counter()
                r = delete_task(p)
                r["ms"] = int((time.perf_counter() - t) * 1000)
                return p, r
            with ThreadPoolExecutor(max_workers=6) as ex:
                for p, r in ex.map(one, left):
                    results[p] = r
            results["__fallback_ms__"] = int((time.perf_counter() - t1) * 1000)
    all_paths = [item.get("path", "") for item in tasks]
    out = [results.get(p) or {"path": p, "ok": False, "msg": "未处理"} for p in all_paths]
    total_ms = int((time.perf_counter() - t_all) * 1000)
    line = (f"[delete-perf] {time.strftime('%H:%M:%S')} 共{len(paths)}项 现存{len(existing)}项 "
            f"总计{total_ms}ms " + " | ".join(
                f"{Path(str(r.get('path', ''))).name}:{r.get('ms', '-')}ms/{str(r.get('mode', r.get('msg', '')))[:14]}"
                for r in out[:60]))
    print(line, flush=True)
    try:
        with open(BASE / "delete-perf.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    return out


def open_in_explorer(path):
    p = Path(path)
    if not p.exists():
        return {"ok": False, "msg": "目录不存在（可能已被清理）"}
    try:
        subprocess.Popen(["explorer", str(p)])
        return {"ok": True}
    except OSError as e:
        return {"ok": False, "msg": str(e)}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _static(self, rel, ctype):
        f = BASE / rel
        if not f.exists():
            self._json({"error": "not found"}, 404)
            return
        body = f.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(u.query)
        if u.path == "/":
            self._static("index.html", "text/html; charset=utf-8")
        elif u.path == "/app.js":
            self._static("app.js", "application/javascript; charset=utf-8")
        elif u.path == "/style.css":
            self._static("style.css", "text/css; charset=utf-8")
        elif u.path == "/api/status":
            with _lock:
                self._json({"scanning": _state["scanning"], "progress": _state["progress"],
                            "error": _state["error"], "has_result": _state["result"] is not None})
        elif u.path == "/api/result":
            with _lock:
                if _state["result"]:
                    # 读取时同步校验：目录已不存在的“幽灵条目”即时剔除
                    res = _state["result"]
                    alive = [t for t in res["tasks"] if os.path.isdir(t["path"])]
                    if len(alive) != len(res["tasks"]):
                        res["tasks"] = alive
                    self._json(res)
                else:
                    self._json({"tasks": [], "notes": [], "scanned_at": None})
        elif u.path == "/api/config":
            self._json(load_conf())
        elif u.path == "/api/apps":
            self._json(APP_NAMES)
        elif u.path == "/api/caches":
            if qs.get("cached"):
                with _lock:
                    self._json(_state.get("caches") or {"items": [], "scanned_at": None})
                return
            with _lock:
                tasks = (_state.get("result") or {}).get("tasks", [])
            data = scan_caches(lambda m: _state.update(progress=m))
            # 关联任务：缓存路径命中任务目录（或其祖先），或缓存自带 task_path
            tmap = [(os.path.normcase(_norm(t["path"])), t) for t in tasks]
            for it in data["items"]:
                ip = os.path.normcase(it["path"].rstrip("\\"))
                hit = None
                tp_self = it.get("task_path")
                if tp_self:
                    tps = os.path.normcase(_norm(tp_self))
                    for tp, t in tmap:
                        if tp == tps:
                            hit = t
                            break
                if hit is None:
                    for tp, t in tmap:
                        if tp == ip or tp.startswith(ip + "\\"):
                            hit = t
                            break
                if hit:
                    it["task_title"] = hit["title"]
                    it["task_status"] = hit["status"]
                    it["task_exists"] = hit["exists"]
                    if not it["orphan"] and hit["status"] == "deleted_residual" and not hit["exists"]:
                        it["orphan"] = True
                elif it.get("task_title") is None:
                    it["task_title"] = ""
            with _lock:
                _state["caches"] = data
            self._json(data)
        elif u.path == "/api/selection":
            with _lock:
                self._json({"selection": _state.get("selection", [])})
        else:
            self._json({"error": "404"}, 404)

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        try:
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}") if length else {}
        except json.JSONDecodeError:
            body = {}
        if u.path == "/api/scan":
            conf = load_conf()
            sources = body.get("sources") or conf["sources"]
            custom = body.get("custom_dirs") if body.get("custom_dirs") is not None else conf.get("custom_dirs", [])
            if body.get("sources") or body.get("custom_dirs") is not None:
                conf["sources"] = sources
                conf["custom_dirs"] = custom
                save_conf(conf)
            if _state["scanning"]:
                self._json({"ok": False, "msg": "正在扫描中"})
            else:
                threading.Thread(target=do_scan, args=(sources, custom), daemon=True).start()
                self._json({"ok": True})
        elif u.path == "/api/backup":
            results = []
            for t in body.get("tasks", []):
                results.append({"path": t.get("path"), **backup_task(t.get("path", ""), t.get("app", "misc"), t.get("title", ""))})
            self._json({"ok": True, "results": results, "backup_root": str(BACKUP_ROOT)})
        elif u.path == "/api/recycle":
            results = []
            for item in body.get("tasks", []):
                p, app = item.get("path", ""), item.get("app", "")
                if not body.get("allow_external") and is_external(app, p):
                    results.append({"path": p, "ok": False, "blocked": True,
                                    "msg": "受保护：疑似用户自有项目（软件工作区之外）"})
                    continue
                results.append({"path": p, **recycle_task(p)})
            self._json({"ok": True, "results": results, "quarantine": str(QUARANTINE)})
        elif u.path == "/api/delete":
            t0 = time.perf_counter()
            items = body.get("tasks", [])
            # 缓存清理项：app=="__cache__"，走系统回收站，不受"工作区外"限制，但 never 级拒绝
            cache_items = [i for i in items if i.get("app") == "__cache__"]
            task_items = [i for i in items if i.get("app") != "__cache__"]
            blocked = [{"path": i["path"], "ok": False, "blocked": True,
                        "msg": "级别为『别碰』，拒绝清理（历史数据依赖）"}
                       for i in cache_items if i.get("level") == "never"]
            cache_del = [{"path": i["path"], "app": ""} for i in cache_items if i.get("level") != "never"]
            cache_out = delete_batch(cache_del, allow_external=True)
            task_out = delete_batch(task_items, bool(body.get("allow_external")))
            self._json({"ok": True, "results": task_out + cache_out + blocked,
                        "total_ms": int((time.perf_counter() - t0) * 1000)})
        elif u.path == "/api/open":
            self._json(open_in_explorer(body.get("path", "")))
        elif u.path == "/api/config":
            conf = load_conf()
            conf.update({k: v for k, v in body.items() if k in ("sources", "custom_dirs")})
            save_conf(conf)
            self._json({"ok": True, "conf": conf})
        elif u.path == "/api/selection":
            with _lock:
                _state["selection"] = body.get("tasks", [])
            self._json({"ok": True, "count": len(_state.get("selection", []))})
        else:
            self._json({"error": "404"}, 404)


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8766
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError as e:
        print(f"❌ 端口 {port} 已被占用：可能已有一个实例在运行（或残留了旧进程）。")
        print("   处理办法：关闭另一个服务窗口后重试；或用其他端口：python server.py 8767")
        print(f"   原始错误: {e}")
        sys.exit(1)
    url = f"http://127.0.0.1:{port}"
    print(f"AI 任务管家已启动: {url}")
    print(f"备份目录: {BACKUP_ROOT}\n回收区: {QUARANTINE}")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
