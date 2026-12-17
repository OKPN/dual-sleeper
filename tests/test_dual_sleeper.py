# -*- coding: utf-8 -*-
"""Dual Sleeper 本体ロジックの自動テスト (標準ライブラリ unittest のみ使用)。

実行方法 (リポジトリ直下で):
    python -m unittest discover -s tests -v
    または
    python tests/test_dual_sleeper.py

dual_sleeper.py と ds_*.py を一時ディレクトリへコピーしてから読み込むため、
実物の config.json には一切触れない。Windows 以外でも実行できるよう、
Windows 専用モジュールはスタブで補う (WASAPI の実機確認テストは Windows のみ)。
"""
import ctypes
import glob
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import threading
import types
import unittest
from collections import namedtuple

# subprocess は msvcrt の有無で Windows 判定するため、スタブ登録より先に読み込む
import subprocess as _subprocess  # noqa: F401

if os.name != "nt":
    if not hasattr(ctypes, "windll"):
        ctypes.windll = types.SimpleNamespace()
    sys.modules.setdefault("msvcrt", types.ModuleType("msvcrt"))
    try:
        import psutil  # noqa: F401
    except ImportError:
        _stub = types.ModuleType("psutil")
        _stub.net_connections = lambda kind="all": []
        sys.modules.setdefault("psutil", _stub)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_fresh_module(workdir):
    """dual_sleeper.py と ds_*.py を workdir へコピーし、独立したモジュールとして読み込む。

    分割モジュール (ds_*.py) も一緒にコピーし、前回読み込んだ ds_* を
    sys.modules から除去してから読み直すことで、テスト間の状態共有と
    リポジトリ直下の実物モジュール参照 (config.json 隔離の破壊) を防ぐ。
    """
    for src in [os.path.join(REPO_ROOT, "dual_sleeper.py")] + sorted(glob.glob(os.path.join(REPO_ROOT, "ds_*.py"))):
        shutil.copy(src, os.path.join(workdir, os.path.basename(src)))
    for name in [n for n in sys.modules if n == "dual_sleeper_under_test" or n.startswith("ds_")]:
        del sys.modules[name]
    # 前回テストの一時ディレクトリが sys.path に残っていると古い ds_* を掴むため除去する
    sys.path[:] = [p for p in sys.path if "ds_test_" not in os.path.basename(p.rstrip("/\\"))]
    if workdir not in sys.path:
        sys.path.insert(0, workdir)
    spec = importlib.util.spec_from_file_location("dual_sleeper_under_test", os.path.join(workdir, "dual_sleeper.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules["dual_sleeper_under_test"] = mod
    spec.loader.exec_module(mod)
    return mod


class FakeResp:
    def __init__(self, payload, status=200):
        self._data = json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class DualSleeperTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ds_test_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ds = load_fresh_module(self.tmp)
        self.config_path = os.path.join(self.tmp, "config.json")


class TestParseLocation(DualSleeperTestCase):
    def test_numeric_string(self):
        self.assertEqual(self.ds.parse_location({"location": "35.6812, 139.7671"}), (35.6812, 139.7671))

    def test_lat_lon_keys(self):
        self.assertEqual(self.ds.parse_location({"latitude": 36.0, "longitude": 140.0}), (36.0, 140.0))

    def test_empty_and_non_dict(self):
        self.assertEqual(self.ds.parse_location({"location": ""}), (None, None))
        self.assertEqual(self.ds.parse_location("not a dict"), (None, None))
        self.assertEqual(self.ds.parse_location({}), (None, None))


class TestLoadConfig(DualSleeperTestCase):
    def test_missing_file_returns_defaults(self):
        cfg = self.ds.load_config()
        self.assertEqual(cfg["idle_limit_seconds"], 300)

    def test_last_good_fallback_on_corrupt_file(self):
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump({"idle_limit_seconds": 999, "custom_marker": "LASTGOOD"}, f)
        c1 = self.ds.load_config()
        self.assertEqual(c1["idle_limit_seconds"], 999)
        c1["idle_limit_seconds"] = 111  # 返却 dict の改変がキャッシュへ波及しないこと
        with open(self.config_path, "w", encoding="utf-8") as f:
            f.write("{ this is not valid json")
        c2 = self.ds.load_config()
        self.assertEqual(c2["idle_limit_seconds"], 999)
        self.assertEqual(c2["custom_marker"], "LASTGOOD")


class TestSaveConfig(DualSleeperTestCase):
    JSONC = (
        "{\n"
        "  // user's comment line\n"
        '  "idle_limit_seconds": 120, // trailing comment\n'
        '  "wol_url": "https://example.com/?a=1//not-a-comment",\n'
        '  "server_mode": "desktop",\n'
        '  "server_mode_standby_delay_seconds": 600,\n'
        '  "note": "keep # this",\n'
        "}\n"
    )

    def test_surgical_write_preserves_comments(self):
        with open(self.config_path, "w", encoding="utf-8") as f:
            f.write(self.JSONC)
        cfg = self.ds._parse_jsonc_text(self.JSONC)
        cfg["server_mode"] = "always"
        self.ds.save_config(cfg)
        with open(self.config_path, encoding="utf-8") as f:
            out = f.read()
        self.assertIn("// user's comment line", out)
        self.assertIn("// trailing comment", out)
        self.assertIn("keep # this", out)
        self.assertIn('"server_mode": "always"', out)
        changed = [a for a, b in zip(self.JSONC.splitlines(), out.splitlines()) if a != b]
        self.assertEqual(changed, ['  "server_mode": "desktop",'])
        self.assertEqual(self.ds._parse_jsonc_text(out), cfg)

    def test_missing_key_is_inserted(self):
        with open(self.config_path, "w", encoding="utf-8") as f:
            f.write(self.JSONC)
        cfg = self.ds._parse_jsonc_text(self.JSONC)
        cfg["brand_new_key"] = 42
        self.ds.save_config(cfg)
        with open(self.config_path, encoding="utf-8") as f:
            out = f.read()
        self.assertIn('"brand_new_key": 42', out)
        self.assertEqual(self.ds._parse_jsonc_text(out), cfg)


Addr = namedtuple("Addr", ["ip", "port"])
Conn = namedtuple("Conn", ["laddr", "raddr", "status"])


class TestPortChecks(DualSleeperTestCase):
    def setUp(self):
        super().setUp()
        self.ds.ds_monitors.get_local_ip_set = lambda: {"127.0.0.1", "100.119.77.64", "192.168.1.10"}
        self.netstat_calls = []
        orig_check_output = self.ds.subprocess.check_output
        self.addCleanup(setattr, self.ds.subprocess, "check_output", orig_check_output)

    def _netstat(self, output):
        def fake(*args, **kwargs):
            self.netstat_calls.append(1)
            return output
        return fake

    def test_established_counted_and_netstat_skipped(self):
        self.ds.psutil.net_connections = lambda kind="all": [
            Conn(Addr("0.0.0.0", 22), Addr("203.0.113.5", 50000), "ESTABLISHED")]
        self.ds.subprocess.check_output = self._netstat("")
        self.assertEqual(self.ds.check_game_server_port([22]), (True, 1, "22"))
        self.assertEqual(self.netstat_calls, [])

    def test_time_wait_not_counted(self):
        self.ds.psutil.net_connections = lambda kind="all": [
            Conn(Addr("0.0.0.0", 22), Addr("203.0.113.5", 50000), "TIME_WAIT")]
        self.ds.subprocess.check_output = self._netstat("")
        self.assertFalse(self.ds.check_game_server_port([22])[0])
        self.assertEqual(self.netstat_calls, [])

    def test_self_ip_excluded(self):
        self.ds.psutil.net_connections = lambda kind="all": [
            Conn(Addr("0.0.0.0", 22), Addr("192.168.1.10", 50000), "ESTABLISHED")]
        self.assertFalse(self.ds.check_game_server_port([22])[0])

    def test_udp_none_counted(self):
        self.ds.psutil.net_connections = lambda kind="all": [
            Conn(Addr("0.0.0.0", 8211), Addr("203.0.113.9", 40000), "NONE")]
        self.assertEqual(self.ds.check_game_server_port([8211]), (True, 1, "8211"))

    def test_netstat_fallback_only_on_psutil_failure(self):
        def boom(kind="all"):
            raise RuntimeError("psutil down")
        self.ds.psutil.net_connections = boom
        out = (
            "  TCP    0.0.0.0:22             203.0.113.5:50000      ESTABLISHED     1234\r\n"
            "  TCP    0.0.0.0:22             203.0.113.6:50001      TIME_WAIT       0\r\n"
        )
        self.ds.subprocess.check_output = self._netstat(out)
        self.assertEqual(self.ds.check_game_server_port([22]), (True, 1, "22"))
        self.assertEqual(self.netstat_calls, [1])

    def test_remote_ports_established(self):
        self.ds.psutil.net_connections = lambda kind="tcp": [
            Conn(Addr("192.168.1.10", 50000), Addr("203.0.113.20", 993), "ESTABLISHED")]
        self.ds.subprocess.check_output = self._netstat("")
        self.assertEqual(self.ds.check_remote_ports_active([993, 995]), (True, 1, "993, 995"))
        self.assertEqual(self.netstat_calls, [])


class TestTelegramOffset(DualSleeperTestCase):
    def test_startup_skips_stale_updates(self):
        payloads = []
        state = {"n": 0}

        def fake_urlopen(req, timeout=0):
            state["n"] += 1
            payloads.append(json.loads(req.data.decode("utf-8")))
            if state["n"] == 1:
                return FakeResp({"ok": True, "result": [
                    {"update_id": 555, "message": {"chat": {"id": 1}, "text": "/server"}}]})
            raise SystemExit("stop worker")

        orig = self.ds.urllib.request.urlopen
        self.addCleanup(setattr, self.ds.urllib.request, "urlopen", orig)
        self.ds.urllib.request.urlopen = fake_urlopen
        self.ds.state.telegram_offset = 0
        t = threading.Thread(target=self.ds.telegram_worker, args=("dummy", "12345", "TESTPC"), daemon=True)
        t.start()
        t.join(timeout=10)
        self.assertEqual(payloads[0].get("offset"), -1)
        self.assertEqual(self.ds.state.telegram_offset, 556)
        self.assertEqual(payloads[1].get("offset"), 556)


class TestReverseGeocode(DualSleeperTestCase):
    def test_returns_and_caches(self):
        calls = {"n": 0}

        def fake_ok(req, timeout=0):
            calls["n"] += 1
            return FakeResp({"principalSubdivision": "東京都", "city": "千代田区", "locality": ""})

        orig = self.ds.urllib.request.urlopen
        self.addCleanup(setattr, self.ds.urllib.request, "urlopen", orig)
        self.ds.urllib.request.urlopen = fake_ok
        self.assertEqual(self.ds.get_address_from_coords(35.6812, 139.7671), "東京都 千代田区")
        self.assertEqual(self.ds.get_address_from_coords(35.6812, 139.7671), "東京都 千代田区")
        self.assertEqual(calls["n"], 1)

    def test_failure_returns_empty_and_not_cached(self):
        def fake_fail(req, timeout=0):
            raise OSError("network down")

        orig = self.ds.urllib.request.urlopen
        self.addCleanup(setattr, self.ds.urllib.request, "urlopen", orig)
        self.ds.urllib.request.urlopen = fake_fail
        self.assertEqual(self.ds.get_address_from_coords(34.0, 135.0), "")
        self.assertEqual(self.ds.get_address_from_coords(None, None), "")


class TestWeatherReport(DualSleeperTestCase):
    def test_report_includes_thunder_details(self):
        self.ds.ds_notify.check_lightning_alert = lambda cfg, lookahead_hours=3: (
            False, "sunny", "loc", True,
            "⚡️ 今後3時間以内に落雷警戒 (最大CAPE 2600 J/kg)",
            "`15:00` 頃に解除となる見込みです。", 120.0, 2600.0,
            [("13:00", 2600.0)],
        )
        orig = self.ds.urllib.request.urlopen
        self.addCleanup(setattr, self.ds.urllib.request, "urlopen", orig)
        self.ds.urllib.request.urlopen = lambda req, timeout=0: FakeResp(
            {"current": {"temperature_2m": 21.5, "precipitation": 0.0}})
        report = self.ds.get_weather_report({"lightning_protection": {
            "location": "35.6812, 139.7671",
            "forecast_protection": {"enabled": True, "lookahead_hours": 3}}})
        self.assertIn("雷なし (NORMAL)", report)
        self.assertIn("落雷警戒", report)
        self.assertIn("解除となる見込み", report)
        self.assertIn("2600 J/kg", report)


class TestLocalIpCache(DualSleeperTestCase):
    def test_ttl_cache_and_copy_isolation(self):
        AddrF = namedtuple("AddrF", ["address"])
        calls = {"n": 0}

        def fake_if_addrs():
            calls["n"] += 1
            return {"eth0": [AddrF("192.168.1.10"), AddrF("100.119.77.64")]}

        orig = getattr(self.ds.psutil, "net_if_addrs", None)
        if orig is None:
            self.addCleanup(delattr, self.ds.psutil, "net_if_addrs")
        else:
            self.addCleanup(setattr, self.ds.psutil, "net_if_addrs", orig)
        self.ds.psutil.net_if_addrs = fake_if_addrs
        self.ds._LOCAL_IP_CACHE["ips"] = None
        self.ds._LOCAL_IP_CACHE["time"] = 0.0

        s1 = self.ds.get_local_ip_set()
        self.assertIn("192.168.1.10", s1)
        self.assertEqual(calls["n"], 1)
        s1.add("9.9.9.9")  # 返却 set の改変がキャッシュを汚染しないこと
        s2 = self.ds.get_local_ip_set()
        self.assertEqual(calls["n"], 1)
        self.assertNotIn("9.9.9.9", s2)
        self.ds._LOCAL_IP_CACHE["time"] -= 31.0  # TTL 経過を再現
        self.ds.get_local_ip_set()
        self.assertEqual(calls["n"], 2)


class TestNetworkMonitor(DualSleeperTestCase):
    def test_median_and_baseline(self):
        mon = self.ds.NetworkMonitor()
        mon.speed_history = [10.0, 12.0, 100.0, 11.0]
        self.assertEqual(mon.get_median_speed(), 12.0)

    def test_speed_window_only_keeps_recent_samples(self):
        win = self.ds.SpeedWindow(window_sec=300.0)
        win.add(0.0, 900.0)      # 5分より前のスパイクは窓から落ちる
        win.add(290.0, 10.0)
        win.add(295.0, 20.0)
        win.add(301.0, 30.0)
        median, max_sp, max_age = win.stats(301.0)
        self.assertEqual(median, 20.0)
        self.assertEqual(max_sp, 30.0)
        self.assertEqual(max_age, 0.0)
        # 窓内の最高が古い場合は経過秒が返る
        median, max_sp, max_age = win.stats(400.0)
        self.assertEqual(max_sp, 30.0)
        self.assertEqual(max_age, 99.0)
        self.assertEqual(self.ds.format_speed_age(99.0), "約1分前")
        self.assertEqual(self.ds.format_speed_age(30.0), "約30秒前")
        # 全サンプルが窓外なら空
        self.assertEqual(win.stats(1000.0), (0.0, 0.0, None))

    def test_speed_window_seconds_follows_standby_setting(self):
        f = self.ds.speed_window_seconds_from_standby
        self.assertEqual(f(300), 300.0)
        self.assertEqual(f(600), 600.0)
        self.assertEqual(f(30), 60.0)      # 下限1分
        self.assertEqual(f(7200), 1800.0)  # 上限30分
        self.assertEqual(f(0), 300.0)      # 無効値は既定5分
        self.assertEqual(f(None), 300.0)
        self.assertEqual(f("abc"), 300.0)
        self.assertEqual(self.ds.format_window_label(300), "5分")
        self.assertEqual(self.ds.format_window_label(90), "1分30秒")
        self.assertEqual(self.ds.format_window_label(45), "45秒")


@unittest.skipUnless(os.name == "nt", "WASAPI は Windows 実機でのみ確認する")
class TestAudioSessionWindows(unittest.TestCase):
    def test_audio_session_returns_bool_repeatedly(self):
        tmp = tempfile.mkdtemp(prefix="ds_test_win_")
        try:
            ds = load_fresh_module(tmp)
            for _ in range(3):
                self.assertIsInstance(ds.is_audio_session_active(), bool)
        finally:
            shutil.rmtree(tmp, True)


class TestParseSsEstablished(DualSleeperTestCase):
    # 2026-11-15 に host01 の檻で実測した `ss -tn state established` 出力 (State 列なし・4フィールド)
    REAL = (
        "Recv-Q Send-Q Local Address:Port     Peer Address:Port Process\n"
        "0      0      100.119.77.64:2222   100.103.190.89:60808\n"
        "0      0       192.168.0.29:4001   189.146.38.228:4001\n"
        "0      0          127.0.0.1:3000        127.0.0.1:55200\n"
        "0      72     100.119.77.64:2222   100.103.190.89:44048\n"
        "0      0       192.168.0.29:45640 149.154.166.110:443\n"
    )

    def test_real_format_counts_remote_sessions(self):
        self.assertEqual(self.ds._parse_ss_established(self.REAL, 2222), 2)

    def test_state_column_format(self):
        out = (
            "State Recv-Q Send-Q Local Address:Port Peer Address:Port\n"
            "ESTAB 0 0 100.119.77.64:2222 100.103.190.89:60808\n"
            "LISTEN 0 4096 0.0.0.0:2222 0.0.0.0:*\n"
            "ESTAB 0 0 [::ffff:100.119.77.64]:2222 [::ffff:100.103.190.89]:51000\n"
            "ESTAB 0 0 127.0.0.1:2222 127.0.0.1:50000\n"
        )
        self.assertEqual(self.ds._parse_ss_established(out, 2222), 2)

    def test_loopback_peer_excluded(self):
        out = "0 0 100.119.77.64:2222 127.0.0.1:50000\n0 0 [::1]:2222 [::1]:50001\n"
        self.assertEqual(self.ds._parse_ss_established(out, 2222), 0)

    def test_empty_and_garbage(self):
        self.assertEqual(self.ds._parse_ss_established("", 2222), 0)
        self.assertEqual(self.ds._parse_ss_established(None, 2222), 0)
        self.assertEqual(self.ds._parse_ss_established("garbage line\n", 2222), 0)


class TestCheckWslSshActive(DualSleeperTestCase):
    CFG = {"enabled": True, "distro": "Ubuntu-Server-24.04", "port": 2222, "poll_interval_seconds": 60}

    def setUp(self):
        super().setUp()
        self.queries = {"n": 0}
        orig = self.ds._query_wsl_ss_output
        self.addCleanup(setattr, self.ds, "_query_wsl_ss_output", orig)

    def _fake(self, output):
        def fake(distro):
            self.queries["n"] += 1
            return output
        return fake

    def test_disabled_never_queries(self):
        self.ds.ds_monitors._query_wsl_ss_output = self._fake(TestParseSsEstablished.REAL)
        self.assertEqual(self.ds.check_wsl_ssh_active({"enabled": False}), (False, 0))
        self.assertEqual(self.ds.check_wsl_ssh_active({}), (False, 0))
        self.assertEqual(self.ds.check_wsl_ssh_active(None), (False, 0))
        self.assertEqual(self.queries["n"], 0)

    def test_active_and_cache_and_force(self):
        self.ds.ds_monitors._query_wsl_ss_output = self._fake(TestParseSsEstablished.REAL)
        self.assertEqual(self.ds.check_wsl_ssh_active(self.CFG), (True, 2))
        self.assertEqual(self.queries["n"], 1)
        self.assertEqual(self.ds.check_wsl_ssh_active(self.CFG), (True, 2))
        self.assertEqual(self.queries["n"], 1)  # キャッシュ命中 (再問い合わせなし)
        self.assertEqual(self.ds.check_wsl_ssh_active(self.CFG, force=True), (True, 2))
        self.assertEqual(self.queries["n"], 2)  # force は再問い合わせ

    def test_distro_not_running_returns_inactive(self):
        self.ds.ds_monitors._query_wsl_ss_output = self._fake(None)
        self.assertEqual(self.ds.check_wsl_ssh_active(self.CFG), (False, 0))

    def test_no_sessions_returns_inactive(self):
        self.ds.ds_monitors._query_wsl_ss_output = self._fake("Recv-Q Send-Q Local Address:Port Peer Address:Port Process\n")
        self.assertEqual(self.ds.check_wsl_ssh_active(self.CFG), (False, 0))


class TestParseWslGpuOutput(DualSleeperTestCase):
    def test_typical(self):
        self.assertEqual(self.ds._parse_wsl_gpu_output("10314, 99\n"), (10314, 99))

    def test_idle(self):
        self.assertEqual(self.ds._parse_wsl_gpu_output("312, 0\n"), (312, 0))

    def test_empty_and_garbage(self):
        self.assertIsNone(self.ds._parse_wsl_gpu_output(""))
        self.assertIsNone(self.ds._parse_wsl_gpu_output(None))
        self.assertIsNone(self.ds._parse_wsl_gpu_output("garbage line\n"))
        self.assertIsNone(self.ds._parse_wsl_gpu_output("[N/A], [N/A]\n"))


class TestCheckWslGpuActive(DualSleeperTestCase):
    CFG = {"enabled": True, "distro": "Ubuntu-Server-24.04", "min_vram_mb": 4000, "min_util_percent": 40, "poll_interval_seconds": 60}

    def setUp(self):
        super().setUp()
        self.queries = {"n": 0}
        orig = self.ds._query_wsl_gpu_output
        self.addCleanup(setattr, self.ds, "_query_wsl_gpu_output", orig)

    def _fake(self, output):
        def fake(distro):
            self.queries["n"] += 1
            return output
        return fake

    def test_disabled_never_queries(self):
        self.ds.ds_monitors._query_wsl_gpu_output = self._fake("10314, 99\n")
        self.assertEqual(self.ds.check_wsl_gpu_active({"enabled": False}), (False, 0, 0))
        self.assertEqual(self.ds.check_wsl_gpu_active({}), (False, 0, 0))
        self.assertEqual(self.ds.check_wsl_gpu_active(None), (False, 0, 0))
        self.assertEqual(self.queries["n"], 0)

    def test_active_and_cache_and_force(self):
        self.ds.ds_monitors._query_wsl_gpu_output = self._fake("10314, 99\n")
        self.assertEqual(self.ds.check_wsl_gpu_active(self.CFG), (True, 10314, 99))
        self.assertEqual(self.queries["n"], 1)
        self.assertEqual(self.ds.check_wsl_gpu_active(self.CFG), (True, 10314, 99))
        self.assertEqual(self.queries["n"], 1)  # キャッシュ命中 (再問い合わせなし)
        self.assertEqual(self.ds.check_wsl_gpu_active(self.CFG, force=True), (True, 10314, 99))
        self.assertEqual(self.queries["n"], 2)  # force は再問い合わせ

    def test_vram_without_util_is_inactive(self):
        # モデルを載せたままアイドルの常駐プロセス: VRAM は大きいが計算していないので保護しない
        self.ds.ds_monitors._query_wsl_gpu_output = self._fake("10314, 0\n")
        self.assertEqual(self.ds.check_wsl_gpu_active(self.CFG), (False, 10314, 0))

    def test_util_without_vram_is_inactive(self):
        self.ds.ds_monitors._query_wsl_gpu_output = self._fake("512, 99\n")
        self.assertEqual(self.ds.check_wsl_gpu_active(self.CFG), (False, 512, 99))

    def test_distro_not_running_returns_inactive(self):
        self.ds.ds_monitors._query_wsl_gpu_output = self._fake(None)
        self.assertEqual(self.ds.check_wsl_gpu_active(self.CFG), (False, 0, 0))


class TestParseHibernateIdleAc(DualSleeperTestCase):
    # host01 実機の `powercfg /query <省電力> SUB_SLEEP` 出力から、関係する2ブロックを verbatim 抜粋
    REAL_ZERO = (
        "電源設定の GUID: a1841308-3541-4fab-bc81-f71556f20b4a  (省電力)\n"
        "  サブグループの GUID: 238c9fa8-0aad-41ed-83f4-97be242c8f20  (スリープ)\n"
        "    電源設定の GUID: 29f6c1db-86da-48c5-9fdb-f2b67b1f44da  (次の時間が経過後スリープする)\n"
        "      GUID エイリアス: STANDBYIDLE\n"
        "    現在の AC 電源設定のインデックス: 0x00000000\n"
        "    現在の DC 電源設定のインデックス: 0x00000258\n"
        "\n"
        "    電源設定の GUID: 9d7815a6-7ee4-497e-8888-515a05f02364  (次の時間が経過後休止状態にする)\n"
        "      GUID エイリアス: HIBERNATEIDLE\n"
        "    現在の AC 電源設定のインデックス: 0x00000000\n"
        "    現在の DC 電源設定のインデックス: 0x00000000\n"
    )

    def test_real_output_zero(self):
        self.assertEqual(self.ds._parse_hibernate_idle_ac(self.REAL_ZERO), 0)

    def test_does_not_misread_standbyidle(self):
        # STANDBYIDLE が 600 秒でも、読むのは HIBERNATEIDLE の 3600 秒でなければならない
        out = self.REAL_ZERO.replace(
            "現在の AC 電源設定のインデックス: 0x00000000\n    現在の DC 電源設定のインデックス: 0x00000258",
            "現在の AC 電源設定のインデックス: 0x00000258\n    現在の DC 電源設定のインデックス: 0x00000258",
        ).replace(
            "現在の AC 電源設定のインデックス: 0x00000000\n    現在の DC 電源設定のインデックス: 0x00000000",
            "現在の AC 電源設定のインデックス: 0x00000e10\n    現在の DC 電源設定のインデックス: 0x00000000",
        )
        self.assertEqual(self.ds._parse_hibernate_idle_ac(out), 3600)

    def test_empty_and_garbage(self):
        self.assertIsNone(self.ds._parse_hibernate_idle_ac(""))
        self.assertIsNone(self.ds._parse_hibernate_idle_ac(None))
        self.assertIsNone(self.ds._parse_hibernate_idle_ac("関係ない出力\nAC: 0x10\n"))


class TestEnsureHibernateIdle(DualSleeperTestCase):
    BALANCED = "381b4222-f694-41f0-9685-ff5bb260df2e"
    SAVER = "a1841308-3541-4fab-bc81-f71556f20b4a"
    HIGH = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"
    ULTIMATE = "e9a42b02-d5df-448d-aa00-03f14749eb61"
    CFG = {"power_plan_control": {"enabled": True, "hibernate_after_standby_seconds": 3600}}

    def setUp(self):
        super().setUp()
        ds = self.ds
        self.values = {}
        self.set_calls = []
        self.get_calls = {"n": 0}
        self.fail_set_for = set()
        schemes = {"省電力": self.SAVER, "高パフォーマンス": self.HIGH, "究極": self.ULTIMATE}
        # ensure/collect の内部呼び出しは ds_power 名前空間で解決されるためそちらを差し替える
        for name in ("get_power_scheme_by_keyword", "get_hibernate_idle_seconds", "set_hibernate_idle_seconds"):
            self.addCleanup(setattr, ds.ds_power, name, getattr(ds.ds_power, name))
        for name in ("original_power_plan_guid", "original_power_plan_name"):
            self.addCleanup(setattr, ds.state, name, getattr(ds.state, name))
        ds.ds_power.get_power_scheme_by_keyword = lambda keyword="": schemes.get(keyword)
        ds.state.original_power_plan_guid = self.BALANCED
        ds.state.original_power_plan_name = "バランス"

        def fake_get(guid):
            self.get_calls["n"] += 1
            return self.values.get(guid)

        def fake_set(guid, seconds):
            self.set_calls.append((guid, seconds))
            if guid in self.fail_set_for:
                return False
            self.values[guid] = seconds
            return True

        ds.ds_power.get_hibernate_idle_seconds = fake_get
        ds.ds_power.set_hibernate_idle_seconds = fake_set

    def test_disabled_or_zero_never_touches(self):
        self.assertEqual(self.ds.ensure_hibernate_idle({"power_plan_control": {"enabled": False, "hibernate_after_standby_seconds": 3600}}), [])
        self.assertEqual(self.ds.ensure_hibernate_idle({"power_plan_control": {"enabled": True, "hibernate_after_standby_seconds": 0}}), [])
        self.assertEqual(self.ds.ensure_hibernate_idle({}), [])
        self.assertEqual(self.ds.ensure_hibernate_idle(None), [])
        self.assertEqual(self.get_calls["n"], 0)
        self.assertEqual(self.set_calls, [])

    def test_sets_all_targets_and_verifies(self):
        self.values = {g: 0 for g in (self.BALANCED, self.SAVER, self.HIGH, self.ULTIMATE)}
        results = self.ds.ensure_hibernate_idle(self.CFG)
        self.assertEqual(len(results), 4)
        self.assertTrue(all(r[4] for r in results))
        self.assertTrue(all(r[3] == 3600 for r in results))
        self.assertEqual(len(self.set_calls), 4)

    def test_already_set_skips_writes(self):
        self.values = {g: 3600 for g in (self.BALANCED, self.SAVER, self.HIGH, self.ULTIMATE)}
        results = self.ds.ensure_hibernate_idle(self.CFG)
        self.assertEqual(len(results), 4)
        self.assertTrue(all(r[4] and r[2] == 3600 for r in results))
        self.assertEqual(self.set_calls, [])

    def test_original_deduped_with_keyword_guid(self):
        self.ds.state.original_power_plan_guid = self.SAVER
        self.values = {g: 0 for g in (self.SAVER, self.HIGH, self.ULTIMATE)}
        results = self.ds.ensure_hibernate_idle(self.CFG)
        self.assertEqual(len(results), 3)
        self.assertEqual(len(self.set_calls), 3)

    def test_failed_set_reports_not_ok(self):
        self.values = {g: 0 for g in (self.BALANCED, self.SAVER, self.HIGH, self.ULTIMATE)}
        self.fail_set_for = {self.HIGH}
        results = self.ds.ensure_hibernate_idle(self.CFG)
        by_guid = {r[1]: r for r in results}
        self.assertFalse(by_guid[self.HIGH][4])
        self.assertTrue(by_guid[self.SAVER][4])


@unittest.skipUnless(os.name == "nt", "wsl.exe は Windows 実機でのみ確認する")
class TestWslSshWindows(unittest.TestCase):
    def test_check_returns_tuple_without_raising(self):
        tmp = tempfile.mkdtemp(prefix="ds_test_win_")
        try:
            ds = load_fresh_module(tmp)
            active, count = ds.check_wsl_ssh_active(
                {"enabled": True, "distro": "Ubuntu-Server-24.04", "port": 2222})
            self.assertIsInstance(active, bool)
            self.assertIsInstance(count, int)
        finally:
            shutil.rmtree(tmp, True)


class TestParseParsecLogLine(DualSleeperTestCase):
    def test_connected_and_disconnected(self):
        self.assertEqual(
            self.ds._parse_parsec_log_line("[I 2026-11-27 19:33:15] OKPN#16729573 connected."),
            ("connected", "OKPN#16729573"),
        )
        self.assertEqual(
            self.ds._parse_parsec_log_line("[I 2026-11-27 19:34:35] OKPN#16729573 disconnected."),
            ("disconnected", "OKPN#16729573"),
        )

    def test_ignores_other_lines(self):
        self.assertIsNone(self.ds._parse_parsec_log_line("[D 2026-11-27 19:33:28] [0] FPS:7.6/0, L:6.3/170.3"))
        self.assertIsNone(self.ds._parse_parsec_log_line("[D 2026-11-27 19:33:22] cg event: cwindow: 101"))
        self.assertIsNone(self.ds._parse_parsec_log_line(""))
        self.assertIsNone(self.ds._parse_parsec_log_line(None))


class TestParsecMonitor(DualSleeperTestCase):
    def setUp(self):
        super().setUp()
        self.log_path = os.path.join(self.tmp, "parsec_log.txt")
        self.proc_running = True

    def _cfg(self, enabled=True, stale=60):
        return {
            "parsec_wake_protection": {
                "enabled": enabled,
                "log_path": self.log_path,
                "stale_timeout_seconds": stale,
            }
        }

    def test_disabled_returns_inactive(self):
        with open(self.log_path, "w", encoding="utf-8") as f:
            f.write("[I 2026-11-27 19:33:15] OKPN#16729573 connected.\n")
        mon = self.ds.ParsecMonitor(process_checker=lambda: True)
        self.assertEqual(mon.poll(self._cfg(enabled=False)), (False, set()))
        self.assertEqual(mon.poll({}), (False, set()))

    def test_connect_and_disconnect_lifecycle_with_multi_client(self):
        with open(self.log_path, "w", encoding="utf-8") as f:
            f.write("[D 2026-11-27 19:30:00] hosting: Initial /me interval\n")
        mon = self.ds.ParsecMonitor(process_checker=lambda: self.proc_running)
        self.assertEqual(mon.poll(self._cfg()), (False, set()))

        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write("[I 2026-11-27 19:33:15] Alice#1 connected.\n")
        self.assertEqual(mon.poll(self._cfg()), (True, {"Alice#1"}))

        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write("[I 2026-11-27 19:33:20] Bob#2 connected.\n")
        self.assertEqual(mon.poll(self._cfg()), (True, {"Alice#1", "Bob#2"}))

        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write("[I 2026-11-27 19:34:00] Alice#1 disconnected.\n")
        self.assertEqual(mon.poll(self._cfg()), (True, {"Bob#2"}))

        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write("[I 2026-11-27 19:34:35] Bob#2 disconnected.\n")
        self.assertEqual(mon.poll(self._cfg()), (False, set()))

    def test_log_rotation_resets_offset(self):
        with open(self.log_path, "w", encoding="utf-8") as f:
            f.write("[D 2026-11-27 19:30:00] " + ("x" * 200) + "\n")
        mon = self.ds.ParsecMonitor(process_checker=lambda: True)
        self.assertEqual(mon.poll(self._cfg()), (False, set()))

        with open(self.log_path, "w", encoding="utf-8") as f:
            f.write("[I 2026-11-27 19:35:00] Carol#3 connected.\n")
        self.assertEqual(mon.poll(self._cfg()), (True, {"Carol#3"}))

    def test_stale_startup_leftover_is_ignored(self):
        with open(self.log_path, "w", encoding="utf-8") as f:
            f.write("[I 2026-11-27 19:33:15] OKPN#16729573 connected.\n")
        old_ts = self.ds.time.time() - 3600
        os.utime(self.log_path, (old_ts, old_ts))
        mon = self.ds.ParsecMonitor(process_checker=lambda: True)
        self.assertEqual(mon.poll(self._cfg(stale=60)), (False, set()))

    def test_process_exit_clears_active_clients(self):
        with open(self.log_path, "w", encoding="utf-8") as f:
            f.write("[I 2026-11-27 19:33:15] OKPN#16729573 connected.\n")
        mon = self.ds.ParsecMonitor(process_checker=lambda: self.proc_running)
        self.assertEqual(mon.poll(self._cfg()), (True, {"OKPN#16729573"}))

        self.proc_running = False
        mon._last_proc_check_mono = 0.0  # 5秒チェック間隔を強制経過させる
        self.assertEqual(mon.poll(self._cfg()), (False, set()))


class TestTelegramInlineButtons(DualSleeperTestCase):
    def test_build_sleep_pending_reply_markup_without_wol(self):
        markup = self.ds.build_sleep_pending_reply_markup("")
        rows = markup["inline_keyboard"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0]["callback_data"], "extend_sleep")

    def test_build_sleep_pending_reply_markup_with_wol(self):
        markup = self.ds.build_sleep_pending_reply_markup("https://example.com/wol?x=1")
        rows = markup["inline_keyboard"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][0]["callback_data"], "extend_sleep")
        self.assertEqual(rows[1][0]["url"], "https://example.com/wol?x=1")

    def test_handle_callback_extend_when_pending(self):
        self.ds.state.is_sleep_pending = True
        self.ds.state.telegram_extend_request = False
        sent = []
        answered = []
        self.ds.ds_notify.send_telegram_notification = lambda tok, cid, msg, reply_markup=None: sent.append(msg)
        self.ds.ds_notify.answer_telegram_callback_query = lambda tok, qid, text="": answered.append((qid, text))

        cb = {"id": "cb1", "data": "extend_sleep", "message": {"chat": {"id": 12345}}}
        self.ds._handle_telegram_callback_query("tok", "12345", "MYPC", cb)

        self.assertTrue(self.ds.state.telegram_extend_request)
        self.assertEqual(answered[0][0], "cb1")
        self.assertEqual(len(sent), 1)

    def test_handle_callback_ignores_wrong_chat_or_expired_pending(self):
        self.ds.state.is_sleep_pending = True
        self.ds.state.telegram_extend_request = False
        answered = []
        self.ds.ds_notify.answer_telegram_callback_query = lambda tok, qid, text="": answered.append((qid, text))

        # 別チャットからは無視
        self.ds._handle_telegram_callback_query("tok", "12345", "MYPC", {"id": "cb_bad", "data": "extend_sleep", "message": {"chat": {"id": 99999}}})
        self.assertFalse(self.ds.state.telegram_extend_request)
        self.assertEqual(answered, [])

        # 予告期間終了後は延長せず案内のみ返す
        self.ds.state.is_sleep_pending = False
        self.ds._handle_telegram_callback_query("tok", "12345", "MYPC", {"id": "cb2", "data": "extend_sleep", "message": {"chat": {"id": 12345}}})
        self.assertFalse(self.ds.state.telegram_extend_request)
        self.assertEqual(answered[0][0], "cb2")

    def test_escalating_extend_seconds_and_dedup_within_same_pending(self):
        self.assertEqual(self.ds.calculate_telegram_extend_seconds(1), 600)
        self.assertEqual(self.ds.calculate_telegram_extend_seconds(2), 900)
        self.assertEqual(self.ds.calculate_telegram_extend_seconds(3), 1200)
        self.assertEqual(self.ds.calculate_telegram_extend_seconds(5), 1800)
        self.assertEqual(self.ds.calculate_telegram_extend_seconds(20), 1800)

        markup_15 = self.ds.build_sleep_pending_reply_markup("", extend_minutes=15)
        self.assertIn("15分", markup_15["inline_keyboard"][0][0]["text"])

        self.ds.state.is_sleep_pending = True
        self.ds.state.telegram_extend_request = False
        self.ds.state.telegram_extend_streak = 0
        self.ds.ds_notify.send_telegram_notification = lambda *a, **kw: None
        self.ds.ds_notify.answer_telegram_callback_query = lambda *a, **kw: None

        cb = {"id": "cb1", "data": "extend_sleep", "message": {"chat": {"id": 12345}}}
        # 同じ予告中に2回押されても streak は 1 のまま
        self.ds._handle_telegram_callback_query("tok", "12345", "MYPC", cb)
        self.ds._handle_telegram_callback_query("tok", "12345", "MYPC", cb)
        self.assertEqual(self.ds.state.telegram_extend_streak, 1)

        # 次の予告(State 2継続)で押されると streak=2 (15分) になる
        self.ds.state.telegram_extend_request = False
        self.ds._handle_telegram_callback_query("tok", "12345", "MYPC", cb)
        self.assertEqual(self.ds.state.telegram_extend_streak, 2)


