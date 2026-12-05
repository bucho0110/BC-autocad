# Copyright © 2026 BUCHO — BUCHO 무료 공개 라이선스 (https://github.com/bucho0110/BC-autocad)
"""BC 명령 쪽 계산 시험(AutoCAD 없이): 측점·삼각망·DDGP 계획선·CSAR 배치·LISP 주석 나누기·도곽 읽기 결과 재사용.
핵심(src) 검사는 tests/test_checks.py에 있다.

실행: <python> -X utf8 tests\\test_skills_units.py   끝에 "FAIL: []"이면 통과.
"""
import os
import sys

sys.dont_write_bytecode = True  # 패키지 폴더(동기화 폴더일 수 있음)에 __pycache__를 만들지 않는다
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from skills.common import coords as C  # noqa: E402
from skills.windows import ddgp, dtin  # noqa: E402

FAIL = []


def check(name, cond, info=""):
    print(("OK   " if cond else "FAIL ") + name, "" if cond else info)
    if not cond:
        FAIL.append(name)


def close(a, b, tol=1e-6):
    return len(a) == len(b) and all(abs(p[0] - q[0]) < tol and abs(p[1] - q[1]) < tol for p, q in zip(a, b))


check("측점 1+250.5", C.station_to_dist("1+250.5") == 1250.5)
check("측점 No.12+5(20)", C.station_to_dist("No.12+5", "Number", 20) == 245.0)
check("측점 문자 No.62+10.5", C.sta_str(1250.5, "Number", 20, 1, prefix="No.") == "No.62+10.5")
P, T = dtin.triangulate([(0, 0, 1), (10, 0, 2), (0, 10, 3), (10, 10, 4), (5, 5, 5)])
check("삼각망 4면", len(T) == 4, T)

sec = {"center": [0, 0, 40], "y_g": 5.0, "el_g": 12.5, "dist": 0, "station": "0+000",
       "ground_pts": [[-150, 6], [-20, 10], [0, 5], [20, 10], [150, 6]]}
cfg = dict(ddgp.DEFAULTS)
head = ["측점", "하상고", "계획고", "하폭", "제방폭", "제내지경사", "제외지경사"]
t = ddgp.parse_table([head, ["0+000", 11.5, 30.5, 15, 4, 2, 2]], cfg)
pts, why = ddgp.side_points(sec, t[0.0], "L", cfg)
check("DDGP 기본", close(pts, [(-15, 4), (-53, 23), (-57, 23), (-87.13114754, 7.93442623)], 1e-6), pts)
head2 = head + ["고수부지고", "고수호안폭", "저수호안경사", "고수부지경사", "제방경사"]
t = ddgp.parse_table([head2, ["0+000", 11.5, 30.5, 40, 4, 2, 2, 15.5, 20, 2, 1, 2]], cfg)
pts, why = ddgp.side_points(sec, t[0.0], "L", cfg)
check("DDGP 고수부지·제방경사", close(pts[:5], [(-12, 4), (-20, 8), (-40, 8.2), (-69.6, 23), (-73.6, 22.92)], 1e-6), pts)
t = ddgp.parse_table([["측점", "하상고"], ["0+000", 11.5]], cfg)
pts, why = ddgp.side_points(sec, t[0.0], "L", cfg)
check("DDGP 값 모자람 보고", pts is None and "계획고" in why, why)

from skills.windows import drre  # noqa: E402
rows = [drre.HEAD, [0, "", "", 2, 3, 0, ""], [20, "BC", 100, 2, 3, 0, 5], [40, "EC", 100, 2, 3, 0, 5], [60, "", "", 0.5, 2, 1, ""]]
r = drre.compute(rows, dict(drre.DEFAULTS))
sg = r["segs"]
check("DRRE 직선 면적 60", abs(sg[0]["area"] - 60) < 1e-9, sg[0])
check("DRRE 곡선 안쪽 연장 19.0·18.4633", abs(sg[1]["L_top"] - 19.0) < 1e-9 and abs(sg[1]["L_bot"] - 18.46334) < 1e-4, sg[1])
check("DRRE 높이 입력(1:0.5) 비탈 2.2361", abs(drre.slope_len(0.5, 2)[0] - 2.236068) < 1e-6)
check("DRRE 밑다짐 면적 10", abs(sg[2]["mat_area"] - 10) < 1e-9, sg[2])
cv = drre.curves_from_segs([((0, 0), (100, 0), 0.41421356), ((100, 0), (200, 0), 0.0)], 1.0)
check("DRRE 곡선 R 70.71(90°)", abs(cv[0][2] - 70.710678) < 1e-4 and cv[0][3] == 1, cv)

