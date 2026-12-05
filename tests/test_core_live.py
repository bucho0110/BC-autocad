# Copyright © 2026 BUCHO — BUCHO 무료 공개 라이선스 (https://github.com/bucho0110/BC-autocad)
"""핵심 도구 70개 실제 AutoCAD 시험. 켜 둔 AutoCAD에 새 빈 도면을 만들어 그 위에서만 돈다.

실행: python -X utf8 tests/test_core_live.py
- MCP 클라이언트(stdio)로 src/tools.py를 띄워 도구를 부른다.
- 시험 도면은 임시 폴더에 한 번 저장해 열기 시험에 쓰고, 마지막에는 저장하지 않고 닫는다.
"""

import asyncio
import json
import os
import shutil
import sys
import tempfile
import time

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
sys.path.insert(0, SRC)


class ToolFailed(Exception):
    pass


class Runner:
    def __init__(self, session):
        self.s = session
        self.called = set()
        self.passed = 0
        self.failed = []

    async def call(self, tool, /, **args):
        self.called.add(tool)
        res = await self.s.call_tool(tool, args)
        text = "".join(getattr(c, "text", "") for c in res.content)
        if res.isError:
            raise ToolFailed(text)
        data = json.loads(text)
        assert isinstance(data, dict), "%s가 객체가 아닌 값을 돌려줌" % tool
        return data

    async def fails(self, tool, /, **args):
        """오류가 나야 맞는 호출. 오류 문구를 돌려준다."""
        try:
            await self.call(tool, **args)
        except ToolFailed as exc:
            return str(exc)
        raise AssertionError("%s가 오류 없이 끝남(오류를 기대함)" % tool)

    def check(self, label, cond, info=""):
        if cond:
            self.passed += 1
            print("  ok   %s" % label)
        else:
            self.failed.append("%s %s" % (label, info))
            print("  FAIL %s %s" % (label, info))


async def scenario(r, work):
    # ---- 연결·안내
    print("[연결]")
    p = await r.call("ping")
    r.check("ping", p.get("ok") is True and p.get("version"))
    info = await r.call("get_cad_info")
    r.check("get_cad_info", "AutoCAD" in info.get("product", ""), info)
    hc = await r.call("health_check")
    r.check("health_check", hc.get("attached") is True and hc.get("responsive") is True, hc)
    g = await r.call("guide", topic="all")
    r.check("guide all", "get_geometry" in g["text"] and "skill_list" in g["text"])
    r.check("guide 모르는 주제 거부", "drawing" in await r.fails("guide", topic="nope"))

    # ---- 새 도면
    print("[도면]")
    nd = await r.call("new_drawing")
    dwg = nd["dwg"]
    docs = await r.call("list_documents")
    r.check("list_documents 활성", any(d["active"] and d["name"] == dwg for d in docs["docs"]))
    act = await r.call("activate_document", name=dwg)
    r.check("activate_document", act["active"] == dwg)
    di = await r.call("get_drawing_info")
    r.check("get_drawing_info 빈 도면", di["model_count"] == 0 and di["titled"] is False, di)
    try:
        await body(r, work, dwg)
    except BaseException:
        # 중간에 멈췄을 때만 시험 도면을 닫는다(정상 끝에서는 body가 이미 닫았다)
        try:
            await r.call("activate_document", name=dwg)
            await r.call("close_drawing", save=False)
        except Exception as exc:  # noqa: BLE001
            print("  (정리) 시험 도면 닫기 실패: %s" % exc)
        raise


