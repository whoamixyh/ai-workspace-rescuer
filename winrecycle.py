# -*- coding: utf-8 -*-
"""把目录移入 Windows 回收站（可还原），供 AI 任务管家使用。"""
import ctypes
from ctypes import wintypes


def to_recycle(paths):
    """FOF_ALLOWUNDO 删除，返回 (成功数, 错误列表)。"""
    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", ctypes.c_uint),
            ("pFrom", ctypes.c_wchar_p),
            ("pTo", ctypes.c_wchar_p),
            ("fFlags", ctypes.c_ushort),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", ctypes.c_wchar_p),
        ]

    FO_DELETE = 3
    FOF_ALLOWUNDO = 0x40
    FOF_NOCONFIRMATION = 0x10
    FOF_SILENT = 0x4
    buf = "\0".join(paths) + "\0\0"
    op = SHFILEOPSTRUCTW(None, FO_DELETE, buf, None,
                         FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT,
                         False, None, None)
    res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    return res, bool(op.fAnyOperationsAborted)


if __name__ == "__main__":
    import sys
    lines = [l.strip() for l in open(sys.argv[1], encoding="utf-8") if l.strip()]
    ok = 0
    errs = []
    # 逐个删除以精确定位失败项（回收站 API 对不存在路径整体报错）
    import os
    lines = [p for p in lines if os.path.isdir(p)]
    res, aborted = to_recycle(lines)
    if res == 0:
        ok = len(lines)
    else:
        # 整体失败时逐个重试
        for p in lines:
            r, _ = to_recycle([p])
            if r == 0:
                ok += 1
            else:
                errs.append(f"{p} (code {r})")
    print(f"recycled: {ok}/{len(lines)}")
    for e in errs:
        print("FAILED:", e)
