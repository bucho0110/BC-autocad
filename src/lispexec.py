# Copyright © 2026 BUCHO — BUCHO 무료 공개 라이선스 (https://github.com/bucho0110/BC-autocad)
"""AutoCAD 활성 도면에서 LISP 본문을 돌리고 결과 줄을 받는 실행기와 창 도우미.

본문은 한 줄짜리 UTF-8 파일로 넘기고, SendCommand에는 그 파일을 읽어 eval 하는 짧은 식만 보낸다.
긴 글자를 SendCommand에 직접 실으면 AutoCAD가 돌아오지 않기 때문이다.
"""

import atexit
import ctypes
import itertools
import logging
import os
import shutil
import tempfile
import threading
import uuid
from ctypes import wintypes

try:
    from .checks import ensure_balanced, flatten_lisp, lisp_quote, lisp_tokens
except ImportError:
    from checks import ensure_balanced, flatten_lisp, lisp_quote, lisp_tokens

log = logging.getLogger("bc-autocad.lisp")

OUT_FN = "mcp-out"
ROW_FN = "mcp-row"
PUT_FN = "mcp-put"
TAB_SYM = "mcp-tab"
END_MARK = "<<mcp:fin>>"
ERR_MARK = "<<mcp:err>>"

_JOB_FN = "mcp-job"
_FH = "mcp-fh"
_PREV_ERR = "mcp-prev-err"
_MARK = "mcp-mark"
_FROM0 = "mcp-from0"
_SUBPARTS = '(quote ("ATTRIB" "VERTEX" "SEQEND"))'


class LispRuntimeError(RuntimeError):
    """LISP가 실행 도중 오류로 멈췄다."""


class LispTimeout(RuntimeError):
    """제한시간을 넘겨 ESC로 끊었거나, 끊으려 했으나 끊지 못했다."""


# ====== 지역 변수 모으기

def local_symbols(code):
    """본문 코드 부분에 나오는 밑줄 시작 기호를 처음 나온 순서대로 소문자로 모은다(콜론 든 이름 제외)."""
    seen = []
    keys = set()
    for kind, text in lisp_tokens(code):
        if kind != "atom":
            continue
        word = []
        for ch in text + " ":
            if ch.isspace() or ch == "'":
                if word:
                    w = "".join(word)
                    word = []
                    low = w.lower()
                    # 콜론이 든 이름은 BC 명령 사이에서 일부러 공유하는 전역이라 남긴다
                    if len(w) > 1 and w[0] == "_" and ":" not in w and "." not in w and low not in keys:
                        keys.add(low)
                        seen.append(low)
            else:
                word.append(ch)
    return seen


# ====== 감싸기

def wrap_body(body, result_path):
    """본문을 결과 파일·오류 처리기가 갖춰진 함수 하나로 감싼 LISP 식(아직 여러 줄일 수 있음)."""
    locs = local_symbols(body)
    params = ("/ " + " ".join(locs)) if locs else ""
    res = lisp_quote(result_path)
    return (
        "(progn"
        " (defun " + _JOB_FN + " (" + params + ")"
        "  (setq " + _FH + " (open \"" + res + "\" \"w\" \"utf8\") " + TAB_SYM + " (chr 9))"
        "  (defun " + OUT_FN + " (s) (write-line s " + _FH + ") nil)"
        "  (defun " + PUT_FN + " (s) (princ s " + _FH + ") nil)"
        "  (defun " + ROW_FN + " (vals / acc)"
        "   (foreach v vals"
        "    (setq acc (cons (cond ((null v) \"\") ((= (type v) (quote STR)) v) ((= (type v) (quote INT)) (itoa v))"
        "                          ((= (type v) (quote REAL)) (rtos v 2 8)) (T (vl-prin1-to-string v))) acc)))"
        "   (setq acc (reverse acc))"
        "   (if acc (progn (princ (car acc) " + _FH + ")"
        "    (foreach s (cdr acc) (princ (chr 9) " + _FH + ") (princ s " + _FH + "))))"
        "   (write-line \"\" " + _FH + ") nil)"
        # 기준점: 본문이 만든 개체만 골라 지울 수 있게 지금 마지막 개체(딸린 ATTRIB·VERTEX·SEQEND 포함)를 기억한다
        "  (setq " + _MARK + " (entlast) " + _FROM0 + " nil)"
        "  (if " + _MARK +
        "   (progn (setq mcp-nx (entnext " + _MARK + "))"
        "    (while (and mcp-nx (member (cdr (assoc 0 (entget mcp-nx))) (quote (\"ATTRIB\" \"VERTEX\"))))"
        "     (setq " + _MARK + " mcp-nx mcp-nx (entnext mcp-nx)))"
        "    (if (and mcp-nx (= (cdr (assoc 0 (entget mcp-nx))) \"SEQEND\")) (setq " + _MARK + " mcp-nx)))"
        "   (setq " + _FROM0 + " (null (entnext))))"
        "  (setq " + _PREV_ERR + " *error*)"
        "  (defun *error* (msg / cur bag cnt r)"
        "   (setq cnt 0 cur (cond (" + _MARK + " (entnext " + _MARK + ")) (" + _FROM0 + " (entnext)) (T nil)))"
        "   (while cur"
        "    (if (not (member (cdr (assoc 0 (entget cur))) " + _SUBPARTS + ")) (setq bag (cons cur bag)))"
        "    (setq cur (entnext cur)))"
        "   (foreach x bag"
        "    (setq r (vl-catch-all-apply (function entdel) (list x)))"
        "    (if (and r (not (vl-catch-all-error-p r))) (setq cnt (1+ cnt))))"
        "   (if " + _FH + " (progn"
        "    (setq r (cond ((= (quote STR) (type msg)) msg) (T \"\")))"
        "    (write-line (strcat \"" + ERR_MARK + "\" (chr 9) r (chr 9) (itoa cnt)) " + _FH + ")"
        "    (write-line \"" + END_MARK + "\" " + _FH + ") (close " + _FH + ") (setq " + _FH + " nil)))"
        "   (setq *error* " + _PREV_ERR + ")"
        "   (princ))\n"
        + body +
        # 본문 끝줄이 ; 주석이면 아래 마무리까지 주석이 되므로 줄을 바꿔 둔다
        "\n"
        "  (write-line \"" + END_MARK + "\" " + _FH + ") (close " + _FH + ") (setq " + _FH + " nil)"
        "  (setq *error* " + _PREV_ERR + ")"
        "  (princ))"
        " (" + _JOB_FN + "))"
    )


