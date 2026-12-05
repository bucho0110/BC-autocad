# Copyright © 2026 BUCHO — BUCHO 무료 공개 라이선스 (https://github.com/bucho0110/BC-autocad)
"""IntelliCAD 계열 CAD 적합성 시험(실제 CAD 필요). 켜 둔 IntelliCAD 계열 CAD에 새 빈 도면을 만들어 그 위에서만 돈다.

실행: <python> -X utf8 tests\\test_icad_live.py   끝에 "FAIL: []"이면 통과.
- AutoCAD가 함께 켜져 있어도 BC_CAD_PROGID=Icad.Application으로 IntelliCAD 계열에 붙는다.
- 시간 제한 ESC 시험(무한 반복 LISP)은 하지 않는다. IntelliCAD 계열은 ESC로 LISP 반복이 끊기지 않는다.
- 시험 도면은 임시 폴더에 저장해 열기 시험에 쓰고, 마지막에 저장하지 않고 닫는다.
"""
import asyncio
import json
import os
import shutil
import sys
import tempfile

sys.dont_write_bytecode = True
from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAIL = []


def check(name, cond, info=""):
    print(("OK   " if cond else "FAIL ") + name, info if not cond else "")
    if not cond:
        FAIL.append(name)


async def scenario(s, work):
    async def call(tool, **args):
        res = await s.call_tool(tool, args)
        text = "".join(getattr(c, "text", "") for c in res.content)
        if res.isError:
            return {"_error": text}
        return json.loads(text)

    def ok(d):
        return "_error" not in d

    p = await call("ping")
    check("ping", p.get("ok") is True, p)
    hc = await call("health_check")
    check("health_check", hc.get("responsive") is True, hc)
    nd = await call("new_drawing")
    check("new_drawing", ok(nd), nd)
    dwg = nd.get("dwg")
    try:
        ts = await call("set_text_style", name="T-KR", typeface="맑은 고딕")
        check("set_text_style 트루타입", ts.get("font_file", "").lower().endswith((".ttf", ".ttc")), ts)
        sl = await call("set_layer", name="T-LINE", color=1, linetype="DASHED", lineweight=25)
        check("set_layer 선종류", sl.get("created") is True and "linetype" in sl.get("changed", []), sl)
        ln = await call("create_line", start=[0, 0], end=[100, 0], layer="T-LINE")
        check("create_line", ln.get("type") == "LINE" and abs(ln.get("length", 0) - 100) < 1e-9, ln)
        pl = await call("create_polyline", points=[[0, 10], [50, 10], [50, 40]], closed=True, color=3)
        check("create_polyline", pl.get("vertex_count") == 3, pl)
        ci = await call("create_circle", center=[300, 50], radius=10, rgb="255,0,0")
        check("create_circle", ci.get("type") == "CIRCLE", ci)
        el = await call("create_ellipse", center=[400, 0], major_end=[30, 0], ratio=0.5)
        check("create_ellipse", el.get("type") == "ELLIPSE", el)
        tx = await call("create_text", text="한글 시험", point=[0, 100], height=5, style="T-KR", align="MC")
        check("create_text", tx.get("type") == "TEXT", tx)
        mt = await call("create_mtext", text="첫 줄\\P둘째 줄", point=[100, 100], height=3, width=40, style="T-KR")
        check("create_mtext", mt.get("type") == "MTEXT", mt)
        hp = await call("create_hatch", boundary=[[500, 0], [540, 0], [540, 20]], pattern="SOLID")
        check("create_hatch", hp.get("type") == "HATCH" and hp.get("boundary_handle"), hp)
        dm = await call("create_dimension", p1=[0, 0], p2=[100, 0], kind="horizontal")
        check("create_dimension", abs(dm.get("measurement", 0) - 100) < 1e-9, dm)
        ld = await call("create_leader", points=[[50, 50], [30, 70], [10, 70]], text="철근 D13", style="T-KR")
        check("create_leader 일반 지시선", ld.get("type") == "LEADER" and ld.get("text_handle") and ld.get("note"), ld)
        ar = await call("run_lisp", code='(mcp-row (list (cdr (assoc 71 (entget (handent "%s"))))))' % ld.get("handle", ""))
        check("지시선 화살표 있음", ar.get("out") == ["1"], ar)
        ge = await call("get_entity", handle=pl.get("handle", ""))
        check("get_entity 꼭짓점", ge.get("vertices") == [[0, 10], [50, 10], [50, 40]], ge)
        gg = await call("get_geometry", handles=[pl.get("handle", "")])
        check("get_geometry", gg.get("total") == 1, gg)
        await call("run_lisp", code=(
            "(entmake (list (cons 0 \"BLOCK\") (cons 2 \"T-ATT\") (cons 70 2) (list 10 0.0 0.0 0.0)))"
            "(entmake (list (cons 0 \"ATTDEF\") (cons 8 \"0\") (list 10 0.0 0.0 0.0) (cons 40 2.5) (cons 1 \"기본\")"
            " (cons 3 \"값\") (cons 2 \"TAG1\") (cons 70 0)))"
            "(entmake (list (cons 0 \"ENDBLK\")))"))
        cb = await call("create_block", name="T-EMPTY")
        check("create_block 새 이름", cb.get("created") is True, cb)
        gb = await call("get_blocks")
        check("get_blocks", {"T-EMPTY", "T-ATT"} <= {b["name"] for b in gb.get("blocks", [])}, gb)
        ib = await call("insert_block", name="T-ATT", point=[600, 0])
        ga = await call("get_block_attributes", handle=ib.get("handle", ""))
        check("get_block_attributes", [a["tag"] for a in ga.get("attributes", [])] == ["TAG1"], ga)
        sa = await call("set_block_attribute", handle=ib.get("handle", ""), tag="TAG1", value="바뀜")
        check("set_block_attribute", sa.get("value") == "바뀜", sa)
        me = await call("modify_entity", handle=ln.get("handle", ""), color=5, lineweight=50)
        check("modify_entity 선가중치", set(me.get("changed", [])) == {"color", "lineweight"}, me)
        lw = await call("run_lisp", code='(mcp-row (list (cdr (assoc 370 (entget (handent "%s"))))))' % ln.get("handle", ""))
        check("선가중치 실제 값", lw.get("out") == ["50"], lw)
        of = await call("offset_entity", handle=ci.get("handle", ""), distance=5)
        check("offset_entity", len(of.get("handles", [])) == 1, of)
        al = await call("array_linear", handle=ci.get("handle", ""), rows=1, columns=3, column_gap=40)
        check("array_linear", len(al.get("handles", [])) == 2, al)
        n0 = (await call("count_entities")).get("in_space")
        await call("create_circle", center=[700, 0], radius=3)
        ud = await call("undo")
        rd = await call("redo")
        n2 = (await call("count_entities")).get("in_space")
        check("undo·redo", ud.get("changed") is True and rd.get("changed") is True and n2 == n0 + 1, (ud, rd))
        rl = await call("run_lisp", code='(mcp-out "가") (mcp-row (list (+ 1 2) "끝"))')
        check("run_lisp", rl.get("out") == ["가", "3\t끝"], rl)
        bad = await call("run_lisp", code="(entmake (list (cons 0 \"LINE\") (list 10 0.0 0.0 0.0) (list 11 1.0 1.0 0.0)))"
                                          "(/ 1 0)")
        check("run_lisp 오류 시 새 개체 지움", "1개" in bad.get("_error", ""), bad)
        await call("zoom_extents")
        png = os.path.join(work, "view.png")
        cv = await call("capture_view", png_path=png)
        check("capture_view", os.path.isfile(png) and cv.get("bytes", 0) > 1000, cv)
        saved = os.path.join(work, "icad.dwg")
        sv = await call("save_drawing", path=saved)
        check("save_drawing", os.path.isfile(saved), sv)
        cd = await call("close_drawing", save=False)
        check("close_drawing", ok(cd), cd)
        dwg = None
        od = await call("open_drawing", path=saved, read_only=True)
        check("open_drawing", ok(od), od)
        await call("close_drawing", save=False)
    finally:
        if dwg:
            await call("activate_document", name=dwg)
            await call("close_drawing", save=False)


async def main():
    work = tempfile.mkdtemp(prefix="bc_icad_live_")
    env = dict(os.environ, PYTHONIOENCODING="utf-8", BC_CAD_PROGID="Icad.Application")
    params = StdioServerParameters(command=sys.executable, args=["-X", "utf8", os.path.join(ROOT, "src", "tools.py")],
                                   env=env)
    try:
        async with stdio_client(params) as (rd, wr):
            async with ClientSession(rd, wr) as session:
                await session.initialize()
                await scenario(session, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("FAIL:", FAIL)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