try:
    from skills.windows import csar
    order = csar.cell_order(5, 2, 3, "아래→위 열 우선")
    check("CSAR 칸 순서(열 우선 아래→위)", order[:4] == [(0, 0), (0, 1), (0, 2), (1, 0)], order)
    frames = csar.frame_offsets(5, "행", 2, 100.0, 50.0, 10.0)
    check("CSAR 도곽 배치(행 2개씩)", frames == [(0.0, 0.0), (110.0, 0.0), (0.0, -60.0), (110.0, -60.0), (0.0, -120.0)], frames)
except ImportError:
    pass

# 실도면(실제 하천 도면 횡단면도)에서 드러난 것: 괄호 설명 붙은 측점, 단면별 세로 눈금, 긴 LISP 나누기
check("측점 괄호 설명 NO.1+250(부초교(취입보))", C.station_to_dist("NO.1+250(부초교(취입보))") == 1250.0)
from skills.common import xsec as XS
from skills.common.lisplib import split_forms
_ents = [{"type": "LWPOLYLINE", "layer": "C", "handle": "1", "points": [(0.0, 10.0, 0.0), (0.0, 12.4, 0.0)], "text": ""},
         {"type": "LWPOLYLINE", "layer": "G", "handle": "2", "points": [(-50.0, 20.0, 0.0), (0.0, 11.2, 0.0), (50.0, 21.0, 0.0)], "text": ""},
         {"type": "TEXT", "layer": "S", "handle": "3", "points": [(5.0, -30.0, 0.0)], "text": "NO.1+100(교량)"},
         {"type": "TEXT", "layer": "E", "handle": "4", "points": [(5.0, -35.0, 0.0)], "text": "EL=30.00"}]
# 왼쪽 눈금: 1m = 2 단위(1/500), 글자는 눈금선보다 0.6 위
_ents += [{"type": "TEXT", "layer": "dt", "handle": "n%d" % v, "points": [(-60.0, 11.2 + (v - 30) * 2 + 0.6, 0.0)], "text": str(v)}
          for v in range(26, 50, 2)]
# 아래 거리 눈금: 1m = 0.5 단위(1/2000), 0은 x=-2, 100m마다 50단위
_ents += [{"type": "TEXT", "layer": "dt", "handle": "h%d" % k, "points": [(-2.0 + k * 50.0, 5.0, 0.0)], "text": str(abs(k) * 100)}
          for k in range(-2, 3)]
_sp = {"ground_layer": "G", "center_layer": "C", "center_len": 2.4, "sta_off": [0.0, -20.0], "el_off": [0.0, -25.0], "tol": 4.0,
       "sta_layer": "S", "el_layer": "E"}
_sec = XS.find(_sp, _ents)[0]
check("단면: 문자 레이어·괄호 측점", _sec["station"] == "NO.1+100(교량)" and _sec["dist"] == 1100.0, _sec)
check("단면: 눈금으로 축척 1/500", _sec["axis"] is not None and abs(_sec["axis"][1] - 2.0) < 1e-9, _sec.get("axis"))
check("단면: EL 35 높이 = 지반 + 10 (V축척 설정 1000 무시)", abs(XS.y_of(_sec, 35.0, 1000.0) - (11.2 + 10.0)) < 1e-9)
check("단면: 거리 눈금으로 가로 축척 1/2000", _sec["haxis"] is not None and abs(XS.uh(_sec, 1000.0) - 0.5) < 1e-9, _sec.get("haxis"))
_b = '(bc:text "a)(" 1)' * 50
check("긴 LISP 식 경계 나누기", len(split_forms(_b, 100)) > 1 and "".join(split_forms(_b, 100)) == _b
      and all(x.startswith("(") and x.endswith(")") for x in split_forms(_b, 100)))