def _boot_expr(src_path):
    p = lisp_quote(src_path)
    return ("(progn (setq mcp-src (open \"" + p + "\" \"r\" \"utf8\")) (setq mcp-code (read (read-line mcp-src)))"
            " (close mcp-src) (setq mcp-src nil) (eval mcp-code))\n")


# ====== 임시 폴더

_work = None
_work_lock = threading.Lock()
_seq = itertools.count(1)


def _work_dir():
    global _work
    with _work_lock:
        if _work is None or not os.path.isdir(_work):
            _work = tempfile.mkdtemp(prefix="bc_lisp_")
            atexit.register(shutil.rmtree, _work, True)
        return _work


def _slash(path):
    return os.path.abspath(path).replace(chr(92), "/")


def _remove(*paths):
    for p in paths:
        try:
            os.remove(p)
        except OSError:
            pass


# ====== 실행

class _Watch:
    """제한시간이 지나도 SendCommand가 안 돌아오면 ESC를 넣는 감시 스레드."""

    def __init__(self, hwnd, timeout_s):
        self.hwnd = hwnd
        self.timeout_s = timeout_s
        self.done = threading.Event()
        self.fired = False
        self.sent = False
        self.first = None
        self.thread = threading.Thread(target=self._patrol, name="bc-lisp-watch", daemon=True)

    def _patrol(self):
        if self.done.wait(self.timeout_s):
            return
        self.fired = True
        # 한 번으로 안 풀리는 경우가 있어 몇 번 더 넣어 본다(그 사이 끝나면 멈춘다)
        for attempt in range(3):
            info = send_escape(self.hwnd) if self.hwnd else {"hwnd": None, "top_class": "", "top_title": "",
                                                              "sent": False}
            if self.first is None:
                self.first = info
            self.sent = self.sent or info.get("sent", False)
            log.warning("LISP 제한시간 %.0f초 초과, ESC %s(%s)", self.timeout_s,
                        "보냄" if info.get("sent") else "못 보냄", info.get("top_title", ""))
            if self.done.wait(3.0):
                return


def _parse_err(line):
    cells = line.split("\t")
    msg = cells[1] if len(cells) > 1 else ""
    try:
        killed = int(cells[2]) if len(cells) > 2 else 0
    except ValueError:
        killed = 0
    return msg, killed


def execute(doc, hwnd, body, timeout_s=60.0):
    """body를 doc에서 돌리고 결과 줄(빈 줄·끝 표시 제외)을 돌려준다. 사람 명령 중 확인은 부르는 쪽 몫."""
    ensure_balanced(body)
    work = _work_dir()
    stem = "j%05d_%s" % (next(_seq), uuid.uuid4().hex[:8])
    res = os.path.join(work, stem + ".txt")
    src = os.path.join(work, stem + ".lsp")
    line = flatten_lisp(wrap_body(body, _slash(res)))
    with open(src, "w", encoding="utf-8", newline="\n") as f:
        f.write(line)

    watch = _Watch(hwnd, float(timeout_s))
    watch.thread.start()
    try:
        doc.SendCommand(_boot_expr(_slash(src)))
    except BaseException:
        _remove(res, src)
        raise
    finally:
        watch.done.set()
        watch.thread.join(5.0)
    try:
        with open(res, "r", encoding="utf-8-sig", errors="replace") as f:
            raw = f.read()
    except OSError:
        raw = ""
    finally:
        _remove(res, src)
    rows = [ln.rstrip("\r") for ln in raw.split("\n")]
    rows = [ln for ln in rows if ln != ""]
    complete = bool(rows) and rows[-1] == END_MARK
    return _judge(rows, complete, watch)


