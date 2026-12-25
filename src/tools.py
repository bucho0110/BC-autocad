# Copyright © 2026 BUCHO — BUCHO 무료 공개 라이선스 (https://github.com/bucho0110/BC-autocad)
"""bc-autocad MCP 서버: 도구 70개 정의와 진입점."""

import asyncio
import contextvars
import functools
import importlib
import inspect
import json
import logging
import math
import os
import sys
from logging.handlers import RotatingFileHandler
from typing import Annotated

import pywintypes
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

_SRC = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_SRC)

try:
    from . import geom_query as _gq
    from .cadlink import (CadBusyError, CadLink, CadNotRunning, Style, com_text, link_lost)
    from .checks import (as_aci, as_float, as_handles, as_point, as_points, as_positive, as_rgb, as_window,
                         canon_type, ensure_balanced, ensure_no_loader, ensure_no_wait, lisp_tokens)
    from .lispexec import LispRuntimeError, LispTimeout, dialog_in_front, input_focus, send_escape
except ImportError:
    if _SRC not in sys.path:
        sys.path.insert(0, _SRC)
    import geom_query as _gq
    from cadlink import (CadBusyError, CadLink, CadNotRunning, Style, com_text, link_lost)
    from checks import (as_aci, as_float, as_handles, as_point, as_points, as_positive, as_rgb, as_window,
                        canon_type, ensure_balanced, ensure_no_loader, ensure_no_wait, lisp_tokens)
    from lispexec import LispRuntimeError, LispTimeout, dialog_in_front, input_focus, send_escape

# ====== 로그

_LOCAL = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
LOG_PATH = os.path.join(_LOCAL, "bc-autocad", "logs", "bc-autocad.log")
log = logging.getLogger("bc-autocad")


def _setup_logging():
    """stdio 통신을 더럽히지 않게 파일로만 남긴다."""
    if any(isinstance(h, RotatingFileHandler) for h in log.handlers):
        return
    try:
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        fh = RotatingFileHandler(LOG_PATH, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    except OSError:
        return
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    log.addHandler(fh)
    log.setLevel(logging.INFO)
    log.propagate = False


_setup_logging()

# ====== 서버 안내문

_INSTRUCTIONS = """\
bc-autocad: 사용자가 이미 띄워 둔 AutoCAD에서, 지금 앞에 있는 도면을 대상으로 동작한다. AutoCAD 실행은 사용자 몫이다.

[처음에]
* 작도나 BC 명령 작업이면 guide부터 읽는다.
* 도면에 무엇을 그리거나 표기하기 전에 [BC 명령 목록](이 안내문 맨 아래, guide에도 있음)에서 같은 일을 하는 명령부터 찾는다.
  있으면 skill_list(command)로 설정 키를 보고 skill_run으로 한다. 목록에 없을 때만 전용 도구, 마지막에 run_lisp.

[값의 약속]
* 길이·위치 = 도면 단위 / 각 = degree / 색 = ACI(color) 또는 rgb "R,G,B".
* 작도·편집 호출 하나가 UNDO 하나. 응답의 dwg = 실제로 다룬 도면.
* space 기본 = 모형. 배치는 그 이름, 조회에서 모든 공간은 "all".
* 핸들은 도면별 값. 도면이 둘 이상 열렸으면 먼저 activate_document.

[거절·오류]
* 사용자가 AutoCAD 명령을 쓰는 중이면 도구는 손대지 않고 거절한다. 사용자에게 말하고 끝날 때까지 둔다.
* 시간 초과·취소 계열 오류 뒤에는 재전송 대신 도면부터 본다.
* 같은 실패가 반복되거나 사용자가 문제를 말하면 bug_report를 한 번 제안한다(거절하면 끝).

[사용자 도면 보호]
* 사용자가 시킨 것이 아니면 먼저 확인받는다: 사용자가 연 도면의 save_drawing·close_drawing, 여러 개체 delete_entities,
  mirror_entity(keep_source=false), send_command, 파일을 지우거나 덮어쓰는 run_lisp,
  도면 파일을 고치거나 개체를 지우는 skill_run(EMTT·DDE·DOE 등)과 파일 경로를 주는 skill_run(CEX csv_path 등).
* 도면 밖 자료(해석 결과 파일 등)를 읽으려고 파이썬 패키지 등 프로그램을 새로 설치해야 하면 설치 전에 사용자 허락을 받는다.
* 시험·연습은 new_drawing으로 만든 새 도면에서 한다.

[조회]
* 수만: count_entities / 핸들 위주 목록: find_entities detail=brief / 글자: find_text
* 꼭짓점·호 등 정밀값: get_geometry / 배치·뷰포트: get_layouts / XREF: get_xrefs / 글자 겹침: find_text_overlaps
* more=true → 다음 쪽은 start=next_start로. 핸들 조회는 handles를 next_at번째부터 잘라 다시 부른다. window 조회는 지금 화면에 안 보이는 개체도 포함.

[run_lisp]
* 출력: (mcp-out "글자") 또는 (mcp-row (list …)) — 탭으로 이은 한 줄.
* 예약: mcp-out, mcp-row, mcp-put, mcp-tab 및 mcp- 접두 이름. _로 시작하는 기호는 호출이 끝나면 사라진다.
* 금지: (command …), 사용자 입력 함수, 파일 load.
* LISP 다음에 한 줌도 UNDO 기록이 된다. undo 응답의 view_only로 추가 undo 여부를 판단한다.

[한글]
* 기본 스타일(txt.shx)에서는 한글이 ?로 나온다. get_text_styles에서 korean_ok인 스타일을 쓰고, 마땅한 것이 없을 때는
  typeface="맑은 고딕" 또는 font_file="romans.shx"+bigfont_file="whgtxt.shx"로 set_text_style을 불러 하나 마련해 style 인자로 넘긴다.

[기타]
* 단면도 표기: 치수 create_dimension(dimscale) / 재료 지시선 create_leader / 그려 둔 경계 채우기 create_hatch(boundary_handles).
* 사용자 화면에 손대지 말아야 하거나 새 도면이 크면 build_drawing_background.
* 결과 보기: capture_view.

[BC 명령 94개]
* BC 명령은 AutoCAD 전용이다. IntelliCAD 계열 CAD에서는 MCP 도구(create_* 등)만 쓴다.
* 사람이 값을 고르면 skill_open, 값이 정해졌으면 skill_run. 실행 앞서 skill_list(command)로 설정 키부터 본다.
* skill_run은 기본값 + settings로 돈다. 사용자가 창에서 저장한 설정·견본·도곽 등록대로 하라고 할 때만 "use_saved": true.
* XY·CEX·CIM·ZBC·WCD의 좌표 기본값은 측량식(X가 북쪽)이다. CAD 순서로 받으려면 settings {"좌표": "수학"}.
* 글자 높이의 기준은 명령별로 다르다. 경사는 '1:1.5', '2%'처럼 글자로 준다.
"""


def _bc_list():
    """[BC 명령 목록] — 분류별 '명령:하는 일'. 명령 정의(skills/registry.py)에서 만들어 목록과 안내가 어긋나지 않게 한다."""
    if _ROOT not in sys.path:
        sys.path.insert(0, _ROOT)
    groups = {}
    for cmd, d in importlib.import_module("skills.registry").COMMANDS.items():
        groups.setdefault(d.get("group") or "기타", []).append("%s:%s" % (cmd, d["title"]))
    return "\n[BC 명령 목록]\n" + "".join("* %s — %s\n" % (g, ", ".join(c)) for g, c in groups.items())


try:
    _BC_LIST = _bc_list()
except Exception:  # noqa: BLE001 — 목록을 못 만들어도 서버는 뜨게 하고 기록을 남긴다
    _BC_LIST = ""
    log.exception("BC 명령 목록을 만들지 못했습니다")
# 안내문을 대화에 넣지 않는 클라이언트도 있어(안티그래비티 CLI 등) guide(drawing·commands)에도 같은 목록을 붙인다
_INSTRUCTIONS += _BC_LIST

mcp = FastMCP("bc-autocad", instructions=_INSTRUCTIONS)
link = CadLink()

# ====== 공통 장치

_QUIET = (ValueError, LookupError, CadBusyError, CadNotRunning, LispRuntimeError, LispTimeout)
# W_INFO는 COM 재시도 시간(cadlink.RETRY_WINDOW_S 20초)보다 길어야 한다 — 짧으면 재시도 중에 기다림이 먼저 끊긴다
W_INFO, W_DEFAULT, W_FILE, W_LIST, W_OVERLAP, W_BATCH, W_ARRAY = 25.0, 90.0, 120.0, 150.0, 200.0, 330.0, 300.0


def _say(exc):
    if isinstance(exc, _QUIET):
        return str(exc)
    if isinstance(exc, pywintypes.com_error):
        msg = com_text(exc)
        if link_lost(exc):
            msg += " (AutoCAD 연결이 끊겼습니다. 다시 부르면 새로 붙습니다.)"
        return msg
    return "%s: %s" % (type(exc).__name__, exc)


def _dump(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)


# AI 클라이언트에 알리는 도구 성격(MCP ToolAnnotations). 읽기만 하는 도구 / 이미 있는 것을 바꾸거나 지울 수 있는 도구.
# 나머지(새 개체·새 도면·화면 보기)는 '추가만 하는 도구'로 표시한다.
_READ_ONLY = frozenset((
    "ping", "guide", "get_cad_info", "health_check", "list_documents", "get_drawing_info", "get_layers",
    "get_entities", "find_entities", "get_entities_by_handles", "get_entity", "count_entities", "find_text",
    "get_geometry", "get_xrefs", "get_layouts", "find_text_overlaps", "get_text_styles", "get_blocks",
    "get_block_attributes", "skill_list"))
_DESTRUCTIVE = frozenset((
    "save_drawing", "close_drawing", "set_layer", "set_text_style", "set_block_attribute", "modify_entity",
    "delete_entity", "delete_entities", "move_entity", "move_entities", "rotate_entity", "scale_entity",
    "mirror_entity", "undo", "redo", "run_lisp", "send_command", "cancel_command", "build_drawing_background",
    "skill_run", "insert_block", "capture_view"))  # insert_block은 같은 이름 블록 정의를, capture_view는 같은 PNG를 덮어쓴다
_OPEN_WORLD = frozenset(("guide",))  # 새 버전 알림을 위해 GitHub에 묻는다


def _hints(name):
    if name in _READ_ONLY:
        return ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=name in _OPEN_WORLD)
    return ToolAnnotations(readOnlyHint=False, destructiveHint=name in _DESTRUCTIVE, openWorldHint=name in _OPEN_WORLD)


