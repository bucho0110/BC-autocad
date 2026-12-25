# Copyright © 2026 BUCHO — BUCHO 무료 공개 라이선스 (https://github.com/bucho0110/BC-autocad)
"""COM 작업 스레드의 기다림·취소 시험(AutoCAD 없이). 실행: python -X utf8 tests/test_worker.py"""

import asyncio
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import cadlink as K  # noqa: E402


class _Link:
    def main_window(self):
        return 0


class Worker(unittest.TestCase):
    def setUp(self):
        self.w = K.DeskThread(_Link())

    def test_waiting_job_is_not_run_after_timeout(self):
        """차례를 기다리다 포기한 일감은 나중에도 실행되지 않고, '실행하지 않았다'고 알린다."""
        gate = threading.Event()
        ran = []

        async def go():
            first = asyncio.ensure_future(self.w.run(gate.wait, 3.0, wait_s=5.0))
            await asyncio.sleep(0.1)
            with self.assertRaises(K.CadBusyError) as cm:
                await self.w.run(lambda: ran.append(1), wait_s=0.3)
            gate.set()
            await first
            await asyncio.sleep(0.2)
            return str(cm.exception)

        msg = asyncio.run(go())
        self.assertIn("실행하지 않았으니", msg)
        self.assertEqual(ran, [])

    def test_running_job_timeout_says_maybe_applied(self):
        async def go():
            with self.assertRaises(K.CadBusyError) as cm:
                await self.w.run(time.sleep, 0.8, wait_s=0.3)
            await asyncio.sleep(0.8)
            return str(cm.exception)

        self.assertIn("반영됐을 수 있으므로", asyncio.run(go()))

    def test_sync_call_same_rules(self):
        gate = threading.Event()
        ran = []
        t = threading.Thread(target=lambda: self.w.call(gate.wait, 3.0, wait_s=5.0))
        t.start()
        time.sleep(0.1)
        with self.assertRaises(K.CadBusyError) as cm:
            self.w.call(lambda: ran.append(1), wait_s=0.3)
        gate.set()
        t.join()
        time.sleep(0.2)
        self.assertIn("실행하지 않았으니", str(cm.exception))
        self.assertEqual(ran, [])

    def test_result_returned(self):
        self.assertEqual(asyncio.run(self.w.run(lambda: 42, wait_s=2.0)), 42)


if __name__ == "__main__":
    unittest.main(verbosity=2)
