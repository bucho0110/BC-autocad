# Copyright © 2026 BUCHO — BUCHO 무료 공개 라이선스 (https://github.com/bucho0110/BC-autocad)
"""백그라운드 작도: 화면 없는 AutoCAD(accoreconsole.exe)로 도면 파일(DWG)을 만든다.

켜져 있는 AutoCAD 화면·도면·키보드는 건드리지 않는다(AutoCAD가 꺼져 있어도 된다. 설치만 되어 있으면 된다).
- LISP 본문을 UTF-8 한 줄 파일로 써 두고, 스크립트(.scr)는 그 파일을 읽어 eval만 한다(한글 그대로).
- 백그라운드에는 객체 스냅·대화창이 없어 (command ...)도 쓸 수 있다(OSMODE 0으로 시작).
- BC 명령 함수(skills/lisp)를 먼저 불러 둘 수 있다(use_skills).
- 끝나면 DWG(기본 2018 형식, save_as로 바꿈)로 저장하고, 결과 파일의 마지막 줄 DONE으로 끝까지 돌았는지 확인한다.
실측(AutoCAD 2023): 새 도면 작도·저장 약 2.4초, 한글 파일 이름·문자 정상, 스크립트가 끝나면 스스로 종료.
"""

import glob
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid

try:
    from .checks import ensure_balanced, flatten_lisp
    from .lispexec import END_MARK, ERR_MARK
except ImportError:
    from checks import ensure_balanced, flatten_lisp
    from lispexec import END_MARK, ERR_MARK

log = logging.getLogger("bc-autocad.background")
DONE = END_MARK  # 화면 있는 실행기와 같은 끝 표시를 쓴다
_FH = "bcbg:fh"  # 결과 파일 핸들(전역 — 콘솔 프로세스는 이 작업 하나만 돌고 끝난다)
_YEAR = re.compile(r"AutoCAD (\d{4})")


def find_console() -> str:
    """accoreconsole.exe 경로. 환경 변수 BC_ACCORECONSOLE이 있으면 그것, 없으면 설치된 AutoCAD 2021 이상 중 가장 새 판."""
    env = os.environ.get("BC_ACCORECONSOLE", "")
    if env and os.path.isfile(env):
        return env
    found = []
    for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramW6432", "")):
        if not base:
            continue
        for p in glob.glob(os.path.join(base, "Autodesk", "AutoCAD *", "accoreconsole.exe")):
            m = _YEAR.search(p)
            if m and int(m.group(1)) >= 2021:
                found.append((int(m.group(1)), p))
    if not found:
        raise FileNotFoundError("화면 없는 AutoCAD(accoreconsole.exe)를 찾지 못했습니다. AutoCAD 2021 이상이 설치되어 "
                                "있어야 합니다. 다른 위치에 있으면 환경 변수 BC_ACCORECONSOLE에 경로를 지정하세요.")
    return sorted(found)[-1][1]


def _slash(p: str) -> str:
    return os.path.abspath(p).replace(chr(92), "/")


def _skills_lib():
    """BC 명령 함수 묶음(한 줄 파일) 경로. skills 패키지를 처음 쓸 때만 불러온다."""
    import sys
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if root not in sys.path:
        sys.path.insert(0, root)
    from skills.common import lisplib
    return lisplib.build()[1]


PREVIEW_DIR = os.path.join(tempfile.gettempdir(), "bc_bg_preview")


def _plot_lisp(png: str) -> str:
    """모형 공간 전체를 PNG로 출력(PublishToWeb PNG.pc3, 기본 용지 1600×1280 픽셀, 색은 acad.ctb 그대로).
    한국어판은 용지 이름이 한글이라 용지는 빈 입력(기본값)으로 받는다(실측). 실패해도 작도·저장은 그대로 둔다."""
    p = _slash(png)
    return ('(if (and (> _bccount 0) (setq _bcok (vl-catch-all-apply (function (lambda () (command "_.ZOOM" "_E")'
            ' (command "_.-PLOT" "_Y" "Model" "PublishToWeb PNG.pc3" "" "_L" "_N" "_E" "_F" "_C" "_Y" "acad.ctb" "_Y" "_A"'
            ' "%s" "_N" "_Y")))))) (princ))'
            ' (mcp-out (strcat "BC_BG_PNG" (chr 9) (if (findfile "%s") "1" "0")))') % (p, p)


