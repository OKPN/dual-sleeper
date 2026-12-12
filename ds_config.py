# -*- coding: utf-8 -*-
"""設定の読み書き・位置/時間/ダウンロード等のユーティリティ。

dual_sleeper.py から逐語移動したモジュール。config.json のパスは
このファイルと同じディレクトリ基準 (分割前と同じ)。
"""
import copy
import ctypes
import datetime
import glob
import json
import os
import re
import socket
import urllib.parse
import urllib.request

from ds_power import FOLDERID_Downloads

def calculate_median(data_list):
    """通信速度データリストの中央値(Median)を計算して返します。"""
    if not data_list:
        return 0.0
    sorted_list = sorted(data_list)
    n = len(sorted_list)
    mid = n // 2
    if n % 2 == 1:
        return sorted_list[mid]
    else:
        return (sorted_list[mid - 1] + sorted_list[mid]) / 2.0


def get_server_mode_type(config):
    """設定された server_mode の値を解析して、対応するモード文字列を返します。
    後方互換性のため True/False も判定します。
    """
    val = config.get("server_mode", "off")
    if val is True:
        return "desktop"
    if val is False:
        return "off"
    
    val_str = str(val).strip().lower()
    if val_str in ("desktop", "always", "off"):
        return val_str
    return "off"


def is_no_sleep_time(start_hour, end_hour):
    """現在時刻が「スリープ禁止（モニター消灯のみ許可）」を適用する時間帯にあるか判定します。"""
    if start_hour is None or end_hour is None:
        return False
    if start_hour == 0 and end_hour == 0:
        return False
    
    now = datetime.datetime.now()
    current_hour = now.hour
    
    if start_hour <= end_hour:
        # 同一日の範囲 (例: 12:00 - 18:00)
        return start_hour <= current_hour < end_hour
    else:
        # 日をまたぐ範囲 (例: 22:00 - 6:00)
        return current_hour >= start_hour or current_hour < end_hour


def get_computer_name():
    """PC名を取得します。"""
    return socket.gethostname()


def get_downloads_folder():
    """Windows APIから、現在のDownloadsフォルダの絶対パスを取得します。"""
    buf = ctypes.c_wchar_p()
    res = ctypes.windll.shell32.SHGetKnownFolderPath(
        ctypes.byref(FOLDERID_Downloads), 0, None, ctypes.byref(buf)
    )
    if res == 0:
        path = buf.value
        ctypes.windll.ole32.CoTaskMemFree(buf)
        return path
    return os.path.join(os.path.expanduser("~"), "Downloads")


def is_downloading_active(downloads_dir):
    """ダウンロードフォルダ内にブラウザの一時ファイルが存在するかチェックします。"""
    if not downloads_dir or not os.path.exists(downloads_dir):
        return False
    crdownload_files = glob.glob(os.path.join(downloads_dir, "*.crdownload"))
    part_files = glob.glob(os.path.join(downloads_dir, "*.part"))
    return (len(crdownload_files) + len(part_files)) > 0


_LOCATION_CACHE = {}


def parse_location_info(lightning_cfg):
    """
    lightning_protection 設定辞書から location を解析します。
    数字カンマ区切り (例: "35.6812, 139.7671") または 日本語テキスト住所 (例: "東京都千代田区") の両方に対応。
    戻り値: (lat, lon, is_address_mode, display_name)
    """
    if not isinstance(lightning_cfg, dict):
        return None, None, False, ""
        
    raw_loc = str(lightning_cfg.get("location", "")).strip()
    if not raw_loc:
        lat = lightning_cfg.get("latitude")
        lon = lightning_cfg.get("longitude")
        if lat is not None and lon is not None:
            try:
                return float(lat), float(lon), False, ""
            except (ValueError, TypeError):
                pass
        return None, None, False, ""
        
    if raw_loc in _LOCATION_CACHE:
        return _LOCATION_CACHE[raw_loc]
        
    # カンマまたはスペース区切りの数値判定
    parts = [p.strip() for p in raw_loc.replace(",", " ").split() if p.strip()]
    if len(parts) >= 2:
        try:
            lat = float(parts[0])
            lon = float(parts[1])
            res = (lat, lon, False, "")
            _LOCATION_CACHE[raw_loc] = res
            return res
        except ValueError:
            pass
            
    # テキスト住所の正ジオコーディング (Nominatim API)
    try:
        q = urllib.parse.quote(raw_loc)
        url = f"https://nominatim.openstreetmap.org/search?q={q}&format=json&accept-language=ja&limit=1"
        req = urllib.request.Request(url, headers={"User-Agent": "DualSleeper/1.0"})
        with urllib.request.urlopen(req, timeout=5) as response:
            if response.status == 200:
                data = json.loads(response.read().decode("utf-8"))
                if data and isinstance(data, list) and len(data) > 0:
                    lat = float(data[0]["lat"])
                    lon = float(data[0]["lon"])
                    display_name = raw_loc
                    res = (lat, lon, True, display_name)
                    _LOCATION_CACHE[raw_loc] = res
                    return res
    except Exception:
        pass
        
    return None, None, False, ""


