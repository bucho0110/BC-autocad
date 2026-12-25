# Copyright © 2026 BUCHO — BUCHO 무료 공개 라이선스 (https://github.com/bucho0110/BC-autocad)
"""checks·lispexec 순수 함수 시험(AutoCAD 없이). 실행: python -X utf8 tests/test_checks.py"""

import math
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import checks as C  # noqa: E402
import lispexec as L  # noqa: E402

BS = chr(92)


class NumberChecks(unittest.TestCase):
    def test_as_float_rejects_odd_values(self):
        for bad in (True, False, float("nan"), float("inf"), -math.inf, "1.5", None, [1]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                C.as_float(bad, "x")
        self.assertEqual(C.as_float(3, "x"), 3.0)
        self.assertEqual(C.as_float(-0.25, "x"), -0.25)

    def test_as_positive_boundary(self):
        with self.assertRaises(ValueError):
            C.as_positive(0, "r")
        with self.assertRaises(ValueError):
            C.as_positive(-1e-9, "r")
        self.assertEqual(C.as_positive(1e-9, "r"), 1e-9)

    def test_as_aci_range(self):
        self.assertEqual(C.as_aci(0, "c"), 0)
        self.assertEqual(C.as_aci(256, "c"), 256)
        self.assertEqual(C.as_aci(7.0, "c"), 7)
        for bad in (-1, 257, 1.5, True, "3", float("nan")):
            with self.assertRaises(ValueError, msg=repr(bad)):
                C.as_aci(bad, "c")

    def test_as_rgb_forms(self):
        self.assertEqual(C.as_rgb("255, 0,10", "rgb"), (255, 0, 10))
        self.assertEqual(C.as_rgb([0, 128, 255], "rgb"), (0, 128, 255))
        for bad in ("256,0,0", "1,2", "a,b,c", [1, 2, 3, 4], [True, 0, 0], [-1, 0, 0], [1.5, 0, 0]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                C.as_rgb(bad, "rgb")

    def test_as_point_and_points(self):
        self.assertEqual(C.as_point([1, 2], "p"), (1.0, 2.0, 0.0))
        self.assertEqual(C.as_point((1, 2, 3), "p"), (1.0, 2.0, 3.0))
        for bad in ([1], [1, 2, 3, 4], "1,2", [1, float("inf")], [True, 1]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                C.as_point(bad, "p")
        self.assertEqual(C.as_points("[[0,0],[1,1]]", "pts", 2), [(0.0, 0.0, 0.0), (1.0, 1.0, 0.0)])
        with self.assertRaises(ValueError):
            C.as_points([[0, 0]], "pts", 2)
        with self.assertRaises(ValueError):
            C.as_points("[[0,0],", "pts", 1)

    def test_as_window(self):
        self.assertIsNone(C.as_window(None, "w"))
        self.assertEqual(C.as_window([10, 5, 0, 0], "w"), (0.0, 0.0, 10.0, 5.0))
        self.assertEqual(C.as_window([3, 3, 3, 3], "w"), (3.0, 3.0, 3.0, 3.0))  # 한 점 영역도 허용
        with self.assertRaises(ValueError):
            C.as_window([0, 0, 1], "w")


class HandleChecks(unittest.TestCase):
    def test_single_string_rejected(self):
        with self.assertRaises(ValueError) as cm:
            C.as_handles("1A0")
        self.assertIn('"1A0"', str(cm.exception))

    def test_hex_and_upper(self):
        self.assertEqual(C.as_handles([" 1a0 ", "ff"]), ["1A0", "FF"])
        self.assertEqual(C.as_handles('["2b", "3C"]'), ["2B", "3C"])
        for bad in (["1G0"], [""], [12], ["1A 0"]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                C.as_handles(bad)


class TokenChecks(unittest.TestCase):
    def kinds(self, code):
        return [k for k, _ in C.lisp_tokens(code)]

    def test_paren_inside_string_and_comment(self):
        code = '(princ "a ( b") ; x ( y\n(setq a 1)'
        C.ensure_balanced(code)
        self.assertIn("string", self.kinds(code))
        self.assertIn("comment", self.kinds(code))

    def test_escaped_quote(self):
        code = '(princ "say ' + BS + '"hi' + BS + '" (")'
        toks = C.lisp_tokens(code)
        self.assertEqual([t for k, t in toks if k == "string"], ['"say ' + BS + '"hi' + BS + '" ("'])
        C.ensure_balanced(code)

    def test_lone_cr_ends_line_comment(self):
        code = "(setq a 1) ; note\r(setq b 2)"
        toks = C.lisp_tokens(code)
        self.assertIn(("comment", "; note"), toks)
        C.ensure_balanced(code)

    def test_block_comment(self):
        code = "(setq a ;| ) ) ) |; 1)"
        self.assertIn("comment_block", self.kinds(code))
        C.ensure_balanced(code)

    def test_unclosed_three_kinds(self):
        with self.assertRaises(ValueError) as a:
            C.ensure_balanced('(princ "abc)')
        with self.assertRaises(ValueError) as b:
            C.ensure_balanced("(setq a 1) ;| open")
        with self.assertRaises(ValueError) as c:
            C.ensure_balanced("(setq a (+ 1 2)")
        msgs = {str(a.exception), str(b.exception), str(c.exception)}
        self.assertEqual(len(msgs), 3)
        self.assertIn("string_open", self.kinds('(princ "abc)'))
        self.assertIn("comment_open", self.kinds("(a) ;| x"))

    def test_extra_close(self):
        with self.assertRaises(ValueError) as cm:
            C.ensure_balanced("(a))")
        self.assertNotEqual(str(cm.exception), "")


class LoaderChecks(unittest.TestCase):
    def test_blocked_forms(self):
        for code in ('(load "x.lsp")', '( load "x")', "(mapcar 'load lst)", "(apply (quote load) (list f))",
                     "(apply (function arxload) (list f))", "(vl-load-all f)", "(APPLOAD)", "(vl-vbarun m)",
                     "(vl-vbaload p)", "(vla-loadarx app f)", "(vla-runmacro app m)", "(autoload f lst)",
                     "(autoarxload f lst)", "(vla-loaddvb app f)"):
            with self.assertRaises(ValueError, msg=code):
                C.ensure_no_loader(code)

    def test_allowed_when_not_code(self):
        for code in ('(princ "load")', "; (load \"x\")\n(princ)", ";| (load x) |; (princ)", "(setq loader 1)",
                     "(vl-load-com)", "(setq my-load 2)"):
            C.ensure_no_loader(code)


class WaitChecks(unittest.TestCase):
    WAITERS = ("alert", "new_dialog", "start_dialog", "acad_colordlg", "acad_truecolordlg", "vl-cmdf", "nentselp", "nentsel", "grread", "getstring", "getreal", "getpoint", "getorient",
               "getkword", "getint", "getfiled", "getdist", "getcorner", "getangle", "entsel", "command-s", "command")

    def test_every_waiter_blocked(self):
        for fn in self.WAITERS:
            with self.assertRaises(ValueError, msg=fn):
                C.ensure_no_wait("(%s)" % fn)

    def test_readers_pass(self):
        C.ensure_no_wait('(getvar "CLAYER")')
        C.ensure_no_wait('(princ "command")')
        C.ensure_no_wait("; (getpoint)\n(princ)")

    def test_ssget_modes(self):
        for ok in ('(ssget "_X")', '(ssget "X" (list (cons 0 "LINE")))', '(ssget "_W" p1 p2)', '(ssget "_:L" p1)',
                   '(ssget "_P")', '(ssget "_A")', '(ssget "_I")', '(ssget "_L")', '(ssget "_C" a b)',
                   '(ssget "_F" pts)', "(ssget p1 p2)", "(ssget pt)", '(ssget "_:L" p1 (list (cons 0 "LINE")))',
                   '(ssget "_X" (list (cons 0 "LINE")))', '(ssget "_W" p1 p2 (list (cons 0 "LINE")))'):
            C.ensure_no_wait(ok)
        for bad in ("(ssget)", "(ssget '((0 . \"LINE\")))", '(ssget "_:S")', '(ssget ":E")', '(ssget "_+.:S")',
                    '(ssget (list (cons 0 "LINE")))', '(ssget "_:L")', '(ssget "_W")', '(ssget "_C" p1)',
                    '(ssget "_F")', '(ssget "_WP")', "(ssget \"_:L\" '((0 . \"LINE\")))",
                    '(ssget "_:L" (list (cons 0 "LINE")))', '(ssget "_W" (list (cons 0 "LINE")))'):
            with self.assertRaises(ValueError, msg=bad):
                C.ensure_no_wait(bad)


class FlattenChecks(unittest.TestCase):
    def test_no_newlines(self):
        code = '(setq a "x\ny\tz")\r\n; tail comment\n(setq b ;| blk\n |; 2)\n'
        flat = C.flatten_lisp(code)
        self.assertNotIn("\n", flat)
        self.assertNotIn("\r", flat)
        self.assertIn('"x' + BS + "ny" + BS + 'tz"', flat)
        self.assertNotIn("tail comment", flat)
        C.ensure_balanced(flat)

    def test_continuation_backslash(self):
        code = '(setq s "ab' + BS + '\ncd")'
        flat = C.flatten_lisp(code)
        self.assertEqual(flat, '(setq s "ab' + BS + BS + BS + 'ncd")')
        C.ensure_balanced(flat)

    def test_cr_dropped_in_string(self):
        flat = C.flatten_lisp('(princ "a\r\nb")')
        self.assertEqual(flat, '(princ "a' + BS + 'nb")')

    def test_comment_removal_keeps_balance(self):
        code = "(defun f () ; ) ) )\n  (princ))\n;| ( ( |;"
        flat = C.flatten_lisp(code)
        C.ensure_balanced(flat)
        self.assertNotIn(";", flat)


class WildcardChecks(unittest.TestCase):
    def test_all_special(self):
        self.assertEqual(C.wcm_literal("~`][@?.-,*#"), "`~```]`[`@`?`.`-`,`*`#")
        self.assertEqual(C.wcm_literal("A-1.B"), "A`-1`.B")
        self.assertEqual(C.wcm_literal("한글"), "한글")

    def test_lisp_quote(self):
        self.assertEqual(C.lisp_quote('a"b' + BS + "c"), "a" + BS + '"b' + BS + BS + "c")


class TypeNames(unittest.TestCase):
    def test_canon(self):
        self.assertEqual(C.canon_type("line, AcDbText ,mleader"), "LINE,TEXT,MULTILEADER")
        self.assertEqual(C.canon_type("AcDbBlockReference"), "INSERT")
        self.assertEqual(C.canon_type("acdb2dpolyline,AcDb3dPolyline"), "POLYLINE")
        self.assertEqual(C.canon_type("AcDbRotatedDimension"), "DIMENSION")
        self.assertEqual(C.canon_type("xline"), "XLINE")
        self.assertEqual(C.canon_type(""), "")


class LocalSymbols(unittest.TestCase):
    def test_collect(self):
        code = ('(setq _a 1 _B 2 bc:keep 3) (foreach _x lst (princ "_notme")) ; _nope\n'
                "(setq _A 4 _bc:glob 5) (mapcar '_q l)")
        self.assertEqual(L.local_symbols(code), ["_a", "_b", "_x", "_q"])

    def test_wrap_has_locals_and_one_line(self):
        body = "(setq _n 1) ; last line comment"
        text = C.flatten_lisp(L.wrap_body(body, "C:/tmp/r.txt"))
        self.assertNotIn("\n", text)
        C.ensure_balanced(text)
        self.assertIn("(/ _n)", text.replace("( / _n)", "(/ _n)"))
        self.assertIn(L.END_MARK, text)
        self.assertIn("(mcp-job)", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