_CUR_TOOL = contextvars.ContextVar("bc_tool", default="")  # 지금 도는 도구 이름(_com의 재실행 판단용)

# 인자 설명(MCP 입력 스키마의 description). 여러 도구가 같은 뜻으로 쓰는 인자는 _ARG_DOC에 한 번만 적고,
# 도구마다 뜻이 다른 인자는 _ARG_DOC_BY_TOOL에 적는다. 모든 인자에 설명이 있는지는 tests/test_tool_docs.py가 확인한다.
_ARG_DOC = {
    "layer": "레이어 이름(없으면 만든다, 비우면 현재 레이어)",
    "color": "ACI 색 0~256(0=블록 따름, 256=레이어 따름, 비우면 레이어 색)",
    "rgb": '트루컬러 "R,G,B"(각 0~255, color보다 우선)',
    "linetype": "선종류 이름(예 DASHED, 도면에 없으면 .lin에서 불러온다)",
    "lineweight": "선굵기 1/100 mm 표준값(예 25, -1=레이어·-2=블록·-3=기본값)",
    "space": '그릴 공간("model" 기본, 또는 배치 탭 이름)',
    "handle": "대상 개체 핸들(16진 문자열)",
    "handles": '개체 핸들 배열 1~5000개(예 ["1A0","1A1"], 하나여도 배열로)',
    "limit": "이번에 받을 최대 개수(1~10000)",
    "start": "건너뛸 개수(0부터, 응답이 more=true면 next_start)",
    "window": "[x1,y1,x2,y2] 사각 영역(외곽이 걸치거나 들어가면 포함, 비우면 전체)",
    "type": '개체 종류, 쉼표로 여러 개(예 "LINE,LWPOLYLINE", TEXT·MTEXT·INSERT). 비우면 전부',
    "point": "삽입점 [x,y] 또는 [x,y,z](도면 단위)",
    "center": "중심점 [x,y] 또는 [x,y,z]",
    "radius": "반지름(도면 단위, 0보다 큼)",
    "text": "넣을 글자",
    "height": "문자 높이(도면 단위, 0보다 큼)",
    "rotation": "회전각(°, 반시계 +)",
    "style": "문자 스타일 이름(get_text_styles·set_text_style). 비우면 현재 스타일. 한글은 korean_ok 스타일",
    "delta": "이동량 [dx,dy] 또는 [dx,dy,dz](도면 단위)",
    "base": "기준점 [x,y] 또는 [x,y,z]",
    "corner1": "사각 영역의 한 모서리 [x,y]",
    "corner2": "corner1의 대각선 반대 모서리 [x,y]",
    "name": "이름",
    "timeout_s": "제한 시간(초)",
}

_ARG_DOC_BY_TOOL = {
    "guide": {"topic": "drawing(작도 순서, 기본) | commands(BC 명령 쓰는 법) | reading(읽기 도구 고르기) | all"},
    "activate_document": {"name": "도면 이름이나 경로의 일부(대소문자 무시). list_documents의 name"},
    "open_drawing": {"path": "열 .dwg 파일의 전체 경로", "read_only": "true면 읽기 전용으로 연다"},
    "save_drawing": {"path": "비우면 원래 파일에 저장. 경로(.dwg·.dxf)를 주면 다른 이름으로 저장"},
    "close_drawing": {"save": "true(기본)면 저장하고 닫는다. false면 변경을 버린다"},
    "set_layer": {
        "name": "만들거나 고칠 레이어 이름", "color": "레이어 ACI 색 1~255",
        "rgb": '레이어 트루컬러 "R,G,B"(color보다 우선)', "on": "켜기(true)·끄기(false)",
        "frozen": "동결(true)·해제(false)", "locked": "잠금(true)·해제(false)", "linetype": "레이어 선종류 이름",
        "lineweight": "레이어 선굵기(1/100 mm 표준값, -3=기본값)"},
    "set_active_layer": {"name": "현재 레이어로 둘 기존 레이어 이름"},
    "get_entities": {"layer": "레이어 이름(정확히 일치, 패턴 아님). 비우면 전부",
                     "space": '"model"(기본), 배치 이름, 또는 "all"(모든 공간)'},
    "find_entities": {
        "layer": "레이어 이름 패턴(와일드카드 *·?·# 등, 예 \"C-*\". 특수문자가 든 정확한 이름은 get_entities). 비우면 전부",
        "text": "TEXT·MTEXT·ATTDEF 내용 패턴(와일드카드 전체 일치, 포함은 \"*글자*\", 대소문자 무시). 주면 문자 개체만 고른다",
        "color": "ACI 색 번호로 거르기(0~256)", "space": '"model"(기본), 배치 이름, 또는 "all"',
        "detail": "full(기본, 외곽·삽입점·문자 포함) | brief(핸들·종류·레이어만, 가볍다)"},
    "count_entities": {"layer": "레이어 이름(정확히 일치). 비우면 전부", "space": '"model"(기본), 배치 이름, 또는 "all"'},
    "find_text": {"text": "찾을 글자(그대로 포함 여부, 패턴 아님, 대소문자 무시)",
                  "space": '"model"(기본), 배치 이름, 또는 "all"'},
    "get_geometry": {"vertex_start": "폴리선 꼭짓점(스플라인 제어점)을 몇 번째(0부터)부터 줄지. 잘리면 응답의 next_vertex_start",
                     "max_vertices": "개체 하나에서 돌려줄 최대 꼭짓점(제어점) 수(1~3000)"},
    "get_xrefs": {"max_refs": "XREF마다 돌려줄 삽입 위치의 최대 개수"},
    "get_layouts": {"viewports": "true(기본)면 배치마다 뷰포트(축척·모형 범위·동결 레이어)를 함께 준다",
                    "max_frozen": "뷰포트마다 돌려줄 VP 동결 레이어 이름의 최대 개수",
                    "limit": "이번에 받을 뷰포트(items) 최대 개수(1~5000, viewports=true일 때만)",
                    "start": "건너뛸 뷰포트 수(0부터, viewports=true일 때만. more=true면 next_start)"},
    "find_text_overlaps": {
        "layer": "이 레이어(정확히 일치)의 문자만 본다. 비우면 전부",
        "min_ratio": "겹친 넓이 ÷ 작은 문자 넓이가 이 값(0~1) 이상인 쌍만. 0이면 조금이라도 겹치면(변만 맞닿은 것은 제외)",
        "limit": "이번에 받을 최대 개수(1~5000)",
        "include_hidden": "true면 꺼지거나 동결된 레이어의 문자도 본다",
        "space": '"model"(기본), 배치 이름, 또는 "all"(배치끼리는 비교하지 않음)'},
    "create_line": {"start": "시작점 [x,y] 또는 [x,y,z]", "end": "끝점 [x,y] 또는 [x,y,z]"},
    "create_polyline": {"points": "꼭짓점 목록 [[x,y],...] 2개 이상(JSON 글자도 됨)",
                        "closed": "true면 마지막 점과 첫 점을 이어 닫는다"},
    "create_arc": {"start_angle": "시작각(°, x축 +방향이 0, 반시계 +)", "end_angle": "끝각(°). 시작각에서 반시계로 여기까지"},
    "create_ellipse": {"major_end": "중심에서 장축 끝까지의 벡터 [dx,dy]", "ratio": "단축 ÷ 장축, 0보다 크고 1 이하"},
    "create_text": {"point": "삽입점 [x,y] 또는 [x,y,z]. align을 주면 그 정렬 기준점", "rotation": "문자 회전각(°, 반시계 +)",
                    "align": "정렬 TL·TC·TR·ML·MC·MR·BL·BC·BR·L·C·R·M. 비우면 왼쪽 아래(기준선) 기준"},
    "create_mtext": {"text": "넣을 글자. 줄바꿈은 \\P", "point": "삽입점 [x,y] 또는 [x,y,z](attach 기준)",
                     "width": "줄바꿈 폭(도면 단위). 0이면 폭 제한 없음", "attach": "붙임점 TL~BR 9가지. 비우면 TL"},
    "set_text_style": {"name": "만들거나 고칠 문자 스타일 이름", "typeface": '트루타입 글꼴 이름(예 "맑은 고딕")',
                       "font_file": 'SHX 글꼴 파일(예 "romans.shx"). typeface와 함께 쓰지 않는다',
                       "bigfont_file": 'SHX 큰 글꼴 파일(한글은 "whgtxt.shx")'},
    "create_hatch": {"pattern": '해치 패턴 이름(예 SOLID 기본, ANSI31, AR-CONC, EARTH)',
                     "pattern_scale": "패턴 축척(0보다 큼)",
                     "boundary": "경계 점 목록 [[x,y],...] 3개 이상. boundary_handles와 둘 중 하나만",
                     "boundary_handles": "경계가 될 닫힌 개체의 핸들 배열. 첫째가 바깥, 나머지는 구멍",
                     "space": '그릴 공간("model" 기본 또는 배치 이름). boundary일 때만 쓰고, boundary_handles는 경계 개체의 공간을 따른다'},
    "create_dimension": {
        "p1": "첫째 치수 기준점 [x,y]", "p2": "둘째 치수 기준점 [x,y]",
        "line_at": "치수선이 지날 점 [x,y]. 한쪽을 null로 두면 그 축은 가운데. 비우면 자동으로 조금 띄운다",
        "kind": "aligned(두 점 방향, 기본) | horizontal | vertical | rotated(angle 방향)",
        "angle": "kind=rotated일 때 치수선 각도(°)", "dimscale": "치수 전체 축척(DIMSCALE). 비우면 도면 설정",
        "text_height": "치수 문자 높이(도면 단위). 비우면 치수 스타일 값"},
    "create_leader": {"points": "지시선 꺾임점 [[x,y],...] 2개 이상. 첫 점에 화살표, 마지막 점에 문자",
                      "text": "지시선 끝에 붙일 글자", "text_height": "문자 높이(도면 단위)",
                      "arrow_size": "화살표 크기(도면 단위). 비우면 text_height와 같게"},
    "create_line_batch": {"lines": "선 목록 [[x1,y1,x2,y2],...] 1~1000개(JSON 글자도 됨)",
                          "match_handle": "이 개체의 레이어·공간을 따른다. 비우면 layer·space 인자대로"},
    "create_block": {"name": "만들 블록 이름", "base": "블록 기준점 [x,y]"},
    "insert_block": {"name": "블록 이름 또는 .dwg 파일 경로(파일이면 같은 이름 블록 정의를 덮어쓴다)",
                     "scale": "축척. 숫자 하나 또는 [x,y,z], 0은 안 됨"},
    "set_block_attribute": {"tag": "속성 태그(대소문자 무시, get_block_attributes로 확인)", "value": "새 값"},
    "modify_entity": {
        "layer": "옮길 레이어 이름(없으면 만든다)", "color": "새 ACI 색 0~256",
        "rgb": '새 트루컬러 "R,G,B"(color보다 우선)', "linetype": "새 선종류",
        "lineweight": "새 선굵기(1/100 mm 표준값, -1=레이어·-2=블록·-3=기본값)", "visible": "보이기(true)·숨기기(false)",
        "text": "문자 개체의 새 내용", "height": "문자 개체의 새 높이",
        "rotation": "문자·블록 참조의 새 회전각(°, 절대값). 다른 개체는 rotate_entity"},
    "copy_entity": {"delta": "사본을 둘 이동량 [dx,dy] 또는 [dx,dy,dz]. 기본 [0,0]은 제자리 사본"},
    "copy_entities": {"delta": "사본을 둘 이동량 [dx,dy] 또는 [dx,dy,dz]. 기본 [0,0]은 제자리 사본"},
    "rotate_entity": {"base": "회전 중심 [x,y]", "angle": "회전각(°, 반시계 +)"},
    "scale_entity": {"base": "축척 기준점 [x,y]", "factor": "배율(0보다 큼, 2=두 배)"},
    "mirror_entity": {"axis_p1": "대칭축 첫 점 [x,y]", "axis_p2": "대칭축 둘째 점 [x,y]",
                      "keep_source": "true(기본)면 원본을 남긴다. false면 원본을 지운다(사용자 확인 뒤)"},
    "offset_entity": {"distance": "띄울 거리(도면 단위, 0 아님). 부호를 바꾸면 반대쪽에 생긴다"},
    "array_linear": {"rows": "행 수(rows×columns는 2~5000)", "columns": "열 수(rows×columns는 2~5000)",
                     "row_gap": "행 간격 = y 방향 거리(음수면 아래로, rows≥2면 0 아님)",
                     "column_gap": "열 간격 = x 방향 거리(음수면 왼쪽으로, columns≥2면 0 아님)"},
    "array_polar": {"center": "배열 중심 [x,y]", "count": "원본을 포함한 개수(2~5000)",
                    "fill_angle": "펼칠 각(°, -360~360, 0 아님, 음수면 시계 방향)",
                    "rotate_items": "true(기본)면 사본도 배열 각만큼 함께 회전한다. false면 위치만 옮긴다"},
    "undo": {"steps": "되돌릴 단계 수(1 이상)"},
    "run_lisp": {"code": "실행할 AutoLISP 코드. (command …)·사용자 입력 함수·파일 load는 거절된다",
                 "timeout_s": "제한 시간(초, 1~600)"},
    "send_command": {"expr": '평가할 LISP 식 하나, 예 "(getvar \\"DIMSCALE\\")". 결과는 out'},
    "cancel_command": {"force": "이 서버 작업이 없어도 ESC를 보낸다. 사용자가 직접 끊어 달라고 했을 때만 true"},
    "capture_view": {"png_path": "저장할 .png 경로(같은 경로면 덮어쓴다). 비우면 임시 폴더에 새 이름으로"},
    "build_drawing_background": {
        "code": "실행할 AutoLISP 코드. 결과 줄은 (mcp-out \"...\")·(mcp-row (list ...))로 쓴다",
        "output_path": "결과를 저장할 .dwg 경로(폴더가 있어야 함)",
        "base_drawing": "바탕으로 열 .dwg 경로. 원본은 그대로 두고 결과만 output_path에. 비우면 빈 도면",
        "overwrite": "true면 이미 있는 output_path를 덮어쓴다", "use_skills": "true(기본)면 BC 명령 LISP 함수를 먼저 불러 둔다",
        "timeout_s": "제한 시간(초, 0 초과 3600 이하)", "preview": "true(기본)면 모형 공간 전체 PNG 미리보기 경로를 함께 준다"},
    "skill_list": {"command": "BC 명령 이름(BC 접두어 없이, 예 XY·DSTA). 비우면 94개 목록, 주면 그 명령의 설정 키·기본값·run_args"},
    "skill_open": {"command": "설정 창을 띄울 BC 명령 이름(BC 접두어 없이, 예 XY·DSTA)"},
    "skill_run": {"command": "실행할 BC 명령 이름(BC 접두어 없이, 예 XY·DSTA)",
                  "args": 'JSON 객체(또는 그 글자). 예 {"settings":{"좌표":"수학"}}. 키는 skill_list(command)의 settings·run_args, 저장값을 쓸 때만 최상위에 "use_saved": true',
                  "timeout": "제한 시간(초, 30 이상). MPL은 기본값이면 1800초"},
    "bug_report": {"problem": "사용자가 겪은 문제를 한두 문장으로", "command": "실패한 도구나 BC 명령 이름",
                   "error_text": "받은 오류 문구 그대로", "log_lines": "보고서에 붙일 최근 로그 줄 수(5~200)"},
}