def parse_location(lightning_cfg):
    """
    lightning_protection から (lat, lon) を抽出します (従来互換)。
    """
    lat, lon, _, _ = parse_location_info(lightning_cfg)
    return lat, lon


def get_auto_hibernate_mode(lightning_cfg):
    """
    lightning_protection 設定辞書から auto_hibernate モードを取得します。
    戻り値: "off", "state2_only", "always"
    """
    if not isinstance(lightning_cfg, dict):
        return "off"
        
    val = lightning_cfg.get("auto_hibernate", "off")
    if isinstance(val, bool):
        return "always" if val else "off"
        
    val_str = str(val).strip().lower()
    if val_str in ("always", "true", "all"):
        return "always"
    elif val_str in ("state2_only", "state2", "standby"):
        return "state2_only"
    else:
        return "off"


_LAST_GOOD_CONFIG = None  # load_config が最後に成功した設定 (読込失敗時の継続使用)


def load_config():
    """設定ファイルを読み込みます。存在しない場合はデフォルト値を返します。"""
    global _LAST_GOOD_CONFIG
    default_config = {
        "idle_limit_seconds": 300,
        "network_check_duration_seconds": 30,
        "check_interval_seconds": 5,
        "standby_after_monitor_off_seconds": 300,
        "no_sleep_start_hour": 0,
        "no_sleep_end_hour": 0,
        "force_monitor_off_idle_seconds": 900,
        "discord_webhook_url": "",
        "telegram_bot_token": "",
        "telegram_chat_id": "",
        "sleep_pending_seconds": 30,
        "wakeup_mouse_distance_px": 100,
        "wakeup_mouse_grace_seconds": 20,
        "wakeup_active_threshold_seconds": 5,
        "power_plan_control": {
            "enabled": False,
            "restore_on_exit": True,
            "power_saver_on_idle_monitor_off": True,
            "ultimate_on_game": False,
            "high_performance_on_ai": False,
            "high_performance_on_cpu": False,
            "cpu_heavy_threshold_percent": 80,
            "cpu_heavy_duration_seconds": 5,
            "auto_background_saver_seconds": 60,
            "hibernate_after_standby_seconds": 0
        },
        "gpu_protect_processes": [
            "python.exe", "python",
            "llama-server.exe", "llama-server",
            "language_server.exe", "language_server",
            "lmstudio.exe", "lm-studio.exe", "lms.exe",
            "vmmemwsl", "wsl.exe", "wslhost.exe"
        ],
        "gpu_protect_min_vram_mb": 4000,
        "gpu_limit_percent": 40,
        "game_gpu_threshold_percent": 30,
        "network_limit_kbs": 30.0,
        "high_network_limit_kbs": 625.0,
        "dynamic_network_margin_kbs": 30.0,
        "state2_net_reset_duration_seconds": 15,
        "state2_mid_net_max_grace_seconds": 1200,
        "keep_awake_window_titles": ["youtube:20", "twitch", "zoom:60", "obs:360"],
        "server_mode": "off",
        "server_mode_standby_delay_seconds": 600,
        "game_server_protection": {
            "enabled": False,
            "port": 8211
        },
        "wsl_ssh_protection": {
            "enabled": False,
            "distro": "Ubuntu-Server-24.04",
            "port": 2222,
            "poll_interval_seconds": 60
        },
        "wsl_gpu_protection": {
            "enabled": False,
            "distro": "Ubuntu-Server-24.04",
            "min_vram_mb": 4000,
            "min_util_percent": 40,
            "poll_interval_seconds": 60
        },
        "parsec_wake_protection": {
            "enabled": False,
            "log_path": r"C:\ProgramData\Parsec\log.txt",
            "stale_timeout_seconds": 60
        },
        "windows_update_protection": {
            "enabled": True,
            "processes": ["tiworker.exe", "trustedinstaller.exe", "mousocoreworker.exe"],
            "min_cpu_delta_seconds": 0.05
        },
        "wol_url": "",
        "lightning_protection": {
            "enabled": False,
            "location": "35.6812, 139.7671",
            "latitude": 35.6812,
            "longitude": 139.7671,
            "check_interval_seconds": 300,
            "auto_hibernate": "off",
            "forecast_protection": {
                "enabled": False,
                "lookahead_hours": 3
            },
            "extended_standby_on_alert": {
                "enabled": True,
                "standby_seconds": 1200
            }
        }
    }
    config_path = os.path.join(os.path.dirname(__file__), "config.json")
    if os.path.exists(config_path):
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                lines = f.readlines()
            
            clean_lines = []
            for line in lines:
                stripped = line.strip()
                if stripped.startswith("//") or stripped.startswith("#"):
                    continue
                
                # 文字列リテラル内の // や # をコメントとして誤誤認しない堅牢な解析
                in_string = False
                clean_chars = []
                i = 0
                while i < len(line):
                    ch = line[i]
                    if ch == '"' and (i == 0 or line[i-1] != '\\'):
                        in_string = not in_string
                    elif not in_string and line[i:i+2] == "//":
                        break
                    elif not in_string and ch == '#':
                        break
                    clean_chars.append(ch)
                    i += 1
                clean_lines.append("".join(clean_chars))
                
            config_content = "".join(clean_lines)
            # 末尾カンマ (Trailing Comma) や余分な改行コメントを自動除去してパースエラーを物理防止
            config_content = re.sub(r',(\s*[}\]])', r'\1', config_content)
            config = json.loads(config_content)
            
            # 旧キー "network_limit_kbs" が config.json に残っている場合、マージン値として自動読み替え
            if "network_limit_kbs" in config and "dynamic_network_margin_kbs" not in config:
                config["dynamic_network_margin_kbs"] = config["network_limit_kbs"]

            # デフォルト値のキーが欠落している場合に補完
            for key, val in default_config.items():
                if key not in config:
                    config[key] = val
            _LAST_GOOD_CONFIG = copy.deepcopy(config)  # 成功した設定を保持 (次回の読込失敗に備える)
            return config
        except Exception as e:
            if _LAST_GOOD_CONFIG is not None:
                print(f"設定ファイルの読み込みに失敗しました。前回成功した設定を継続使用します。エラー: {e}")
                return copy.deepcopy(_LAST_GOOD_CONFIG)
            print(f"設定ファイルの読み込みに失敗しました。デフォルト値を使用します。エラー: {e}")
    return default_config


