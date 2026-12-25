# Copyright © 2026 BUCHO — BUCHO 무료 공개 라이선스 (https://github.com/bucho0110/BC-autocad)
"""도구 설명·인자 설명 시험(AutoCAD 없이). 실행: python -X utf8 tests/test_tool_docs.py"""

import asyncio
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import tools  # noqa: E402


def _listed():
    return asyncio.run(tools.mcp.list_tools())


class ToolDocs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tools = _listed()

    def test_count(self):
        self.assertEqual(len(self.tools), 70)

    def test_every_tool_has_description(self):
        for t in self.tools:
            self.assertGreaterEqual(len((t.description or "").strip()), 20, t.name)

    def test_every_argument_has_description(self):
        missing = []
        for t in self.tools:
            for arg, schema in t.inputSchema.get("properties", {}).items():
                if not (schema.get("description") or "").strip():
                    missing.append("%s.%s" % (t.name, arg))
        self.assertEqual(missing, [])

    def test_no_stale_doc_entries(self):
        """설명표에 있는데 도구나 인자가 없으면(이름을 바꾸고 표를 안 고친 경우) 알린다."""
        args = {t.name: set(t.inputSchema.get("properties", {})) for t in self.tools}
        stale = ["%s.%s" % (n, a) for n, d in tools._ARG_DOC_BY_TOOL.items() for a in d
                 if n not in args or a not in args[n]]
        self.assertEqual(stale, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