def _judge(rows, complete, watch):
    if watch.fired and not watch.sent:
        info = watch.first or {}
        if dialog_in_front(info):
            why = "앞에 대화창 '%s'이 있어 ESC는 보내지 않았습니다" % info.get("top_title", "")
        else:
            why = "키 입력을 받는 창이 없어 ESC를 못 넣었습니다"
        later = "결과 파일은 나중에 끝까지 채워졌습니다" if complete else "결과 파일도 끝나지 않았습니다"
        raise LispTimeout("LISP가 %.0f초 제한을 넘겼고, %s. %s. 도면에 이미 반영된 부분이 있을 수 있으므로 재전송하지 말고 "
                          "AutoCAD 화면과 도면 상태부터 살펴보세요." % (watch.timeout_s, why, later))
    if not complete:
        if watch.fired:
            raise LispTimeout("%.0f초 제한을 넘겨 ESC로 중단했습니다. 결과 파일이 끝나지 않아 성공 여부를 알 수 없고 일부만 "
                              "반영되었을 가능성이 있습니다. 재전송 전에 도면부터 살펴보세요." % watch.timeout_s)
        raise LispRuntimeError("끝 표시 없이 결과가 끊겼습니다. 명령줄 기록(F2)에 남은 메시지를 살펴보세요.")
    err_at = None
    for k in range(len(rows) - 1, -1, -1):
        if rows[k].startswith(ERR_MARK):
            err_at = k
            break
    if err_at is not None:
        msg, killed = _parse_err(rows[err_at])
        detail = ("오류 내용: %s. 오류가 나기 전 결과 %d줄을 썼습니다. 이번 실행에서 생긴 새 개체 %d개는 삭제했지만, 원래 있던 "
                  "개체에 가한 변경은 그대로이니 도면을 살펴보세요." % (msg or "(메시지 없음)", err_at, killed))
        if watch.fired:
            raise LispTimeout("%.0f초 제한을 넘겨 ESC로 중단했습니다. %s" % (watch.timeout_s, detail))
        raise LispRuntimeError("LISP가 실행 도중 오류로 멈췄습니다. " + detail)
    if watch.fired:
        raise LispTimeout("LISP는 %.0f초 제한을 넘긴 뒤 ESC를 받고 나서야 끝났습니다. 반영이 끝났을 수 있으니 재실행하지 말고 "
                          "도면 상태를 먼저 보세요." % watch.timeout_s)
    return rows[:-1]


# ====== 창 도우미 (COM 없음)

class _GuiInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD), ("hwndActive", wintypes.HWND),
                ("hwndFocus", wintypes.HWND), ("hwndCapture", wintypes.HWND), ("hwndMenuOwner", wintypes.HWND),
                ("hwndMoveSize", wintypes.HWND), ("hwndCaret", wintypes.HWND), ("rcCaret", wintypes.RECT)]


_user = None
_TOPWIN_CB = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def _u32():
    """user32 함수에 인자 형식을 모두 지정한다 — 64비트 창 핸들이 int로 잘리지 않게."""
    global _user
    if _user is not None:
        return _user
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.EnumWindows.argtypes = [_TOPWIN_CB, wintypes.LPARAM]
    u.EnumWindows.restype = wintypes.BOOL
    u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u.GetClassNameW.restype = ctypes.c_int
    u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u.GetWindowTextW.restype = ctypes.c_int
    u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    u.GetWindowTextLengthW.restype = ctypes.c_int
    u.IsWindowVisible.argtypes = [wintypes.HWND]
    u.IsWindowVisible.restype = wintypes.BOOL
    u.IsWindow.argtypes = [wintypes.HWND]
    u.IsWindow.restype = wintypes.BOOL
    u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    u.GetWindowThreadProcessId.restype = wintypes.DWORD
    u.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(_GuiInfo)]
    u.GetGUIThreadInfo.restype = wintypes.BOOL
    u.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    u.GetAncestor.restype = wintypes.HWND
    u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    u.PostMessageW.restype = wintypes.BOOL
    _user = u
    return u