def _arg_doc(tool, arg):
    return _ARG_DOC_BY_TOOL.get(tool, {}).get(arg) or _ARG_DOC.get(arg)


def _documented(fn):
    """인자마다 설명을 붙인 시그니처. FastMCP는 inspect.signature로 입력 스키마를 만들므로
    Annotated[원래 형, Field(description=...)]로 바꿔 두면 스키마의 description이 된다."""
    sig = inspect.signature(fn)
    params = []
    for p in sig.parameters.values():
        doc = _arg_doc(fn.__name__, p.name)
        params.append(p.replace(annotation=Annotated[p.annotation, Field(description=doc)]) if doc else p)
    return sig.replace(parameters=params)


def _tool(fn):
    """도구 함수를 FastMCP에 올린다. 결과는 JSON 객체 글자, 오류는 ToolError."""

    @functools.wraps(fn)
    async def wrapper(*args, **kw):
        _CUR_TOOL.set(fn.__name__)
        try:
            res = await fn(*args, **kw)
        except ToolError:
            raise
        except Exception as exc:  # noqa: BLE001 — 모든 오류를 사람이 읽을 문구로 바꾼다
            if isinstance(exc, _QUIET):
                log.info("%s 거절: %s", fn.__name__, exc)
            else:
                log.error("%s 실패", fn.__name__, exc_info=True)
            raise ToolError(_say(exc)) from exc
        return _dump(res)

    wrapper.__signature__ = _documented(fn)
    mcp.tool(structured_output=False, annotations=_hints(fn.__name__))(wrapper)
    return wrapper


async def _com(fn, *args, wait_s=W_DEFAULT, **kw):
    """COM 스레드에서 돌린다. 쥐고 있던 연결이 죽었으면, 읽기 도구만 새로 붙어 딱 한 번 다시 돌린다.
    새로 붙는 CAD가 방금까지 쓰던 CAD라는 보장이 없으므로(다른 AutoCAD 창이나 IntelliCAD 계열이 떠 있을 수 있다)
    도면을 바꾸는 도구는 다시 돌리지 않고 멈춘다."""
    had = link.attached
    ro = _CUR_TOOL.get() in _READ_ONLY
    try:
        return await link.worker.run(fn, *args, wait_s=wait_s, _ro=ro, **kw)
    except Exception as exc:  # noqa: BLE001
        if had and link_lost(exc) and not link.attached:
            tool = _CUR_TOOL.get()
            if tool in _READ_ONLY:
                log.info("끊긴 연결을 버리고 다시 붙어 %s 재실행", tool)
                return await link.worker.run(fn, *args, wait_s=wait_s, _ro=ro, **kw)
            raise CadNotRunning("작업 중에 CAD 연결이 끊겼습니다(CAD가 꺼졌을 수 있습니다). 다른 CAD 창에 붙어 이어 하지 않았습니다. "
                                "사용자에게 CAD 상태를 확인받고, list_documents로 열린 도면을 본 뒤 다시 부르세요.") from exc
        raise


def _src_module(name):
    if _SRC not in sys.path:
        sys.path.insert(0, _SRC)
    return importlib.import_module(name)


def _bc_cmds():
    if _ROOT not in sys.path:
        sys.path.insert(0, _ROOT)
    return importlib.import_module("skills.mcp_tools")


# ====== 입력 검사

_LW_STEPS = frozenset((0, 5, 9, 13, 15, 18, 20, 25, 30, 35, 40, 50, 53, 60, 70, 80, 90, 100, 106, 120, 140, 158,
                          200, 211))
_NAME_BAD = set('<>/\\":;?*|,=`')
_ALIGNS = ("TL", "TC", "TR", "ML", "MC", "MR", "BL", "BC", "BR", "L", "C", "R", "M")


def _int_in(v, label, lo, hi):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != int(v):
        raise ValueError("%s는 정수여야 합니다(받은 값: %r)." % (label, v))
    n = int(v)
    if n < lo or n > hi:
        raise ValueError("%s는 %d~%d 사이여야 합니다(받은 값: %r)." % (label, lo, hi, v))
    return n


def _name(v, label):
    s = (v or "").strip() if isinstance(v, str) else ""
    if not s:
        raise ValueError("%s를 비우지 말고 이름을 주세요." % label)
    bad = sorted(set(s) & _NAME_BAD)
    if bad:
        raise ValueError("%s에 쓸 수 없는 글자가 있습니다: %s. 다른 이름을 주세요." % (label, " ".join(bad)))
    return s


