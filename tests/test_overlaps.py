# Copyright © 2026 BUCHO — BUCHO 무료 공개 라이선스 (https://github.com/bucho0110/BC-autocad)
"""문자 겹침 찾기(geom_query.find_overlaps) 시험(AutoCAD 없이). 실행: python -X utf8 tests/test_overlaps.py"""

import os
import random
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import geom_query as G  # noqa: E402


def _box(h, x, y, w, ht, layout="Model"):
    return {"handle": h, "layer": "0", "type": "TEXT", "text": h, "layout": layout,
            "box": [(x, y), (x + w, y), (x + w, y + ht), (x, y + ht)]}


def _brute(boxes):
    """모든 짝을 직접 비교한 겹침 짝(핸들 쌍) — 격자 결과와 대조용."""
    out = set()
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            a, b = boxes[i], boxes[j]
            if a["layout"] != b["layout"]:
                continue
            n, pairs = G.find_overlaps([a, b])
            if pairs:
                out.add(tuple(sorted((a["handle"], b["handle"]))))
    return out


class Overlaps(unittest.TestCase):
    def test_matches_brute_force(self):
        rnd = random.Random(7)
        boxes = [_box("T%d" % k, rnd.uniform(0, 200), rnd.uniform(0, 200), 6, 2.5) for k in range(120)]
        got = {tuple(sorted((p["a"]["handle"], p["b"]["handle"]))) for p in G.find_overlaps(boxes)[1]}
        self.assertEqual(got, _brute(boxes))

    def test_one_huge_box_is_fast_and_found(self):
        """축척이 다른 큰 문자 하나가 섞여도 격자가 폭증하지 않고, 큰 상자와의 겹침도 찾는다."""
        boxes = [_box("T%d" % k, k * 10.0, 0, 6, 2.5) for k in range(300)]
        boxes.append(_box("BIG", -50, -50, 5_000_000, 2_000_000))
        t0 = time.monotonic()
        n, pairs = G.find_overlaps(boxes)
        self.assertLess(time.monotonic() - t0, 10.0)
        self.assertEqual(n, 301)
        big_hits = {p["a"]["handle"] if p["b"]["handle"] == "BIG" else p["b"]["handle"]
                    for p in pairs if "BIG" in (p["a"]["handle"], p["b"]["handle"])}
        self.assertEqual(len(big_hits), 300)

    def test_layouts_not_mixed(self):
        boxes = [_box("A", 0, 0, 5, 2, "Model"), _box("B", 0, 0, 5, 2, "Layout1"),
                 _box("BIG", -1e6, -1e6, 2e6, 2e6, "Layout1")]
        pairs = G.find_overlaps(boxes)[1]
        self.assertEqual({tuple(sorted((p["a"]["handle"], p["b"]["handle"]))) for p in pairs}, {("B", "BIG")})


if __name__ == "__main__":
    unittest.main(verbosity=2)