def _class_of(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    _u32().GetClassNameW(hwnd, buf, 256)
    return buf.value


def _title_of(hwnd):
    u = _u32()
    n = u.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(max(n + 1, 2))
    u.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


_k32 = None


def _exe_of(hwnd) -> str:
    """창을 가진 프로세스의 실행 파일 이름(소문자). 알아내지 못하면 ''."""
    global _k32
    if _k32 is None:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.OpenProcess.restype = wintypes.HANDLE
        k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                 ctypes.POINTER(wintypes.DWORD)]
        k.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.CloseHandle.restype = wintypes.BOOL
        _k32 = k
    pid = wintypes.DWORD()
    _u32().GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return ""
    hp = _k32.OpenProcess(0x1000, False, pid.value)  # 0x1000 = 이름 조회만 하는 최소 권한
    if not hp:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = wintypes.DWORD(1024)
        if not _k32.QueryFullProcessImageNameW(hp, 0, buf, ctypes.byref(n)):
            return ""
        return buf.value.replace("/", chr(92)).rsplit(chr(92), 1)[-1].lower()
    finally:
        _k32.CloseHandle(hp)


def find_main_window(kind="acad") -> int:
    """최상위 창 목록을 훑어 CAD 메인 프레임을 찾는다. 없으면 0. COM을 거치지 않아 CAD가 바빠도 된다.
    AutoCAD는 창 제목이 아니라 실행 파일(acad.exe)로 가린다 — Civil 3D·Map 3D 같은 AutoCAD 기반 제품도 제목만 다르고 같은 실행 파일이다.
    실행 파일 이름을 못 읽으면(권한 등) 제목이 'Autodesk '로 시작하는지로 대신 본다.
    IntelliCAD 계열은 제품마다 실행 파일 이름이 달라 창 종류 이름(IntelliCAD로 시작)으로 가린다.
    kind는 'acad' 또는 'icad' — 둘이 함께 켜져 있어도 붙은 쪽 창만 고른다."""
    u = _u32()
    found = []

    def visit(hwnd, _lp):
        if not u.IsWindowVisible(hwnd):
            return True
        cls = _class_of(hwnd)
        if kind == "acad" and cls.startswith("AfxMDIFrame"):
            exe = _exe_of(hwnd)
            if exe == "acad.exe" or (not exe and _title_of(hwnd).startswith("Autodesk ")):
                found.append(hwnd)
                return False
        elif kind == "icad" and cls.startswith("IntelliCAD"):
            found.append(hwnd)
            return False
        return True

    u.EnumWindows(_TOPWIN_CB(visit), 0)
    return int(found[0]) if found else 0


def input_focus(hwnd) -> dict:
    """hwnd 창을 돌리는 GUI 스레드에서 지금 키 입력을 받는 창과 그 최상위 창의 클래스·제목."""
    empty = {"hwnd": None, "top_class": "", "top_title": ""}
    if not hwnd:
        return empty
    u = _u32()
    if not u.IsWindow(hwnd):
        return empty
    tid = u.GetWindowThreadProcessId(hwnd, None)
    gi = _GuiInfo()
    gi.cbSize = ctypes.sizeof(_GuiInfo)
    if not tid or not u.GetGUIThreadInfo(tid, ctypes.byref(gi)):
        return empty
    target = gi.hwndFocus or gi.hwndActive
    if not target:
        return empty
    top = u.GetAncestor(target, 2) or target  # 2 = GA_ROOT
    return {"hwnd": int(target), "top_class": _class_of(top), "top_title": _title_of(top)}


def root_window(hwnd) -> int:
    """hwnd가 속한 맨 위 창. 없으면 0."""
    if not hwnd or not _u32().IsWindow(hwnd):
        return 0
    return int(_u32().GetAncestor(hwnd, 2) or 0)  # 2 = GA_ROOT


def window_alive(hwnd) -> bool:
    return bool(hwnd) and bool(_u32().IsWindow(hwnd))


def dialog_in_front(info) -> bool:
    return bool(info) and info.get("top_class") == "#32770"


def send_escape(hwnd, times=2, allow_dialog=False) -> dict:
    """입력 포커스 창에 ESC 글자를 넣는다. 주 창에 넣으면 AutoCAD가 무시하므로 포커스 창을 찾아 넣는다."""
    info = input_focus(hwnd)
    out = dict(info)
    out["sent"] = False
    if not info["hwnd"]:
        return out
    if dialog_in_front(info) and not allow_dialog:
        # 대화창에 ESC를 넣으면 사람이 보던 창이 말없이 닫혀 작업을 잃을 수 있다
        return out
    u = _u32()
    ok = False
    for _ in range(max(1, int(times))):
        ok = bool(u.PostMessageW(info["hwnd"], 0x0102, 0x1B, 0)) or ok  # 0x0102 = WM_CHAR
    out["sent"] = ok
    return out
