# Copyright © 2026 BUCHO — BUCHO 무료 공개 라이선스 (https://github.com/bucho0110/BC-autocad)
"""켜져 있는 AutoCAD와의 연결, COM 전용 작업 스레드, 도구가 부르는 AutoCAD 작업 모음.
IntelliCAD 계열 CAD(COM 이름 Icad.Application)에도 붙는다. 그쪽은 좌표를 배열 대신 점 객체로 주고받으므로
_v3·_vflat·_icad_value에서 바꿔 준다."""

import asyncio
import collections
import concurrent.futures
import contextlib
import ctypes
import functools
import json
import logging
import math
import os
import queue
import re
import tempfile
import threading
import time
from ctypes import wintypes

import pythoncom
import pywintypes
import win32com.client
from win32com.client import VARIANT

try:
    from . import geom_query as gq
    from .checks import canon_type, lisp_quote, wcm_literal
    from .lispexec import dialog_in_front, execute, find_main_window, input_focus, root_window, window_alive
except ImportError:
    import geom_query as gq
    from checks import canon_type, lisp_quote, wcm_literal
    from lispexec import dialog_in_front, execute, find_main_window, input_focus, root_window, window_alive

log = logging.getLogger("bc-autocad.cad")


# ====== 예외·HRESULT

class CadBusyError(RuntimeError):
    """AutoCAD가 사람 명령 중이거나 앞 일감이 아직 돈다."""


class CadNotRunning(RuntimeError):
    """붙을 AutoCAD가 없다."""


def _signed(code):
    code &= 0xFFFFFFFF
    return code - (1 << 32) if code >= 0x80000000 else code


_REJECT_CODES = frozenset((_signed(0x80010001), _signed(0x8001010A)))
_SAVE_GLITCH = _signed(0x80210063)
_NOT_RUNNING = frozenset((_signed(0x800401E3), _signed(0x800401F3)))
LINK_LOST = frozenset(_signed(c) for c in (0x80010108, 0x80010007, 0x80010012, 0x800706BA, 0x800706BE,
                                           0x800401E3, 0x800401FD))
RETRY_WINDOW_S = 20.0
# 붙을 프로그램의 COM 이름(앞에서부터 찾는다). 환경 변수 BC_CAD_PROGID가 있으면 그것만 쓴다.
PROGIDS = ("AutoCAD.Application", "Icad.Application")
# IntelliCAD 계열에 붙었으면 점 객체를 만드는 Library 객체, AutoCAD면 None
_ICAD = {"lib": None}


def _hresult(exc):
    if isinstance(exc, pywintypes.com_error) and exc.args:
        try:
            return _signed(int(exc.args[0]))
        except (TypeError, ValueError):
            return None
    return None


def _inner_code(exc):
    try:
        info = exc.args[2]
        if isinstance(info, tuple) and len(info) >= 6 and info[5] is not None:
            return _signed(int(info[5]))
    except (IndexError, TypeError, ValueError):
        pass
    return None


def is_transient(exc, member=None) -> bool:
    """다시 보내도 되는 '바빠서 거절' 응답인가. AutoCAD가 거절한 호출은 처리 전에 되돌아온 것이라 그 호출만 다시 보내면 된다."""
    hr = _hresult(exc)
    if hr is not None:
        return hr in _REJECT_CODES or _inner_code(exc) == _SAVE_GLITCH
    if isinstance(exc, AttributeError) and member and _ICAD["lib"] is None:
        # 늦은 바인딩에서는 멤버 조회가 거절되면 HRESULT 대신 AttributeError가 올라온다
        # (IntelliCAD 계열에서는 정말 없는 멤버라서 기다려도 소용없다)
        return str(member).lower() in str(exc).lower()
    return False


def link_lost(exc) -> bool:
    return _hresult(exc) in LINK_LOST


def com_text(exc):
    """com_error를 사람이 읽을 한 줄로."""
    hr = _hresult(exc)
    desc = ""
    try:
        info = exc.args[2]
        if isinstance(info, tuple) and len(info) >= 3 and info[2]:
            desc = str(info[2]).strip()
    except (IndexError, TypeError):
        pass
    if not desc and len(exc.args) > 1:
        desc = str(exc.args[1])
    return "COM 오류 0x%08X: %s" % ((hr or 0) & 0xFFFFFFFF, desc)


# ====== 재시도 감싸개

def _is_com(v):
    return hasattr(v, "_oleobj_") and not isinstance(v, RetryingCom)


def _icad_value(v):
    """IntelliCAD 계열의 점 객체는 (x, y, z), 점 목록은 그 튜플들로 바꾼다. 점이 아니면 None."""
    if _ICAD["lib"] is None or not _is_com(v):
        return None
    try:
        kind = v._oleobj_.GetTypeInfo().GetDocumentation(-1)[0]
    except Exception:  # noqa: BLE001 — 형식 정보가 없으면 점이 아니다
        return None
    if kind == "IIcadPoint":
        return (float(v.x), float(v.y), float(v.z))
    if kind == "IIcadPoints":
        return tuple((float(p.x), float(p.y), float(p.z)) for p in (v.Item(i) for i in range(int(v.Count))))
    return None


def _cloak(v, owner):
    if isinstance(v, RetryingCom):
        return v
    pt = _icad_value(v)
    if pt is not None:
        return pt
    if _is_com(v):
        return RetryingCom(v, owner)
    if isinstance(v, tuple):
        return tuple(_cloak(x, owner) for x in v)
    if isinstance(v, list):
        return [_cloak(x, owner) for x in v]
    return v


def _unwrap(v):
    if isinstance(v, RetryingCom):
        return object.__getattribute__(v, "_com")
    if isinstance(v, tuple):
        return tuple(_unwrap(x) for x in v)
    if isinstance(v, list):
        return [_unwrap(x) for x in v]
    return v


def _retry(fn, member, owner, raw=None):
    """COM 호출 한 번을 거절이 그칠 때까지 짧은 간격으로 되풀이한다. 끊김 코드면 연결을 버리고 그대로 올린다."""
    deadline = None
    pause = 0.2
    while True:
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 — 아래에서 골라 다시 올린다
            if link_lost(exc):
                if owner is not None:
                    owner._forget("COM 연결 끊김(%s)" % member)
                raise
            ok = is_transient(exc, member)
            if not ok:
                raise
            now = time.monotonic()
            if deadline is None:
                deadline = now + RETRY_WINDOW_S
            if now >= deadline:
                raise
            try:
                pythoncom.PumpWaitingMessages()
            except Exception:  # noqa: BLE001
                pass
            time.sleep(pause)
            pause = min(0.5, pause + 0.1)


class _Call:
    """COM 메서드 하나. 부를 때마다 거절 재시도를 건다."""

    __slots__ = ("_fn", "_name", "_owner")

    def __init__(self, fn, name, owner):
        self._fn, self._name, self._owner = fn, name, owner

    def __call__(self, *args, **kw):
        a = _unwrap(args)
        k = {key: _unwrap(val) for key, val in kw.items()}
        return _cloak(_retry(lambda: self._fn(*a, **k), self._name, self._owner), self._owner)


class RetryingCom:
    """COM 객체를 감싸 모든 접근(읽기·쓰기·호출)에 거절 재시도를 붙인다."""

    __slots__ = ("_com", "_owner")

    def __init__(self, raw, owner=None):
        object.__setattr__(self, "_com", _unwrap(raw))
        object.__setattr__(self, "_owner", owner)

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        raw = object.__getattribute__(self, "_com")
        owner = object.__getattribute__(self, "_owner")
        val = _retry(lambda: getattr(raw, name), name, owner, raw)
        if _is_com(val):
            pt = _icad_value(val)
            return pt if pt is not None else RetryingCom(val, owner)
        if callable(val):
            return _Call(val, name, owner)
        return _cloak(val, owner)

    def __setattr__(self, name, value):
        raw = object.__getattribute__(self, "_com")
        owner = object.__getattribute__(self, "_owner")
        v = _unwrap(value)
        _retry(lambda: setattr(raw, name, v), name, owner, raw)

    def __call__(self, *args, **kw):
        raw = object.__getattribute__(self, "_com")
        return _Call(raw, "(기본 멤버)", object.__getattribute__(self, "_owner"))(*args, **kw)

    def __iter__(self):
        n = int(self.Count)
        for i in range(n):
            yield self.Item(i)

    def __repr__(self):
        return "<RetryingCom %r>" % (object.__getattribute__(self, "_com"),)


def _raw(obj):
    return _unwrap(obj)


def _kind_lib(raw):
    """IntelliCAD 계열이면 점 객체를 만드는 Library 객체, AutoCAD면 None.
    COM 형식 이름(IIcad…)으로 가리고, 바빠서 거절하면 다시 묻는다(거절을 AutoCAD로 잘못 읽지 않게)."""
    kind = _retry(lambda: raw._oleobj_.GetTypeInfo().GetDocumentation(-1)[0], "GetTypeInfo", None)
    if not str(kind).startswith("IIcad"):
        return None
    return _retry(lambda: raw.Library, "Library", None)


def attach_running(progid=None, tries=None):
    """실행 중인 인스턴스를 잡아 RetryingCom으로 감싼다. 실행 중이 아니면 곧바로 CadNotRunning.
    progid를 주지 않으면 BC_CAD_PROGID, 그것도 없으면 PROGIDS를 앞에서부터 찾는다."""
    if progid:
        names = [progid]
    elif os.environ.get("BC_CAD_PROGID", "").strip():
        names = [os.environ["BC_CAD_PROGID"].strip()]
    else:
        names = list(PROGIDS)
    attempts = int(tries) if tries else int(RETRY_WINDOW_S / 0.5)
    for k in range(max(1, attempts)):
        busy = None
        for name in names:
            try:
                raw = win32com.client.GetActiveObject(name)
            except pywintypes.com_error as exc:
                if _hresult(exc) in _NOT_RUNNING:
                    continue
                if not is_transient(exc):
                    raise
                # 앞 후보가 켜져 있지만 바쁘면 다음 후보로 넘어가지 않고 그쪽을 기다린다
                busy = exc
                break
            return RetryingCom(raw)
        if busy is None:
            raise CadNotRunning("실행 중인 CAD(AutoCAD 또는 IntelliCAD 계열)가 없습니다. CAD를 띄운 뒤 다시 부르세요"
                                "(MCP 서버와 CAD는 관리자 권한 여부가 같아야 연결됩니다).")
        if k == attempts - 1:
            raise busy
        time.sleep(0.5)
    raise CadNotRunning("AutoCAD 연결에 실패했습니다. AutoCAD가 떠 있는지 보고 다시 부르세요.")


# ====== 작업 스레드

class _Ticket:
    """대기열에 넣는 일감 한 장: 부를 함수, 기다릴 한도, 결과를 받을 Future."""

    def __init__(self, fn, args, kw, limit):
        self.name = getattr(fn, "__name__", "작업")
        self.limit = float(limit)
        self.call = functools.partial(fn, *args, **kw)
        self.fut = concurrent.futures.Future()
        self.t0 = None


