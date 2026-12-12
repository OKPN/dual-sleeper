# -*- coding: utf-8 -*-
"""電源プラン・HIBERNATEIDLE・Win32 入力/画面/スリープ制御。

dual_sleeper.py から逐語移動したモジュール。共有状態は ds_state.app_state
経由で参照する。atexit / シグナルハンドラ登録は import 時に行われる
(分割前と同じタイミング)。
"""
import atexit
import ctypes
import ctypes.wintypes
import os
import re
import signal
import subprocess
import sys
import time

from ds_state import app_state, get_timestamp, _warn_throttled

def get_active_power_scheme():
    """現在アクティブな電源プランの (GUID, 名前) を取得します。"""
    if os.name != 'nt':
        return None, None
    try:
        res = subprocess.run(["powercfg", "/getactivescheme"], capture_output=True, check=True)
        try:
            out = res.stdout.decode('cp932').strip()
        except Exception:
            out = res.stdout.decode('utf-8', errors='replace').strip()
        match = re.search(r"GUID:\s+([a-fA-F0-9\-]+)\s+\((.+)\)", out)
        if match:
            return match.group(1).lower(), match.group(2)
    except Exception as e:
        _warn_throttled("get_active_power_scheme", f"アクティブな電源プランの取得に失敗しました: {e}")
    return None, None


def get_power_scheme_by_keyword(keyword="省電力"):
    """指定されたキーワード (例: 省電力, 究極, 高パフォーマンス) に該当する電源プランの GUID を検索して返します。"""
    if os.name != 'nt':
        return None
    try:
        res = subprocess.run(["powercfg", "/list"], capture_output=True, check=True)
        try:
            out = res.stdout.decode('cp932').strip()
        except Exception:
            out = res.stdout.decode('utf-8', errors='replace').strip()
            
        default_saver_guid = "a1841308-3541-4fab-bc81-f71556f20b4a"
        default_high_guid = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"
        default_ultimate_guid = "e9a42b02-d5df-448d-aa00-03f14749eb61"
        
        # 1. 優先ワード検索
        for line in out.splitlines():
            match = re.search(r"GUID:\s+([a-fA-F0-9\-]+)\s+\((.+)\)", line)
            if match:
                g = match.group(1).lower()
                name = match.group(2).lower()
                kw = keyword.lower()
                if kw in name:
                    return g
                if kw in ("究極", "ultimate") and ("究極" in name or "ultimate" in name or g == default_ultimate_guid):
                    return g
                if kw in ("高パフォーマンス", "high") and ("高パフォーマンス" in name or "high" in name or g == default_high_guid):
                    return g
                    
        # 2. フォールバック検索 (究極が見つからなければ高パフォーマンス)
        if keyword in ("究極", "ultimate"):
            for line in out.splitlines():
                match = re.search(r"GUID:\s+([a-fA-F0-9\-]+)\s+\((.+)\)", line)
                if match:
                    g = match.group(1).lower()
                    name = match.group(2).lower()
                    if "高パフォーマンス" in name or "high" in name or g == default_high_guid:
                        return g
            return default_high_guid
        elif keyword in ("省電力", "saver"):
            return default_saver_guid
    except Exception as e:
        _warn_throttled("get_power_scheme_by_keyword", f"電源プラン検索 (keyword={keyword}) に失敗しました: {e}")
    return None


def set_power_scheme(guid):
    """指定された GUID の電源プランへ一瞬で切り替えます。（※サインイン等のセキュリティ設定には一切介入しません）"""
    if os.name != 'nt' or not guid:
        return False
    try:
        flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
        subprocess.run(["powercfg", "/setactive", guid], creationflags=flags, check=True)
        return True
    except Exception as e:
        _warn_throttled("set_power_scheme", f"電源プランの切り替えに失敗しました (GUID={guid}): {e}", interval=300.0)
        return False