async def body(r, work, dwg):
    # ---- 스타일·레이어
    print("[스타일·레이어]")
    ts = await r.call("set_text_style", name="T-KR", typeface="맑은 고딕")
    r.check("set_text_style", ts["name"] == "T-KR")
    sts = await r.call("get_text_styles")
    kr = [s for s in sts["styles"] if s["name"] == "T-KR"]
    r.check("get_text_styles korean_ok", kr and kr[0]["korean_ok"], kr)
    r.check("set_text_style 둘 다 주면 거부", "함께" in await r.fails("set_text_style", name="X", typeface="a",
                                                                      font_file="romans.shx"))
    sl = await r.call("set_layer", name="T-LINE", color=1, linetype="DASHED", lineweight=25)
    r.check("set_layer 생성", sl["created"] is True and "linetype" in sl["changed"], sl)
    await r.call("set_layer", name="T-TXT", rgb="0,128,255")
    lays = {x["name"]: x for x in (await r.call("get_layers"))["layers"]}
    r.check("get_layers 색·선종류", lays.get("T-LINE", {}).get("color") == 1 and lays["T-TXT"].get("rgb") == "0,128,255",
            lays.get("T-TXT"))
    cur = await r.call("set_active_layer", name="T-LINE")
    r.check("set_active_layer", cur["current_layer"].upper() == "T-LINE")
    r.check("현재 레이어 동결 거부", "동결" in await r.fails("set_layer", name="T-LINE", frozen=True))
    await r.call("set_active_layer", name="0")

    # ---- 작도
    print("[작도]")
    ln = await r.call("create_line", start=[0, 0], end=[100, 0], layer="T-LINE")
    r.check("create_line", ln["type"] == "LINE" and abs(ln["length"] - 100) < 1e-9, ln)
    pl = await r.call("create_polyline", points=[[0, 10], [50, 10], [50, 40]], closed=True, color=3)
    r.check("create_polyline", pl["type"] == "LWPOLYLINE" and pl["vertex_count"] == 3)
    rc = await r.call("create_rectangle", corner1=[200, 0], corner2=[260, 30])
    r.check("create_rectangle", rc["type"] == "LWPOLYLINE")
    ci = await r.call("create_circle", center=[300, 50], radius=10, rgb="255,0,0")
    r.check("create_circle", ci["type"] == "CIRCLE")
    ar = await r.call("create_arc", center=[0, 0], radius=20, start_angle=0, end_angle=90)
    r.check("create_arc", ar["type"] == "ARC" and abs(ar["arc_length"] - 31.4159265) < 1e-5, ar)
    el = await r.call("create_ellipse", center=[400, 0], major_end=[30, 0], ratio=0.5)
    r.check("create_ellipse", el["type"] == "ELLIPSE")
    t1 = await r.call("create_text", text="한글 시험", point=[0, 100], height=5, style="T-KR", align="MC",
                      layer="T-TXT")
    r.check("create_text 한글 스타일", t1["type"] == "TEXT" and "font_warning" not in t1, t1)
    t2 = await r.call("create_text", text="한글 경고", point=[0, 120], height=5)
    r.check("create_text 경고", "font_warning" in t2, t2)
    t3 = await r.call("create_text", text="겹침", point=[1, 100], height=5, style="T-KR", align="MC")
    mt = await r.call("create_mtext", text="첫 줄\\P둘째 줄", point=[100, 100], height=3, width=40, style="T-KR",
                      attach="TL")
    r.check("create_mtext", mt["type"] == "MTEXT")
    hp = await r.call("create_hatch", boundary=[[500, 0], [540, 0], [540, 20]], pattern="SOLID", layer="T-TXT")
    r.check("create_hatch 점", hp["type"] == "HATCH" and hp.get("boundary_handle"), hp)
    hh = await r.call("create_hatch", boundary_handles=[rc["handle"]], pattern="ANSI31", pattern_scale=2)
    r.check("create_hatch 핸들", hh["type"] == "HATCH")
    dm = await r.call("create_dimension", p1=[0, 0], p2=[100, 0], kind="horizontal", dimscale=2)
    r.check("create_dimension", dm["type"] == "DIMENSION" and abs(dm["measurement"] - 100) < 1e-9, dm)
    ld = await r.call("create_leader", points=[[50, 50], [30, 70], [10, 70]], text="철근 D13", style="T-KR")
    r.check("create_leader 왼쪽", ld["type"] == "MULTILEADER", ld)
    lb = await r.call("create_line_batch", lines=[[0, -10, 10, -10], [0, -20, 10, -20], [0, -30, 10, -30]],
                      match_handle=ln["handle"])
    r.check("create_line_batch", lb["count"] == 3)
    r.check("create_line 두 점 같음 거부", "같습니다" in await r.fails("create_line", start=[1, 1], end=[1, 1]))

    # ---- 조회
    print("[조회]")
    cnt = await r.call("count_entities")
    r.check("count_entities", cnt["in_space"] >= 15, cnt)
    cl = await r.call("count_entities", layer="T-LINE")
    r.check("count_entities 레이어", cl["matched"] == 4, cl)  # 선 1 + 일괄 3(원본 레이어를 따름)
    ge = await r.call("get_entities", layer="T-LINE", limit=2)
    r.check("get_entities 페이지", ge["total"] == 4 and len(ge["items"]) == 2 and ge["more"] and ge["next_start"] == 2, ge)
    fe = await r.call("find_entities", type="TEXT,MTEXT", detail="brief")
    r.check("find_entities brief", fe["total"] == 4 and "box" not in fe["items"][0], fe)
    fw = await r.call("find_entities", window=[-1, -1, 101, 1])
    r.check("find_entities 영역", any(i["handle"] == ln["handle"] for i in fw["items"]))
    gb = await r.call("get_entities_by_handles", handles=[ln["handle"], "FFFFFF", pl["handle"]])
    r.check("get_entities_by_handles", gb["not_found"] == 1 and [i["at"] for i in gb["items"]] == [0, 2], gb)
    r.check("핸들 하나 글자 거부", "배열" in await r.fails("get_entities_by_handles", handles="1A0"))
    gp = await r.call("get_entity", handle=pl["handle"])
    r.check("get_entity 폴리선", gp["closed"] is True and len(gp["vertices"]) == 3, gp)
    ft = await r.call("find_text", text="한글")
    r.check("find_text", ft["total"] == 2 and ft["current_space"], ft)
    gg = await r.call("get_geometry", handles=[pl["handle"], ar["handle"]])
    r.check("get_geometry", gg["total"] == 2 and gg["items"][0].get("vertex_count") == 3, gg)
    gx = await r.call("get_xrefs")
    r.check("get_xrefs", gx["count"] == 0)
    gl = await r.call("get_layouts")
    r.check("get_layouts", any(lo["model"] for lo in gl["layouts"]))
    ov = await r.call("find_text_overlaps")
    r.check("find_text_overlaps", any({p["a"]["handle"], p["b"]["handle"]} == {t1["handle"], t3["handle"]}
                                      for p in ov["items"]), ov)

    # ---- 블록
    print("[블록]")
    cb = await r.call("create_block", name="T-EMPTY", base=[0, 0])
    r.check("create_block", cb["created"] is True)
    cb2 = await r.call("create_block", name="T-EMPTY")
    r.check("create_block 중복", cb2["created"] is False)
    await r.call("run_lisp", code=(
        "(entmake (list (cons 0 \"BLOCK\") (cons 2 \"T-ATT\") (cons 70 2) (list 10 0.0 0.0 0.0)))"
        "(entmake (list (cons 0 \"CIRCLE\") (cons 8 \"0\") (list 10 0.0 0.0 0.0) (cons 40 2.0)))"
        "(entmake (list (cons 0 \"ATTDEF\") (cons 8 \"0\") (list 10 0.0 0.0 0.0) (cons 40 2.5) (cons 1 \"기본\")"
        " (cons 3 \"값\") (cons 2 \"TAG1\") (cons 70 0)))"
        "(entmake (list (cons 0 \"ENDBLK\")))"))
    bl = await r.call("get_blocks")
    r.check("get_blocks", {"T-EMPTY", "T-ATT"} <= {b["name"] for b in bl["blocks"]}, bl)
    ib = await r.call("insert_block", name="T-ATT", point=[600, 0], scale=2, rotation=30)
    r.check("insert_block", ib["type"] == "INSERT")
    ga = await r.call("get_block_attributes", handle=ib["handle"])
    r.check("get_block_attributes", [a["tag"] for a in ga["attributes"]] == ["TAG1"], ga)
    sa = await r.call("set_block_attribute", handle=ib["handle"], tag="tag1", value="바뀜")
    r.check("set_block_attribute", sa["value"] == "바뀜")
    r.check("없는 태그 거부", "TAG1" in await r.fails("set_block_attribute", handle=ib["handle"], tag="NOPE", value="x"))

    # ---- 편집
    print("[편집]")
    me = await r.call("modify_entity", handle=ln["handle"], color=5, lineweight=50)
    r.check("modify_entity", set(me["changed"]) == {"color", "lineweight"}, me)
    r.check("rotation 대상 아님 거부", "rotate_entity" in await r.fails("modify_entity", handle=ln["handle"], rotation=10))
    await r.call("move_entity", handle=ci["handle"], delta=[10, 0])
    c2 = await r.call("get_entity", handle=ci["handle"])
    r.check("move_entity", abs(c2["center"][0] - 310) < 1e-9, c2)
    cp = await r.call("copy_entity", handle=ci["handle"], delta=[0, 30])
    r.check("copy_entity", cp["handle"] != ci["handle"])
    await r.call("rotate_entity", handle=cp["handle"], base=[310, 50], angle=90)
    await r.call("scale_entity", handle=cp["handle"], base=[310, 50], factor=2)
    c3 = await r.call("get_entity", handle=cp["handle"])
    r.check("rotate·scale_entity", abs(c3["radius"] - 20) < 1e-9 and abs(c3["center"][0] - 250) < 1e-6, c3)
    mi = await r.call("mirror_entity", handle=ln["handle"], axis_p1=[0, 200], axis_p2=[100, 200])
    r.check("mirror_entity", mi["handle"] != ln["handle"])
    of = await r.call("offset_entity", handle=ci["handle"], distance=5)
    r.check("offset_entity", len(of["handles"]) == 1)
    al = await r.call("array_linear", handle=ci["handle"], rows=2, columns=3, row_gap=40, column_gap=40)
    r.check("array_linear", len(al["handles"]) == 5)
    r.check("배열 간격 0 거부", "간격" in await r.fails("array_linear", handle=ci["handle"], columns=3))
    ap = await r.call("array_polar", handle=el["handle"], center=[400, 100], count=4, rotate_items=False)
    r.check("array_polar", len(ap["handles"]) == 3)
    de = await r.call("delete_entity", handle=mi["handle"])
    r.check("delete_entity", de["deleted"] == mi["handle"])

    # ---- 되돌리기
    print("[되돌리기]")
    n0 = (await r.call("count_entities"))["in_space"]
    await r.call("create_circle", center=[700, 0], radius=3)
    # undo와 redo 사이에는 LISP 도구(count_entities 등)를 부르지 않는다 — 끼면 redo가 되살릴 기록을 잃는다
    ud = await r.call("undo")
    r.check("undo", ud["changed"] is True, ud)
    rd = await r.call("redo")
    n2 = (await r.call("count_entities"))["in_space"]
    r.check("redo", rd["changed"] is True and n2 == n0 + 1, rd)

    # ---- 일괄 편집
    print("[일괄 편집]")
    ce = await r.call("copy_entities", handles=[ci["handle"], ln["handle"]], delta=[0, -100])
    r.check("copy_entities", len(ce["copies"]) == 2 and not ce["failed"], ce)
    mv = await r.call("move_entities", handles=[c["to"] for c in ce["copies"]], delta=[5, 0])
    r.check("move_entities", mv["moved"] == 2)
    dl = await r.call("delete_entities", handles=[c["to"] for c in ce["copies"]] + ["FFFFFF"])
    r.check("delete_entities", dl["deleted"] == 2 and len(dl["failed"]) == 1 and "hint" in dl, dl)

    # ---- LISP
    print("[LISP]")
    rl = await r.call("run_lisp", code='(setq _a (+ 1 2)) (mcp-out "가") (mcp-row (list _a 1.5 nil "끝"))')
    r.check("run_lisp", rl["out"][0] == "가" and rl["out"][1].startswith("3\t1.5"), rl)
    sc = await r.call("send_command", expr="(+ 40 2)")
    r.check("send_command", sc["out"] == ["42"], sc)
    r.check("send_command 글자 명령 거부", "괄호" in await r.fails("send_command", expr="LINE"))
    r.check("run_lisp load 거부", await r.fails("run_lisp", code='(load "x.lsp")'))
    r.check("run_lisp 괄호 부족 거부", "모자랍니다" in await r.fails("run_lisp", code="(setq a (+ 1 2)"))
    before = (await r.call("count_entities"))["in_space"]
    msg = await r.fails("run_lisp", code=(
        "(entmake (list (cons 0 \"LINE\") (list 10 0.0 0.0 0.0) (list 11 5.0 5.0 0.0)))"
        "(entmake (list (cons 0 \"CIRCLE\") (list 10 0.0 0.0 0.0) (cons 40 1.0)))"
        "(mcp-out \"앞줄\") (/ 1 0)"))
    after = (await r.call("count_entities"))["in_space"]
    r.check("LISP 오류 시 새 개체 지움", after == before and "2개" in msg, msg)
    t0 = time.time()
    msg = await r.fails("run_lisp", code="(setq _z 0) (while T (setq _z (1+ _z)))", timeout_s=3)
    r.check("제한시간 ESC 취소", "ESC" in msg and time.time() - t0 < 30, msg)
    pg = await r.call("ping")
    r.check("ESC 뒤 살아 있음", pg["ok"] is True)
    cc = await r.call("cancel_command")
    r.check("cancel_command", "esc_sent" in cc and "focus" in cc and "worker" in cc, cc)

    # ---- 화면
    print("[화면]")
    ze = await r.call("zoom_extents")
    r.check("zoom_extents", ze["height"] > 0)
    zw = await r.call("zoom_window", corner1=[0, 0], corner2=[100, 50])
    r.check("zoom_window", zw["matched"] is True, zw)
    rg = await r.call("regen")
    r.check("regen", rg["regenerated"] is True)
    png = os.path.join(work, "view.png")
    cv = await r.call("capture_view", png_path=png)
    r.check("capture_view", os.path.isfile(png) and cv["bytes"] > 1000 and cv["width"] > 100, cv)

    # ---- 백그라운드·BC 명령·보고
    print("[백그라운드·BC]")
    out_dwg = os.path.join(work, "bg.dwg")
    bg = await r.call("build_drawing_background",
                      code="(entmake (list (cons 0 \"LINE\") (list 10 0.0 0.0 0.0) (list 11 10.0 0.0 0.0)))",
                      output_path=out_dwg, use_skills=False, preview=False, timeout_s=120)
    r.check("build_drawing_background", os.path.isfile(out_dwg) and bg["entities"] == 1, bg)
    sk = await r.call("skill_list")
    r.check("skill_list", len(sk["commands"]) >= 90 and "settings" not in sk["commands"][0])
    one = sk["commands"][0]["command"]
    sk1 = await r.call("skill_list", command=one.lower())
    r.check("skill_list 한 명령", sk1.get("command") == one and "settings" in sk1)
    r.check("skill_open 모르는 명령", await r.fails("skill_open", command="NO_SUCH_CMD"))
    r.check("skill_run 모르는 명령", await r.fails("skill_run", command="NO_SUCH_CMD", args="{}"))
    br = await r.call("bug_report", problem="핵심 시험에서 만든 보고서", log_lines=5)
    r.check("bug_report", os.path.isfile(br["path"]) and "github.com" in br["next"], br.get("path"))

    # ---- 저장·열기·닫기
    print("[저장·닫기]")
    saved = os.path.join(work, "sub", "core.dwg")
    sv = await r.call("save_drawing", path=saved)
    r.check("save_drawing", os.path.isfile(saved) and sv["saved"].lower().endswith("core.dwg"), sv)
    sv2 = await r.call("save_drawing")
    r.check("save_drawing 제자리", sv2["saved"].lower() == sv["saved"].lower())
    od = await r.call("open_drawing", path=saved)
    r.check("open_drawing 이미 열림", od.get("already_open") is True, od)
    cd = await r.call("close_drawing", save=False)
    r.check("close_drawing", cd["saved"] is False)
    od2 = await r.call("open_drawing", path=saved, read_only=True)
    r.check("open_drawing", od2["read_only"] is True and od2["dwg"].lower() == "core.dwg", od2)
    r.check("읽기 전용 제자리 저장 거부", "읽기 전용" in await r.fails("save_drawing"))
    await r.call("close_drawing", save=False)  # 시험 도면(core.dwg로 저장됨)은 여기서 닫혔다


async def main():
    work = tempfile.mkdtemp(prefix="bc_core_live_")
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    params = StdioServerParameters(command=sys.executable, args=["-X", "utf8", os.path.join(SRC, "tools.py")], env=env)
    try:
        async with stdio_client(params) as (rd, wr):
            async with ClientSession(rd, wr) as session:
                await session.initialize()
                names = {t.name for t in (await session.list_tools()).tools}
                r = Runner(session)
                r.check("도구 수 70", len(names) == 70, len(names))
                await scenario(r, work)
                missing = sorted(names - r.called)
                r.check("70개 모두 부름", not missing, missing)
                print("\n통과 %d, 실패 %d" % (r.passed, len(r.failed)))
                for f in r.failed:
                    print("  - " + f)
                return 0 if not r.failed else 1
    finally:
        shutil.rmtree(work, ignore_errors=True)


def test_core_live():
    """pytest로 부를 때: AutoCAD가 켜져 있지 않으면 건너뛴다."""
    import pytest
    from lispexec import find_main_window
    if not find_main_window():
        pytest.skip("AutoCAD가 켜져 있지 않음")
    assert asyncio.run(main()) == 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
