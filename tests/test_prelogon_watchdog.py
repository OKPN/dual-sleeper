import importlib.util
import os
import unittest

_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "prelogon_watchdog.py")
_spec = importlib.util.spec_from_file_location("prelogon_watchdog", _PATH)
wd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wd)


class DecideTest(unittest.TestCase):
    def test_logged_on_exits_immediately(self):
        self.assertEqual(wd.decide(0, True, False), "exit")
        self.assertEqual(wd.decide(99999, True, True), "exit")

    def test_waits_during_grace(self):
        self.assertEqual(wd.decide(300, False, False), "wait")
        self.assertEqual(wd.decide(1799, False, False), "wait")

    def test_sleeps_after_grace_without_logon(self):
        self.assertEqual(wd.decide(1800, False, False), "sleep")

    def test_extends_while_update_runs_but_not_forever(self):
        self.assertEqual(wd.decide(1800, False, True), "extend")
        self.assertEqual(wd.decide(4 * 3600, False, True), "sleep")


if __name__ == "__main__":
    unittest.main()
