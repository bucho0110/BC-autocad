# Copyright © 2026 BUCHO — BUCHO 무료 공개 라이선스 (https://github.com/bucho0110/BC-autocad)
"""BC 명령 창이 AutoCAD와 이야기하는 통로. MCP 본체(src)의 연결 감싸개(cadlink)와 LISP 실행기(lispexec)를 그대로 쓴다.

- 창 프로세스는 MCP와 다른 프로세스다. COM 연결도 따로 맺는다.
- 쓰기·LISP 전에는 사람이 명령 중인지 확인한다(MCP와 같은 원칙).
- 객체 고르기(getpoint·entsel)는 LISP로 하고, 사람이 고를 때까지 기다린다(제한시간 넘으면 ESC).
"""

import pythoncom

from . import paths  # noqa: F401 — src를 sys.path에 올린다
from cadlink import LINK_LOST, attach_running  # noqa: E402
import lispexec  # noqa: E402

PICK_TIMEOUT = 600.0


class CadNotReady(RuntimeError):
    pass


def _icad_running() -> bool:
    """IntelliCAD 계열 CAD가 켜져 있는지(BC 명령을 못 쓰는 이유를 알려 주려고만 본다)."""
    try:
        import win32com.client
        win32com.client.GetActiveObject("Icad.Application")
        return True
    except Exception:  # noqa: BLE001 — 없거나 확인 못 하면 '아니오'
        return False


class Acad:
    def __init__(self):
        self.app = None
        self.hwnd = 0

    def connect(self):
        if self.app is not None:
            return self.app
        pythoncom.CoInitialize()
        try:
            self.app = attach_running("AutoCAD.Application")  # 바빠서 거절하면 기다렸다 다시 붙는다(BC 명령은 AutoCAD 전용)
        except Exception as e:
            if _icad_running():
                raise CadNotReady("BC 명령은 AutoCAD 전용입니다. 지금은 IntelliCAD 계열 CAD만 켜져 있어 BC 명령을 쓸 수 없습니다. "
                                  "작도·조회는 MCP 도구(create_* 등)로 할 수 있습니다.")
            raise CadNotReady("실행 중인 AutoCAD를 찾지 못했습니다. AutoCAD를 먼저 켜 주세요. (%s)" % e)
        self.hwnd = int(self.app.HWND)
        return self.app

    @property
    def doc(self):
        """활성 도면. AutoCAD를 다시 켜서 옛 연결이 죽었으면 한 번 다시 붙는다."""
        for attempt in (0, 1):
            try:
                return self.connect().ActiveDocument
            except CadNotReady:
                raise
            except Exception as e:
                if attempt == 0 and getattr(e, "hresult", None) in LINK_LOST:
                    self.app, self.hwnd = None, 0
                    continue
                raise CadNotReady("활성 도면이 없습니다. (%s)" % e)

    def undo_group(self):
        """여러 번 나눠 실행해도 UNDO 한 번에 되돌리게 묶는다(DTIN 배치 —)."""
        acad = self

        class _G:
            def __enter__(self):
                self.d = acad.require_idle()
                self.d.StartUndoMark()
                return self.d

            def __exit__(self, *exc):
                try:
                    self.d.EndUndoMark()
                except Exception:
                    pass
                return False
        return _G()

    def require_idle(self):
        doc = self.doc
        if int(doc.GetVariable("CMDACTIVE")):
            raise CadNotReady("AutoCAD가 명령 중입니다. 명령을 끝낸 뒤 다시 누르세요.")
        return doc

    def lisp(self, body: str, timeout_s: float = 60.0):
        """body를 실행하고 결과 줄을 돌려준다. body는 (mcp-out ...)로 결과를 쓴다."""
        doc = self.require_idle()
        return lispexec.execute(doc, self.hwnd, ensure_lib() + body, timeout_s)

    def lisp_undo(self, body: str, timeout_s: float = 60.0):
        """쓰기 작업: UNDO 한 번에 되돌릴 묶음으로 실행한다(오류 때 롤백은 LISP 실행기가 한다)."""
        doc = self.require_idle()
        doc.StartUndoMark()
        try:
            rows = []
            from .lisplib import split_forms
            for part in split_forms(body):
                rows += lispexec.execute(doc, self.hwnd, ensure_lib() + part, timeout_s)
            return rows
        finally:
            try:
                doc.EndUndoMark()
            except Exception:
                pass

    def activate(self):
        """객체를 고르게 하기 전에 AutoCAD 창을 앞으로."""
        try:
            import ctypes
            import ctypes.wintypes
            ctypes.windll.user32.SetForegroundWindow(ctypes.wintypes.HWND(self.hwnd or self.connect().HWND))
        except Exception:
            pass


def ensure_lib() -> str:
    """BC 명령 LISP 라이브러리가 이 도면에 아직 없으면 정의하는 식(파일 eval, (load) 없음)."""
    from . import lisplib
    return lisplib.ensure_expr()