class DeskThread:
    """COM 객체를 혼자 쥐는 STA 스레드 하나와 그 대기열."""

    FAST_FAIL_S = 5.0

    def __init__(self, link):
        self._link = link
        self._q = queue.Queue()
        self._cur = None
        self._thread = threading.Thread(target=self._loop, name="bc-com-desk", daemon=True)
        self._thread.start()

    def _loop(self):
        pythoncom.CoInitialize()
        while True:
            ticket = self._q.get()
            # 호출한 쪽이 기다림을 접으며 취소한 표는 False가 되어 건너뛴다
            if ticket.fut.set_running_or_notify_cancel():
                self._serve(ticket)

    def _serve(self, ticket):
        ticket.t0 = time.monotonic()
        self._cur = ticket
        try:
            value = ticket.call()
        except BaseException as exc:  # noqa: BLE001 — 예외도 Future로 넘겨 부른 쪽에서 올린다
            ticket.fut.set_exception(exc)
        else:
            ticket.fut.set_result(value)
        finally:
            self._cur = None

    def on_worker(self):
        return threading.current_thread() is self._thread

    def now(self):
        job = self._cur
        if job is None or job.t0 is None:
            return None
        return {"task": job.name, "seconds": round(time.monotonic() - job.t0, 1), "limit": job.limit}

    def stuck_message(self):
        """앞 일감이 FAST_FAIL_S를 넘겼으면 그 사정을 알리는 글자, 아니면 None."""
        info = self.now()
        if not info or info["seconds"] <= self.FAST_FAIL_S:
            return None
        focus = input_focus(self._link.main_window())
        if info["seconds"] <= info["limit"]:
            msg = ("앞 작업(%s)이 %.0f초째 도는 중입니다(제한 %.0f초 안이라 정상일 수 있음). 끝난 뒤 다시 요청하세요."
                   % (info["task"], info["seconds"], info["limit"]))
        else:
            msg = ("앞 작업(%s)이 제한 %.0f초를 넘겨 %.0f초째 끝나지 않았습니다. AutoCAD 화면의 대화창·명령줄을 확인하거나 "
                   "cancel_command를 부르세요." % (info["task"], info["limit"], info["seconds"]))
        if dialog_in_front(focus):
            msg += " 지금 떠 있는 대화창: '%s'." % focus.get("top_title", "")
        return msg

    def _late(self, job, wait_s, ro=False, ran=True):
        if ro:  # 읽기만 하는 일감 — 도면은 바뀌지 않았으니 '반영됐을 수 있다'고 하지 않는다
            return CadBusyError("조회(%s)가 %.0f초 안에 끝나지 않았습니다. 도면은 바뀌지 않았습니다. AutoCAD에 대화창이 떠 있거나 "
                                "사용자가 명령 중인지 먼저 확인하고, 잠시 뒤 다시 부르세요." % (job.name, wait_s))
        if not ran:
            return CadBusyError("앞 작업이 끝나지 않아 %.0f초 동안 차례가 오지 않았습니다. 이번 요청은 실행하지 않았으니 "
                                "잠시 뒤 다시 보내세요." % wait_s)
        return CadBusyError("작업(%s)을 %.0f초 기다렸지만 끝나지 않았습니다. 도면에 이미 반영됐을 수 있으므로 재요청 전에 "
                            "도면 상태부터 살펴보세요." % (job.name, wait_s))

    async def run(self, fn, *args, wait_s=90.0, _ro=False, **kw):
        if self.on_worker():
            return fn(*args, **kw)
        msg = self.stuck_message()
        if msg:
            raise CadBusyError(msg)
        job = _Ticket(fn, args, kw, wait_s)
        self._q.put(job)
        afut = asyncio.wrap_future(job.fut)
        done, _ = await asyncio.wait({afut}, timeout=wait_s)
        if done:
            return afut.result()
        # 원본 Future를 여기서 바로 취소해 '실행 안 함'을 확정한다. afut.cancel()만 부르면 원본 취소가 다음 차례로 미뤄져
        # 그 사이 작업자가 일감을 꺼내 실행할 수 있다(실행됐는데 '실행하지 않았다'고 알리면 AI가 다시 보내 두 번 그린다).
        ran = not job.fut.cancel()
        afut.cancel()
        if ran and job.fut.done():  # 한도와 거의 같은 때 끝났으면 결과를 그대로 돌려준다
            return job.fut.result()
        raise self._late(job, wait_s, _ro, ran)

    def call(self, fn, *args, wait_s=90.0, **kw):
        """스레드에서 쓰는 동기판."""
        if self.on_worker():
            return fn(*args, **kw)
        msg = self.stuck_message()
        if msg:
            raise CadBusyError(msg)
        job = _Ticket(fn, args, kw, wait_s)
        self._q.put(job)
        try:
            return job.fut.result(timeout=wait_s)
        except concurrent.futures.TimeoutError:
            ran = not job.fut.cancel()
            if ran and job.fut.done():
                return job.fut.result()
            raise self._late(job, wait_s, ran=ran)


# ====== 조회 도우미 LISP

QUERY_LISP = (
    "(vl-load-com)"
    "(defun mcpq:n (v) (rtos v 2 8))"
    "(defun mcpq:txt (e / s)"
    " (setq s \"\")"
    " (foreach g e (if (= (car g) 3) (setq s (strcat s (cdr g)))))"
    " (setq s (strcat s (if (assoc 1 e) (cdr (assoc 1 e)) \"\")))"
    " (vl-string-translate \"\\r\\n\" \"  \" s))"
    # 외곽: ActiveX 외곽 상자를 먼저 쓰고, 못 얻으면 10·11번 점으로 대신한다(XLINE·RAY의 11번은 방향이라 뺀다)
    "(defun mcpq:box (en e / bmin bmax res kind a b)"
    " (setq res (vl-catch-all-apply (function vlax-ename->vla-object) (list en)))"
    " (if (not (vl-catch-all-error-p res))"
    "  (setq res (vl-catch-all-apply (function vla-getboundingbox) (list res (quote bmin) (quote bmax)))))"
    " (cond"
    "  ((and bmin bmax (not (vl-catch-all-error-p res)))"
    "   (setq a (append (vlax-safearray->list bmin) (vlax-safearray->list bmax)))"
    "   (mapcar (function (lambda (k) (nth k a))) (list 0 1 3 4)))"
    "  ((setq a (cdr (assoc 10 e)))"
    "   (setq kind (cdr (assoc 0 e)) b (if (or (= kind \"XLINE\") (= kind \"RAY\")) a (cdr (assoc 11 e))))"
    "   (if (null b) (setq b a))"
    "   (list (min (car a) (car b)) (min (cadr a) (cadr b)) (max (car a) (car b)) (max (cadr a) (cadr b))))))"
    "(defun mcpq:hit (b w)"
    " (and b (<= (car b) (caddr w)) (>= (caddr b) (car w)) (<= (cadr b) (cadddr w)) (>= (cadddr b) (cadr w))))"
    "(defun mcpq:row (i en e b / ty p)"
    " (setq ty (cdr (assoc 0 e))"
    "       p (cond ((member ty (quote (\"TEXT\" \"INSERT\" \"ATTDEF\"))) (trans (cdr (assoc 10 e)) en 0))"
    "               ((member ty (quote (\"MTEXT\" \"POINT\"))) (cdr (assoc 10 e)))))"
    " (mcp-row (list (itoa i) (cdr (assoc 5 e)) ty (cdr (assoc 8 e))"
    "  (itoa (if (assoc 62 e) (cdr (assoc 62 e)) 256))"
    "  (if (and (assoc 60 e) (/= 0 (cdr (assoc 60 e)))) \"0\" \"1\")"
    "  (if b (mcpq:n (car b)) \"\") (if b (mcpq:n (cadr b)) \"\") (if b (mcpq:n (caddr b)) \"\") (if b (mcpq:n (cadddr b)) \"\")"
    "  (if p (mcpq:n (car p)) \"\") (if p (mcpq:n (cadr p)) \"\")"
    "  (if (assoc 420 e) (itoa (cdr (assoc 420 e))) \"\")"
    "  (if (assoc 410 e) (cdr (assoc 410 e)) \"\")"
    "  (if (member ty (quote (\"TEXT\" \"MTEXT\" \"ATTDEF\"))) (mcpq:txt e) \"\"))))"
    "(defun mcpq:brief (i e)"
    " (mcp-row (cons (itoa i) (mapcar (function (lambda (k) (if (assoc k e) (cdr (assoc k e)) \"\"))) (list 5 0 8 410)))))"
)

PAGE_BYTES = 200_000
_TEXTISH = ("TEXT", "MTEXT", "ATTDEF")


def _num_or_none(s):
    return float(s) if s not in ("", None) else None


def _rgb_of(n):
    n = int(n)
    return "%d,%d,%d" % ((n >> 16) & 255, (n >> 8) & 255, n & 255)


def _is_paper(name):
    return bool(name) and name.lower() != "model"


def parse_row(line):
    """mcpq:row 한 줄(탭 15칸)을 행 사전으로."""
    cells = line.split("\t", len(_ROW_COLS) - 1)
    cells += [""] * (len(_ROW_COLS) - len(cells))
    raw = dict(zip(_ROW_COLS, cells))
    row = {"at": int(raw["at"]), "handle": raw["handle"], "type": raw["type"], "layer": raw["layer"]}
    row["color"] = int(raw["aci"]) if raw["aci"] else 256
    row["visible"] = raw["shown"] != "0"
    if raw["x1"]:
        row["box"] = [_num_or_none(raw[k]) for k in ("x1", "y1", "x2", "y2")]
    if raw["px"]:
        row["point"] = [_num_or_none(raw["px"]), _num_or_none(raw["py"])]
    if raw["tc"]:
        row["rgb"] = _rgb_of(raw["tc"])
    if _is_paper(raw["tab"]):
        row["space"] = raw["tab"]
    if row["type"] in _TEXTISH:
        row["text"] = raw["words"]
    return row


# mcpq:row가 쓰는 열 순서
_ROW_COLS = ("at", "handle", "type", "layer", "aci", "shown", "x1", "y1", "x2", "y2", "px", "py", "tc", "tab", "words")


def _row_size(row):
    return len(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 1


def page_rows(rows, total, start):
    """start부터 받은 행을 응답 크기 상한 안에서 담는다."""
    items, size = [], 0
    for r in rows:
        n = _row_size(r)
        if not items and n > PAGE_BYTES:
            raise ValueError("행 하나(%s)가 응답 상한보다 큽니다. 그 개체만 따로 읽으세요(get_geometry는 vertex_start로 나눠 읽기)."
                             % r.get("handle", "?"))
        if size + n > PAGE_BYTES:
            break
        items.append(r)
        size += n
    end = start + len(items)
    out = {"total": total, "items": items, "more": end < total}
    if out["more"]:
        out["next_start"] = end
    return out


def page_by_at(rows, asked):
    """입력 위치(at)가 붙은 행을 응답 크기 상한 안에서 담는다."""
    items, size = [], 0
    for r in rows:
        n = _row_size(r)
        if not items and n > PAGE_BYTES:
            raise ValueError("행 하나(%s)가 응답 상한보다 큽니다. 그 개체만 따로, 더 작게 나눠 읽으세요." % r.get("handle", "?"))
        if size + n > PAGE_BYTES:
            break
        items.append(r)
        size += n
    out = {"total": len(rows), "items": items, "more": len(items) < len(rows), "not_found": asked - len(rows)}
    if out["more"]:
        out["next_at"] = rows[len(items)]["at"]
    return out


# ====== 작은 도우미

Style = collections.namedtuple("Style", "layer aci rgb linetype lineweight")
NO_STYLE = Style(None, None, None, None, None)


def _v3(p):
    x = list(p) + [0.0] * (3 - len(p))
    lib = _ICAD["lib"]
    if lib is not None:
        return lib.CreatePoint(float(x[0]), float(x[1]), float(x[2]))
    return VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, (float(x[0]), float(x[1]), float(x[2])))


def _vec(p):
    """방향(벡터). AutoCAD는 점과 같은 배열, IntelliCAD 계열은 벡터 객체를 받는다."""
    lib = _ICAD["lib"]
    if lib is not None:
        x = list(p) + [0.0] * (3 - len(p))
        return lib.CreateVector(float(x[0]), float(x[1]), float(x[2]))
    return _v3(p)


def _many(got):
    """여러 개체를 돌려주는 COM 호출의 결과를 목록으로. AutoCAD는 튜플, IntelliCAD 계열은 모음 객체(Count·Item)다."""
    if isinstance(got, (tuple, list)):
        return list(got)
    if _ICAD["lib"] is not None and isinstance(got, RetryingCom):
        return list(got)
    return [] if got is None else [got]


def _vflat(values, dim=2):
    """좌표를 이어 붙인 목록(dim개씩 한 점). IntelliCAD 계열이면 점 목록 객체로 만든다."""
    lib = _ICAD["lib"]
    if lib is not None:
        pts = lib.CreatePoints()
        vals = [float(v) for v in values]
        for i in range(0, len(vals) - dim + 1, dim):
            c = vals[i:i + dim] + [0.0] * (3 - dim)
            pts.Add(c[0], c[1], c[2])
        return pts
    return VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, tuple(float(v) for v in values))


def _vobjs(objs):
    return VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, tuple(_raw(o)._oleobj_ for o in objs))


def _kind():
    """지금 붙은 CAD 종류: 'icad' 또는 'acad'."""
    return "icad" if _ICAD["lib"] is not None else "acad"


def _coords(o, dim):
    """폴리선 꼭짓점 [[x, y(, z)], ...]. AutoCAD는 이어 붙인 숫자, IntelliCAD 계열은 점마다 튜플로 준다."""
    c = list(o.Coordinates)
    if c and isinstance(c[0], tuple):
        return [list(p[:dim]) for p in c]
    return [[c[i + k] for k in range(dim)] for i in range(0, len(c) - dim + 1, dim)]