# DWG 파일 앞 6바이트(형식 표시) → SAVEAS 형식 이름
DWG_FORMATS = {b"AC1032": "2018", b"AC1027": "2013", b"AC1024": "2010", b"AC1021": "2007", b"AC1018": "2004",
               b"AC1015": "2000"}


def dwg_format(path: str) -> str:
    """도면 파일의 저장 형식(예 '2013'). 읽지 못하거나 모르는 형식이면 '2018'."""
    try:
        with open(path, "rb") as f:
            return DWG_FORMATS.get(f.read(6), "2018")
    except OSError:
        return "2018"


def _lib_expr(use_skills: bool) -> str:
    return ('(progn (setq _bcl (open "%s" "r" "utf8") _bcs (read-line _bcl)) (close _bcl) (eval (read _bcs)) '
            '(setq _bcl nil _bcs nil))' % _slash(_skills_lib())) if use_skills else ""


def _head(work: str) -> str:
    """결과 파일 열기·결과 쓰기 함수·오류 처리기 — 본문 앞에 붙인다(본문 뒤에는 _tail()을 붙인다).
    화면 있는 실행기와 같은 이름(mcp-out·mcp-row·mcp-put·mcp-tab)을 정의해 run_lisp용 코드를 그대로 돌릴 수 있게 한다."""
    return ('(progn (setq %(fh)s (open "%(res)s" "w" "utf8") mcp-tab (chr 9))'
            ' (defun mcp-out (s) (write-line s %(fh)s) nil)'
            ' (defun mcp-put (s) (princ s %(fh)s) nil)'
            ' (defun mcp-row (lst / sep)'
            '  (setq sep "")'
            '  (foreach v lst'
            '   (princ (strcat sep (cond ((null v) "") ((= (type v) (quote STR)) v) ((= (type v) (quote INT)) (itoa v))'
            '                            ((= (type v) (quote REAL)) (rtos v 2 8)) (T (vl-princ-to-string v)))) %(fh)s)'
            '   (setq sep (chr 9)))'
            '  (write-line "" %(fh)s) nil)'
            ' (defun *error* (msg) (write-line (strcat "%(err)s" (chr 9) (if (= (type msg) (quote STR)) msg "")) %(fh)s)'
            '  (write-line "%(done)s" %(fh)s) (close %(fh)s) (princ))'
            ' (setvar "OSMODE" 0) (setvar "CMDECHO" 0) ') % {
        "fh": _FH, "res": _slash(os.path.join(work, "result.txt")), "err": ERR_MARK, "done": DONE}


def _tail() -> str:
    """정상 끝: 끝 표시를 쓰고 파일을 닫는다(_head의 progn도 여기서 닫힌다)."""
    return ' (write-line "%s" %s) (close %s) (princ))' % (DONE, _FH, _FH)