def restore_original_power_scheme():
    """起動時に保存した元の電源プロファイルへ 100% 確実に復元します。"""
    if (app_state.is_power_saver_applied or app_state.is_ultimate_plan_applied or app_state.is_ai_plan_applied or app_state.is_cpu_plan_applied) and app_state.original_power_plan_guid:
        if set_power_scheme(app_state.original_power_plan_guid):
            name_str = f" ({app_state.original_power_plan_name})" if app_state.original_power_plan_name else ""
            print(f"\n{get_timestamp()} [電源プロファイル復元] 元の電源プラン{name_str} へ安全に自動復元しました。")
            app_state.is_power_saver_applied = False
            app_state.is_ultimate_plan_applied = False
            app_state.is_ai_plan_applied = False
            app_state.is_cpu_plan_applied = False


# atexit に登録してアプリ終了時に確実に元に戻す
atexit.register(restore_original_power_scheme)


# 電源プランの SUB_SLEEP サブグループと HIBERNATEIDLE 設定の GUID
_SUB_SLEEP_GUID = "238c9fa8-0aad-41ed-83f4-97be242c8f20"


_HIBERNATEIDLE_GUID = "9d7815a6-7ee4-497e-8888-515a05f02364"


def _parse_hibernate_idle_ac(output):
    """`powercfg /query <GUID> SUB_SLEEP` の出力から HIBERNATEIDLE の AC 設定値 (秒) を取り出します。
    HIBERNATEIDLE のブロック以降で最初に現れる AC インデックスを読むため、
    先行する STANDBYIDLE 等の値を誤読しません。解釈できない場合は None。"""
    if not output:
        return None
    m = re.search(
        re.escape(_HIBERNATEIDLE_GUID) + r".*?AC[^\n]*?:\s*0x([0-9a-fA-F]+)",
        output, flags=re.DOTALL | re.IGNORECASE)
    if not m:
        return None
    try:
        return int(m.group(1), 16)
    except ValueError:
        return None


def get_hibernate_idle_seconds(guid):
    """指定プランの HIBERNATEIDLE (スタンバイから休止状態へ移行するまでの秒数, AC) を取得します。失敗時は None。"""
    if os.name != "nt" or not guid:
        return None
    try:
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        res = subprocess.run(["powercfg", "/query", guid, _SUB_SLEEP_GUID], capture_output=True, creationflags=flags, check=True)
        try:
            out = res.stdout.decode("cp932")
        except Exception:
            out = res.stdout.decode("utf-8", errors="replace")
        return _parse_hibernate_idle_ac(out)
    except Exception as e:
        _warn_throttled("get_hibernate_idle_seconds", f"HIBERNATEIDLE の取得に失敗しました (GUID={guid}): {e}")
        return None


def set_hibernate_idle_seconds(guid, seconds):
    """指定プランの HIBERNATEIDLE (AC) を設定します。"""
    if os.name != "nt" or not guid:
        return False
    try:
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        subprocess.run(["powercfg", "/setacvalueindex", guid, _SUB_SLEEP_GUID, _HIBERNATEIDLE_GUID, str(int(seconds))], creationflags=flags, check=True)
        return True
    except Exception as e:
        _warn_throttled("set_hibernate_idle_seconds", f"HIBERNATEIDLE の設定に失敗しました (GUID={guid}, {seconds}秒): {e}", interval=300.0)
        return False


def collect_hibernate_idle_targets():
    """HIBERNATEIDLE の管理対象プラン {GUID: 表示名} を集めます。
    dual_sleeper がスリープ突入時にアクティブにしうるプランの閉じた集合です:
    復元対象の元プラン + 省電力 + 高パフォーマンス + 究極のパフォーマンス。"""
    targets = {}
    if app_state.original_power_plan_guid:
        targets[app_state.original_power_plan_guid.lower()] = app_state.original_power_plan_name or "元の電源プラン"
    for keyword, label in (("省電力", "省電力"), ("高パフォーマンス", "高パフォーマンス"), ("究極", "究極のパフォーマンス")):
        guid = get_power_scheme_by_keyword(keyword)
        if guid:
            targets.setdefault(guid.lower(), label)
    return targets