class TestWindowsUpdateProtection(DualSleeperTestCase):
    def _fake_iter(self, entries):
        ct_cls = namedtuple("CpuTimes", ["user", "system"])
        class FakeProc:
            def __init__(self, pid, name, cpu_sec):
                self.info = {"pid": pid, "name": name, "cpu_times": ct_cls(cpu_sec, 0.0)}
        return lambda attrs=None: [FakeProc(p, n, c) for p, n, c in entries]

    def test_disabled_returns_inactive(self):
        cfg = {"windows_update_protection": {"enabled": False}}
        active, names = self.ds.check_windows_update_active(
            cfg, process_iter_fn=self._fake_iter([(100, "TiWorker.exe", 5.0)])
        )
        self.assertFalse(active)
        self.assertEqual(names, [])

    def test_first_seen_protects_and_requires_cpu_delta_thereafter(self):
        cfg = {"windows_update_protection": {"enabled": True, "min_cpu_delta_seconds": 0.05}}
        # 1回目: 初回検出は起動直後の取り逃がし防止のため保護
        active1, names1 = self.ds.check_windows_update_active(
            cfg, process_iter_fn=self._fake_iter([(101, "TiWorker.exe", 1.0)])
        )
        self.assertTrue(active1)
        self.assertEqual(names1, ["TiWorker.exe"])

        # 2回目: CPU時間が進んでいるので保護継続
        active2, names2 = self.ds.check_windows_update_active(
            cfg, process_iter_fn=self._fake_iter([(101, "TiWorker.exe", 1.2)])
        )
        self.assertTrue(active2)

        # 3回目: CPU時間が全く増えていない(0%アイドル残骸)なら保護解除
        active3, names3 = self.ds.check_windows_update_active(
            cfg, process_iter_fn=self._fake_iter([(101, "TiWorker.exe", 1.2)])
        )
        self.assertFalse(active3)
        self.assertEqual(names3, [])

    def test_unrelated_process_ignored(self):
        cfg = {"windows_update_protection": {"enabled": True}}
        active, names = self.ds.check_windows_update_active(
            cfg, process_iter_fn=self._fake_iter([(200, "notepad.exe", 10.0)])
        )
        self.assertFalse(active)
        self.assertEqual(names, [])