def _parse_jsonc_text(text):
    """load_config と同じ寛容さで JSONC テキストを dict として読み取る (失敗時は例外)。"""
    clean_lines = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("//") or stripped.startswith("#"):
            continue
        in_string = False
        clean_chars = []
        i = 0
        while i < len(line):
            ch = line[i]
            if ch == '"' and (i == 0 or line[i-1] != '\\'):
                in_string = not in_string
            elif not in_string and line[i:i+2] == "//":
                break
            elif not in_string and ch == '#':
                break
            clean_chars.append(ch)
            i += 1
        clean_lines.append("".join(clean_chars))
    content = "".join(clean_lines)
    content = re.sub(r',(\s*[}\]])', r'\1', content)
    return json.loads(content)


def _replace_top_level_json_value(text, key, new_value_json):
    """JSON/JSONC テキストのトップレベル (深さ1) にある key の値だけを置換したテキストを返す。
    文字列リテラルとコメントを正しく読み飛ばすため、コメント・整形・他のキーは一切変更されない。
    キーが見つからない場合は None を返す。"""
    n = len(text)
    i = 0
    depth = 0

    def skip_ws_comments(pos):
        while pos < n:
            if text[pos] in " \t\r\n":
                pos += 1
            elif text.startswith("//", pos):
                nl = text.find("\n", pos)
                pos = n if nl < 0 else nl + 1
            elif text[pos] == "#":
                nl = text.find("\n", pos)
                pos = n if nl < 0 else nl + 1
            else:
                break
        return pos

    def scan_string(pos):
        # pos は開始クォート位置。終了クォートの次の位置を返す
        pos += 1
        while pos < n:
            ch = text[pos]
            if ch == "\\":
                pos += 2
                continue
            if ch == '"':
                return pos + 1
            pos += 1
        return n

    def scan_value_end(pos):
        # 値の開始位置から、その値の直後の位置を返す
        pos = skip_ws_comments(pos)
        if pos >= n:
            return pos
        ch = text[pos]
        if ch == '"':
            return scan_string(pos)
        if ch in "{[":
            open_ch = ch
            close_ch = "}" if ch == "{" else "]"
            d = 0
            p = pos
            while p < n:
                c2 = text[p]
                if c2 == '"':
                    p = scan_string(p)
                    continue
                if text.startswith("//", p) or c2 == "#":
                    p = skip_ws_comments(p)
                    continue
                if c2 == open_ch:
                    d += 1
                elif c2 == close_ch:
                    d -= 1
                    if d == 0:
                        return p + 1
                p += 1
            return n
        # 数値・true・false・null 等のリテラル
        p = pos
        while p < n and text[p] not in ",}] \t\r\n":
            p += 1
        return p

    while i < n:
        ch = text[i]
        if ch == '"':
            str_start = i
            str_end = scan_string(i)
            if depth == 1:
                try:
                    token = json.loads(text[str_start:str_end])
                except Exception:
                    token = None
                if token == key:
                    colon = skip_ws_comments(str_end)
                    if colon < n and text[colon] == ":":
                        v_start = skip_ws_comments(colon + 1)
                        v_end = scan_value_end(v_start)
                        return text[:v_start] + new_value_json + text[v_end:]
            i = str_end
            continue
        if text.startswith("//", i) or ch == "#":
            i = skip_ws_comments(i)
            continue
        if ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
        i += 1
    return None