def _console(body: str, base: str, timeout_s: float, work: str) -> list:
    """body를 화면 없는 AutoCAD로 돌려 결과 줄(마지막 DONE 포함)을 돌려준다."""
    acc = find_console()
    src = os.path.join(work, "code.lsp.txt")
    with open(src, "w", encoding="utf-8") as f:
        f.write(flatten_lisp(body))
    scr = os.path.join(work, "run.scr")
    # 스크립트에는 영문만 쓴다 — 작업 폴더(cwd=work) 기준 상대 이름으로 부르므로, 사용자 폴더 이름이 한글이어도 된다
    with open(scr, "w", encoding="ascii") as f:
        f.write('(progn (setq _in (open "%s" "r" "utf8") _s (read-line _in)) (close _in) (eval (read _s)) (princ))\n'
                % os.path.basename(src))
    args = [acc] + (["/i", base] if base else []) + ["/s", scr]
    if os.path.isdir(os.path.join(os.path.dirname(acc), "ko-KR")):
        args += ["/l", "ko-KR"]
    try:
        # MCP 서버(stdio)에서 부르면 TEMP·TMP가 빠진 환경일 수 있다 — 그러면 콘솔이 드라이브 맨 위에 임시 파일을
        # 만들려다 "Can't redirect stdout (errno=13)"로 멈춘다(실측). 작업 폴더를 임시 폴더로 넘기고 입력은 막는다.
        env = dict(os.environ, TEMP=work, TMP=work)
        proc = subprocess.run(args, capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout_s, cwd=work,
                              env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise TimeoutError("백그라운드 작업이 %d초 안에 끝나지 않아 중단했습니다." % timeout_s)
    res = os.path.join(work, "result.txt")
    lines = []
    if os.path.exists(res):
        with open(res, "r", encoding="utf-8-sig", errors="replace") as f:
            lines = [ln.rstrip("\r\n") for ln in f if ln.strip()]
    tail = proc.stdout.decode("utf-16-le", errors="replace")[-800:].strip()
    err = [(ln.split("\t") + [""])[1] for ln in lines if ln.startswith(ERR_MARK)]
    if err:
        raise RuntimeError("LISP 오류: %s (저장하지 않았습니다)" % err[0])
    if not lines or lines[-1] != DONE:
        raise RuntimeError("백그라운드 작업이 끝까지 돌지 않았습니다(종료 코드 %s). 화면 없는 AutoCAD 출력 끝부분:\n%s"
                           % (proc.returncode, tail))
    return lines


def query(code: str, base_drawing: str, use_skills: bool = True, timeout_s: float = 300.0) -> list:
    """base_drawing을 화면 없는 AutoCAD로 열어 code(LISP)를 돌리고 결과 줄만 돌려준다.
    저장하지 않는다(읽기 전용) — code가 도면을 바꿔도 파일에는 남지 않는다."""
    ensure_balanced(code)
    base = os.path.abspath(base_drawing)
    if not os.path.isfile(base):
        raise FileNotFoundError("도면이 없습니다: %s" % base_drawing)
    if timeout_s <= 0 or timeout_s > 3600:
        raise ValueError("timeout_s는 1~3600초입니다.")
    work = tempfile.mkdtemp(prefix="bc_bq_")
    try:
        body = _head(work) + '%s\n%s\n' % (_lib_expr(use_skills), code) + _tail()
        return _console(body, base, timeout_s, work)[:-1]
    finally:
        shutil.rmtree(work, ignore_errors=True)


def build(code: str, output_path: str, base_drawing: str = "", overwrite: bool = False, use_skills: bool = True,
          timeout_s: float = 300.0, preview: bool = True, save_as: str = "2018") -> dict:
    """code(LISP)를 화면 없는 AutoCAD에서 실행하고 output_path(.dwg)로 저장한다.
    base_drawing을 주면 그 도면을 열어 시작한다(원본은 그대로, 결과는 output_path에만 저장).
    결과는 code가 (mcp-out "...")·(mcp-row (list ...))로 쓴 줄을 lines로 돌려준다.
    preview면 저장한 뒤 모형 공간 전체를 PNG로 출력해 preview(임시 폴더 경로)로 돌려준다 — 화면 없이 결과를 눈으로 확인할 때.
    save_as는 저장 형식(2018·2013·2010·2007·2004·2000) — 원본 형식을 지키려면 dwg_format(원본)을 넘긴다."""
    ensure_balanced(code)
    if save_as not in DWG_FORMATS.values():
        raise ValueError("save_as는 %s 중 하나입니다." % "·".join(DWG_FORMATS.values()))
    out = os.path.abspath(output_path)
    if not out.lower().endswith(".dwg"):
        raise ValueError("output_path는 .dwg 파일이어야 합니다: %s" % output_path)
    if not os.path.isdir(os.path.dirname(out)):
        raise FileNotFoundError("저장할 폴더가 없습니다: %s" % os.path.dirname(out))
    base = os.path.abspath(base_drawing) if base_drawing else ""
    if base and not os.path.isfile(base):
        raise FileNotFoundError("base_drawing 도면이 없습니다: %s" % base_drawing)
    if base and os.path.normcase(base) == os.path.normcase(out):
        raise ValueError("base_drawing과 output_path가 같습니다. 원본을 지키기 위해 다른 이름으로 저장하세요.")
    if os.path.exists(out) and not overwrite:
        raise FileExistsError("이미 있는 파일입니다: %s (덮어쓰려면 overwrite=true)" % out)
    if timeout_s <= 0 or timeout_s > 3600:
        raise ValueError("timeout_s는 1~3600초입니다.")

    # 먼저 같은 폴더의 임시 이름으로 저장하고, 끝까지 성공했을 때만 output_path로 바꾼다(실패해도 기존 파일은 그대로).
    # 같은 폴더에 두는 것은 상대 경로 외부 참조가 그대로 맞고, 바꾸기(os.replace)가 한 번에 되게 하려는 것이다.
    tmp = os.path.join(os.path.dirname(out), "~bc_%s_%s" % (uuid.uuid4().hex[:8], os.path.basename(out)))
    work = tempfile.mkdtemp(prefix="bc_bg_")
    try:
        png = ""
        if preview:
            os.makedirs(PREVIEW_DIR, exist_ok=True)
            png = os.path.join(PREVIEW_DIR, "%s_%s.png" % (os.path.splitext(os.path.basename(out))[0],
                                                           time.strftime("%Y%m%d_%H%M%S")))
        body = _head(work) + (
            '%s\n%s\n'
            ' (setq _bccount (if (setq _bcss (ssget "_X")) (sslength _bcss) 0))'
            ' (mcp-out (strcat "BC_BG_COUNT" (chr 9) (itoa _bccount)))'
            ' (command "_.SAVEAS" "%s" "%s")'
            ' (mcp-out (strcat "BC_BG_SAVED" (chr 9) (if (findfile "%s") "1" "0")))'
            ' %s'
        ) % (_lib_expr(use_skills), code, save_as, _slash(tmp), _slash(tmp), _plot_lisp(png) if png else "") + _tail()
        t0 = time.time()
        lines = _console(body, base, timeout_s, work)
        sec = round(time.time() - t0, 1)
        info = dict(ln.split("\t", 1) for ln in lines if ln.startswith("BC_BG_") and "\t" in ln)
        if info.get("BC_BG_SAVED") != "1" or not os.path.isfile(tmp):
            raise RuntimeError("도면을 저장하지 못했습니다: %s" % out)
        try:
            os.replace(tmp, out)
        except PermissionError:
            raise RuntimeError("작도는 끝났지만 %s를 덮어쓰지 못했습니다. 그 파일이 AutoCAD 등 다른 프로그램에 열려 있으면 "
                               "닫고 다시 부르세요(기존 파일은 그대로입니다)." % out)
        user = [ln for ln in lines[:-1] if not ln.startswith("BC_BG_")]
        result = {"output": out, "entities": int(info.get("BC_BG_COUNT", "0")), "seconds": sec,
                  "bytes": os.path.getsize(out), "lines": user, "console": os.path.basename(os.path.dirname(find_console()))}
        if preview:
            ok = info.get("BC_BG_PNG") == "1" and os.path.isfile(png)
            result["preview"] = png if ok else None
            if not ok:
                result["preview_note"] = ("빈 도면이라 출력하지 않았습니다." if result["entities"] == 0 else
                                          "PNG 출력에 실패했습니다(도면은 저장됨). open_drawing 후 capture_view로 확인하세요.")
        return result
    finally:
        shutil.rmtree(work, ignore_errors=True)
        # 실패·시간 초과로 남은 임시 저장 파일과 그 잠금 파일(.dwl·.dwl2)·백업(.bak)만 지운다(output_path는 건드리지 않는다)
        stem = os.path.splitext(tmp)[0]
        for left in (tmp, stem + ".dwl", stem + ".dwl2", stem + ".bak"):
            if os.path.exists(left):
                try:
                    os.remove(left)
                except OSError as exc:
                    log.warning("임시 파일을 지우지 못했습니다: %s (%s)", left, exc)