def _named(coll, name):
    """이름으로 고른 항목, 없으면 None. AutoCAD는 없는 이름에 오류를, IntelliCAD 계열은 빈 값을 준다."""
    try:
        return coll.Item(name)
    except pywintypes.com_error:
        return None


def _evaluate(hatch):
    """해치 다시 계산. IntelliCAD 계열에는 이 메서드가 없고 경계를 넣을 때 계산된다."""
    if _ICAD["lib"] is None:
        hatch.Evaluate()


def _ttf_file(typeface):
    """글꼴 이름(예: 맑은 고딕)의 글꼴 파일 이름. Windows 글꼴 등록 정보에서 찾는다."""
    import winreg
    face = typeface.strip()
    want = [face.lower()]
    if face in _FACE_ALIAS:
        want.insert(0, _FACE_ALIAS[face].lower())
    found = {}
    sub = chr(92).join(("SOFTWARE", "Microsoft", "Windows NT", "CurrentVersion", "Fonts"))
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            key = winreg.OpenKey(hive, sub)
        except OSError:
            continue
        with key:
            i = 0
            while True:
                try:
                    nm, val, _kind = winreg.EnumValue(key, i)
                except OSError:
                    break
                i += 1
                base = re.sub(r"\s*\((TrueType|OpenType)\)\s*$", "", str(nm), flags=re.I)
                for fam in base.split("&"):
                    # 시스템 글꼴은 파일 이름만, 사용자 설치 글꼴은 전체 경로로 등록되어 있다
                    found.setdefault(fam.strip().lower(), str(val))
    for w in want:
        if w in found:
            return found[w]
    raise ValueError("글꼴 '%s'의 파일을 찾지 못했습니다. font_file에 글꼴 파일 이름(예: malgun.ttf)을 직접 주세요." % typeface)


# 한글 글꼴 이름 → Windows 글꼴 등록 정보의 영문 이름
_FACE_ALIAS = {"맑은 고딕": "Malgun Gothic", "굴림": "Gulim", "굴림체": "GulimChe", "돋움": "Dotum",
               "돋움체": "DotumChe", "바탕": "Batang", "바탕체": "BatangChe", "궁서": "Gungsuh",
               "궁서체": "GungsuhChe"}


def _xy(p):
    return [float(p[0]), float(p[1])]


def _xyz(p):
    return [float(p[0]), float(p[1]), float(p[2]) if len(p) > 2 else 0.0]


def dxf_name(object_name):
    name = canon_type(object_name)
    if name.startswith("ACDB") and name == str(object_name).upper():
        return name[4:]
    return name


def _bbox(ent):
    """개체 외곽 [x1,y1,x2,y2] 또는 None."""
    try:
        lo, hi = ent.GetBoundingBox()
        return [lo[0], lo[1], hi[0], hi[1]]
    except Exception:  # noqa: BLE001 — 지연 바인딩에서 out 인자를 못 받는 경우 아래로
        pass
    try:
        lo = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_ARRAY | pythoncom.VT_R8, (0.0, 0.0, 0.0))
        hi = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_ARRAY | pythoncom.VT_R8, (0.0, 0.0, 0.0))
        _raw(ent).GetBoundingBox(lo, hi)
        return [lo.value[0], lo.value[1], hi.value[0], hi.value[1]]
    except Exception:  # noqa: BLE001
        return None


def _paint_of(obj):
    """(ACI, 'R,G,B' 또는 None). 트루컬러면 ACI는 가장 가까운 번호."""
    fixed = {192: 256, 193: 0}  # 레이어 따름, 블록 따름
    try:
        cm = obj.TrueColor
        how = int(cm.ColorMethod)
        if how in fixed:
            return fixed[how], None
        shade = None
        if how == 194:  # RGB로 지정된 색
            shade = ",".join(str(int(getattr(cm, part))) for part in ("Red", "Green", "Blue"))
        return int(cm.ColorIndex), shade
    except Exception:  # noqa: BLE001
        try:
            return int(obj.Color), None
        except Exception:  # noqa: BLE001
            return None, None


_HANGUL = re.compile("[ㄱ-ㆎ가-힣]")
_FONT_EXT = (".ttf", ".ttc", ".otf")
_TEXT_OBJ = ("AcDbText", "AcDbMText", "AcDbAttributeDefinition", "AcDbAttribute")
_ALIGN = {"L": 0, "C": 1, "R": 2, "M": 4, "TL": 6, "TC": 7, "TR": 8, "ML": 9, "MC": 10, "MR": 11,
          "BL": 12, "BC": 13, "BR": 14}
_ATTACH = {"TL": 1, "TC": 2, "TR": 3, "ML": 4, "MC": 5, "MR": 6, "BL": 7, "BC": 8, "BR": 9}


def _lisp_num(v):
    s = repr(float(v))
    if "e" in s or "E" in s or "inf" in s or "nan" in s:
        s = "%.12f" % float(v)
    return s


def _filter_lisp(pairs):
    """[(코드, 값)] → (list (cons 코드 값) ...) 또는 빈 글자."""
    if not pairs:
        return ""
    parts = []
    for code, val in pairs:
        if isinstance(val, str):
            parts.append('(cons %d "%s")' % (code, lisp_quote(val)))
        else:
            parts.append("(cons %d %d)" % (code, int(val)))
    return "(list %s)" % " ".join(parts)


def _ssget_x(pairs):
    flt = _filter_lisp(pairs)
    return '(ssget "_X" %s)' % flt if flt else '(ssget "_X")'


def _handle_list(handles):
    return "(list %s)" % " ".join('"%s"' % lisp_quote(h) for h in handles)


# ====== 화면 캡처 (GDI 직접 호출)

class _BIH(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


class _BMI(ctypes.Structure):
    _fields_ = [("bmiHeader", _BIH), ("bmiColors", wintypes.DWORD * 3)]


_gdi_ready = None
_CHILDPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def _gdi():
    global _gdi_ready
    if _gdi_ready:
        return _gdi_ready
    u = ctypes.WinDLL("user32", use_last_error=True)
    g = ctypes.WinDLL("gdi32", use_last_error=True)
    u.GetWindowDC.argtypes = [wintypes.HWND]
    u.GetWindowDC.restype = wintypes.HDC
    u.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    u.ReleaseDC.restype = ctypes.c_int
    u.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    u.PrintWindow.restype = wintypes.BOOL
    u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    u.GetWindowRect.restype = wintypes.BOOL
    u.IsIconic.argtypes = [wintypes.HWND]
    u.IsIconic.restype = wintypes.BOOL
    u.EnumChildWindows.argtypes = [wintypes.HWND, _CHILDPROC, wintypes.LPARAM]
    u.EnumChildWindows.restype = wintypes.BOOL
    u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u.GetClassNameW.restype = ctypes.c_int
    try:
        u.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        u.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    except AttributeError:
        pass
    g.CreateCompatibleDC.argtypes = [wintypes.HDC]
    g.CreateCompatibleDC.restype = wintypes.HDC
    g.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    g.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    g.SelectObject.restype = wintypes.HGDIOBJ
    g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    g.DeleteObject.restype = wintypes.BOOL
    g.DeleteDC.argtypes = [wintypes.HDC]
    g.DeleteDC.restype = wintypes.BOOL
    g.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                            ctypes.POINTER(_BMI), wintypes.UINT]
    g.GetDIBits.restype = ctypes.c_int
    _gdi_ready = (u, g)
    return _gdi_ready


def _rect(u, hwnd):
    r = wintypes.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(r))
    return r


def _drawing_area(u, hwnd):
    """자식 창 중 가장 큰 MDIClient의 화면 사각형."""
    best = []

    def visit(child, _lp):
        buf = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(child, buf, 64)
        if buf.value == "MDIClient":
            r = _rect(u, child)
            best.append(((r.right - r.left) * (r.bottom - r.top), (r.left, r.top, r.right, r.bottom)))
        return True

    u.EnumChildWindows(hwnd, _CHILDPROC(visit), 0)
    if not best:
        return None
    best.sort(reverse=True)
    return best[0][1] if best[0][0] > 0 else None