def ensure_hibernate_idle(config):
    """power_plan_control.hibernate_after_standby_seconds を管理対象プランへ反映します。
    戻り値: 実施結果のリスト [(表示名, GUID, 変更前, 変更後, 成功可否)]。
    制御オフまたは 0 秒 (管理しない) の場合は何もせず空リストを返します。"""
    results = []
    p_cfg = config.get("power_plan_control", {}) if config else {}
    if not p_cfg.get("enabled", False):
        return results
    try:
        seconds = int(p_cfg.get("hibernate_after_standby_seconds", 0) or 0)
    except (TypeError, ValueError):
        return results
    if seconds <= 0:
        return results
    for guid, label in collect_hibernate_idle_targets().items():
        before = get_hibernate_idle_seconds(guid)
        if before == seconds:
            results.append((label, guid, before, before, True))
            continue
        ok = set_hibernate_idle_seconds(guid, seconds)
        after = get_hibernate_idle_seconds(guid) if ok else before
        results.append((label, guid, before, after, bool(ok and after == seconds)))
    return results


def _signal_handler(signum, frame):
    restore_original_power_scheme()
    sys.exit(0)


try:
    signal.signal(signal.SIGINT, _signal_handler)
    signal.signal(signal.SIGTERM, _signal_handler)
except Exception:
    pass


# Windows API 定義
class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


# XInput (コントローラー入力) 構造体定義
class XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = [
        ("wButtons", ctypes.c_ushort),
        ("bLeftTrigger", ctypes.c_ubyte),
        ("bRightTrigger", ctypes.c_ubyte),
        ("sThumbLX", ctypes.c_short),
        ("sThumbLY", ctypes.c_short),
        ("sThumbRX", ctypes.c_short),
        ("sThumbRY", ctypes.c_short),
    ]


class XINPUT_STATE(ctypes.Structure):
    _fields_ = [
        ("dwPacketNumber", ctypes.c_ulong),
        ("Gamepad", XINPUT_GAMEPAD),
    ]


# XInput DLLの安全な読み込み
xinput_dll = None


for dll_name in ["xinput1_4.dll", "xinput9_1_0.dll", "xinput1_3.dll"]:
    try:
        xinput_dll = ctypes.windll.LoadLibrary(dll_name)
        break
    except Exception:
        pass


# GUIDの定義 (Downloadsフォルダの自動取得およびWASAPI用)
class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_ulong),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8)
    ]


# FOLDERID_Downloads の GUID ({374DE290-123F-4565-9164-39C4925E467B})
FOLDERID_Downloads = GUID(
    0x374DE290, 0x123F, 0x4565,
    (ctypes.c_ubyte * 8)(0x91, 0x64, 0x39, 0xC4, 0x92, 0x5E, 0x46, 0x7B)
)


HWND_BROADCAST = 0xFFFF


WM_SYSCOMMAND = 0x0112


SC_MONITORPOWER = 0xF170


# コントローラー前回の入力状態記憶用辞書 (プレイヤー0〜3: デッドゾーン対応)
last_controller_states = {}


def _com_release(ptr):
    """COM インターフェースポインタを IUnknown::Release (vtable index 2) で解放します。
    CoTaskMemFree は COM が割り当てたメモリ用であり、インターフェースの解放には使いません。"""
    if not ptr:
        return
    try:
        vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0]
        release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(
            ctypes.cast(vtable, ctypes.POINTER(ctypes.c_void_p))[2]
        )
        release(ptr)
    except Exception:
        pass