class TestState2NetworkFilter(DualSleeperTestCase):
    def test_spike_does_not_reset_and_drop_clears_timer(self):
        # t=100: 瞬間スパイク 342 KB/s ➔ まだ15秒連続していないのでリセットしない
        r1 = self.ds.evaluate_state2_network_filter(342.0, 35.0, 625.0, 100.0, None, None)
        self.assertFalse(r1["should_reset_timer"])
        self.assertEqual(r1["high_net_continue_start_time"], 100.0)

        # t=105: 500 KB/s (連続5秒) ➔ まだ15秒未満なのでリセットしない
        r2 = self.ds.evaluate_state2_network_filter(500.0, 35.0, 625.0, 105.0, r1["high_net_continue_start_time"], r1["mid_net_first_reset_time"])
        self.assertFalse(r2["should_reset_timer"])

        # t=110: 6.4 KB/s に落ちた ➔ 継続タイマーがクリアされリセットなし
        r3 = self.ds.evaluate_state2_network_filter(6.4, 35.0, 625.0, 110.0, r2["high_net_continue_start_time"], r2["mid_net_first_reset_time"])
        self.assertFalse(r3["should_reset_timer"])
        self.assertIsNone(r3["high_net_continue_start_time"])

    def test_sustained_15s_resets_and_mid_net_grace_expires_after_20min(self):
        # 15秒連続で超過すればリセットされ、mid_net_first_reset_time が記録される
        r0 = self.ds.evaluate_state2_network_filter(200.0, 35.0, 625.0, 1000.0, None, None)
        r1 = self.ds.evaluate_state2_network_filter(200.0, 35.0, 625.0, 1015.0, r0["high_net_continue_start_time"], r0["mid_net_first_reset_time"])
        self.assertTrue(r1["should_reset_timer"])
        self.assertFalse(r1["mid_net_expired"])
        self.assertEqual(r1["mid_net_first_reset_time"], 1015.0)

        # 1200秒(20分)経過後は中速通信 (<625) ではリセットせず mid_net_expired=True
        r2 = self.ds.evaluate_state2_network_filter(200.0, 35.0, 625.0, 2215.0, r1["high_net_continue_start_time"], r1["mid_net_first_reset_time"])
        self.assertFalse(r2["should_reset_timer"])
        self.assertTrue(r2["mid_net_expired"])

        # 一方、625 KB/s 以上の高トラフィック(本物のDL/配信)は20分以降も保護される
        r3 = self.ds.evaluate_state2_network_filter(800.0, 35.0, 625.0, 2220.0, r2["high_net_continue_start_time"], r2["mid_net_first_reset_time"])
        self.assertTrue(r3["should_reset_timer"])
        self.assertTrue(r3["high_traffic_override"])
        self.assertFalse(r3["mid_net_expired"])