def _lineweight(v, extra):
    n = _int_in(v, "lineweight", -3, 211)
    if n not in _LW_STEPS and n not in extra:
        raise ValueError("lineweight %d는 표준값이 아닙니다. 쓸 수 있는 값: %s%s" % (
            n, ", ".join(str(x) for x in sorted(_LW_STEPS)), "".join(", %d" % x for x in extra)))
    return n


def _look(layer=None, color=None, rgb=None, linetype=None, lineweight=None, allow_specials=(-1, -2, -3)):
    lay = _name(layer, "layer") if layer not in (None, "") else None
    aci = as_aci(color, "color") if color is not None else None
    tc = as_rgb(rgb, "rgb") if rgb not in (None, "") else None
    lt = linetype.strip() if isinstance(linetype, str) and linetype.strip() else None
    lw = _lineweight(lineweight, allow_specials) if lineweight is not None else None
    return Style(lay, aci, tc, lt, lw)


def _page_args(limit, start, top=10000):
    return _int_in(limit, "limit", 1, top), _int_in(start, "start", 0, 10 ** 9)


def _space(v):
    s = (v or "model").strip() if isinstance(v, str) else "model"
    return s or "model"


def _types(v):
    return canon_type(v) if v else ""


def _need_text(value, label="text"):
    """문자를 넣는 도구들이 함께 쓰는 빈 글자 검사."""
    if isinstance(value, str) and value:
        return value
    raise ValueError("%s에 넣을 글자가 없습니다. 내용을 채워 다시 부르세요." % label)


def _lisp_checks(code, label):
    if not isinstance(code, str) or not code.strip():
        raise ValueError("%s가 비어 있습니다. 실행할 LISP를 주세요." % label)
    ensure_balanced(code)
    ensure_no_loader(code)
    ensure_no_wait(code)


# ================================================================ 7.1 연결·안내

@_tool
async def ping() -> dict:
    """AutoCAD 연결을 가장 가볍게 확인한다. 도면은 바꾸지 않는다. 연결된 CAD의 version과 활성 도면 이름을 돌려준다."""
    return await _com(link.ping, wait_s=W_INFO)


_GUIDE = {
    "drawing": """\
[작도 순서]
1) skill_list에 같은 일을 하는 BC 명령이 있는지 본다.
2) 한글을 넣을 거면 get_text_styles로 korean_ok 스타일을 고르거나 set_text_style로 하나 마련한다.
3) 요소 종류별로 레이어를 정한다. 색·선종류는 set_layer로, 작도 도구의 layer에 새 이름을 주면 그 자리에서 생긴다.
4) 요소마다 맞는 도구:
   외곽·단면선 create_polyline / 사각형 create_rectangle / 선 묶음 create_line_batch(최대 1000, UNDO 하나)
   치수 create_dimension / 재료 지시선 create_leader / 채우기 create_hatch
   글자 create_text(align) · create_mtext(\\P 줄바꿈) / 되풀이 array_linear·array_polar·copy_entities
   같은 모양 여러 개 create_block → insert_block
5) zoom_extents 뒤 capture_view로 그림을 열어 글자 크기와 겹침을 본다(find_text_overlaps 병행).
""",
    "commands": """\
[BC 명령]
1) skill_list() — 목록
2) skill_list(command="이름") — 설정 키와 기본값, run_args (명령별로 다르다)
3) 실행: 값이 정해졌으면 skill_run(command, args="{...}"), 사용자가 고를 거면 skill_open(command)
유의
· XY·CEX·CIM·ZBC·WCD는 기본이 측량 좌표 순서(북쪽이 X). CAD 순서로 쓰려면 settings에 {"좌표": "수학"}.
· '높이' 값이 축척 1000 기준인지 도면 단위인지는 label에 적혀 있다. 처음엔 기본값으로 그리고 capture_view로 본다.
· 경사는 숫자 대신 '1:1.5'·'2%' 글자로 준다.
· skill_run의 입출력은 JSON이다. 표는 rows로 넘기고 결과는 table·rows에서 읽는다.
""",
    "reading": """\
[읽기 도구]
· 몇 개인지: count_entities
· 가벼운 목록: find_entities(detail="brief") — layer·text 와일드카드, color, window
· 속성 목록: get_entities(레이어 이름 정확히) / 핸들로: get_entities_by_handles / 하나 자세히: get_entity
· 글자 검색: find_text (그대로 일치, 대소문자 무시)
· 정밀 기하: get_geometry — 꼭짓점·bulge·원호·스플라인·정렬점을 WCS 좌표로
· 배치·뷰포트 get_layouts / XREF get_xrefs / 블록 속성 get_block_attributes
· 잘린 응답: more=true면 start=next_start로 이어 읽는다. 핸들 조회는 handles를 next_at번째부터 잘라 다시 부른다
""",
}


async def _update_notice():
    try:
        if _ROOT not in sys.path:
            sys.path.insert(0, _ROOT)
        upd = importlib.import_module("skills.common.update")
        return await asyncio.wait_for(asyncio.to_thread(upd.notice), 8.0) or ""
    except Exception as exc:  # noqa: BLE001 — 알림 확인 실패로 안내문을 막지 않는다
        log.warning("새 버전 확인 실패: %s", exc)
        return ""


@_tool
async def guide(topic: str = "drawing") -> dict:
    """작업 전에 읽는 사용 요령(작도 순서·BC 명령 쓰는 법·읽기 도구 고르기)을 글자로 돌려준다. reading이 아니면 BC 명령 94개 목록도 붙는다. 새 버전이 있으면 그 소식도 붙는다."""
    key = (topic or "drawing").strip().lower()
    if key == "all":
        text = "\n".join(_GUIDE[k] for k in ("drawing", "commands", "reading"))
    elif key in _GUIDE:
        text = _GUIDE[key]
    else:
        raise ValueError("모르는 주제입니다: %s. drawing·commands·reading·all 중에서 고르세요." % topic)
    if key in ("drawing", "commands", "all"):
        text += chr(10) + _BC_LIST
    note = await _update_notice()
    if note:
        text = ("[새 판 소식] %s 지금 하던 작업을 끝낸 다음 사용자에게 알려 업데이트를 권하세요. "
                "직접 설치하지는 마세요.\n\n" % note) + text
    return {"text": text}


@_tool
async def get_cad_info() -> dict:
    """연결된 CAD의 제품 이름·버전과 활성 도면 경로를 돌려준다. AutoCAD인지 IntelliCAD 계열인지 확인할 때."""
    return await _com(link.cad_info, wait_s=W_INFO)


@_tool
async def health_check() -> dict:
    """도구가 계속 거절되거나 멈춘 듯할 때 원인을 진단한다. 앞에 뜬 대화창, 입력 포커스, 이 서버가 돌리는 작업과 경과 시간, 다음 행동 hint를 돌려준다."""
    cur = link.worker.now()
    hw = link.main_window()
    if cur and cur["seconds"] > link.worker.FAST_FAIL_S:
        focus = input_focus(hw)
        dlg = focus.get("top_title") if dialog_in_front(focus) else None
        if dlg or cur["seconds"] > cur["limit"]:
            hint = "대화창이나 명령줄에 막힌 것이 없는지 보고, 필요하면 cancel_command로 푸세요."
        else:
            hint = "앞 작업이 제한시간 안에서 도는 중입니다. 끝날 때까지 기다리세요."
        return {"worker": cur, "dialog": dlg, "focus": {"class": focus["top_class"], "title": focus["top_title"]},
                "hint": hint}
    try:
        res = await link.worker.run(link.diagnose, wait_s=W_INFO, _ro=True)
        res["worker"] = link.worker.now()
        return res
    except Exception as exc:  # noqa: BLE001 — 진단은 실패도 결과로 돌려준다
        focus = input_focus(link.main_window())
        return {"worker": link.worker.now(), "dialog": focus.get("top_title") if dialog_in_front(focus) else None,
                "focus": {"class": focus["top_class"], "title": focus["top_title"]}, "error": _say(exc)}


# ================================================================ 7.2 도면

@_tool
async def list_documents() -> dict:
    """지금 열린 도면 목록과 어느 것이 활성인지 돌려준다. 도면이 둘 이상이면 activate_document 전에 본다."""
    return await _com(link.list_docs, wait_s=W_INFO)