def get_idle_duration():
    """最後にマウス・キーボード操作があってからの経過時間（秒）を取得します。"""
    lii = LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
        tick_count = ctypes.windll.kernel32.GetTickCount()
        # 32ビット符号なし整数のオーバーフローに対応するためのマスク処理
        millis = (tick_count - lii.dwTime) & 0xFFFFFFFF
        return millis / 1000.0
    return 0.0


def check_controller_activity():
    """
    接続されているゲームコントローラー(XInput)の入力をチェックし、
    ボタン押下やデッドゾーンを超えるスティック/トリガー操作が行われた場合のみ True を返します。
    (※高ポーリングによるdwPacketNumber単体の変動は無視し、無操作放置の誤検知を完全防止)
    """
    if not xinput_dll:
        return False

    activity_detected = False
    state = XINPUT_STATE()

    # 最大4台のコントローラーをチェック
    for i in range(4):
        try:
            res = xinput_dll.XInputGetState(i, ctypes.byref(state))
            if res == 0:  # ERROR_SUCCESS (接続中)
                gp = state.Gamepad
                
                # 1. いずれかのボタンが押されているか
                has_button = (gp.wButtons != 0)
                # 2. アナログトリガーがしきい値(30 / 255)を超えて引かれているか
                has_trigger = (gp.bLeftTrigger > 30 or gp.bRightTrigger > 30)
                # 3. アナログスティックが公式推奨デッドゾーンを超えて倒されているか
                #    (XINPUT_GAMEPAD_LEFT_THUMB_DEADZONE=7849, RIGHT_THUMB_DEADZONE=8689)
                has_stick = (abs(gp.sThumbLX) > 7849 or abs(gp.sThumbLY) > 7849 or 
                             abs(gp.sThumbRX) > 8689 or abs(gp.sThumbRY) > 8689)
                
                if has_button or has_trigger or has_stick:
                    # 倒しっぱなし放置等の誤検知を防ぐため、入力値に変化があるかをチェック
                    current_input_tuple = (
                        gp.wButtons,
                        gp.bLeftTrigger > 30,
                        gp.bRightTrigger > 30,
                        gp.sThumbLX // 2000,
                        gp.sThumbLY // 2000,
                        gp.sThumbRX // 2000,
                        gp.sThumbRY // 2000
                    )
                    prev_input = last_controller_states.get(i, None)
                    if prev_input != current_input_tuple:
                        activity_detected = True
                    last_controller_states[i] = current_input_tuple
                else:
                    last_controller_states[i] = None
        except Exception:
            pass

    return activity_detected


def get_last_input_time_raw():
    """最後の入力イベントのタイムスタンプ（TickCount）を取得します。"""
    lii = LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
        return lii.dwTime
    return 0


def get_mouse_position():
    """現在のマウスカーソルの座標 (x, y) を取得します。"""
    pt = POINT()
    if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
        return pt.x, pt.y
    return 0, 0


def get_active_window_title():
    """現在アクティブなウィンドウのタイトルを取得します（小文字で返却）。"""
    try:
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            ctypes.windll.user32.GetWindowTextW(hwnd, buf, length + 1)
            return buf.value.lower()
    except Exception:
        pass
    return ""


def is_desktop_active():
    """現在デスクトップ画面またはタスクバーがアクティブウィンドウになっているか判定します。"""
    try:
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        class_name = ctypes.create_unicode_buffer(256)
        ctypes.windll.user32.GetClassNameW(hwnd, class_name, 256)
        name = class_name.value
        # Progman, WorkerW (デスクトップ背景/アイコン), Shell_TrayWnd (タスクバー)
        return name in ("Progman", "WorkerW", "Shell_TrayWnd")
    except Exception:
        pass
    return False


def turn_off_monitor():
    """モニターの電源をオフにします。"""
    ctypes.windll.user32.PostMessageW(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, 2)