def save_config(config):
    """設定を config.json に保存（永続化）します。
    既存ファイルがある場合は、内容が変わったトップレベルキーだけをテキスト置換し、
    コメントや整形を保持する。置換できない場合のみ、従来どおり JSON 全体を書き出す。"""
    config_path = os.path.join(os.path.dirname(__file__), "config.json")
    try:
        if isinstance(config, dict) and os.path.exists(config_path):
            with open(config_path, "r", encoding="utf-8") as f:
                original_text = f.read()
            existing = _parse_jsonc_text(original_text)
            if isinstance(existing, dict):
                changed = [k for k, v in config.items() if k not in existing or existing[k] != v]
                new_text = original_text
                applied = True
                for key in changed:
                    val_json = json.dumps(config[key], ensure_ascii=False)
                    if key in existing:
                        replaced = _replace_top_level_json_value(new_text, key, val_json)
                        if replaced is None:
                            applied = False
                            break
                        new_text = replaced
                    else:
                        # ファイルに無いキーは先頭ブレース直後へ挿入する
                        brace = new_text.find("{")
                        if brace < 0:
                            applied = False
                            break
                        rest = new_text[brace + 1:].lstrip()
                        comma = "" if rest.startswith("}") else ","
                        new_text = new_text[:brace + 1] + f"\n  {json.dumps(key)}: {val_json}{comma}" + new_text[brace + 1:]
                if applied and _parse_jsonc_text(new_text) == config:
                    with open(config_path, "w", encoding="utf-8") as f:
                        f.write(new_text)
                    return
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2, ensure_ascii=False)
    except Exception as e:
        print(f"[エラー] 設定の保存に失敗しました: {e}")