@_tool
async def activate_document(name: str) -> dict:
    """작업 대상 도면을 바꾼다(그 탭을 활성으로). 이후 도구는 이 도면을 다룬다. 핸들은 도면마다 다르므로 바꾼 뒤에는 다시 조회한다."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("name에 도면 이름을 주세요. list_documents로 확인할 수 있습니다.")
    return await _com(link.activate, name, wait_s=60.0)


@_tool
async def open_drawing(path: str, read_only: bool = False) -> dict:
    """DWG 파일을 열어 활성으로 둔다. 같은 파일이 이미 열려 있으면 새로 열지 않고 그 탭으로 옮긴다."""
    if not isinstance(path, str) or not path.strip():
        raise ValueError("path에 열 도면 파일 경로를 주세요.")
    return await _com(link.open_dwg, path.strip(), bool(read_only), wait_s=W_FILE)


@_tool
async def save_drawing(path: str = "") -> dict:
    """활성 도면을 저장한다. path를 주면 다른 이름으로 저장한다. 사용자가 연 도면은 시킨 경우에만."""
    return await _com(link.save, (path or "").strip(), wait_s=W_FILE)


@_tool
async def close_drawing(save: bool = True) -> dict:
    """활성 도면을 닫는다. 사용자가 연 도면은 시킨 경우에만 쓴다(save=false면 변경을 버린다)."""
    return await _com(link.close, bool(save), wait_s=W_FILE)


@_tool
async def new_drawing() -> dict:
    """빈 도면 하나를 새로 열어 활성으로 둔다. 시험·연습 작도는 사용자 도면 대신 여기서 한다."""
    return await _com(link.new_doc, wait_s=W_FILE)


@_tool
async def get_drawing_info() -> dict:
    """활성 도면의 경로, 저장 상태, 도면 범위, 현재 레이어, 단위 등 요약을 돌려준다."""
    return await _com(link.drawing_info, wait_s=W_INFO)


# ================================================================ 7.3 레이어

@_tool
async def get_layers() -> dict:
    """모든 레이어의 이름과 켬·동결·잠금 상태, 색, 선종류, 선굵기를 돌려준다. 레이어를 바꾸려면 set_layer."""
    return await _com(link.layers, wait_s=W_DEFAULT)


@_tool
async def set_layer(name: str, color: int | None = None, rgb: str | None = None, on: bool | None = None,
                    frozen: bool | None = None, locked: bool | None = None, linetype: str | None = None,
                    lineweight: int | None = None) -> dict:
    """레이어를 만들거나 속성(색·켬·동결·잠금·선종류·선굵기)을 고친다. null 인자는 건드리지 않는다."""
    nm = _name(name, "name")
    aci = None
    if color is not None:
        aci = as_aci(color, "color")
        if not 1 <= aci <= 255:
            raise ValueError("레이어 color는 1~255입니다(받은 값: %r)." % color)
    tc = as_rgb(rgb, "rgb") if rgb not in (None, "") else None
    lw = _lineweight(lineweight, (-3,)) if lineweight is not None else None
    lt = linetype.strip() if isinstance(linetype, str) and linetype.strip() else None
    return await _com(link.set_layer, nm, aci, tc, on, frozen, locked, lt, lw)


@_tool
async def set_active_layer(name: str) -> dict:
    """새로 그리는 개체가 들어갈 현재 레이어를 정한다. 없는 레이어는 set_layer로 먼저 만든다."""
    return await _com(link.make_layer_current, _name(name, "name"))


# ================================================================ 7.4 조회

@_tool
async def get_entities(layer: str = "", type: str = "", window: list[float] | None = None, space: str = "model",
                       limit: int = 100, start: int = 0) -> dict:
    """정확한 레이어 이름·종류·영역으로 고른 개체의 속성(핸들·레이어·색·외곽·삽입점·문자)을 쪽 단위로 돌려준다. 패턴 검색은 find_entities, 개수만은 count_entities."""
    lim, st = _page_args(limit, start)
    win = as_window(window, "window")
    return await _com(link.entities, (layer or "").strip(), _types(type), win, _space(space), lim, st, wait_s=W_LIST)


@_tool
async def find_entities(type: str = "", layer: str = "", text: str = "", color: int | None = None,
                        window: list[float] | None = None, space: str = "model", detail: str = "full",
                        limit: int = 1000, start: int = 0) -> dict:
    """종류·레이어 패턴·문자 패턴·색·영역을 조합해 개체를 찾는다. 핸들 목록만 필요하면 detail="brief"로 가볍게. 결과는 쪽 단위(more·next_start)."""
    lim, st = _page_args(limit, start)
    win = as_window(window, "window")
    mode = (detail or "full").strip().lower()
    if mode not in ("full", "brief"):
        raise ValueError("detail은 full 또는 brief입니다.")
    aci = as_aci(color, "color") if color is not None else None
    return await _com(link.find, _types(type), (layer or "").strip(), text or "", aci, win, _space(space),
                      mode == "brief", lim, st, wait_s=W_LIST)


@_tool
async def get_entities_by_handles(handles: list[str] | str) -> dict:
    """이미 아는 핸들 여러 개(최대 5000)의 속성을 한 번에 돌려준다. 하나를 자세히 볼 때는 get_entity, 정밀 좌표는 get_geometry."""
    hs = as_handles(handles)
    if not hs or len(hs) > 5000:
        raise ValueError("handles는 1~5000개여야 합니다.")
    return await _com(link.by_handles, hs, wait_s=W_LIST)


@_tool
async def get_entity(handle: str) -> dict:
    """개체 하나의 속성과 상세 정보(선종류·선굵기·보임·외곽·꼭짓점·길이·반지름·블록 축척 등)를 돌려준다. bulge·WCS 정밀 좌표·여러 개의 기하는 get_geometry."""
    return await _com(link.entity, as_handles([handle])[0])


@_tool
async def count_entities(layer: str = "", type: str = "", space: str = "model") -> dict:
    """조건에 맞는 개체 수만 센다(목록 없이 가볍다)."""
    return await _com(link.count, (layer or "").strip(), _types(type), _space(space))


@_tool
async def find_text(text: str, space: str = "model", limit: int = 1000, start: int = 0) -> dict:
    """주어진 글자가 들어 있는 TEXT·MTEXT를 찾아 핸들·레이어·위치·내용을 돌려준다(포함 검색, 패턴 아님, 대소문자 무시). 패턴은 find_entities(text=...), 찾은 곳 보기는 zoom_window."""
    if not isinstance(text, str) or text == "":
        raise ValueError("text에 찾을 글자를 주세요.")
    lim, st = _page_args(limit, start)
    return await _com(link.find_words, text, _space(space), lim, st, wait_s=W_LIST)


@_tool
async def get_geometry(handles: list[str] | str, vertex_start: int = 0, max_vertices: int = 2000) -> dict:
    """정밀 기하를 WCS 좌표로 돌려준다: 폴리선 꼭짓점·bulge, 원·호, 스플라인, 문자 정렬점, 블록 삽입점. 긴 폴리선은 vertex_start로 나눠 읽는다."""
    hs = as_handles(handles)
    if not hs or len(hs) > 5000:
        raise ValueError("handles는 1~5000개여야 합니다.")
    vs = _int_in(vertex_start, "vertex_start", 0, 10 ** 9)
    mv = _int_in(max_vertices, "max_vertices", 1, _gq.MAX_VERTICES)
    return await _com(link.geometry, hs, vs, mv, wait_s=W_LIST)


@_tool
async def get_xrefs(max_refs: int = 50) -> dict:
    """부착된 XREF마다 파일 경로·해결 상태·삽입 위치를 돌려준다. 읽기만 한다."""
    return await _com(link.xrefs, _int_in(max_refs, "max_refs", 0, 100000), wait_s=W_LIST)


@_tool
async def get_layouts(viewports: bool = True, max_frozen: int = 50, limit: int = 200, start: int = 0) -> dict:
    """배치 탭 목록과 뷰포트 정보(축척, 모형 쪽 범위, VP 동결 레이어)를 돌려준다. 뷰포트는 탭 순서로 items에 담긴다."""
    lim, st = _page_args(limit, start, 5000)
    mf = _int_in(max_frozen, "max_frozen", 0, 100000)
    return await _com(link.layouts, bool(viewports), mf, lim, st, wait_s=W_LIST)


@_tool
async def find_text_overlaps(layer: str = "", window: list[float] | None = None, min_ratio: float = 0.0,
                             include_hidden: bool = False, limit: int = 200, start: int = 0,
                             space: str = "model") -> dict:
    """서로 겹친 문자(TEXT·MTEXT) 쌍을 찾아 위치와 겹침 비율을 돌려준다. 읽기만 한다."""
    lim, st = _page_args(limit, start, 5000)
    win = as_window(window, "window")
    mr = as_float(min_ratio, "min_ratio")
    if not 0.0 <= mr <= 1.0:
        raise ValueError("min_ratio는 0~1입니다.")
    return await _com(link.overlaps, (layer or "").strip(), win, mr, bool(include_hidden), lim, st, _space(space),
                      wait_s=W_OVERLAP)


# ================================================================ 7.5 작도

@_tool
async def create_line(start: list[float], end: list[float], layer: str | None = None, color: int | None = None,
                      rgb: str | None = None, linetype: str | None = None, lineweight: int | None = None,
                      space: str = "model") -> dict:
    """직선 1개를 그리고 새 핸들을 돌려준다. 여러 개를 그릴 때는 create_line_batch(UNDO 하나)."""
    p1, p2 = as_point(start, "start"), as_point(end, "end")
    if p1 == p2:
        raise ValueError("start와 end가 같습니다. 서로 다른 두 점을 주세요.")
    return await _com(link.put_line, p1, p2, _look(layer, color, rgb, linetype, lineweight), _space(space))


@_tool
async def create_polyline(points: list[list[float]] | str, closed: bool = False, layer: str | None = None,
                          color: int | None = None, rgb: str | None = None, linetype: str | None = None,
                          lineweight: int | None = None, space: str = "model") -> dict:
    """경량 폴리선(LWPOLYLINE)을 그린다. 외곽선·단면선처럼 이어진 선에 쓴다. 새 핸들을 돌려준다."""
    pts = as_points(points, "points", 2)
    return await _com(link.put_pline, pts, bool(closed), _look(layer, color, rgb, linetype, lineweight),
                      _space(space))


@_tool
async def create_rectangle(corner1: list[float], corner2: list[float], layer: str | None = None,
                           color: int | None = None, rgb: str | None = None, linetype: str | None = None,
                           lineweight: int | None = None, space: str = "model") -> dict:
    """대각선 두 모서리로 닫힌 4점 폴리선 사각형을 그리고 새 핸들을 돌려준다."""
    a, b = as_point(corner1, "corner1"), as_point(corner2, "corner2")
    if a[0] == b[0] or a[1] == b[1]:
        raise ValueError("사각형 가로나 세로가 0입니다. 대각선 두 모서리를 주세요.")
    pts = [(a[0], a[1], 0.0), (b[0], a[1], 0.0), (b[0], b[1], 0.0), (a[0], b[1], 0.0)]
    return await _com(link.put_pline, pts, True, _look(layer, color, rgb, linetype, lineweight), _space(space))


@_tool
async def create_circle(center: list[float], radius: float, layer: str | None = None, color: int | None = None,
                        rgb: str | None = None, linetype: str | None = None, lineweight: int | None = None,
                        space: str = "model") -> dict:
    """중심과 반지름으로 원을 그리고 새 핸들을 돌려준다."""
    return await _com(link.put_circle, as_point(center, "center"), as_positive(radius, "radius"),
                      _look(layer, color, rgb, linetype, lineweight), _space(space))


@_tool
async def create_arc(center: list[float], radius: float, start_angle: float, end_angle: float,
                     layer: str | None = None, color: int | None = None, rgb: str | None = None,
                     linetype: str | None = None, lineweight: int | None = None, space: str = "model") -> dict:
    """중심·반지름·시작각·끝각으로 호를 그린다. 시작각에서 반시계 방향으로 끝각까지(°). 새 핸들을 돌려준다."""
    return await _com(link.put_arc, as_point(center, "center"), as_positive(radius, "radius"),
                      as_float(start_angle, "start_angle"), as_float(end_angle, "end_angle"),
                      _look(layer, color, rgb, linetype, lineweight), _space(space))


@_tool
async def create_ellipse(center: list[float], major_end: list[float], ratio: float, layer: str | None = None,
                         color: int | None = None, rgb: str | None = None, linetype: str | None = None,
                         lineweight: int | None = None, space: str = "model") -> dict:
    """중심·장축 벡터·축 비율로 타원을 그리고 새 핸들을 돌려준다."""
    c = as_point(center, "center")
    m = as_point(major_end, "major_end")
    if m[0] == 0 and m[1] == 0 and m[2] == 0:
        raise ValueError("major_end 벡터 길이가 0입니다. 중심에서 장축 끝까지의 [dx, dy]를 주세요.")
    r = as_positive(ratio, "ratio")
    if r > 1.0:
        raise ValueError("ratio는 0보다 크고 1 이하여야 합니다(단축/장축).")
    return await _com(link.put_ellipse, c, m, r, _look(layer, color, rgb, linetype, lineweight), _space(space))


@_tool
async def create_text(text: str, point: list[float], height: float = 2.5, rotation: float = 0, style: str | None = None,
                      align: str | None = None, layer: str | None = None, color: int | None = None,
                      rgb: str | None = None, linetype: str | None = None, lineweight: int | None = None,
                      space: str = "model") -> dict:
    """한 줄 문자(TEXT)를 쓴다. align을 주면 point가 그 정렬 기준점이 된다. 여러 줄은 create_mtext. 한글은 korean_ok 스타일을 style로."""
    _need_text(text)
    al = None
    if align not in (None, ""):
        al = str(align).strip().upper()
        if al not in _ALIGNS:
            raise ValueError("align은 %s 중 하나입니다." % "·".join(_ALIGNS))
    sty = style.strip() if isinstance(style, str) and style.strip() else None
    return await _com(link.put_text, text, as_point(point, "point"), as_positive(height, "height"),
                      as_float(rotation, "rotation"), sty, al, _look(layer, color, rgb, linetype, lineweight),
                      _space(space))


@_tool
async def create_mtext(text: str, point: list[float], height: float = 2.5, width: float = 0, style: str | None = None,
                       attach: str | None = None, layer: str | None = None, color: int | None = None,
                       rgb: str | None = None, linetype: str | None = None, lineweight: int | None = None,
                       space: str = "model") -> dict:
    """여러 줄 문자(MTEXT)를 쓴다. \\P로 줄을 나누고, width로 줄바꿈 폭, attach로 붙임점을 정한다. 새 핸들을 돌려준다."""
    _need_text(text)
    w = as_float(width, "width")
    if w < 0:
        raise ValueError("width에 음수는 쓸 수 없습니다(0이면 자동 폭).")
    at = None
    if attach not in (None, ""):
        at = str(attach).strip().upper()
        if at not in _ALIGNS[:9]:
            raise ValueError("attach는 %s 중 하나입니다." % "·".join(_ALIGNS[:9]))
    sty = style.strip() if isinstance(style, str) and style.strip() else None
    return await _com(link.put_mtext, text, as_point(point, "point"), as_positive(height, "height"), w, sty, at,
                      _look(layer, color, rgb, linetype, lineweight), _space(space))


@_tool
async def get_text_styles() -> dict:
    """문자 스타일마다 글꼴과 한글 표시 가능 여부(korean_ok)를 돌려준다. 한글을 쓰기 전에 본다."""
    return await _com(link.text_styles)


@_tool
async def set_text_style(name: str, typeface: str | None = None, font_file: str | None = None,
                         bigfont_file: str | None = None) -> dict:
    """문자 스타일을 만들거나 글꼴을 바꾼다(한글용 스타일 마련). typeface(TTF)와 font_file·bigfont_file(SHX) 가운데 한쪽만 준다."""
    nm = _name(name, "name")
    tf = typeface.strip() if isinstance(typeface, str) and typeface.strip() else None
    ff = font_file.strip() if isinstance(font_file, str) and font_file.strip() else None
    bf = bigfont_file.strip() if isinstance(bigfont_file, str) else None
    if tf and (ff or bf):
        raise ValueError("typeface와 font_file·bigfont_file은 함께 줄 수 없습니다. 하나만 고르세요.")
    if not tf and not ff and not bf:
        raise ValueError("typeface 또는 font_file(+bigfont_file)을 주세요. 예: typeface=\"맑은 고딕\"")
    return await _com(link.set_text_style, nm, tf, ff, bf)


@_tool
async def create_hatch(pattern: str = "SOLID", pattern_scale: float = 1.0, boundary: list[list[float]] | str | None = None,
                       boundary_handles: list[str] | str | None = None, layer: str | None = None,
                       color: int | None = None, rgb: str | None = None, linetype: str | None = None,
                       lineweight: int | None = None, space: str = "model") -> dict:
    """영역을 해치로 채운다. 경계는 점 목록 boundary나 이미 그린 닫힌 개체 boundary_handles(첫째가 바깥, 나머지는 구멍) 중 하나. boundary를 쓰면 닫힌 경계 폴리선도 함께 만들어 boundary_handle로 돌려준다. 새 핸들을 돌려준다."""
    pat = (pattern or "SOLID").strip()
    sc = as_positive(pattern_scale, "pattern_scale")
    st = _look(layer, color, rgb, linetype, lineweight)
    has_pts = boundary not in (None, "", [])
    has_hs = boundary_handles not in (None, "", [])
    if has_pts == has_hs:
        raise ValueError("boundary(점 목록)와 boundary_handles 중 하나만 주세요.")
    if has_pts:
        pts = as_points(boundary, "boundary", 3)
        return await _com(link.hatch_points, pts, pat, sc, st, _space(space))
    hs = as_handles(boundary_handles)
    if not hs:
        raise ValueError("boundary_handles가 비어 있습니다.")
    return await _com(link.hatch_handles, hs, pat, sc, st)


def _dim_location(p1, p2, line_at, kind, angle):
    mx, my = (p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0
    if line_at is not None:
        if not isinstance(line_at, (list, tuple)) or len(line_at) != 2:
            raise ValueError("line_at은 [x, y]이고 한쪽만 null로 둘 수 있습니다.")
        x = mx if line_at[0] is None else as_float(line_at[0], "line_at")
        y = my if line_at[1] is None else as_float(line_at[1], "line_at")
        if line_at[0] is not None or line_at[1] is not None:
            return (x, y, 0.0)
    dist = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
    gap = max(1.0, dist * 0.1)
    if kind == "horizontal":
        return (mx, max(p1[1], p2[1]) + gap, 0.0)
    if kind == "vertical":
        return (min(p1[0], p2[0]) - gap, my, 0.0)
    if kind == "rotated":
        a = math.radians(angle)
        ux, uy = math.cos(a), math.sin(a)
    else:
        ux, uy = (p2[0] - p1[0]) / dist, (p2[1] - p1[1]) / dist
    return (mx - uy * gap, my + ux * gap, 0.0)  # 진행 방향의 왼쪽


@_tool
async def create_dimension(p1: list[float], p2: list[float], line_at: list[float | None] | None = None,
                           kind: str = "aligned", angle: float = 0, dimscale: float | None = None,
                           text_height: float | None = None, layer: str | None = None, color: int | None = None,
                           rgb: str | None = None, linetype: str | None = None, lineweight: int | None = None,
                           space: str = "model") -> dict:
    """두 점 사이 선형 치수를 그린다. kind로 정렬·수평·수직·회전을 고르고 line_at으로 치수선 위치를 정한다. 새 핸들을 돌려준다."""
    a, b = as_point(p1, "p1"), as_point(p2, "p2")
    if a[:2] == b[:2]:
        raise ValueError("p1과 p2가 같습니다. 서로 다른 두 점을 주세요.")
    k = (kind or "aligned").strip().lower()
    if k not in ("aligned", "horizontal", "vertical", "rotated"):
        raise ValueError("kind 값 %r을(를) 모릅니다. aligned, horizontal, vertical, rotated 가운데 하나를 쓰세요." % kind)
    ang = as_float(angle, "angle")
    ds = as_positive(dimscale, "dimscale") if dimscale is not None else None
    th = as_positive(text_height, "text_height") if text_height is not None else None
    loc = _dim_location(a, b, line_at, k, ang)
    return await _com(link.put_dimension, a, b, loc, k, ang, ds, th, _look(layer, color, rgb, linetype, lineweight),
                      _space(space))


@_tool
async def create_leader(points: list[list[float]] | str, text: str, text_height: float = 2.5,
                        arrow_size: float | None = None, style: str | None = None, layer: str | None = None,
                        color: int | None = None, rgb: str | None = None, linetype: str | None = None,
                        lineweight: int | None = None, space: str = "model") -> dict:
    """MLEADER 지시선 + 문자(재료·철근 표기용). points의 첫 점에 화살표가 붙는다.
    IntelliCAD 계열 CAD에서는 MTEXT와 일반 지시선(LEADER) 둘로 만들고 arrow_size는 쓰지 않는다(응답의 text_handle·note)."""
    pts = as_points(points, "points", 2)
    _need_text(text)
    th = as_positive(text_height, "text_height")
    ar = as_positive(arrow_size, "arrow_size") if arrow_size is not None else th
    sty = style.strip() if isinstance(style, str) and style.strip() else None
    return await _com(link.put_leader, pts, text, th, ar, sty, _look(layer, color, rgb, linetype, lineweight),
                      _space(space))


@_tool
async def create_line_batch(lines: list[list[float]] | str, match_handle: str | None = None, layer: str | None = None,
                            color: int | None = None, rgb: str | None = None, linetype: str | None = None,
                            lineweight: int | None = None, space: str = "model") -> dict:
    """선 최대 1000개를 한 번에 그린다(UNDO 하나로 묶임). 새 핸들 목록을 돌려준다. 선 1개는 create_line."""
    arr = json.loads(lines) if isinstance(lines, str) else lines
    if not isinstance(arr, list) or not 1 <= len(arr) <= 1000:
        raise ValueError("선 목록 lines에는 1개부터 1000개까지 넣을 수 있고, 한 선은 네 숫자 배열입니다(배열 안 배열).")
    clean = []
    for i, ln in enumerate(arr):
        if not isinstance(ln, (list, tuple)) or len(ln) != 4:
            raise ValueError("lines[%d]: 시작 x·y와 끝 x·y, 숫자 네 개가 필요합니다." % i)
        v = [as_float(x, "lines[%d]" % i) for x in ln]
        if v[0] == v[2] and v[1] == v[3]:
            raise ValueError("lines[%d]의 두 끝점이 같습니다(길이 0)." % i)
        clean.append(v)
    mh = as_handles([match_handle])[0] if match_handle not in (None, "") else None
    return await _com(link.line_batch, clean, mh, _look(layer, color, rgb, linetype, lineweight), _space(space))


# ================================================================ 7.6 블록

@_tool
async def get_blocks() -> dict:
    """사용자 블록 정의 목록(익명·배치·XREF 블록 제외)과 각 블록의 개체 수, 기준점을 돌려준다."""
    return await _com(link.blocks)


@_tool
async def create_block(name: str, base: list[float] = [0, 0]) -> dict:  # noqa: B006 — 읽기만 한다
    """빈 블록 정의를 만든다. 이름이 이미 있으면 손대지 않고 created=false를 돌려준다."""
    return await _com(link.make_block, _name(name, "name"), as_point(base, "base"))


@_tool
async def insert_block(name: str, point: list[float], scale: list[float] | float = [1, 1, 1],  # noqa: B006
                       rotation: float = 0, layer: str | None = None, color: int | None = None,
                       rgb: str | None = None, linetype: str | None = None, lineweight: int | None = None,
                       space: str = "model") -> dict:
    """블록 참조를 삽입하고 새 핸들을 돌려준다. name은 도면 안 블록 이름이나 .dwg 경로."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("name에 블록 이름이나 .dwg 경로를 주세요.")
    if isinstance(scale, (list, tuple)):
        vals = [as_float(s, "scale") for s in scale]
        if len(vals) not in (1, 2, 3):
            raise ValueError("scale은 숫자 하나나 [x, y, z]입니다.")
        vals = (vals + [vals[-1]] * 3)[:3] if len(vals) < 3 else vals
    else:
        vals = [as_float(scale, "scale")] * 3
    if any(v == 0 for v in vals):
        raise ValueError("scale에 0이 있습니다. 0이 아닌 축척을 주세요.")
    return await _com(link.place_block, name.strip(), as_point(point, "point"), tuple(vals),
                      as_float(rotation, "rotation"), _look(layer, color, rgb, linetype, lineweight), _space(space))