class TestSendNotificationsTelegramOverride(unittest.TestCase):
    def test_telegram_message_overrides_only_telegram(self):
        import ds_notify
        discord_msgs = []
        tg_msgs = []
        orig_d = ds_notify.send_discord_notification
        orig_t = ds_notify.send_telegram_notification
        self.addCleanup(setattr, ds_notify, "send_discord_notification", orig_d)
        self.addCleanup(setattr, ds_notify, "send_telegram_notification", orig_t)

        ds_notify.send_discord_notification = lambda url, msg: discord_msgs.append(msg)
        ds_notify.send_telegram_notification = lambda tok, cid, msg, reply_markup=None: tg_msgs.append((msg, reply_markup))

        cfg = {
            "discord_webhook_url": "https://discord.example/hook",
            "telegram_bot_token": "tok",
            "telegram_chat_id": "123",
            "desktop_notification": "off",
        }
        ds_notify.send_notifications(
            cfg,
            "full message with URL",
            telegram_reply_markup={"inline_keyboard": []},
            telegram_message="slim telegram message",
        )
        self.assertEqual(discord_msgs, ["full message with URL"])
        self.assertEqual(tg_msgs, [("slim telegram message", {"inline_keyboard": []})])


class TestNvidiaPmonAndGpuStatus(unittest.TestCase):
    REAL_PMON = (
        "# gpu         pid   type     fb   ccpm     sm    mem    enc    dec    jpg    ofa    command \n"
        "# Idx           #    C/G     MB     MB      %      %      %      %      %      %    name \n"
        "    0       25516   C+G      0      0      -      -      -      -      -      -    Antigravity.exe\n"
        "    0       28940     C      0      0     49      0      -      -      -      -    python.exe     \n"
    )

    def test_parse_nvidia_pmon_output(self):
        import ds_monitors
        parsed = ds_monitors._parse_nvidia_pmon_output(self.REAL_PMON)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0], (25516, "C+G", 0, "antigravity.exe"))
        self.assertEqual(parsed[1], (28940, "C", 49, "python.exe"))
        self.assertEqual(ds_monitors._parse_nvidia_pmon_output(""), [])

    def test_get_gpu_status_detects_wddm_small_rss_via_pmon(self):
        import ds_monitors
        orig_co = ds_monitors.subprocess.check_output
        orig_pmon = ds_monitors._query_nvidia_pmon_output
        orig_iter = ds_monitors.psutil.process_iter
        self.addCleanup(setattr, ds_monitors.subprocess, "check_output", orig_co)
        self.addCleanup(setattr, ds_monitors, "_query_nvidia_pmon_output", orig_pmon)
        self.addCleanup(setattr, ds_monitors.psutil, "process_iter", orig_iter)

        def fake_co(cmd, *a, **kw):
            s = " ".join(cmd) if isinstance(cmd, list) else str(cmd)
            if "utilization.gpu" in s:
                return b"100\n"
            return b"C:\\Python\\python.exe, [N/A]\n"

        mem_cls = namedtuple("MemInfo", ["rss", "vms"])
        class FakeProc:
            def __init__(self, name, rss_mb, vms_mb):
                self.info = {"name": name, "memory_info": mem_cls(rss_mb * 1024 * 1024, vms_mb * 1024 * 1024)}

        ds_monitors.subprocess.check_output = fake_co
        ds_monitors._query_nvidia_pmon_output = lambda: self.REAL_PMON
        ds_monitors.psutil.process_iter = lambda attrs=None: [FakeProc("python.exe", 800, 1200)]

        util, active = ds_monitors.get_gpu_status(["python.exe"], min_vram_mb=4000)
        self.assertEqual(util, 100)
        self.assertTrue(active)

        # アイドル状態 (pmon sm=0 かつ rss=300MB, vms=500MB) は保護しない
        ds_monitors._query_nvidia_pmon_output = lambda: (
            "# gpu pid type sm command\n"
            "# Idx # C/G % name\n"
            "0 28940 C - python.exe\n"
        )
        ds_monitors.psutil.process_iter = lambda attrs=None: [FakeProc("python.exe", 300, 500)]
        util2, active2 = ds_monitors.get_gpu_status(["python.exe"], min_vram_mb=4000)
        self.assertFalse(active2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