def turn_on_monitor():
    """モニターの電源をオンにし、マウス入力をシミュレートして確実な点灯を促します。"""
    # 1. モニター電源オンのSysCommand送信
    ctypes.windll.user32.PostMessageW(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, -1)
    
    # 2. Windows OSに物理的なマウス移動イベント(mouse_event)を発射してバックライトを点灯させる
    # MOUSEEVENTF_MOVE = 0x0001
    ctypes.windll.user32.mouse_event(0x0001, 1, 0, 0, 0)
    time.sleep(0.05)
    ctypes.windll.user32.mouse_event(0x0001, -1, 0, 0, 0)


def go_to_sleep(hibernate=False):
    """システムをスタンバイ（スリープ）または休止状態（ハイバネート）にします。"""
    try:
        # SetSuspendState(hibernate, force, disableWakeup)
        # hibernate=True (1) で休止状態、False (0) でスリープ
        if hibernate:
            res = ctypes.windll.powrprof.SetSuspendState(1, 0, 0)
            # OS側で休止状態が無効化されているなどの理由で失敗した場合(戻り値が0)、通常のスタンバイにフォールバック
            if not res:
                print(f"{get_timestamp()} [警告] 休止状態の実行に失敗しました。通常のスタンバイ（スリープ）を実行します。")
                res = ctypes.windll.powrprof.SetSuspendState(0, 0, 0)
            return bool(res)
        else:
            res = ctypes.windll.powrprof.SetSuspendState(0, 0, 0)
            return bool(res)
    except Exception as e:
        print(f"{get_timestamp()} [警告] 電源状態の変更に失敗しました: {e}")
        return False


def disable_quick_edit():
    """Windowsコンソールの簡易編集モード(QuickEdit Mode)を無効化し、誤クリックによるフリーズを防止します。"""
    try:
        kernel32 = ctypes.windll.kernel32
        # 標準入力のハンドルを取得 (STD_INPUT_HANDLE = -10)
        h_input = kernel32.GetStdHandle(-10)
        mode = ctypes.c_uint()
        if kernel32.GetConsoleMode(h_input, ctypes.byref(mode)):
            # ENABLE_QUICK_EDIT_MODE (0x0040) を取り除く
            # ENABLE_EXTENDED_FLAGS (0x0080) も一緒に設定して適用する
            new_mode = (mode.value & ~0x0040) | 0x0080
            kernel32.SetConsoleMode(h_input, new_mode)
    except Exception:
        pass


def hotkey_worker():
    """HyperKey (Win + Ctrl + Shift + Alt + M) を監視するバックグラウンドスレッド"""
    try:
        user32 = ctypes.windll.user32
        HOTKEY_ID = 1001
        # MOD_ALT(1) | MOD_CONTROL(2) | MOD_SHIFT(4) | MOD_WIN(8) | MOD_NOREPEAT(0x4000) = 0x400F (16400)
        # 左右の修飾キー(L-Win/L-Ctrl/L-Alt/L-Shift 等)のどちらが送信されてもWindowsが確実に認識するように設定
        registered = user32.RegisterHotKey(None, HOTKEY_ID, 0x400F, 0x4D)
        if not registered:
            # バックアップ：MOD_NOREPEAT なしの 15 (0x0F) で再試行
            registered = user32.RegisterHotKey(None, HOTKEY_ID, 15, 0x4D)
            
        if registered:
            print(f"{get_timestamp()} [システム] グローバルホットキー登録完了: [Win + Ctrl + Shift + Alt + M] (即時トグル切替)")
            msg = ctypes.wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                if msg.message == 0x0312: # WM_HOTKEY
                    if msg.wParam == HOTKEY_ID:
                        app_state.hotkey_state2_triggered = True
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            user32.UnregisterHotKey(None, HOTKEY_ID)
        else:
            print(f"{get_timestamp()} [警告] グローバルホットキーの登録に失敗しました。他のアプリと競合している可能性があります。")
    except Exception as e:
        print(f"[警告] ホットキー監視スレッドでエラーが発生しました: {e}")