@_tool
async def get_block_attributes(handle: str) -> dict:
    """블록 참조에 달린 속성(ATTRIB)의 태그와 값을 모두 돌려준다. 값을 바꾸려면 set_block_attribute."""
    return await _com(link.block_attributes, as_handles([handle])[0])


@_tool
async def set_block_attribute(handle: str, tag: str, value: str) -> dict:
    """블록 참조 속성 하나의 값을 고친다."""
    if not isinstance(tag, str) or not tag.strip():
        raise ValueError("tag를 주세요. get_block_attributes로 확인할 수 있습니다.")
    return await _com(link.set_attribute, as_handles([handle])[0], tag.strip(), "" if value is None else str(value))


# ================================================================ 7.7 편집

@_tool
async def modify_entity(handle: str, layer: str | None = None, color: int | None = None, rgb: str | None = None,
                        linetype: str | None = None, lineweight: int | None = None, visible: bool | None = None,
                        text: str | None = None, height: float | None = None, rotation: float | None = None) -> dict:
    """개체 하나의 레이어·색·선종류·선굵기·보임, 문자 내용·높이, 문자·블록 회전각을 고친다. null 인자는 그대로 둔다. 위치·크기 변경은 move_/rotate_/scale_entity."""
    h = as_handles([handle])[0]
    st = _look(layer, color, rgb, linetype, lineweight)
    ht = as_positive(height, "height") if height is not None else None
    rot = as_float(rotation, "rotation") if rotation is not None else None
    return await _com(link.modify, h, st, visible, text, ht, rot)