# LISP 함수 이름 중복: 파일이 이름순으로 불려 나중 것이 앞의 것을 덮어쓴다(CR의 bc:bbox가 공통 bc:bbox를 덮어써 CSAR이 깨진 일)
import glob  # noqa: E402
import re  # noqa: E402
_defs = {}
for _f in sorted(glob.glob(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "skills", "lisp", "*.lsp"))):
    for _m in re.finditer(r"^\(defun\s+([^\s(]+)", open(_f, encoding="utf-8-sig").read(), re.M):
        _defs.setdefault(_m.group(1).lower(), []).append(os.path.basename(_f))
_dup = {k: v for k, v in _defs.items() if len(v) > 1}
check("LISP 함수 이름 중복 없음", not _dup, _dup)

# 좌표 소수 표기: 사사오입(보이는 10진 값 기준), 끝 0 유지
_f = [C.fmt(7.125, 2), C.fmt(2.675, 2), C.fmt(100, 4), C.fmt(110.5, 0), C.fmt(-3, 2), C.fmt(1234567.12345, 4)]
check("좌표 소수 사사오입", _f == ["7.13", "2.68", "100.0000", "111", "-3.00", "1234567.1235"], _f)

# 긴 LISP 나누기·괄호 깊이 검사: 주석 안 괄호는 세지 않는다
from skills.common import lisplib as LL  # noqa: E402
_body = "(princ 1) ; 주석 (괄호" + chr(10) + "(setq a 1)" * 20
_parts = LL.split_forms(_body, 30)
check("주석 안 괄호가 있어도 식 경계에서 나눔", len(_parts) > 1 and "".join(_parts) == _body, [len(x) for x in _parts])
try:
    LL.check_depth("(princ ;| 블록 ( |; 1)", "t")
    check("블록 주석 안 괄호는 세지 않음", True)
except LL.LispSourceError as _e:
    check("블록 주석 안 괄호는 세지 않음", False, _e)
_caught = 0
for _src in ("(a))", '(a "x)', "(a ;| x"):
    try:
        LL.check_depth("x" + chr(10) + _src, "t")
    except LL.LispSourceError:
        _caught += 1
check("괄호·문자열·블록 주석 안 닫힘 잡음", _caught == 3, _caught)

import tempfile  # noqa: E402

# EMTT: 같은 세션에서 지운 문자(handent는 살아 있고 entget이 nil)는 N(대상 없음)으로
from skills.windows import emtt as EM  # noqa: E402
check("EMTT 지운 문자는 entget으로 확인", "(and _e (setq _ed (entget _e)))" in EM.edit_lisp([("1A", "x")]))

# MPTE·EMTT: 같은 파일을 다시 읽을 때 파일이 그대로면 화면 없는 AutoCAD를 다시 띄우지 않음
import shutil  # noqa: E402
from skills.windows import mpte as MP  # noqa: E402


class _FakeBG:
    n = 0

    @classmethod
    def query(cls, code, f):
        cls.n += 1
        return ["읽음%d" % cls.n]


_d = tempfile.mkdtemp(prefix="bc_qc_")
try:
    _f = os.path.join(_d, "a.dwg")
    open(_f, "wb").write(b"AC1032")
    MP._QUERY_CACHE.clear()
    _r1 = MP._query_cached("(code)", _f, _FakeBG)
    _r2 = MP._query_cached("(code)", _f, _FakeBG)
    check("그대로인 파일은 앞서 읽은 결과", _r1 == (["읽음1"], False) and _r2 == (["읽음1"], True) and _FakeBG.n == 1,
          (_r1, _r2))
    _r3 = MP._query_cached("(other)", _f, _FakeBG)
    check("읽기 코드가 다르면 다시 읽음", _r3 == (["읽음2"], False), _r3)
    open(_f, "ab").write(b"x")  # 파일이 바뀜
    _r4 = MP._query_cached("(code)", _f, _FakeBG)
    check("파일이 바뀌면 다시 읽음", _r4 == (["읽음3"], False), _r4)