def snap_acad_frame(hwnd, png_path):
    """PrintWindow로 창을 메모리에 그려 받은 뒤 MDIClient 부분만 잘라 PNG 파일로 남긴다(창 순서는 건드리지 않음)."""
    from PIL import Image

    u, g = _gdi()
    if not hwnd or not window_alive(hwnd):
        raise RuntimeError("AutoCAD 주 창이 보이지 않습니다. AutoCAD 실행 여부를 살펴보세요.")
    if u.IsIconic(hwnd):
        raise ValueError("AutoCAD 창이 최소화되어 있습니다. 창을 복원한 뒤 다시 부르세요.")
    old_ctx = None
    try:
        # 배율 125%·150% 화면에서 창 크기를 논리 픽셀로 받아 잘리는 것을 막는다
        old_ctx = u.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    except AttributeError:
        pass
    try:
        wr = _rect(u, hwnd)
        w, h = wr.right - wr.left, wr.bottom - wr.top
        if w <= 0 or h <= 0:
            raise RuntimeError("AutoCAD 창 크기를 읽지 못했습니다. 잠시 뒤 다시 부르세요.")
        wdc = u.GetWindowDC(hwnd)
        mdc = g.CreateCompatibleDC(wdc)
        bmp = g.CreateCompatibleBitmap(wdc, w, h)
        prev = g.SelectObject(mdc, bmp)
        try:
            u.PrintWindow(hwnd, mdc, 2)  # 2 = PW_RENDERFULLCONTENT
            bmi = _BMI()
            bmi.bmiHeader.biSize = ctypes.sizeof(_BIH)
            bmi.bmiHeader.biWidth = w
            bmi.bmiHeader.biHeight = -h  # 음수면 위에서 아래로 줄이 놓인다
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            buf = ctypes.create_string_buffer(w * h * 4)
            got = g.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bmi), 0)
        finally:
            g.SelectObject(mdc, prev)
            g.DeleteObject(bmp)
            g.DeleteDC(mdc)
            u.ReleaseDC(hwnd, wdc)
        if got <= 0:
            raise RuntimeError("창 그림을 받지 못했습니다. 잠시 뒤 다시 부르세요.")
        area = _drawing_area(u, hwnd)
    finally:
        if old_ctx:
            try:
                u.SetThreadDpiAwarenessContext(ctypes.c_void_p(old_ctx))
            except Exception:  # noqa: BLE001
                pass
    img = Image.frombuffer("RGB", (w, h), buf.raw, "raw", "BGRX", 0, 1)
    blank = "AutoCAD 화면이 아직 그려지지 않았습니다. 잠시 뒤 다시 부르세요."
    if img.getbbox() is None:
        raise RuntimeError(blank)
    cropped = False
    if area:
        box = (max(0, area[0] - wr.left), max(0, area[1] - wr.top), min(w, area[2] - wr.left), min(h, area[3] - wr.top))
        if box[2] > box[0] and box[3] > box[1]:
            img = img.crop(box)
            cropped = True
            if img.getbbox() is None:
                raise RuntimeError(blank)
    folder = os.path.dirname(png_path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    img.save(png_path, "PNG")
    return {"png": png_path, "width": img.width, "height": img.height, "bytes": os.path.getsize(png_path),
            "cropped": cropped}


# ====== 제어기

class CadLink:
    """도구가 쓰는 AutoCAD 제어기. 메서드는 COM 작업 스레드에서 불린다."""

    def __init__(self):
        self._app = None
        self._hwnd = 0
        self.worker = DeskThread(self)

    # ---- 연결

    @property
    def attached(self):
        return self._app is not None

    def _forget(self, why=""):
        if self._app is not None:
            log.warning("AutoCAD 연결을 버림: %s", why)
        self._app = None
        _ICAD["lib"] = None

    def attach(self):
        if self._app is not None:
            return self._app
        got = attach_running()
        # 종류 기록은 이 연결(COM 전용 스레드)에서만 한다 — BC 명령 쪽 연결이 덮어쓰지 않게
        _ICAD["lib"] = _kind_lib(_raw(got))
        app = RetryingCom(_raw(got), self)
        try:
            self._hwnd = int(_raw(app).HWND)
        except Exception:  # noqa: BLE001 — 창 핸들은 COM 없이도 찾을 수 있다
            # IntelliCAD 계열은 응용 프로그램 창 핸들이 없어 문서 창의 맨 위 창을 쓴다
            # (AutoCAD가 함께 켜져 있어도 창 목록에서 엉뚱한 쪽을 잡지 않게)
            try:
                self._hwnd = root_window(int(_raw(app).ActiveDocument.HWND))
            except Exception:  # noqa: BLE001 — 열린 도면이 없으면 창 목록에서 찾는다
                self._hwnd = 0
            self._hwnd = self._hwnd or find_main_window(_kind())
        self._app = app
        return app

    def kind(self):
        """붙은 CAD 종류 'acad'·'icad'. 붙을 CAD가 없으면 None — 화면 없이 파일만 다루는 BC 명령도 있어 여기서는 오류로 보지 않는다
        (CAD가 필요한 명령은 뒤에서 연결 오류를 그대로 낸다)."""
        try:
            self.attach()
        except Exception:  # noqa: BLE001 — 위 설명대로 None
            return None
        return _kind()

    @property
    def active_doc(self):
        app = self.attach()
        if int(app.Documents.Count) == 0:
            raise ValueError("활성 도면이 하나도 없습니다. 도면을 하나 열거나 new_drawing으로 새로 만드세요.")
        return app.ActiveDocument

    def main_window(self):
        if self._app is not None and self._hwnd and window_alive(self._hwnd):
            return self._hwnd
        return find_main_window(_kind())

    def idle_doc(self, doc=None):
        d = doc if doc is not None else self.active_doc
        busy = int(d.GetVariable("CMDACTIVE"))
        calm = self._quiet()
        if busy or not calm:
            names = str(d.GetVariable("CMDNAMES") or "")
            raise CadBusyError("AutoCAD에서 명령이 진행 중입니다(%s). 사용자에게 알리고, 명령이 끝나거나 취소된 뒤 다시 요청하세요."
                               % (names or "명령 이름 없음"))
        return d

    def _quiet(self):
        """CAD가 쉬는 중인가. IntelliCAD 계열에는 이 물음이 없어 참으로 둔다(CMDACTIVE는 부르는 쪽이 본다)."""
        app = self.attach()
        if _ICAD["lib"] is not None:
            return True
        return bool(app.GetAcadState().IsQuiescent)

    def lisp_rows(self, body, doc=None, timeout_s=45.0):
        d = self.idle_doc() if doc is None else doc
        return execute(d, self.main_window(), QUERY_LISP + body, timeout_s)

    @contextlib.contextmanager
    def undo_block(self, doc):
        doc.StartUndoMark()
        try:
            yield
        finally:
            try:
                doc.EndUndoMark()
            except Exception as exc:  # noqa: BLE001 — 끝 표시 실패로 작업 결과까지 버리지 않는다
                log.warning("UNDO 끝 표시 실패: %s", exc)

    # ---- 진단

    def diagnose(self):
        try:
            app = self.attach()
        except Exception as exc:  # noqa: BLE001
            return {"attached": False, "error": str(exc)}
        try:
            _raw(app).Version  # 감싸개 없이 한 번 — 죽은 연결을 바로 알아내려고
        except Exception as exc:  # noqa: BLE001
            if link_lost(exc):
                self._forget("진단 중 끊김 확인")
                try:
                    app = self.attach()
                except Exception as exc2:  # noqa: BLE001
                    return {"attached": False, "error": str(exc2)}
        focus = input_focus(self.main_window())
        if dialog_in_front(focus):
            return {"attached": True, "responsive": False, "dialog": focus.get("top_title", ""),
                    "hint": "AutoCAD에 대화창이 떠 있어 COM 호출이 거절됩니다. 사용자에게 창을 닫아 달라고 하세요."}
        out = {"attached": True, "version": str(app.Version)}
        out["docs"] = int(app.Documents.Count)
        if out["docs"]:
            t0 = time.perf_counter()
            doc = app.ActiveDocument
            out["latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            out["dwg"] = str(doc.Name)
            out["dwg_path"] = str(doc.FullName)
            out["in_command"] = int(doc.GetVariable("CMDACTIVE"))
        else:
            out["dwg"] = None
        out["idle"] = self._quiet()
        out["responsive"] = True
        return out

    def ping(self):
        app = self.attach()
        dwg = str(app.ActiveDocument.Name) if int(app.Documents.Count) else None
        return {"ok": True, "dwg": dwg, "version": str(app.Version)}

    def cad_info(self):
        app = self.attach()
        out = {"product": str(app.Caption), "version": str(app.Version), "dwg": None, "dwg_path": None}
        if int(app.Documents.Count):
            d = app.ActiveDocument
            out["dwg"], out["dwg_path"] = str(d.Name), str(d.FullName)
        return out

    # ---- 도면

    def list_docs(self):
        app = self.attach()
        docs = app.Documents
        active = str(app.ActiveDocument.Name) if int(docs.Count) else ""
        out = []
        for d in docs:
            nm = str(d.Name)
            out.append({"name": nm, "path": str(d.FullName or ""), "active": nm == active})
        return {"docs": out}

    def _await_front(self, name, limit_s):
        app = self.attach()
        end = time.monotonic() + limit_s
        while True:
            try:
                ad = app.ActiveDocument
                if str(ad.Name).lower() == name.lower():
                    int(ad.ModelSpace.Count)  # 모형 공간까지 읽혀야 다음 도구가 바로 쓸 수 있다
                    return ad
            except Exception as exc:  # noqa: BLE001 — 열리는 중에는 잠깐 실패한다
                if link_lost(exc):
                    raise
            if time.monotonic() > end:
                raise CadBusyError("도면 '%s'이 %.0f초 안에 준비되지 않았습니다. AutoCAD 화면을 확인한 뒤 다시 부르세요."
                                   % (name, limit_s))
            time.sleep(0.3)

    def activate(self, name):
        app = self.attach()
        key = name.strip().lower()
        docs = list(app.Documents)
        pick = None
        for d in docs:
            if str(d.Name).lower() == key:
                pick = d
                break
        if pick is None:
            for d in docs:
                if key in str(d.Name).lower() or key in str(d.FullName or "").lower():
                    pick = d
                    break
        if pick is None:
            raise ValueError("'%s'에 맞는 열린 도면이 없습니다. list_documents로 이름을 확인하세요." % name)
        pick.Activate()
        ad = self._await_front(str(pick.Name), 30)
        return {"active": str(ad.Name), "dwg": str(ad.Name)}

    def open_dwg(self, path, read_only):
        full = os.path.abspath(path)
        if not os.path.isfile(full):
            raise ValueError("파일이 없습니다: %s. 경로를 확인하세요." % full)
        app = self.attach()
        docs = app.Documents
        for d in docs:
            if os.path.normcase(str(d.FullName or "")) == os.path.normcase(full):
                d.Activate()
                ad = self._await_front(str(d.Name), 60)
                return {"dwg": str(ad.Name), "path": full, "read_only": bool(ad.ReadOnly), "already_open": True}
        if int(docs.Count):
            self.idle_doc()
        d = docs.Open(full, bool(read_only))
        ad = self._await_front(str(d.Name), 60)
        return {"dwg": str(ad.Name), "path": full, "read_only": bool(ad.ReadOnly)}

    def save(self, path):
        doc = self.idle_doc()
        if path:
            full = os.path.abspath(path)
            ext = os.path.splitext(full)[1].lower()
            if ext != ".dwg" and ext != ".dxf":
                raise ValueError("확장자가 %s입니다. path는 .dwg나 .dxf로 끝나야 합니다." % (ext or "없음"))
            me = str(doc.Name)
            for d in self.attach().Documents:
                if str(d.Name) != me and os.path.normcase(str(d.FullName or "")) == os.path.normcase(full):
                    raise ValueError("그 파일은 다른 열린 도면(%s)이 쓰고 있습니다. 그 도면을 닫거나 다른 이름으로 저장하세요."
                                     % d.Name)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            if ext == ".dxf":
                doc.SaveAs(full, 65)  # 65 = ac2018_dxf
            else:
                doc.SaveAs(full)
        else:
            if int(doc.GetVariable("DWGTITLED")) == 0:
                raise ValueError("한 번도 저장하지 않은 도면이라 제자리 저장을 할 수 없습니다. path에 저장할 파일 경로를 주세요.")
            if bool(doc.ReadOnly):
                raise ValueError("이 도면은 읽기 전용으로 열려 있어 덮어쓸 수 없습니다. path에 새 파일 경로를 주세요.")
            doc.Save()
        return {"saved": str(doc.FullName), "dwg": str(doc.Name)}

    def close(self, save):
        doc = self.idle_doc()
        name = str(doc.Name)
        saved = False
        if save:
            if int(doc.GetVariable("DWGTITLED")) == 0 or bool(doc.ReadOnly):
                raise ValueError("이 도면은 제자리 저장을 할 수 없습니다(새 도면이거나 읽기 전용). save_drawing(path)로 먼저 "
                                 "저장하거나, 버려도 되면 save=false로 닫으세요.")
            doc.Save()
            saved = True
        doc.Close(False)  # 늘 '저장 안 함'으로 닫아 묻는 창이 뜨지 않게 한다
        return {"closed": name, "saved": saved}

    def new_doc(self):
        app = self.attach()
        if int(app.Documents.Count):
            self.idle_doc()
        d = app.Documents.Add()
        ad = self._await_front(str(d.Name), 60)
        return {"dwg": str(ad.Name)}

    def drawing_info(self):
        doc = self.idle_doc()
        gv = doc.GetVariable
        out = {"dwg": str(doc.Name), "path": str(doc.FullName or ""), "saved": int(gv("DBMOD")) == 0,
               "read_only": bool(doc.ReadOnly), "titled": int(gv("DWGTITLED")) == 1}
        lo, hi = gv("EXTMIN"), gv("EXTMAX")
        if lo[0] <= hi[0] and lo[1] <= hi[1]:
            out["extents"] = {"min": _xyz(lo), "max": _xyz(hi)}
        out["limits"] = {"min": _xy(gv("LIMMIN")), "max": _xy(gv("LIMMAX"))}
        out["model_count"] = int(doc.ModelSpace.Count)
        out["current_layer"] = str(gv("CLAYER"))
        out["insunits"] = int(gv("INSUNITS"))
        return out

    # ---- 레이어

    def layers(self):
        doc = self.idle_doc()
        cur = str(doc.GetVariable("CLAYER")).lower()
        out = []
        for lay in doc.Layers:
            aci, rgb = _paint_of(lay)
            row = {"name": str(lay.Name), "on": bool(lay.LayerOn), "frozen": bool(lay.Freeze), "locked": bool(lay.Lock),
                   "color": aci}
            if rgb:
                row["rgb"] = rgb
            row["linetype"] = str(lay.Linetype)
            row["lineweight"] = int(lay.Lineweight)
            row["current"] = row["name"].lower() == cur
            out.append(row)
        return {"layers": out}

    def _find_layer(self, doc, name):
        return _named(doc.Layers, name)

    def set_layer(self, name, aci, rgb, on, frozen, locked, linetype, lineweight):
        doc = self.idle_doc()
        lay = self._find_layer(doc, name)
        if frozen and str(doc.GetVariable("CLAYER")).lower() == name.lower():
            raise ValueError("지금 현재 레이어라서 동결이 안 됩니다. set_active_layer로 다른 레이어를 현재로 둔 다음 다시 하세요.")
        changed = []
        with self.undo_block(doc):
            created = lay is None
            if created:
                lay = doc.Layers.Add(name)
            if rgb is not None:
                tc = lay.TrueColor
                tc.SetRGB(*rgb)
                lay.TrueColor = tc
                changed.append("rgb")
            elif aci is not None:
                tc = lay.TrueColor
                tc.ColorIndex = aci
                lay.TrueColor = tc
                changed.append("color")
            if on is not None:
                lay.LayerOn = bool(on)
                changed.append("on")
            if frozen is not None:
                lay.Freeze = bool(frozen)
                changed.append("frozen")
            if locked is not None:
                lay.Lock = bool(locked)
                changed.append("locked")
            if linetype:
                lay.Linetype = self._lt_ready(doc, linetype)
                changed.append("linetype")
            if lineweight is not None:
                lay.Lineweight = lineweight
                changed.append("lineweight")
        return {"layer": str(lay.Name), "created": created, "changed": changed, "dwg": str(doc.Name)}

    def make_layer_current(self, name):
        doc = self.idle_doc()
        lay = self._find_layer(doc, name)
        if lay is None:
            raise ValueError("레이어 '%s'가 없습니다. set_layer로 먼저 만드세요." % name)
        if bool(lay.Freeze):
            raise ValueError("레이어 '%s'는 동결되어 현재 레이어로 둘 수 없습니다. set_layer(frozen=false)로 푼 뒤 다시 하세요." % name)
        doc.ActiveLayer = lay
        return {"current_layer": str(doc.GetVariable("CLAYER")), "dwg": str(doc.Name)}

    # ---- 공간·스타일

    def _space(self, doc, space):
        want = (space or "model").strip()
        if want.lower() in ("model", "모형", ""):
            return doc.ModelSpace, None
        names = []
        for lo in doc.Layouts:
            nm = str(lo.Name)
            if bool(lo.ModelType):
                if nm.lower() == want.lower():
                    return doc.ModelSpace, None
                continue
            names.append(nm)
            if nm.lower() == want.lower():
                return lo.Block, nm
        raise ValueError("배치 '%s'를 찾지 못했습니다. 있는 배치: %s. get_layouts로 이름을 확인하세요."
                         % (space, ", ".join(names) or "없음"))

    def _tab_for_query(self, doc, space):
        """조회용 배치 이름(대소문자 맞춘 실제 이름). model이면 None, all이면 '*'."""
        want = (space or "model").strip()
        if want.lower() in ("model", "모형", ""):
            return None
        if want.lower() == "all" or want == "*":
            return "*"
        return self._space(doc, want)[1]

    def _lt_ready(self, doc, name):
        if name.lower() in ("bylayer", "byblock", "continuous"):
            return name
        lts = doc.Linetypes
        got = _named(lts, name)
        if got is not None:
            return str(got.Name)
        iso = int(doc.GetVariable("MEASUREMENT")) == 1
        if _ICAD["lib"] is not None:
            # IntelliCAD 계열은 선종류 파일 이름이 다르고, 찾은 전체 경로를 줘야 불러온다
            lin = "icadiso.lin" if iso else "icad.lin"
            lin = str(doc.Utility.FindFile(lin) or lin)
        else:
            lin = "acadiso.lin" if iso else "acad.lin"
        try:
            lts.Load(name, lin)
        except pywintypes.com_error:
            raise ValueError("선종류 '%s'를 %s에서 찾지 못했습니다. 이름을 확인하세요(예: DASHED, CENTER, HIDDEN)." % (name, lin))
        return name

    def _dress(self, ent, doc, st):
        if st.layer:
            if self._find_layer(doc, st.layer) is None:
                doc.Layers.Add(st.layer)
            ent.Layer = st.layer
        if st.rgb is not None:
            tc = ent.TrueColor
            tc.SetRGB(*st.rgb)
            ent.TrueColor = tc
        elif st.aci is not None:
            tc = ent.TrueColor
            tc.ColorIndex = st.aci
            ent.TrueColor = tc
        if st.linetype:
            ent.Linetype = self._lt_ready(doc, st.linetype)
        if st.lineweight is not None:
            self._set_lineweight(ent, doc, st.lineweight)

    def _set_lineweight(self, ent, doc, lw):
        """개체 선가중치. IntelliCAD 계열은 COM으로 넣으면 오류가 나서 DXF 370번 그룹을 LISP로 바꾼다."""
        if _ICAD["lib"] is None:
            ent.Lineweight = lw
            return
        rows = self.lisp_rows('(setq _e (handent "%s") _ed (entget _e) _g (cons 370 %d))'
                              '(mcp-out (if (and _ed (entmod (if (assoc 370 _ed) (subst _g (assoc 370 _ed) _ed)'
                              ' (append _ed (list _g))))) "1" "0"))'
                              % (lisp_quote(str(ent.Handle)), int(lw)), doc=doc)
        if rows != ["1"]:
            raise ValueError("%s의 선가중치를 바꾸지 못했습니다. 잠긴 레이어에 있는지 살펴보세요." % ent.Handle)

    @staticmethod
    def _drop(*ents):
        for e in ents:
            try:
                e.Delete()
            except Exception as exc:  # noqa: BLE001 — 정리하다 생긴 오류는 기록만 하고, 위로는 처음 오류를 그대로 올린다
                log.warning("만들다 만 개체 지우기 실패: %s", exc)

    def _result(self, ent, doc, layout, **extra):
        out = {"handle": str(ent.Handle), "type": dxf_name(str(ent.ObjectName)), "dwg": str(doc.Name)}
        if layout:
            out["space"] = layout
        out.update(extra)
        return out

    def _draw(self, space, st, add, after=None):
        """개체를 정한 공간에 만들고 후처리·스타일까지 마친다. 그 사이 실패하면 이번에 만든 개체 하나만 없앤다."""
        doc = self.idle_doc()
        blk, layout = self._space(doc, space)
        with self.undo_block(doc):
            ent = add(blk)
            try:
                if after is not None:
                    after(ent)
                self._dress(ent, doc, st)
            except Exception:
                self._drop(ent)
                raise
        return doc, ent, layout

    # ---- 작도

    def put_line(self, p1, p2, st, space):
        doc, ent, lay = self._draw(space, st, lambda b: b.AddLine(_v3(p1), _v3(p2)))
        return self._result(ent, doc, lay, length=float(ent.Length))

    def put_pline(self, pts, closed, st, space):
        flat = [c for p in pts for c in (p[0], p[1])]

        def after(e):
            if closed:
                e.Closed = True

        doc, ent, lay = self._draw(space, st, lambda b: b.AddLightWeightPolyline(_vflat(flat)), after)
        return self._result(ent, doc, lay, vertex_count=len(pts))

    def put_circle(self, c, r, st, space):
        doc, ent, lay = self._draw(space, st, lambda b: b.AddCircle(_v3(c), r))
        return self._result(ent, doc, lay)

    def put_arc(self, c, r, a0, a1, st, space):
        doc, ent, lay = self._draw(space, st, lambda b: b.AddArc(_v3(c), r, math.radians(a0), math.radians(a1)))
        return self._result(ent, doc, lay, arc_length=float(ent.ArcLength))

    def put_ellipse(self, c, major, ratio, st, space):
        doc, ent, lay = self._draw(space, st, lambda b: b.AddEllipse(_v3(c), _vec(major), ratio))
        return self._result(ent, doc, lay)

    def _check_style_name(self, doc, style):
        if not style:
            return
        if _named(doc.TextStyles, style) is None:
            raise ValueError("'%s'라는 문자 스타일은 이 도면에 없습니다. get_text_styles로 이름을 보거나 set_text_style로 새로 "
                             "만든 뒤 쓰세요." % style)

    def put_text(self, text, p, height, rotation, style, align, st, space):
        doc = self.idle_doc()
        self._check_style_name(doc, style)

        def after(e):
            if style:
                e.StyleName = style
            if rotation:
                e.Rotation = math.radians(rotation)
            code = _ALIGN.get(align or "L", 0)
            if code:
                e.Alignment = code
                e.TextAlignmentPoint = _v3(p)

        doc, ent, lay = self._draw(space, st, lambda b: b.AddText(text, _v3(p), height), after)
        res = self._result(ent, doc, lay)
        warn = self._hangul_note(doc, style, text)
        if warn:
            res["font_warning"] = warn
        return res

    def put_mtext(self, text, p, height, width, style, attach, st, space):
        doc = self.idle_doc()
        self._check_style_name(doc, style)

        def after(e):
            if style:
                e.StyleName = style
            e.Height = height
            if attach:
                e.AttachmentPoint = _ATTACH[attach]
                e.InsertionPoint = _v3(p)  # 붙임점을 바꾸면 위치가 밀리므로 다시 놓는다

        doc, ent, lay = self._draw(space, st, lambda b: b.AddMText(_v3(p), width, text), after)
        res = self._result(ent, doc, lay)
        warn = self._hangul_note(doc, style, text)
        if warn:
            res["font_warning"] = warn
        return res

    # ---- 문자 스타일

    _STYLE_BODY = (
        # 모양 파일 항목(70번 비트 1)과 이름 없는 항목은 건너뛰고, 트루타입 이름은 ACAD 확장 자료의 첫 1000번 값에서 읽는다
        "(setq _rewind T)"
        "(while (setq _rec (tblnext \"STYLE\" _rewind))"
        " (setq _rewind nil _nm (cdr (assoc 2 _rec)) _tf \"\")"
        " (cond ((= _nm \"\")) ((= 1 (logand 1 (cdr (assoc 70 _rec)))))"
        "  (T (setq _xd (cdr (assoc -3 (entget (tblobjname \"STYLE\" _nm) (list \"ACAD\")))))"
        "   (foreach _pair (if _xd (cdr (car _xd)))"
        "    (if (and (= _tf \"\") (= 1000 (car _pair))) (setq _tf (cdr _pair))))"
        "   (mcp-row (append (list _nm) (mapcar (function (lambda (k) (if (assoc k _rec) (cdr (assoc k _rec)) \"\"))) (list 3 4))"
        "    (list _tf (cdr (assoc 40 _rec)) (cdr (assoc 41 _rec))))))))"
        "(mcp-out (strcat \"#CUR\" mcp-tab (getvar \"TEXTSTYLE\")))"
    )

    def _style_table(self, doc):
        rows = self.lisp_rows(self._STYLE_BODY, doc, 20)
        cur = ""
        out = []
        for ln in rows:
            c = ln.split("\t")
            if c[0] == "#CUR":
                cur = c[1] if len(c) > 1 else ""
                continue
            c += [""] * (6 - len(c))
            font, big, face = c[1], c[2], c[3]
            row = {"name": c[0], "font_file": font, "bigfont_file": big}
            if face:
                row["typeface"] = face
            row["height"] = _num_or_none(c[4]) or 0.0
            row["width"] = _num_or_none(c[5]) or 1.0
            row["korean_ok"] = bool(face) or font.lower().endswith(_FONT_EXT) or bool(big)
            out.append(row)
        for row in out:
            row["current"] = row["name"].lower() == cur.lower()
        return out

    def text_styles(self):
        doc = self.idle_doc()
        return {"styles": self._style_table(doc), "dwg": str(doc.Name)}

    def _hangul_note(self, doc, style, text):
        if not _HANGUL.search(text or ""):
            return None
        try:
            name = style or str(doc.GetVariable("TEXTSTYLE"))
            for row in self._style_table(doc):
                if row["name"].lower() == name.lower():
                    if row["korean_ok"]:
                        return None
                    return ("'%s' 스타일은 한글을 그릴 글꼴이 없어 글자가 ?로 나올 수 있습니다. get_text_styles로 살피고 "
                            "set_text_style로 한글용 스타일을 만들어 style에 넘기세요." % row["name"])
        except Exception as exc:  # noqa: BLE001 — 경고 확인 실패로 작도 결과를 버리지 않는다
            log.warning("글꼴 확인 실패: %s", exc)
        return None

    def set_text_style(self, name, typeface, font_file, bigfont_file):
        doc = self.idle_doc()
        styles = doc.TextStyles
        sty = _named(styles, name)
        created = sty is None
        ttf = _ttf_file(typeface) if typeface and _ICAD["lib"] is not None else None
        with self.undo_block(doc):
            if sty is None:
                sty = styles.Add(name)
            if ttf:
                sty.FontFile = ttf  # IntelliCAD 계열에는 SetFont가 없다
            elif typeface:
                sty.SetFont(typeface, False, False, 129, 34)  # 129 = 한글 문자셋
            else:
                if font_file:
                    sty.FontFile = font_file
                if bigfont_file is not None:
                    sty.BigFontFile = bigfont_file
        out = {"name": str(sty.Name), "created": created, "font_file": str(sty.FontFile or ""),
               "bigfont_file": str(sty.BigFontFile or "")}
        if typeface:
            out["typeface"] = typeface
        out["dwg"] = str(doc.Name)
        return out

    # ---- 해치·치수·지시선

    def hatch_points(self, pts, pattern, scale, st, space):
        doc = self.idle_doc()
        blk, layout = self._space(doc, space)
        flat = [c for p in pts for c in (p[0], p[1])]
        with self.undo_block(doc):
            edge = blk.AddLightWeightPolyline(_vflat(flat))
            made = [edge]
            try:
                edge.Closed = True
                if st.layer:
                    if self._find_layer(doc, st.layer) is None:
                        doc.Layers.Add(st.layer)
                    edge.Layer = st.layer
                h = blk.AddHatch(1, pattern, True)
                made.append(h)
                h.AppendOuterLoop(_vobjs([edge]))
                if pattern.upper() != "SOLID":
                    h.PatternScale = scale
                self._dress(h, doc, st)
                _evaluate(h)
            except Exception:
                self._drop(*reversed(made))
                raise
        return self._result(h, doc, layout, boundary_handle=str(edge.Handle))

    def hatch_handles(self, handles, pattern, scale, st):
        doc = self.idle_doc()
        ok_types = ("AcDbPolyline", "AcDb2dPolyline", "AcDbCircle", "AcDbEllipse", "AcDbSpline")
        objs = []
        for hd in handles:
            o = self._by_handle(doc, hd)
            on = str(o.ObjectName)
            if on not in ok_types:
                raise ValueError("%s(%s)는 해치 경계가 될 수 없습니다. 경계로는 닫힌 LWPOLYLINE·POLYLINE·CIRCLE·ELLIPSE·SPLINE만 "
                                 "받습니다." % (hd, dxf_name(on)))
            if on in ("AcDbPolyline", "AcDb2dPolyline", "AcDbSpline") and not bool(o.Closed):
                raise ValueError("%s는 닫혀 있지 않습니다. 닫힌 경계를 주세요." % hd)
            objs.append(o)
        blk = doc.ObjectIdToObject(objs[0].OwnerID)
        layout = None
        try:
            if bool(blk.IsLayout) and not bool(blk.Layout.ModelType):
                layout = str(blk.Layout.Name)
        except Exception:  # noqa: BLE001
            pass
        with self.undo_block(doc):
            h = blk.AddHatch(1, pattern, True)
            try:
                h.AppendOuterLoop(_vobjs(objs[:1]))
                for hole in objs[1:]:
                    h.AppendInnerLoop(_vobjs([hole]))
                if pattern.upper() != "SOLID":
                    h.PatternScale = scale
                self._dress(h, doc, st)
                _evaluate(h)
            except Exception:
                self._drop(h)
                raise
        return self._result(h, doc, layout)

    def put_dimension(self, p1, p2, loc, kind, angle, dimscale, text_height, st, space):
        rot = {"horizontal": 0.0, "vertical": math.pi / 2, "rotated": math.radians(angle)}

        def add(b):
            if kind == "aligned":
                return b.AddDimAligned(_v3(p1), _v3(p2), _v3(loc))
            return b.AddDimRotated(_v3(p1), _v3(p2), _v3(loc), rot[kind])

        def after(d):
            if dimscale is not None:
                d.ScaleFactor = dimscale
            if text_height is not None:
                d.TextHeight = text_height

        doc, ent, lay = self._draw(space, st, add, after)
        return self._result(ent, doc, lay, measurement=float(ent.Measurement))

    def put_leader(self, pts, text, text_height, arrow, style, st, space):
        if _ICAD["lib"] is not None:
            return self._put_leader_plain(pts, text, text_height, arrow, style, st, space)
        doc = self.idle_doc()
        self._check_style_name(doc, style)
        flat = [c for p in pts for c in (p[0], p[1], p[2])]
        line_index = [0]

        def add(b):
            try:
                got = b.AddMLeader(_vflat(flat, 3), 0)
            except pywintypes.com_error:
                got = b.AddMLeader(_vflat(flat, 3), VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0))
            if isinstance(got, tuple):
                line_index[0] = int(got[1]) if len(got) > 1 and isinstance(got[1], int) else 0
                return got[0]
            return got

        def after(m):
            m.ContentType = 2  # 2 = MTEXT 내용
            if style:
                m.TextStyleName = style
            m.TextString = text
            m.TextHeight = text_height
            m.ArrowheadSize = arrow
            if pts[-1][0] < pts[-2][0]:
                # AutoCAD는 꺾임을 늘 오른쪽에 붙여 문자가 선을 넘으므로, 왼쪽으로 가는 지시선은 방향을 뒤집고 꼭짓점을 다시 넣는다
                m.SetDoglegDirection(0, _v3((-1.0, 0.0, 0.0)))
                m.SetLeaderLineVertices(line_index[0], _vflat(flat, 3))

        doc, ent, lay = self._draw(space, st, add, after)
        res = self._result(ent, doc, lay)
        warn = self._hangul_note(doc, style, text)
        if warn:
            res["font_warning"] = warn
        return res

    def _put_leader_plain(self, pts, text, text_height, arrow, style, st, space):
        """다중 지시선이 없는 CAD(IntelliCAD 계열)용: MTEXT 하나와 그것을 가리키는 일반 지시선(LEADER)."""
        doc = self.idle_doc()
        self._check_style_name(doc, style)
        blk, layout = self._space(doc, space)
        flat = [c for p in pts for c in (p[0], p[1], p[2])]
        left = pts[-1][0] < pts[-2][0]
        made = []
        with self.undo_block(doc):
            try:
                mt = blk.AddMText(_v3(pts[-1]), 0.0, text)
                made.append(mt)
                if style:
                    mt.StyleName = style
                mt.Height = text_height
                mt.AttachmentPoint = 6 if left else 4  # 6 = 가운데 오른쪽, 4 = 가운데 왼쪽
                mt.InsertionPoint = _v3(pts[-1])  # 붙임점을 바꾸면 위치가 밀리므로 다시 놓는다
                ld = blk.AddLeader(_vflat(flat, 3), mt, 2)  # 2 = 직선 + 화살표
                made.append(ld)
                # 일반 지시선에는 화살표 크기 속성이 없어 치수 스타일 크기를 그대로 쓴다
                self._dress(mt, doc, st)
                self._dress(ld, doc, st)
            except Exception:
                self._drop(*reversed(made))
                raise
        res = self._result(ld, doc, layout, text_handle=str(mt.Handle),
                           note="이 CAD에는 다중 지시선이 없어 MTEXT와 일반 지시선(LEADER)으로 만들었습니다. "
                                "화살표 크기는 치수 스타일 값을 따릅니다.")
        warn = self._hangul_note(doc, style, text)
        if warn:
            res["font_warning"] = warn
        return res

    def line_batch(self, lines, match_handle, st, space):
        doc = self.idle_doc()
        if st.linetype:
            self._lt_ready(doc, st.linetype)
        groups = ["(cons 0 \"LINE\")"]
        if st.rgb is not None:
            r, g, b = st.rgb
            groups.append("(cons 420 %d)" % (r * 65536 + g * 256 + b))
        else:
            groups.append("(cons 62 %d)" % (256 if st.aci is None else st.aci))
        groups.append('(cons 6 "%s")' % lisp_quote(st.linetype or "BYLAYER"))
        groups.append("(cons 370 %d)" % (-1 if st.lineweight is None else st.lineweight))
        if match_handle:
            head = ('(setq _model (handent "%s"))'
                    '(setq _model (if _model (entget _model)))'
                    '(if (null _model) (mcp-out "NOSRC"))'
                    '(setq _tgtlyr (cdr (assoc 8 _model)))'
                    '(setq _room (if (= 1 (cdr (assoc 67 _model)))'
                    ' (vl-remove nil (list (cons 67 1) (assoc 410 _model))) (list (cons 67 0))))'
                    % lisp_quote(match_handle))
            layout = None
        else:
            layout = self._tab_for_query(doc, space)
            if layout == "*":
                raise ValueError("create_line_batch의 space는 model이나 배치 이름 하나여야 합니다.")
            sp = "(list (cons 67 0))" if not layout else '(list (cons 67 1) (cons 410 "%s"))' % lisp_quote(layout)
            ly = '"%s"' % lisp_quote(st.layer) if st.layer else '(getvar "CLAYER")'
            head = "(setq _model T _tgtlyr %s _room %s)" % (ly, sp)
        data = " ".join("(%s %s %s %s)" % tuple(_lisp_num(v) for v in ln) for ln in lines)
        # 한 줄씩 만들고 곧바로 다시 읽어 확인한다. 어긋나면 멈추고 이번에 만든 것을 모두 지운다
        body = (
            head +
            "(setq _made nil _fault nil _no 0 _todo (quote (" + data + ")))"
            "(while (and _model _todo (null _fault))"
            " (setq _seg (car _todo) _todo (cdr _todo)"
            "       _from (list (car _seg) (cadr _seg) 0.0) _to (list (caddr _seg) (cadddr _seg) 0.0))"
            " (cond"
            "  ((not (entmake (append (list " + " ".join(groups) + " (cons 8 _tgtlyr)) _room (list (cons 10 _from) (cons 11 _to)))))"
            "   (setq _fault (list _no \"make\")))"
            "  (T (setq _got (entget (entlast)) _made (cons (cdr (assoc 5 _got)) _made))"
            "   (if (not (and (equal (cdr (assoc 10 _got)) _from 1e-6) (equal (cdr (assoc 11 _got)) _to 1e-6)"
            "                 (= (strcase _tgtlyr) (strcase (cdr (assoc 8 _got))))))"
            "    (setq _fault (list _no \"check\")))))"
            " (setq _no (1+ _no)))"
            "(cond"
            " (_fault (setq _gone 0)"
            "  (foreach _hd _made (setq _ent (handent _hd))"
            "   (if (and _ent (entget _ent)) (progn (entdel _ent) (setq _gone (1+ _gone)))))"
            "  (mcp-row (list \"FAIL\" (car _fault) (cadr _fault) _gone)))"
            " (T (foreach _hd (reverse _made) (mcp-row (list \"H\" _hd)))))"
        )
        rows = self.lisp_rows(body, doc, 60)
        if "NOSRC" in rows:
            raise ValueError("match_handle %s 개체를 찾지 못했습니다. 핸들을 조회 도구로 다시 받으세요." % match_handle)
        for ln in rows:
            c = ln.split("\t")
            if c[0] == "FAIL":
                why = "만들기 실패(레이어 잠김·선종류 없음 등)" if c[2] == "make" else "만든 뒤 레이어·끝점이 요청과 달랐음"
                raise RuntimeError("선 %s번째에서 %s. 이번 호출이 만든 선 %s개를 지웠습니다. 입력을 확인한 뒤 다시 보내세요."
                                   % (int(c[1]) + 1, why, c[3]))
        handles = [ln.split("\t")[1] for ln in rows if ln.startswith("H\t")]
        if len(handles) != len(lines):
            raise RuntimeError("만든 선 수(%d)가 요청 수(%d)와 다릅니다. 일부가 이미 그려졌을 수 있으니 도면을 직접 보고 판단하세요."
                               % (len(handles), len(lines)))
        return {"handles": handles, "count": len(handles), "dwg": str(doc.Name)}

    # ---- 블록

    def blocks(self):
        doc = self.idle_doc()
        out = []
        for b in doc.Blocks:
            nm = str(b.Name)
            if nm.startswith("*") or bool(b.IsLayout) or bool(b.IsXRef):
                continue
            out.append({"name": nm, "entities": int(b.Count), "origin": _xyz(b.Origin)})
        return {"blocks": out, "dwg": str(doc.Name)}

    def make_block(self, name, base):
        doc = self.idle_doc()
        if _named(doc.Blocks, name) is not None:
            return {"block": name, "created": False, "dwg": str(doc.Name)}
        with self.undo_block(doc):
            doc.Blocks.Add(_v3(base), name)
        return {"block": name, "created": True, "dwg": str(doc.Name)}

    def place_block(self, name, p, scale, rotation, st, space):
        doc = self.idle_doc()
        src = name
        if name.lower().endswith(".dwg"):
            src = os.path.abspath(name)
            if not os.path.isfile(src):
                raise ValueError("블록 도면 파일이 없습니다: %s" % src)
        else:
            if _named(doc.Blocks, name) is None:
                raise ValueError("블록 '%s'가 없습니다. get_blocks로 이름을 확인하거나 .dwg 경로를 주세요." % name)
        sx, sy, sz = scale
        doc, ent, lay = self._draw(space, st,
                                   lambda b: b.InsertBlock(_v3(p), src, sx, sy, sz, math.radians(rotation)))
        return self._result(ent, doc, lay, block=str(ent.Name))

    def _by_handle(self, doc, handle):
        try:
            return doc.HandleToObject(handle)
        except pywintypes.com_error:
            raise ValueError("핸들 %s 개체가 이 도면(%s)에 없습니다. 도면 탭이 바뀌지 않았는지 보고 조회 도구로 핸들을 다시 받으세요."
                             % (handle, doc.Name))

    def _insert(self, doc, handle):
        o = self._by_handle(doc, handle)
        if str(o.ObjectName) not in ("AcDbBlockReference", "AcDbMInsertBlock"):
            raise ValueError("%s는 %s 개체입니다. 블록 참조(INSERT) 핸들을 주세요." % (handle, dxf_name(str(o.ObjectName))))
        return o

    def _atts(self, o):
        if not bool(o.HasAttributes):
            return []
        return _many(o.GetAttributes())

    def block_attributes(self, handle):
        doc = self.idle_doc()
        o = self._insert(doc, handle)
        out = [{"tag": str(a.TagString), "value": str(a.TextString), "handle": str(a.Handle)} for a in self._atts(o)]
        return {"attributes": out, "dwg": str(doc.Name)}

    def set_attribute(self, handle, tag, value):
        doc = self.idle_doc()
        o = self._insert(doc, handle)
        atts = self._atts(o)
        for a in atts:
            if str(a.TagString).lower() == tag.lower():
                with self.undo_block(doc):
                    a.TextString = value
                return {"handle": handle, "tag": str(a.TagString), "value": str(a.TextString), "dwg": str(doc.Name)}
        have = ", ".join(str(a.TagString) for a in atts) or "없음"
        raise ValueError("태그 '%s'가 없습니다. 이 블록의 태그: %s" % (tag, have))

    # ---- 개체 상세

    def entity(self, handle):
        doc = self.idle_doc()
        o = self._by_handle(doc, handle)
        on = str(o.ObjectName)
        aci, rgb = _paint_of(o)
        out = {"handle": str(o.Handle), "type": dxf_name(on), "object_name": on, "layer": str(o.Layer), "color": aci}
        if rgb:
            out["rgb"] = rgb
        for key, attr, conv in (("linetype", "Linetype", str), ("lineweight", "Lineweight", int),
                                ("visible", "Visible", bool)):
            try:
                out[key] = conv(getattr(o, attr))
            except Exception:  # noqa: BLE001 — 종류에 따라 없는 속성
                pass
        out["box"] = _bbox(o)

        def opt(key, fn):
            try:
                out[key] = fn()
            except Exception:  # noqa: BLE001
                pass

        if on == "AcDbPolyline":
            out["vertices"] = _coords(o, 2)
            out["closed"] = bool(o.Closed)
            opt("length", lambda: float(o.Length))
            opt("elevation", lambda: float(o.Elevation))
        elif on in ("AcDb2dPolyline", "AcDb3dPolyline"):
            out["vertices"] = _coords(o, 3)
            out["closed"] = bool(o.Closed)
            opt("length", lambda: float(o.Length))
        elif on == "AcDbLine":
            out["start"], out["end"] = _xyz(o.StartPoint), _xyz(o.EndPoint)
            out["length"] = float(o.Length)
            out["angle"] = math.degrees(float(o.Angle))
        elif on in ("AcDbCircle", "AcDbArc"):
            out["center"] = _xy(o.Center)
            out["radius"] = float(o.Radius)
            if on == "AcDbArc":
                out["start_angle"] = math.degrees(float(o.StartAngle))
                out["end_angle"] = math.degrees(float(o.EndAngle))
                out["arc_length"] = float(o.ArcLength)
        elif on == "AcDbEllipse":
            out["center"] = _xyz(o.Center)
            out["major_axis"] = _xyz(o.MajorAxis)
            out["ratio"] = float(o.RadiusRatio)
        elif on in _TEXT_OBJ:
            out["text"] = str(o.TextString)
            out["point"] = _xyz(o.InsertionPoint)
            out["height"] = float(o.Height)
            out["rotation"] = math.degrees(float(o.Rotation))
            out["style"] = str(o.StyleName)
            if on == "AcDbMText":
                out["width"] = float(o.Width)
        elif on in ("AcDbBlockReference", "AcDbMInsertBlock"):
            out["block"] = str(o.Name)
            try:
                eff = str(o.EffectiveName)
                if eff != out["block"]:
                    out["effective_block"] = eff
            except Exception:  # noqa: BLE001
                pass
            out["point"] = _xyz(o.InsertionPoint)
            out["scale"] = [float(o.XScaleFactor), float(o.YScaleFactor), float(o.ZScaleFactor)]
            out["rotation"] = math.degrees(float(o.Rotation))
            out["attribute_count"] = len(self._atts(o))
        elif on == "AcDbHatch":
            out["pattern"] = str(o.PatternName)
            opt("area", lambda: float(o.Area))
        out["dwg"] = str(doc.Name)
        return out

    # ---- 편집

    def modify(self, handle, st, visible, text, height, rotation):
        doc = self.idle_doc()
        o = self._by_handle(doc, handle)
        on = str(o.ObjectName)
        is_text = on in _TEXT_OBJ
        if (text is not None or height is not None) and not is_text:
            raise ValueError("text·height는 문자 개체에만 줄 수 있습니다(%s는 %s)." % (handle, dxf_name(on)))
        if rotation is not None and not (is_text or on in ("AcDbBlockReference", "AcDbMInsertBlock")):
            raise ValueError("rotation을 바꿀 수 있는 것은 문자와 블록 참조뿐입니다. 이 개체는 rotate_entity로 돌리세요.")
        changed = []
        with self.undo_block(doc):
            self._dress(o, doc, st)
            changed += [k for k, v in (("layer", st.layer), ("rgb", st.rgb), ("linetype", st.linetype),
                                       ("lineweight", st.lineweight)) if v is not None]
            if st.aci is not None and st.rgb is None:
                changed.append("color")
            if visible is not None:
                o.Visible = bool(visible)
                changed.append("visible")
            if text is not None:
                o.TextString = text
                changed.append("text")
            if height is not None:
                o.Height = height
                changed.append("height")
            if rotation is not None:
                o.Rotation = math.radians(rotation)
                changed.append("rotation")
        return {"handle": handle, "changed": changed, "dwg": str(doc.Name)}

    def _one_edit(self, handle, fn):
        doc = self.idle_doc()
        o = self._by_handle(doc, handle)
        with self.undo_block(doc):
            extra = fn(o) or {}
        out = {"handle": handle, "dwg": str(doc.Name)}
        out.update(extra)
        return out

    def erase(self, handle):
        doc = self.idle_doc()
        o = self._by_handle(doc, handle)
        with self.undo_block(doc):
            o.Delete()
        return {"deleted": handle, "dwg": str(doc.Name)}

    def move(self, handle, d):
        return self._one_edit(handle, lambda o: o.Move(_v3((0, 0, 0)), _v3(d)))

    def copy(self, handle, d):
        doc = self.idle_doc()
        o = self._by_handle(doc, handle)
        with self.undo_block(doc):
            c = o.Copy()
            try:
                if any(d):
                    c.Move(_v3((0, 0, 0)), _v3(d))
            except Exception:
                self._drop(c)
                raise
        return {"source": handle, "handle": str(c.Handle), "dwg": str(doc.Name)}

    def rotate(self, handle, base, angle):
        return self._one_edit(handle, lambda o: o.Rotate(_v3(base), math.radians(angle)))

    def scale(self, handle, base, factor):
        return self._one_edit(handle, lambda o: o.ScaleEntity(_v3(base), factor))

    def mirror(self, handle, a, b, keep):
        doc = self.idle_doc()
        o = self._by_handle(doc, handle)
        with self.undo_block(doc):
            m = o.Mirror(_v3(a), _v3(b))
            if not keep:
                o.Delete()
        return {"source": handle, "handle": str(m.Handle), "kept_source": bool(keep), "dwg": str(doc.Name)}

    def offset(self, handle, distance):
        doc = self.idle_doc()
        o = self._by_handle(doc, handle)
        with self.undo_block(doc):
            got = o.Offset(distance)
        objs = _many(got)
        return {"source": handle, "handles": [str(x.Handle) for x in objs], "dwg": str(doc.Name)}

    def array_grid(self, handle, rows, cols, row_gap, col_gap):
        doc = self.idle_doc()
        o = self._by_handle(doc, handle)
        made = []
        with self.undo_block(doc):
            try:
                for r in range(rows):
                    for c in range(cols):
                        if r == 0 and c == 0:
                            continue
                        cp = o.Copy()
                        made.append(cp)
                        cp.Move(_v3((0, 0, 0)), _v3((c * col_gap, r * row_gap, 0.0)))
            except Exception:
                self._drop(*reversed(made))
                raise
        return {"source": handle, "handles": [str(x.Handle) for x in made], "dwg": str(doc.Name)}

    def array_round(self, handle, center, count, fill, turn):
        doc = self.idle_doc()
        o = self._by_handle(doc, handle)
        step = fill / count if abs(abs(fill) - 360.0) < 1e-9 else fill / (count - 1)
        pivot = None
        if not turn:
            bb = _bbox(o)
            if bb is None:
                raise ValueError("개체 외곽을 읽지 못해 위치만 옮기는 배열을 할 수 없습니다. rotate_items=true로 하세요.")
            pivot = ((bb[0] + bb[2]) / 2.0, (bb[1] + bb[3]) / 2.0)
        made = []
        with self.undo_block(doc):
            try:
                for i in range(1, count):
                    ang = math.radians(step * i)
                    cp = o.Copy()
                    made.append(cp)
                    if turn:
                        cp.Rotate(_v3(center), ang)
                    else:
                        dx, dy = pivot[0] - center[0], pivot[1] - center[1]
                        nx = center[0] + dx * math.cos(ang) - dy * math.sin(ang)
                        ny = center[1] + dx * math.sin(ang) + dy * math.cos(ang)
                        cp.Move(_v3((pivot[0], pivot[1], 0.0)), _v3((nx, ny, 0.0)))
            except Exception:
                self._drop(*reversed(made))
                raise
        return {"source": handle, "handles": [str(x.Handle) for x in made], "dwg": str(doc.Name)}

    def batch_edit(self, handles, mode, d=(0.0, 0.0, 0.0)):
        """여러 핸들의 지우기·옮기기·복사를 SendCommand 한 번에 처리한다. 한 개체가 실패해도 나머지는 계속한다."""
        doc = self.idle_doc()
        pts = "(vlax-3d-point 0.0 0.0 0.0) (vlax-3d-point %s %s %s)" % tuple(_lisp_num(v) for v in d)
        act = {"delete": "(vla-delete obj)",
               "move": "(vla-move obj %s)" % pts,
               "copy": "(vla-move (setq dup (vla-copy obj)) %s)" % pts}[mode]
        # 핸들 하나를 처리하는 도우미: 결과를 '위치 상태 정보' 한 줄로 쓴다. 복사 도중 실패하면 만든 사본을 치운다
        body = (
            "(defun mcpq:edit1 (pos hd / ent obj dup got why)"
            " (setq ent (handent hd))"
            " (cond"
            "  ((not (and ent (entget ent))) (mcp-row (list pos \"NONE\" \"\")))"
            "  (T (setq obj (vlax-ename->vla-object ent)"
            "           got (vl-catch-all-apply (function (lambda () " + act + "))))"
            "   (cond"
            "    ((not (vl-catch-all-error-p got)) (mcp-row (list pos \"OK\" (if dup (vla-get-handle dup) \"\"))))"
            "    (T (setq why (vl-catch-all-error-message got))"
            "     (if dup (setq why (strcat why (if (vl-catch-all-error-p (vl-catch-all-apply (function vla-delete) (list dup)))"
            "                                    \" / 사본은 남음(지우기 실패)\" \" / 만든 사본은 삭제함\"))))"
            "     (mcp-row (list pos \"FAIL\" why)))))))"
            "(setq _seq 0)"
            "(foreach _hd " + _handle_list(handles) + " (mcpq:edit1 _seq _hd) (setq _seq (1+ _seq)))"
        )
        rows = self.lisp_rows(body, doc, 300)
        parsed = []
        for ln in rows:
            c = ln.split("\t", 2)
            c += [""] * (3 - len(c))
            try:
                parsed.append((int(c[0]), c[1], c[2]))
            except ValueError:
                parsed.append((-1, c[1], c[2]))
        if [p[0] for p in parsed] != list(range(len(handles))):
            raise RuntimeError("결과 줄(%d)이 요청 핸들 수(%d)와 맞지 않습니다. 앞부분은 이미 반영됐을 수 있으니 다시 보내지 말고 "
                               "도면을 직접 보고 판단하세요." % (len(parsed), len(handles)))
        failed, done, copies = [], 0, []
        for i, state, info in parsed:
            if state == "OK":
                done += 1
                if mode == "copy":
                    copies.append({"from": handles[i], "to": info})
            elif state == "NONE":
                failed.append({"handle": handles[i], "reason": "없음(지워졌거나 이 도면의 핸들이 아님)"})
            else:
                failed.append({"handle": handles[i], "reason": info or "알 수 없는 실패"})
        out = {"deleted": done} if mode == "delete" else ({"moved": done} if mode == "move" else {"copies": copies})
        out["failed"] = failed
        out["dwg"] = str(doc.Name)
        if failed:
            out["hint"] = ("핸들은 그 도면 안에서만 뜻이 있습니다. 작업 중 다른 도면 탭으로 바뀌지 않았는지 보고, "
                           "조회 도구로 핸들을 새로 받아 다시 하세요.")
        return out

    # ---- 되돌리기

    def _tally(self, doc):
        snap = []
        for lo in doc.Layouts:
            blk = doc.ModelSpace if bool(lo.ModelType) else lo.Block
            n = int(blk.Count)
            last = str(blk.Item(n - 1).Handle) if n else ""
            snap.append((str(lo.Name), n, last))
        return sorted(snap)

    def _screen_now(self, doc):
        c = doc.GetVariable("VIEWCTR")
        return (float(c[0]), float(c[1]), float(doc.GetVariable("VIEWSIZE")))

    def _walk_history(self, command, steps):
        doc = self.idle_doc()
        ctl = int(doc.GetVariable("UNDOCTL"))
        if not ctl & 1:
            raise ValueError("이 도면은 UNDO가 꺼져 있습니다(UNDOCTL=%d). AutoCAD에서 UNDO 설정을 확인하세요." % ctl)
        if steps > 1 and ctl & 2:
            raise ValueError("UNDO가 한 번만 모드라 여러 단계를 되돌릴 수 없습니다. steps=1로 부르세요.")
        before, v0 = self._tally(doc), self._screen_now(doc)
        doc.SendCommand(command)
        after, v1 = self._tally(doc), self._screen_now(doc)
        changed = before != after
        moved = any(abs(a - b) > 1e-9 * max(1.0, abs(a), abs(b)) for a, b in zip(v0, v1))
        out = {"steps": steps, "changed": changed, "view_only": (not changed) and moved, "dwg": str(doc.Name)}
        if out["view_only"]:
            out["note"] = ("개체 수·끝 개체는 그대로이고 화면만 바뀌었습니다. 기록 맨 위가 화면 이동이었던 것으로 보입니다. "
                           "작도를 취소하려던 것이면 한 번 더 부르세요.")
        elif not changed:
            out["note"] = ("개체 수·끝 개체·화면이 모두 같습니다. 되돌릴 기록이 없었거나, 색·위치처럼 개수에 드러나지 않는 "
                           "변경이었을 수 있습니다. 필요하면 조회 도구로 확인하세요.")
        return out

    def undo(self, steps):
        return self._walk_history("_.UNDO %d\n" % steps, steps)

    def redo(self):
        return self._walk_history("_.REDO\n", 1)

    # ---- 화면

    def zoom_all(self):
        doc = self.idle_doc()
        self.attach().ZoomExtents()
        cx, cy, h = self._screen_now(doc)
        return {"center": [cx, cy], "height": h, "dwg": str(doc.Name)}

    def zoom_box(self, w):
        doc = self.idle_doc()
        self.attach().ZoomWindow(_v3((w[0], w[1])), _v3((w[2], w[3])))
        cx, cy, h = self._screen_now(doc)
        mx, my = (w[0] + w[2]) / 2.0, (w[1] + w[3]) / 2.0
        tol = max(w[2] - w[0], w[3] - w[1]) * 1e-6 + 1e-6
        return {"center": [cx, cy], "height": h, "matched": abs(cx - mx) <= tol and abs(cy - my) <= tol,
                "dwg": str(doc.Name)}

    def regen_view(self):
        doc = self.idle_doc()
        doc.Regen(0)  # 0 = 활성 뷰포트만
        return {"regenerated": True, "dwg": str(doc.Name)}

    def capture(self, png_path):
        doc = self.active_doc
        if png_path:
            full = os.path.abspath(png_path)
            if not full.lower().endswith(".png"):
                raise ValueError("png_path의 확장자가 .png가 아닙니다: %s" % png_path)
        else:
            full = os.path.join(tempfile.gettempdir(), "bc_view_%d.png" % int(time.time() * 1000))
        out = snap_acad_frame(self.main_window(), full)
        out["dwg"] = str(doc.Name)
        return out

    # ---- LISP 조회

    def _space_pairs(self, doc, space):
        lay = self._tab_for_query(doc, space)
        if lay is None:
            return [(67, 0)]
        if lay == "*":
            return []
        return [(410, wcm_literal(lay))]

    def _scan(self, pairs, start, limit, window=None, text_wild=None, text_part=None, brief=False, timeout=130.0):
        """ssget _X로 고른 뒤 조건에 맞는 것을 세고, start부터 limit개만 행으로 쓴다."""
        doc = self.idle_doc()
        conds = []
        if text_wild is not None:
            conds.append('(and (member (cdr (assoc 0 _dat)) (quote ("TEXT" "MTEXT" "ATTDEF")))'
                         ' (wcmatch (strcase (mcpq:txt _dat)) (strcase "%s")))' % lisp_quote(text_wild))
        if text_part is not None:
            conds.append('(vl-string-search (strcase "%s") (strcase (mcpq:txt _dat)))' % lisp_quote(text_part))
        win = "nil"
        if window is not None:
            win = "(list %s)" % " ".join(_lisp_num(v) for v in window)
            conds.append("(mcpq:hit (setq _bx (mcpq:box _ent _dat)) _w)")
        test = "(and %s)" % " ".join(conds) if conds else "T"
        if brief:
            emit = "(mcpq:brief _hits _dat)"
        else:
            emit = "(mcpq:row _hits _ent _dat (if _bx _bx (mcpq:box _ent _dat)))"
        # 셀 개수만큼 repeat으로 돈다. 외곽은 영역 판정에서 이미 구했으면 행 출력에서 다시 구하지 않는다
        body = (
            "(setq _sel " + _ssget_x(pairs) + " _idx -1 _hits 0 _w " + win + ")"
            "(repeat (if _sel (sslength _sel) 0)"
            " (setq _idx (1+ _idx) _bx nil _ent (ssname _sel _idx) _dat (entget _ent))"
            " (cond (" + test +
            "  (if (and (>= _hits %d) (< _hits %d)) %s) (setq _hits (1+ _hits)))))" % (start, start + limit, emit) +
            "(mcp-out (strcat \"#N\" mcp-tab (itoa _hits)))"
        )
        rows = self.lisp_rows(body, doc, timeout)
        total = 0
        out = []
        for ln in rows:
            if ln.startswith("#N\t"):
                total = int(ln[3:])
            elif brief:
                c = ln.split("\t")
                c += [""] * (5 - len(c))
                r = {"at": int(c[0]), "handle": c[1], "type": c[2], "layer": c[3]}
                if _is_paper(c[4]):
                    r["space"] = c[4]
                out.append(r)
            else:
                out.append(parse_row(ln))
        return doc, out, total

    def entities(self, layer, types, window, space, limit, start):
        doc = self.idle_doc()
        pairs = []
        if types:
            pairs.append((0, types))
        if layer:
            pairs.append((8, wcm_literal(layer)))
        pairs += self._space_pairs(doc, space)
        doc, rows, total = self._scan(pairs, start, limit, window=window)
        out = page_rows(rows, total, start)
        out["dwg"] = str(doc.Name)
        return out

    def find(self, types, layer, text, color, window, space, brief, limit, start):
        doc = self.idle_doc()
        pairs = []
        if types:
            pairs.append((0, types))
        if layer:
            pairs.append((8, layer))
        if color is not None:
            pairs.append((62, color))
        pairs += self._space_pairs(doc, space)
        doc, rows, total = self._scan(pairs, start, limit, window=window, text_wild=text or None, brief=brief)
        out = page_rows(rows, total, start)
        out["dwg"] = str(doc.Name)
        return out

    def find_words(self, text, space, limit, start):
        doc = self.idle_doc()
        pairs = [(0, "TEXT,MTEXT")] + self._space_pairs(doc, space)
        doc, rows, total = self._scan(pairs, start, limit, text_part=text)
        keep = []
        for r in rows:
            k = {"handle": r["handle"], "layer": r["layer"], "point": r.get("point"), "text": r.get("text", "")}
            if "space" in r:
                k["space"] = r["space"]
            keep.append(k)
        out = page_rows(keep, total, start)
        out["current_space"] = str(doc.GetVariable("CTAB"))
        out["dwg"] = str(doc.Name)
        return out

    def count(self, layer, types, space):
        doc = self.idle_doc()
        sp = self._space_pairs(doc, space)
        full = []
        if types:
            full.append((0, types))
        if layer:
            full.append((8, wcm_literal(layer)))
        body = ("(mcp-row (mapcar (function (lambda (s) (if s (sslength s) 0)))"
                " (list " + _ssget_x(sp) + " " + _ssget_x(full + sp) + ")))")
        rows = self.lisp_rows(body, doc, 60)
        a, b = rows[0].split("\t")[:2]
        return {"in_space": int(a), "matched": int(b), "dwg": str(doc.Name)}

    def by_handles(self, handles):
        doc = self.idle_doc()
        # 입력 위치를 함께 넘겨 빠진 핸들이 있어도 at으로 짝을 맞출 수 있게 한다
        body = ("(setq _pos -1)"
                "(foreach _hd " + _handle_list(handles) +
                " (setq _pos (1+ _pos))"
                " (cond ((null (setq _ent (handent _hd))))"
                "       ((assoc 8 (setq _dat (entget _ent))) (mcpq:row _pos _ent _dat (mcpq:box _ent _dat)))))")
        rows = [parse_row(ln) for ln in self.lisp_rows(body, doc, 130)]
        out = page_by_at(rows, len(handles))
        out["dwg"] = str(doc.Name)
        return out

    def geometry(self, handles, vertex_start, max_vertices):
        doc = self.idle_doc()
        lines = self.lisp_rows(gq.geometry_body(handles, vertex_start, max_vertices), doc, 130)
        rows = [gq.parse_geom_line(ln) for ln in lines if ln]
        out = page_by_at(rows, len(handles))
        out["dwg"] = str(doc.Name)
        return out

    def xrefs(self, max_refs):
        doc = self.idle_doc()
        lines = self.lisp_rows(gq.GEOM_DEFUN + gq.XREF_BODY, doc, 130)
        out = gq.parse_xrefs(lines, max_refs)
        out["dwg"] = str(doc.Name)
        return out

    def layouts(self, viewports, max_frozen, limit, start):
        doc = self.idle_doc()
        los = gq.layout_info(doc)
        out = {"layouts": los}
        if viewports:
            order = {lo["name"]: lo["tab_order"] for lo in los}
            lines = self.lisp_rows(gq.GEOM_DEFUN + gq.VIEWPORT_BODY, doc, 130)
            vps = gq.parse_viewports(lines, max_frozen)
            last = len(order)

            def tab_rank(vp):
                return order[vp["layout"]] if vp["layout"] in order else last, vp["layout"]

            vps = sorted(vps, key=tab_rank)
            out.update(page_rows(vps[start:start + limit], len(vps), start))
        out["dwg"] = str(doc.Name)
        return out

    def overlaps(self, layer, window, min_ratio, include_hidden, limit, start, space="model"):
        doc = self.idle_doc()
        body = gq.text_boxes_body(wcm_literal(layer) if layer else "", include_hidden, self._space_pairs(doc, space))
        lines = self.lisp_rows(body, doc, 180)
        checked, pairs = gq.find_overlaps(gq.parse_text_boxes(lines), window, min_ratio)
        out = page_rows(pairs[start:start + limit], len(pairs), start)
        out["checked"] = checked
        out["dwg"] = str(doc.Name)
        return out

    # ---- LISP 실행

    def run_code(self, code, timeout_s):
        doc = self.idle_doc()
        out = execute(doc, self.main_window(), code, timeout_s)
        return {"out": out, "dwg": str(doc.Name)}