@_tool
async def delete_entity(handle: str) -> dict:
    """개체 하나를 지운다(undo로 되살릴 수 있다). 여러 개는 delete_entities로 UNDO 하나에."""
    return await _com(link.erase, as_handles([handle])[0])


def _delta(v, label="delta"):
    p = as_point(v, label)
    return p


@_tool
async def move_entity(handle: str, delta: list[float]) -> dict:
    """개체 하나를 delta만큼 옮긴다. 여러 개는 move_entities."""
    return await _com(link.move, as_handles([handle])[0], _delta(delta))


@_tool
async def copy_entity(handle: str, delta: list[float] = [0, 0]) -> dict:  # noqa: B006
    """개체 하나를 복제해 delta만큼 떨어진 곳에 둔다. 응답의 handle이 새 개체. 여러 개는 copy_entities."""
    return await _com(link.copy, as_handles([handle])[0], _delta(delta))


@_tool
async def rotate_entity(handle: str, base: list[float], angle: float) -> dict:
    """개체 하나를 base 둘레로 angle만큼 돌린다(°, 반시계 +)."""
    return await _com(link.rotate, as_handles([handle])[0], as_point(base, "base"), as_float(angle, "angle"))


@_tool
async def scale_entity(handle: str, base: list[float], factor: float) -> dict:
    """개체 하나를 base 기준으로 factor배 확대·축소한다."""
    return await _com(link.scale, as_handles([handle])[0], as_point(base, "base"), as_positive(factor, "factor"))


@_tool
async def mirror_entity(handle: str, axis_p1: list[float], axis_p2: list[float], keep_source: bool = True) -> dict:
    """개체 하나를 대칭축(axis_p1→axis_p2)에 대칭으로 복사하고 새 핸들을 돌려준다. keep_source=false면 원본을 지운다."""
    a, b = as_point(axis_p1, "axis_p1"), as_point(axis_p2, "axis_p2")
    if a[:2] == b[:2]:
        raise ValueError("axis_p1과 axis_p2가 같습니다. 대칭축이 될 서로 다른 두 점을 주세요.")
    return await _com(link.mirror, as_handles([handle])[0], a, b, bool(keep_source))


@_tool
async def offset_entity(handle: str, distance: float) -> dict:
    """선·폴리선·원·호를 distance만큼 띄운 평행 사본을 만들고 새 핸들 목록을 돌려준다."""
    d = as_float(distance, "distance")
    if d == 0:
        raise ValueError("distance가 0입니다. 띄울 거리를 주세요(부호로 방향).")
    return await _com(link.offset, as_handles([handle])[0], d)


@_tool
async def array_linear(handle: str, rows: int = 1, columns: int = 2, row_gap: float = 0, column_gap: float = 0) -> dict:
    """개체 하나를 행×열 직사각 배열로 복사한다. 원본이 첫 칸, row_gap은 y 간격, column_gap은 x 간격. 새 핸들 목록을 돌려준다."""
    r = _int_in(rows, "rows", 1, 5000)
    c = _int_in(columns, "columns", 1, 5000)
    copies = r * c - 1
    if not 1 <= copies <= 4999:
        raise ValueError("사본 수(rows×columns−1)는 1~4999여야 합니다(지금 %d)." % copies)
    rg, cg = as_float(row_gap, "row_gap"), as_float(column_gap, "column_gap")
    if r > 1 and rg == 0:
        raise ValueError("rows가 2 이상인데 row_gap이 0이면 사본이 겹칩니다. 간격을 주세요.")
    if c > 1 and cg == 0:
        raise ValueError("columns가 2 이상인데 column_gap이 0이면 사본이 겹칩니다. 간격을 주세요.")
    return await _com(link.array_grid, as_handles([handle])[0], r, c, rg, cg, wait_s=W_ARRAY)


@_tool
async def array_polar(handle: str, center: list[float], count: int, fill_angle: float = 360,
                      rotate_items: bool = True) -> dict:
    """개체 하나를 center 둘레로 원형 배열 복사한다. count는 원본 포함 개수, fill_angle은 펼칠 각. 새 핸들 목록을 돌려준다."""
    n = _int_in(count, "count", 2, 5000)
    fa = as_float(fill_angle, "fill_angle")
    if fa == 0 or abs(fa) > 360:
        raise ValueError("fill_angle은 0이 아니고 -360~360 사이여야 합니다.")
    return await _com(link.array_round, as_handles([handle])[0], as_point(center, "center"), n, fa,
                      bool(rotate_items), wait_s=W_ARRAY)


def _batch_handles(handles):
    hs = as_handles(handles)
    if not hs or len(hs) > 5000:
        raise ValueError("handles는 1~5000개여야 합니다.")
    return hs


@_tool
async def delete_entities(handles: list[str] | str) -> dict:
    """여러 개체(최대 5000)를 UNDO 하나로 지운다. 사용자가 시킨 것이 아니면 먼저 확인받는다."""
    return await _com(link.batch_edit, _batch_handles(handles), "delete", wait_s=W_BATCH)


@_tool
async def move_entities(handles: list[str] | str, delta: list[float]) -> dict:
    """여러 개체(최대 5000)를 같은 delta만큼 UNDO 하나로 옮긴다."""
    return await _com(link.batch_edit, _batch_handles(handles), "move", _delta(delta), wait_s=W_BATCH)


@_tool
async def copy_entities(handles: list[str] | str, delta: list[float] = [0, 0]) -> dict:  # noqa: B006
    """여러 개체(최대 5000)를 복제해 delta만큼 떨어진 곳에 둔다(UNDO 하나). 응답에 원본(from)과 사본(to) 핸들 짝."""
    return await _com(link.batch_edit, _batch_handles(handles), "copy", _delta(delta), wait_s=W_BATCH)


# ================================================================ 7.8 되돌리기

@_tool
async def undo(steps: int = 1) -> dict:
    """직전 작업을 steps 단계만큼 취소한다. 응답의 view_only=true면 이번 취소는 화면 이동만 되돌린 것이다."""
    return await _com(link.undo, _int_in(steps, "steps", 1, 32767))


@_tool
async def redo() -> dict:
    """방금 undo로 취소한 작업을 되살린다."""
    return await _com(link.redo)


# ================================================================ 7.9 LISP·명령