finally:
    MP._QUERY_CACHE.clear()
    shutil.rmtree(_d, ignore_errors=True)

# 여러 줄 속성: 값은 MTEXT 원문(끝 칸 M) → 줄바꿈 살리고 MTEXT처럼 다룸, 서식 있으면 formatted
_bs = chr(92)
_fr, _bl, _tx = MP.parse(["I\t1A\tTB\tModel\t0\t0\t1\t1\t0",
                          "A\tCHK\t첫줄%sP둘째줄\t2B\tM" % _bs,
                          "A\tNO\t%sC1;빨강\t2C\tM" % _bs,
                          "A\tPLAIN\t한 줄\t2D"])
check("여러 줄 속성 줄바꿈 살림", _fr[0]["att"]["CHK"] == ("첫줄\n둘째줄", "2B"), _fr[0]["att"])
check("여러 줄 속성 표시", _fr[0].get("mt") == {"2B", "2C"} and _fr[0].get("fmt") == {"2C"}, _fr[0])
_items = MP.collect(_fr, _bl, _tx, {"blocks": {"TB": {"items": [{"name": "검수", "kind": "attr", "tag": "CHK"}]}}},
                    dict(MP.DEFAULTS))
check("여러 줄 속성은 mtext 묶음", _items and "2B" in _items[0]["mtext"], _items)
_code = EM.edit_lisp([("2B", ["앞", "끝"], "앞끝")])
check("여러 줄 속성 고치기는 101 앞뒤를 나눔", "(member (assoc 101 _ed) _ed)" in _code and '"앞끝")' in _code)

# 동시 실행: 결과는 항목마다 하나씩, 실패는 그대로 올라옴
_got = dict(MP.run_parallel(lambda x: x * 2, [1, 2, 3, 4, 5]))
check("동시 실행 결과", _got == {1: 2, 2: 4, 3: 6, 4: 8, 5: 10}, _got)
try:
    list(MP.run_parallel(lambda x: 1 / (x - 3), [1, 2, 3, 4]))
    check("동시 실행 실패 전달", False)
except ZeroDivisionError:
    check("동시 실행 실패 전달", True)

# ---------------------------------------------------------------- 저장 설정·견본 격리, DCS → 횡단 찾기 연결
import re  # noqa: E402
import shutil  # noqa: E402
import tempfile  # noqa: E402

from skills.common import settings as S  # noqa: E402