@_tool
async def run_lisp(code: str, timeout_s: float = 60) -> dict:
    """다른 도구로 안 되는 일만 AutoLISP로 실행한다. 작도·표기에 쓰기 전에 guide의 [BC 명령 목록](또는 skill_list)에서 같은 일을 하는 BC 명령이 있는지 먼저 본다.
    출력은 (mcp-out "...") 또는 (mcp-row (list ...))."""
    _lisp_checks(code, "code")
    t = as_float(timeout_s, "timeout_s")
    if not 1 <= t <= 600:
        raise ValueError("timeout_s는 1~600초입니다.")
    return await _com(link.run_code, code, t, wait_s=t + 30.0)


def _one_form(expr):
    depth = 0
    seen_close = False
    for kind, _text in lisp_tokens(expr):
        if kind in ("comment", "comment_block"):
            continue
        if seen_close and kind != "atom":
            return False
        if seen_close and _text.strip():
            return False
        if kind == "(":
            depth += 1
        elif kind == ")":
            depth -= 1
            if depth == 0:
                seen_close = True
    return seen_close


@_tool
async def send_command(expr: str) -> dict:
    """LISP 식 하나를 짧게 평가해 값을 out으로 받는다. '('로 시작해 ')'로 끝나는 한 식만(명령줄 글자 명령은 안 되고, 여러 식은 run_lisp)."""
    s = (expr or "").strip() if isinstance(expr, str) else ""
    if not (s.startswith("(") and s.endswith(")")):
        raise ValueError("expr은 괄호로 시작하고 끝나는 LISP 식 하나여야 합니다. 글자 명령은 완료를 확인할 수 없어 받지 않습니다.")
    _lisp_checks(s, "expr")
    if not _one_form(s):
        raise ValueError("식이 둘 이상입니다. expr에는 하나만 받으니, 여러 식은 run_lisp를 쓰세요.")
    code = "(mcp-out (vl-prin1-to-string %s))" % s
    return await _com(link.run_code, code, 15.0, wait_s=30.0)


@_tool
async def cancel_command(force: bool = False) -> dict:
    """이 서버가 보낸 작업(LISP·명령)이 AutoCAD에 묶여 있을 때 ESC를 넣는다. 대화창이 앞에 있으면 보내지 않는다. 이 서버의 작업이 없으면 보내지 않는다(사용자나 다른 AI 세션의 작업일 수 있음)."""
    hw = link.main_window()
    info = input_focus(hw)
    out = {"esc_sent": False, "focus": {"class": info["top_class"], "title": info["top_title"]}}
    if not hw:
        out["warning"] = "AutoCAD 주 창이 화면에 없어 ESC를 보낼 곳이 없습니다(실행 여부부터 보세요)."
    elif link.worker.now() is None and not bool(force):
        out["warning"] = ("이 서버가 보낸 작업이 돌고 있지 않아 ESC를 넣지 않았습니다. AutoCAD가 바쁘다면 사용자가 명령·BC 대화상자로 "
                          "작업 중이거나 다른 AI 세션의 작업일 수 있으니 사용자에게 확인하세요. 사용자가 끊어 달라고 하면 force=true.")
    elif dialog_in_front(info):
        out["warning"] = ("대화창 '%s'이 떠 있어 ESC를 넣지 않았습니다. 사용자에게 그 창을 확인해 달라고 하세요."
                          % info["top_title"])
    else:
        out["esc_sent"] = bool(send_escape(hw).get("sent"))
        await asyncio.sleep(0.5)
    out["worker"] = link.worker.now()
    return out


# ================================================================ 7.10 화면

@_tool
async def capture_view(png_path: str = "") -> dict:
    """AutoCAD 그리기 영역을 PNG 파일로 찍어 경로를 돌려준다. 작도 결과(글자 크기·겹침)를 눈으로 확인할 때. 창 순서는 바꾸지 않는다."""
    return await _com(link.capture, (png_path or "").strip(), wait_s=60.0)


@_tool
async def zoom_extents() -> dict:
    """도면 전체가 보이게 화면을 맞춘다(capture_view 전에 주로 부른다). 개체는 바꾸지 않는다."""
    return await _com(link.zoom_all)


@_tool
async def zoom_window(corner1: list[float], corner2: list[float]) -> dict:
    """지정한 사각 영역으로 화면을 맞춘다(find_text로 찾은 위치 보기 등). 개체는 바꾸지 않는다."""
    a, b = as_point(corner1, "corner1"), as_point(corner2, "corner2")
    if a[0] == b[0] or a[1] == b[1]:
        raise ValueError("영역의 가로나 세로가 0입니다. 대각선 두 모서리를 주세요.")
    w = (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
    return await _com(link.zoom_box, w)


@_tool
async def regen() -> dict:
    """활성 뷰포트를 재생성한다. 재생성 자체도 UNDO 한 칸이라 바로 이어 부른 undo는 눈에 띄는 변화가 없을 수 있다."""
    return await _com(link.regen_view)


# ================================================================ 7.11 백그라운드·BC 명령·보고

@_tool
async def build_drawing_background(code: str, output_path: str, base_drawing: str = "", overwrite: bool = False,
                                   use_skills: bool = True, timeout_s: float = 300, preview: bool = True) -> dict:
    """보이지 않는 AutoCAD 콘솔(accoreconsole)에서 DWG 파일을 새로 만든다. 사용자가 보는 화면을 그대로 둬야 할 때나 작도량이 클 때."""
    bg = _src_module("background")
    t = as_float(timeout_s, "timeout_s")
    try:
        return await asyncio.to_thread(bg.build, code, output_path, base_drawing, bool(overwrite), bool(use_skills), t,
                                       bool(preview))
    except (ValueError, FileNotFoundError, FileExistsError, TimeoutError, RuntimeError) as exc:
        raise ToolError(str(exc)) from exc


@_tool
async def skill_list(command: str = "") -> dict:
    """BC 명령(토목·도면 작업용) 94개 목록이나, 특정 명령의 설정 키·기본값·run_args를 돌려준다. skill_run 전에 본다."""
    bc = _bc_cmds()
    rows = await asyncio.to_thread(bc.table)
    if command and command.strip():
        key = command.strip().upper()
        for r in rows:
            if str(r.get("command", "")).upper() == key:
                return dict(r, cad="AutoCAD 전용(IntelliCAD 계열 CAD에서는 실행되지 않음)",
                            use_saved="settings의 saved는 사용자가 창에서 저장한 값이다. skill_run은 기본값을 쓰고, "
                                      "사용자가 저장한 설정대로 하라고 했을 때만 args에 \"use_saved\": true를 넣는다.")
        raise ValueError("모르는 BC 명령입니다: %s. skill_list()로 목록을 보세요." % command)
    hidden = {"settings", "settings_file"}
    slim = []
    for row in rows:
        slim.append(dict((key, row[key]) for key in row if key not in hidden))
    return {"commands": slim, "cad": "AutoCAD 전용(IntelliCAD 계열 CAD에서는 실행되지 않음)"}


@_tool
async def skill_open(command: str) -> dict:
    """BC 명령의 설정 창(별도 창)을 화면에 띄워 사용자가 직접 값을 고르고 실행하게 한다. 값이 정해졌으면 skill_run."""
    if not isinstance(command, str) or not command.strip():
        raise ValueError("command에 BC 명령 이름을 주세요.")
    bc = _bc_cmds()
    if await _com(link.kind, wait_s=W_INFO) == "icad":
        raise ToolError("BC 명령은 AutoCAD 전용입니다. 지금 연결된 CAD는 IntelliCAD 계열이라 창을 띄우지 않았습니다. "
                        "작도·조회는 MCP 도구(create_*, find_entities 등)를 사용하세요.")
    try:
        return await asyncio.to_thread(bc.open_window, command.strip())
    except (LookupError, OSError) as exc:
        raise ToolError(str(exc)) from exc


@_tool
async def skill_run(command: str, args: dict | str = "{}", timeout: float = 120) -> dict:
    """BC 명령을 창 없이 실행한다. 설정은 기본값 + args.settings이며, 사용자가 창에서 저장한 설정·견본·도곽 등록대로 하라고 했을 때만 args에 "use_saved": true."""
    if not isinstance(command, str) or not command.strip():
        raise ValueError("command에 BC 명령 이름을 주세요.")
    cmd = command.strip().upper()
    t = as_float(timeout, "timeout")
    # 다중 플롯(MPL)은 장 수만큼 오래 걸리므로 기본 제한을 그대로 두었으면 30분을 준다
    budget = 1800.0 if (cmd == "MPL" and t == 120) else max(30.0, t)
    bc = _bc_cmds()
    settings = dict(args) if isinstance(args, dict) else bc.parse_args(args)
    # 시간 초과 뒤 ESC로 되살리는 데 십여 초가 더 걸리므로 바깥 기다림은 30초 더 길게 둔다(run_lisp와 같다)
    return await _com(bc.run, link, cmd, settings, budget, wait_s=budget + 30.0)


@_tool
async def bug_report(problem: str = "", command: str = "", error_text: str = "", log_lines: int = 40) -> dict:
    """같은 도구가 거듭 실패할 때 GitHub Issues에 올릴 보고서(환경·오류·최근 로그)를 만들어 글자와 파일 경로를 돌려준다. 사용자가 원할 때만."""
    n = _int_in(log_lines, "log_lines", 5, 200)
    rpt = _src_module("report")
    env, env_err = None, ""
    try:
        env = await asyncio.wait_for(link.worker.run(rpt.acad_env, link, wait_s=W_INFO, _ro=True), W_INFO + 5.0)
    except Exception as exc:  # noqa: BLE001 — AutoCAD 정보가 없어도 보고서는 만든다
        env_err = _say(exc)
    text, path = await asyncio.to_thread(rpt.build, command or "", problem or "", error_text or "", env, env_err, n)
    return {"text": text, "path": path,
            "next": ("text 전체를 사용자에게 보여 주세요. 사용자가 직접 읽어 개인 정보나 회사 자료가 섞이지 않았음을 확인하면 "
                     "https://github.com/bucho0110/BC-autocad/issues 에 새 이슈로 올리라고 안내하세요.")}


# ====== 진입점

def main():
    log.info("bc-autocad 서버 시작")
    mcp.run()


if __name__ == "__main__":
    main()