_tmp = tempfile.mkdtemp(prefix="bc_test_")
_real = S.SETTINGS
S.SETTINGS = _tmp  # 이 PC의 실제 설정 파일을 건드리지 않게
try:
    from skills import mcp_tools as MT
    from skills.common import xsec as XS
    from skills.windows import dcs, tte

    S.save("TTE", dict(tte.DEFAULTS, 처리="내보낸 후 삭제"))
    check("기본은 저장값을 쓰지 않음", MT.merged_cfg("TTE", tte.DEFAULTS, None)["처리"] == tte.DEFAULTS["처리"])
    MT._USE_SAVED.update(on=True, used={})
    _c = MT.merged_cfg("TTE", tte.DEFAULTS, None)
    check("use_saved면 저장값", _c["처리"] == "내보낸 후 삭제" and MT._USE_SAVED["used"].get("처리") == "내보낸 후 삭제",
          MT._USE_SAVED)
    MT._USE_SAVED.update(on=False, used={})
    _rows = {r["command"]: r for r in MT.table()}
    check("skill_list에 저장값 표시", any(f.get("saved") == "내보낸 후 삭제" for f in _rows["TTE"]["settings"]))
    check("QCL 설정 파일은 CL", _rows["QCL"]["settings_file"].endswith("CL.txt") and _rows["MPL"]["settings_file"] == "",
          (_rows["QCL"]["settings_file"], _rows["MPL"]["settings_file"]))

    XS.save_spec({"center_len": 10.0, "dwg": "C:/과업/가.dwg"})
    check("같은 도면 견본은 씀", XS.saved_spec_for("c:\\과업\\가.dwg") is not None)
    for _dwg, _use, _name in (("C:/과업/나.dwg", False, "다른 도면 견본은 거절"), ("C:/과업/나.dwg", True, "use_saved면 다른 도면 견본도")):
        try:
            XS.saved_spec_for(_dwg, _use)
            check(_name, _use)
        except ValueError as _e:
            check(_name, not _use and "sample_handles" in str(_e), _e)

    # DCS가 그린 LISP를 도면 객체로 읽어 xsec.find에 넣는다(LINE·문자·LWPOLYLINE)
    def _ents(code):
        out, n = [], 0
        for m in re.finditer(r'\(bc:line \(list ([-\d.]+) ([-\d.]+) 0\.0\) \(list ([-\d.]+) ([-\d.]+) 0\.0\) "([^"]*)"\)', code):
            x0, y0, x1, y1 = map(float, m.group(1, 2, 3, 4))
            n += 1
            out.append({"type": "LINE", "layer": m.group(5), "points": [(x0, y0, 0), (x1, y1, 0)], "handle": "L%d" % n})
        for m in re.finditer(r'\(bc:text \(list ([-\d.]+) ([-\d.]+) 0\.0\) "([^"]*)" [-\d.]+ "([^"]*)"', code):
            out.append({"type": "TEXT", "layer": m.group(4), "points": [(float(m.group(1)), float(m.group(2)), 0)],
                        "text": m.group(3), "handle": ""})
        for m in re.finditer(r'\(cons 8 "([^"]*)"\).*?\(cons 38 [-\d.]+\) ((?:\(list 10 [-\d.]+ [-\d.]+\) ?)+)', code):
            pts = [(float(a), float(b), 0) for a, b in re.findall(r"\(list 10 ([-\d.]+) ([-\d.]+)\)", m.group(2))]
            n += 1
            out.append({"type": "LWPOLYLINE", "layer": m.group(1), "points": pts, "handle": "P%d" % n})
        return out

    _cfg = dict(dcs.DEFAULTS, 열수=3)
    _secs = [{"dist": 100.0 * (k + 1), "center_el": 80.0 + k,
              "ground": [(-30.0, 85.0 + k), (-10.0, 79.0 + k), (0.0, 80.0 + k), (10.0, 79.5 + k), (30.0 + 5 * k, 86.0 + 2 * k)]}
             for k in range(6)]
    _code, _ = dcs.sections_lisp(_secs, (0.0, 0.0), _cfg)
    _sp = dcs.xsec_spec(_secs, (0.0, 0.0), _cfg)
    _found = XS.find(_sp, _ents(_code))
    check("DCS 견본으로 6단면 모두 찾음", [s["station"] for s in _found] == ["0+%03d" % (100 * (k + 1)) for k in range(6)]
          and [s["el_g"] for s in _found] == [80.0 + k for k in range(6)], [(s["station"], s["el_g"]) for s in _found])
    # 가운데 단면(0+200)의 G.H 문자를 지우면 위·아래 단면 것을 가져오지 않고 비어 있어야 한다
    _miss = [e for e in _ents(_code) if e.get("text") != "G.H=81.00"]
    _f2 = {s["station"]: s["el_text"] for s in XS.find(_sp, _miss)}
    check("빠진 지반고 문자를 이웃 단면에서 가져오지 않음", _f2.get("0+200") is None and _f2.get("0+100") == "G.H=80.00", _f2)
finally:
    S.SETTINGS = _real
    shutil.rmtree(_tmp, ignore_errors=True)

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
import report  # noqa: E402

# 이름에 띄어쓰기가 있을 수 있어 앞 낱말까지 가린다(report.mask 설명)
check("보고서에서 PDF 이름 가림", report.mask("결과는 부초천_출력.pdf에 있습니다") == "<도면>.pdf에 있습니다",
      report.mask("결과는 부초천_출력.pdf에 있습니다"))

print("FAIL:", FAIL)
