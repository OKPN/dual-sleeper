import ctypes
import ctypes.wintypes
import json
import os
import sys
import time
import datetime
import socket
import urllib.request
import urllib.error
import urllib.parse
import subprocess
import psutil
import glob
import msvcrt
import threading
import math
import html
import base64
import atexit
import signal
import re
import copy

# ==============================================================================
# 共有状態 (AppState) と共通ユーティリティは ds_state に分離。
# python_embed (embeddable) ではスクリプトのディレクトリが sys.path に
# 入らないため、ds_*.py を import する前に自ディレクトリを追加する。
# ==============================================================================
_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if _BASE_DIR not in sys.path:
    sys.path.insert(0, _BASE_DIR)

import ds_state
from ds_state import AppState, app_state, state, get_timestamp, _warn_throttled, _LAST_WARN_LOG
import ds_notify
from ds_notify import (
    calculate_telegram_extend_seconds,
    send_discord_notification,
    send_telegram_notification,
    answer_telegram_callback_query,
    build_sleep_pending_reply_markup,
    send_windows_desktop_notification,
    send_notifications,
    calculate_distance_km,
    calculate_bearing_deg,
    calculate_bearing_16,
    _ADDRESS_CACHE,
    get_address_from_coords,
    WMO_WEATHER_MAP,
    check_lightning_alert,
    get_weather_report,
    _handle_telegram_callback_query,
    telegram_worker,
)
import ds_monitors
from ds_monitors import (
    is_audio_session_active,
    get_gpu_status,
    _LOCAL_IP_CACHE,
    get_local_ip_set,
    check_game_server_port,
    check_remote_ports_active,
    _WSL_SSH_CACHE,
    _WSL_GPU_CACHE,
    _parse_ss_established,
    _query_wsl_ss_output,
    check_wsl_ssh_active,
    _parse_wsl_gpu_output,
    _query_wsl_gpu_output,
    check_wsl_gpu_active,
    _PARSEC_CONN_RE,
    _parse_parsec_log_line,
    _is_parsec_process_running,
    ParsecMonitor,
    _WIN_UPDATE_CPU_SAMPLES,
    _DEFAULT_WIN_UPDATE_PROCS,
    check_windows_update_active,
    evaluate_state2_network_filter,
    NetworkMonitor,
)
import ds_config
from ds_config import (
    calculate_median,
    get_server_mode_type,
    is_no_sleep_time,
    get_computer_name,
    get_downloads_folder,
    is_downloading_active,
    _LOCATION_CACHE,
    parse_location_info,
    parse_location,
    get_auto_hibernate_mode,
    load_config,
    _parse_jsonc_text,
    _replace_top_level_json_value,
    save_config,
)
import ds_power
from ds_power import (
    get_active_power_scheme,
    get_power_scheme_by_keyword,
    set_power_scheme,
    restore_original_power_scheme,
    _SUB_SLEEP_GUID,
    _HIBERNATEIDLE_GUID,
    _parse_hibernate_idle_ac,
    get_hibernate_idle_seconds,
    set_hibernate_idle_seconds,
    collect_hibernate_idle_targets,
    ensure_hibernate_idle,
    _signal_handler,
    LASTINPUTINFO,
    POINT,
    XINPUT_GAMEPAD,
    XINPUT_STATE,
    xinput_dll,
    GUID,
    FOLDERID_Downloads,
    HWND_BROADCAST,
    WM_SYSCOMMAND,
    SC_MONITORPOWER,
    last_controller_states,
    _com_release,
    get_idle_duration,
    check_controller_activity,
    get_last_input_time_raw,
    get_mouse_position,
    get_active_window_title,
    is_desktop_active,
    turn_off_monitor,
    turn_on_monitor,
    go_to_sleep,
    disable_quick_edit,
    hotkey_worker,
)

_STATE_VAR_NAMES = frozenset({
    "state_lock", "original_power_plan_guid", "original_power_plan_name",
    "is_power_saver_applied", "is_ultimate_plan_applied", "is_ai_plan_applied",
    "is_cpu_plan_applied", "force_power_mode", "current_state_num",
    "current_idle_sec", "current_net_speed", "current_net_median_speed",
    "current_net_max_speed", "current_net_baseline_speed",
    "current_net_dynamic_limit", "current_low_net_sec", "current_gpu_util",
    "current_media_force_until", "current_status_reason", "telegram_offset",
    "is_sleep_pending", "telegram_extend_request", "telegram_extend_streak",
    "lightning_alert_active", "is_lightning_forecast_risk",
    "hotkey_state2_triggered", "last_hotkey_time", "standby_limit",
})

def __getattr__(name):
    # 旧モジュールグローバル名での読み取り互換 (書き込みは app_state.<name> を使うこと)
    if name in _STATE_VAR_NAMES:
        return getattr(app_state, name)
    if name == "_LAST_GOOD_CONFIG":
        return ds_config._LAST_GOOD_CONFIG
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def main():

    # 簡易編集モードを無効化
    disable_quick_edit()

    # Discord Webhook & Telegram テスト送信のコマンドライン引数判定
    if len(sys.argv) > 1 and sys.argv[1] == "--test-webhook":
        config = load_config()
        discord_url = config.get("discord_webhook_url", "")
        telegram_token = config.get("telegram_bot_token", "")
        telegram_chat = config.get("telegram_chat_id", "")
        
        if not discord_url and not (telegram_token and telegram_chat):
            print("[エラー] config.json に通知先（Discord または Telegram）が設定されていません。")
            sys.exit(1)
            
        pc_name = get_computer_name()
        test_message = f"🔔 **[{pc_name}]** Webhookテスト通知です。このメッセージが見えていれば連携は成功しています！"
        
        if discord_url:
            print(f"Discord Webhookのテスト送信を行っています... (URL: {discord_url[:30]}...)")
            send_discord_notification(discord_url, test_message)
        if telegram_token and telegram_chat:
            print(f"Telegramのテスト送信を行っています... (Chat ID: {telegram_chat})")
            send_telegram_notification(telegram_token, test_message)
            
        print("テストメッセージの送信を試みました。スマホや各アプリを確認してください。")
        sys.exit(0)

    print("=" * 60)
    print("""
Dual Sleeper v1.0.0
====================
AI学習サーバー・リモートPC向け インテリジェント電源＆モニター管理システム
""")
    print("=" * 60)
    
    config = load_config()
    print("現在の設定:")
    print(f"  ・無操作しきい値      : {config['idle_limit_seconds']} 秒")
    print(f"  ・動的通信マージン    : {config.get('dynamic_network_margin_kbs', 20.0)} KB/s (平常時+マージン全自動適応)")
    print(f"  ・高通信しきい値      : {config.get('high_network_limit_kbs', 625.0)} KB/s (配信等保護用)")
    print(f"  ・通信監視時間        : {config['network_check_duration_seconds']} 秒")
    print(f"  ・監視ポーリング間隔  : {config['check_interval_seconds']} 秒")
    
    app_state.standby_limit = config.get("standby_after_monitor_off_seconds", 0)
    if app_state.standby_limit > 0:
        print(f"  ・システムスリープ遅延: {app_state.standby_limit} 秒 (モニター消灯後)")
        ppc_tmp = config.get("power_plan_control", {})
        hib_sec = ppc_tmp.get("hibernate_after_standby_seconds", 0)
        if ppc_tmp.get("enabled", False) and hib_sec:
            print(f"  ・スタンバイ後の休止移行: {hib_sec} 秒 (電源プランの自動移行に委任)")
        else:
            print("  ・スタンバイ後の休止移行: 無効 (スタンバイのまま)")
    else:
        print("  ・システムスリープ遅延: 無効 (モニター消灯のみ)")
        
    no_sleep_start = config.get("no_sleep_start_hour", 0)
    no_sleep_end = config.get("no_sleep_end_hour", 0)
    if no_sleep_start > 0 or no_sleep_end > 0:
        print(f"  ・スリープ禁止時間帯  : {no_sleep_start}:00 〜 {no_sleep_end}:00 (モニター消灯のみ実行)")
    else:
        print("  ・スリープ禁止時間帯  : 無効")
        
    force_off_limit = config.get("force_monitor_off_idle_seconds", 0)
    if force_off_limit > 0:
        print(f"  ・強制モニター消灯    : {force_off_limit} 秒 (無操作継続時, 通信の有無を問わず)")
    else:
        print("  ・強制モニター消灯    : 無効")
        
    gpu_limit = config.get("gpu_limit_percent", 0)
    gpu_procs = config.get("gpu_protect_processes", [])
    if gpu_limit > 0 and gpu_procs:
        print(f"  ・GPU保護しきい値     : {gpu_limit} % (対象: {', '.join(gpu_procs)})")
    else:
        print("  ・GPU保護設定         : 無効")
        
    webhook_url = config.get("discord_webhook_url", "")
    tg_token = config.get("telegram_bot_token", "")
    tg_chat = config.get("telegram_chat_id", "")
    
    notifications = []
    if webhook_url:
        notifications.append("Discord")
    if tg_token and tg_chat:
        notifications.append("Telegram")
        
    if notifications:
        print(f"  ・外部通知サービス    : {', '.join(notifications)} (猶予: {config.get('sleep_pending_seconds', 30)} 秒)")
    else:
        print("  ・外部通知サービス    : 無効 (通知先URL・ID未設定)")
        
    # モニター復帰マウス移動距離しきい値の出力
    print(f"  ・モニター復帰マウス距離: {config.get('wakeup_mouse_distance_px', 100)} px (大きく動かした時のみ復帰)")
    
    # コントローラー入力監視状態の出力
    if xinput_dll:
        print("  ・コントローラー監視  : 有効 (XInput非同期チェック機能付き)")
    else:
        print("  ・コントローラー監視  : 非対応 (XInput DLL未検出)")
        
    # WASAPI オーディオセッション監視の出力
    print("  ・オーディオセッション監視: 有効 (WASAPI 通話/音声ストリーム保護)")
        
    # WoL URLの設定出力
    wol_link_url = config.get("wol_url", "").strip()
    if wol_link_url:
        print(f"  ・WoL遠隔起動リンク   : 設定済み ({wol_link_url[:40]}...)")
    else:
        print("  ・WoL遠隔起動リンク   : 未設定")
        
    # 落雷保護アラートの設定出力
    lightning_cfg = config.get("lightning_protection", {})
    if isinstance(lightning_cfg, dict) and lightning_cfg.get("enabled", False):
        lat, lon = parse_location(lightning_cfg)
        interval = lightning_cfg.get("check_interval_seconds", 300)
        hib_mode = get_auto_hibernate_mode(lightning_cfg)
        mode_labels = {
            "off": "スマホ通知＆選択",
            "state2_only": "消灯/放置中(State 2)のみ問答無用自動休止",
            "always": "常時問答無用自動休止"
        }
        hib_label = mode_labels.get(hib_mode, "スマホ通知＆選択")
        
        fc_cfg = lightning_cfg.get("forecast_protection", {})
        fc_enabled = isinstance(fc_cfg, dict) and fc_cfg.get("enabled", False)
        fc_hours = fc_cfg.get("lookahead_hours", 3) if isinstance(fc_cfg, dict) else 3
        fc_label = f"有効 (直近{fc_hours}時間内の雷予報で離席スリープを自動休止化)" if fc_enabled else "無効 (初期無効)"
        
        print(f"  ・落雷保護アラート    : 有効 (位置: {lat}, {lon} | 周期: {interval}秒 | モード: {hib_mode} -> {hib_label})")
        print(f"  ・落雷予報連動休止    : {fc_label}")
        print("    💡 [ワンポイント] 関東等の落雷ピークは「7月〜8月の14:00〜18:00」です。この時期の常用を強く推奨します。")
    else:
        print("  ・落雷保護アラート    : 無効 (初期無効)")
        print("    💡 [ワンポイント] 関東等の落雷ピークは「7月〜8月の14:00〜18:00」です。夏季は config.json で有効化を推奨します。")
    
    # 復帰後の設定出力
    print(f"  ・復帰後判定猶予時間  : {config.get('wakeup_mouse_grace_seconds', 20)} 秒 (OSノイズ回避用)")
    print(f"  ・復帰判断アクティブ値: {config.get('wakeup_active_threshold_seconds', 5)} 秒 (猶予終了時の判定しきい値)")
    
    # 高速消灯・サーバモードの出力
    mode_val = get_server_mode_type(config)
    server_delay = config.get("server_mode_standby_delay_seconds", 600)
    if mode_val == "desktop":
        mode_desc = f"有効 (デスクトップ時のみ | 消灯: 30秒+30秒 | スリープ遅延: {server_delay}秒)"
    elif mode_val == "always":
        mode_desc = f"有効 (常時適用 | 消灯: 30秒+30秒 | スリープ遅延: {server_delay}秒)"
    else:
        mode_desc = "無効"
    print(f"  ・高速消灯サーバモード: {mode_desc}")
    
    gs_cfg = config.get("game_server_protection", {})
    gs_enabled = isinstance(gs_cfg, dict) and gs_cfg.get("enabled", False)
    gs_port_input = gs_cfg.get("ports", gs_cfg.get("port", 8211)) if isinstance(gs_cfg, dict) else 8211
    _, _, gs_ports_str = check_game_server_port(gs_port_input)
    gs_desc = f"有効 (対象ポート: {gs_ports_str} | 接続中はスリープ絶対無効)" if gs_enabled else "無効 (初期無効)"
    print(f"  ・ゲームサーバ保護    : {gs_desc}")
    
    wsl_cfg_boot = config.get("wsl_ssh_protection", {})
    wsl_enabled_boot = isinstance(wsl_cfg_boot, dict) and wsl_cfg_boot.get("enabled", False)
    wsl_desc = f"有効 (ディストロ: {wsl_cfg_boot.get('distro', 'Ubuntu-Server-24.04')} / ポート: {wsl_cfg_boot.get('port', 2222)} | 接続中はスリープ絶対無効)" if wsl_enabled_boot else "無効"
    print(f"  ・WSL SSH保護        : {wsl_desc}")

    wsl_gpu_cfg_boot = config.get("wsl_gpu_protection", {})
    wsl_gpu_enabled_boot = isinstance(wsl_gpu_cfg_boot, dict) and wsl_gpu_cfg_boot.get("enabled", False)
    wsl_gpu_desc = f"有効 (ディストロ: {wsl_gpu_cfg_boot.get('distro', 'Ubuntu-Server-24.04')} / VRAM {wsl_gpu_cfg_boot.get('min_vram_mb', 4000)}MB以上 かつ 使用率 {wsl_gpu_cfg_boot.get('min_util_percent', 40)}%以上でスリープ絶対無効)" if wsl_gpu_enabled_boot else "無効"
    print(f"  ・WSL GPU保護        : {wsl_gpu_desc}")

    parsec_cfg_boot = config.get("parsec_wake_protection", {})
    parsec_enabled_boot = isinstance(parsec_cfg_boot, dict) and parsec_cfg_boot.get("enabled", False)
    parsec_desc = f"有効 (疎通検知で自動点灯＆画面維持 / 切断で通常復帰)" if parsec_enabled_boot else "無効 (初期無効)"
    print(f"  ・Parsec連動点灯      : {parsec_desc}")

    wu_cfg_boot = config.get("windows_update_protection", {})
    wu_enabled_boot = not (isinstance(wu_cfg_boot, dict) and not wu_cfg_boot.get("enabled", True))
    wu_desc = "有効 (TiWorker/TrustedInstaller稼働中はスリープ絶対無効)" if wu_enabled_boot else "無効"
    print(f"  ・WU専用保護          : {wu_desc}")
    
    # 点灯延長対象タイトルの出力
    keep_awake_kw = config.get("keep_awake_window_titles", [])
    if keep_awake_kw:
        print(f"  ・点灯延長対象タイトル: {', '.join(keep_awake_kw)}")
    else:
        print("  ・点灯延長対象タイトル: なし")
        
    # ダウンロードフォルダの自動取得
    downloads_dir = get_downloads_folder()
    print(f"  ・ダウンロードフォルダ: {downloads_dir}")
    print("=" * 60)
    print("【キーボード操作】 h:電源予約切替 | s:サーバモード切替 | [Win+Ctrl+Shift+Alt+M]:即時トグル切替")
    print("【リモート操作】   Telegram Bot から /sleep, /status, /server が利用可能")
    print("=" * 60)
    print("監視を開始します。終了するには Ctrl+C を押してください。\n")

    # グローバルホットキー監視スレッドの起動
    hk_thread = threading.Thread(target=hotkey_worker, daemon=True)
    hk_thread.start()

    # Telegram受信バックグラウンドスレッドの起動
    pc_name = get_computer_name()
    if tg_token and tg_chat:
        tg_thread = threading.Thread(
            target=telegram_worker, 
            args=(tg_token, tg_chat, pc_name), 
            daemon=True
        )
        tg_thread.start()

    net_monitor = NetworkMonitor()
    parsec_monitor = ParsecMonitor()
    was_parsec_active = False
    
    # 電源プロファイル制御の有効化時、現在アクティブな元プランを保存 (default_power_plan 指定 + 省電力誤記憶防止ガード)
    p_cfg = config.get("power_plan_control", {})
    if p_cfg.get("enabled", False):
        user_def_plan = str(p_cfg.get("default_power_plan", "")).strip()
        if user_def_plan:
            target_guid = get_power_scheme_by_keyword(user_def_plan)
            if target_guid:
                app_state.original_power_plan_guid = target_guid
                app_state.original_power_plan_name = user_def_plan
                print(f"{get_timestamp()} [電源プロファイル制御] 設定指定の元プラン ({app_state.original_power_plan_name}) を復元対象として固定保存しました。")
        
        if not app_state.original_power_plan_guid:
            act_guid, act_name = get_active_power_scheme()
            # 安全ガード: 万が一起動時に「省電力」になっていた場合は「バランス」をデフォルト元プランとして安全保存
            if act_name and ("省電力" in act_name.lower() or "saver" in act_name.lower() or act_guid == "a1841308-3541-4fab-bc81-f71556f20b4a"):
                bal_guid = get_power_scheme_by_keyword("バランス")
                if bal_guid:
                    app_state.original_power_plan_guid = bal_guid
                    app_state.original_power_plan_name = "バランス (自動補正)"
                    print(f"{get_timestamp()} [電源プロファイル制御] 起動時プランが「省電力」だったため、復元対象を「バランス (自動補正)」へ安全保存しました。")
            
            if not app_state.original_power_plan_guid and act_guid:
                app_state.original_power_plan_guid = act_guid
                app_state.original_power_plan_name = act_name
                name_str = f" ({app_state.original_power_plan_name})" if app_state.original_power_plan_name else ""
                print(f"{get_timestamp()} [電源プロファイル制御] 元の電源プラン{name_str} を安全保存しました。")

    # スタンバイ→休止の自動移行 (電源プランの HIBERNATEIDLE) を管理対象プランへ反映
    if p_cfg.get("enabled", False):
        for label, guid, before, after, ok in ensure_hibernate_idle(config):
            if ok and before == after:
                print(f"{get_timestamp()} [電源プロファイル制御] {label} のスタンバイ後休止移行は {after} 秒で設定済みです。")
            elif ok:
                print(f"{get_timestamp()} [電源プロファイル制御] {label} のスタンバイ後休止移行を {before} 秒から {after} 秒へ設定しました。")
            else:
                before_str = before if before is not None else "取得失敗"
                print(f"{get_timestamp()} [警告] {label} のスタンバイ後休止移行の設定に失敗しました (設定前: {before_str})。")

    # 状態定義:
    # 0: 通常状態（無操作時間を見守る）
    # 1: 通信監視状態（無操作状態になり、ネットワークの低通信が継続するのを待つ）
    # 2: 消灯状態（モニターがオフ。操作があるのを待つ）
    state = 0 
    last_state = -1 # 状態遷移検知用
    
    low_net_start_time = None
    low_net_standby_start_time = None
    high_net_continue_start_time = None
    background_net_continue_start_time = None
    game_gpu_idle_start_time = None
    ai_gpu_idle_start_time = None
    cpu_heavy_start_time = None
    last_wakeup_time = time.time()
    last_controller_input_time = 0.0
    
    # 時限ポート保護用変数 (メール吸い上げ等の最大猶予制御)
    timed_port_first_active_time = None
    timed_port_notified_expired = False
    state2_mid_net_first_reset_time = None
    state2_mid_net_notified_expired = False
    last_game_server_active_time = 0.0
    last_protection_source = "game"
    
    # 大容量ダウンロード / 高通信完了通知用変数
    high_net_session_start_time = None
    high_net_session_max_speed = 0.0
    high_net_session_drop_start_time = None
    
    # AI処理 / 生成完了通知用変数
    ai_session_start_time = None
    ai_session_max_gpu = 0.0
    ai_session_drop_start_time = None
    
    app_state.standby_limit = config.get("standby_after_monitor_off_seconds", 300)
    
    # 通信監視区間・消灯区間の速度統計（中央値・最高計算用）
    interval_speeds = []
    
    # リトライ制御用変数
    is_retrying = False # スリープ失敗時のリretry中フラグ
    retry_start_time = None # リretry開始 of 物理時刻
    has_sent_10min_warning = False # 10分経過警告の送信済みフラグ
    
    # マウス座標記録用
    last_mouse_x, last_mouse_y = 0, 0
    
    # スリープ復帰後の猶予タイマー関連
    wakeup_grace_until = 0
    user_active_during_grace = False
    wakeup_mouse_x, wakeup_mouse_y = 0, 0

    # メディア強制点灯用変数
    media_force_on_until = 0
    last_detected_media_title = ""
    last_detected_media_key = ""
    media_title_absent_start_time = None # クローズ判定用タイマー
    media_expired_titles = set() # 消化済みタイトル/キーの連続再点灯防止ガード
    media_extensions = (".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp")

    # 一時的な延長時間記憶用
    extended_standby_limit = 0

    # 落雷保護監視用変数
    last_lightning_check_time = 0
    app_state.lightning_alert_active = False
    app_state.is_lightning_forecast_risk = False

    while True:
        try:
            # 5秒の監視ループを 0.1秒単位の超爆速ループに分割し、キーレスポンスを向上
            check_interval = config.get('check_interval_seconds', 5)
            sub_loops = int(check_interval / 0.1)
            
            for _ in range(max(1, sub_loops)):
                # コントローラー(XInput)の操作検知をリアルタイムチェック
                if check_controller_activity():
                    last_controller_input_time = time.time()

                # Parsec 疎通検知 (消灯中/待機中に新規接続されたら即座にサブループを抜けて点灯へ)
                _p_act_sub, _ = parsec_monitor.poll(config)
                if _p_act_sub and (not was_parsec_active or state != 0):
                    break

                # ===== グローバルホットキー (Win + Ctrl + Shift + Alt + M) トグル判定 =====
                if app_state.hotkey_state2_triggered:
                    app_state.hotkey_state2_triggered = False
                    now_t = time.time()
                    
                    # 1.5秒以内の連続・リピート入力を完全にガード（連打による「点灯➔即消灯」の防止）
                    if now_t - app_state.last_hotkey_time >= 1.5:
                        app_state.last_hotkey_time = now_t
                        # 手動消灯の時はメディア強制点灯モードも完全に打ち切る
                        media_force_on_until = 0
                        app_state.current_media_force_until = 0.0
                        last_detected_media_title = ""
                        interval_speeds.clear()
                        
                        if state == 2:
                            # 消灯中 (State 2) の場合は、モニターを確実に点灯し State 0 (通常状態) へ復帰
                            print(f"\n{get_timestamp()} [ホットキー] HyperKey 検知: モニターを点灯し「通常状態 (State 0)」へ復帰します。")
                            turn_on_monitor()
                            state = 0
                            last_wakeup_time = time.time()
                            net_monitor.get_speed()
                            extended_standby_limit = 0
                            app_state.force_power_mode = None
                            with app_state.state_lock:
                                app_state.telegram_extend_streak = 0
                        else:
                            # 点灯中 (State 0 または 1) の場合は、即座にモニターを消灯して State 2 へ遷移
                            print(f"\n{get_timestamp()} [ホットキー] HyperKey 検知: 即座にモニターを消灯し「消灯状態 (State 2)」へ遷移します。")
                            turn_off_monitor()
                            time.sleep(1.0)
                            state = 2
                            last_mouse_x, last_mouse_y = get_mouse_position()
                            low_net_standby_start_time = None
                            state2_mid_net_first_reset_time = None
                            state2_mid_net_notified_expired = False
                    break # インナーループを出てメイン処理へ

                # 常に非同期でローカルのキーボード入力をチェック (即時反映)
                while msvcrt.kbhit():
                    try:
                        char_code = msvcrt.getch()
                        if char_code in (b'\x00', b'\xe0'):
                            msvcrt.getch()
                            continue
                        ch = char_code.decode("utf-8").lower()
                        
                        if ch == "h":
                            # 電源手動予約のトグル切り替え (None -> sleep -> hibernate -> None)
                            next_power_modes = {
                                None: "sleep",
                                "sleep": "hibernate",
                                "hibernate": None
                            }
                            app_state.force_power_mode = next_power_modes.get(app_state.force_power_mode, None)
                            
                            if app_state.force_power_mode == "sleep":
                                print(f"\n{get_timestamp()} [手動予約] 次回スリープ移行時、強制的に「スタンバイ (スリープ)」を実行します。(復帰時にリセット)")
                            elif app_state.force_power_mode == "hibernate":
                                print(f"\n{get_timestamp()} [手動予約] 次回スリープ移行時、強制的に「休止状態 (ハイバネート)」を実行します。(復帰時にリセット)")
                            else:
                                print(f"\n{get_timestamp()} [手動予約] 予約された電源モードを解除しました。(通常動作に戻ります)")
                                
                        elif ch == "s":
                            # サーバモード設定のトグル切り替え (off -> desktop -> always -> off)
                            config = load_config()
                            current_mode = get_server_mode_type(config)
                            next_server_modes = {
                                "off": "desktop",
                                "desktop": "always",
                                "always": "off"
                            }
                            next_mode = next_server_modes.get(current_mode, "off")
                            
                            config["server_mode"] = next_mode
                            save_config(config)
                            
                            mode_labels = {
                                "off": "オフ (通常運用)",
                                "desktop": "デスクトップ時のみ有効",
                                "always": "常時適用"
                            }
                            print(f"\n{get_timestamp()} [設定変更] サーバモードを「{mode_labels[next_mode]}」に変更しました。")
                    except Exception:
                        pass
                
                time.sleep(0.1)

            # ===== 【落雷保護アラートチェック】 =====
            lightning_cfg = config.get("lightning_protection", {})
            if isinstance(lightning_cfg, dict) and lightning_cfg.get("enabled", False):
                lat, lon = parse_location(lightning_cfg)
                interval = lightning_cfg.get("check_interval_seconds", 300)
                
                fc_cfg = lightning_cfg.get("forecast_protection", {})
                fc_enabled = isinstance(fc_cfg, dict) and fc_cfg.get("enabled", False)
                fc_hours = fc_cfg.get("lookahead_hours", 3) if isinstance(fc_cfg, dict) else 3
                
                if time.time() - last_lightning_check_time >= interval:
                    last_lightning_check_time = time.time()
                    res_alert = check_lightning_alert(lightning_cfg, lookahead_hours=fc_hours)
                    is_thunder, thunder_msg, loc_desc, is_fc_thunder, fc_msg, clear_time_info = res_alert[0], res_alert[1], res_alert[2], res_alert[3], res_alert[4], res_alert[5]
                    h_capes_12_alert = res_alert[8] if len(res_alert) >= 9 else []
                    
                    if fc_enabled:
                        if is_fc_thunder and not app_state.is_lightning_forecast_risk:
                            app_state.is_lightning_forecast_risk = True
                            print(f"\n{get_timestamp()} [雷予報検知] ⚡ {fc_msg} が検出されたため、離席スリープの動作を「休止状態（ハイバネート）」へ一時昇格します。({clear_time_info})")
                            
                            c_thresh_n = float(lightning_cfg.get("cape_threshold", 2500))
                            cape_12h_block_str = ""
                            if h_capes_12_alert:
                                c_lines = []
                                for t_str_n, c_val_n in h_capes_12_alert:
                                    badge_n = f"🚨 (警戒{c_thresh_n:.0f}超)" if c_val_n >= c_thresh_n else ("🟡 (注意1000超)" if c_val_n >= 1000 else "🟢 (平穏)")
                                    c_lines.append(f"・`{t_str_n}` ➔ `{c_val_n:.0f} J/kg` {badge_n}")
                                cape_12h_block_str = "\n\n📊 **今後12時間の雷エネルギー (CAPE) 予報:**\n" + "\n".join(c_lines)
                                
                            clear_part = f"\n\n⏰ **警戒解除予想時刻:**\n{clear_time_info}" if clear_time_info else ""
                            
                            send_notifications(
                                config,
                                f"⚡️ **[{pc_name}] 【落雷予兆警戒モード発動】**\n"
                                f"今後{fc_hours}時間以内に大気が極めて不安定化（積乱雲急発達・落雷警戒）する予兆を検出したため、離席放置時のスリープ動作を「休止状態（ハイバネート）」へ事前に自動昇格・警戒セットしました。{clear_part}{cape_12h_block_str}",
                                is_weather_alert=True,
                                weather_title="⚡️ 落雷予兆警戒モード発動 (WARNING)"
                            )
                        elif not is_fc_thunder and app_state.is_lightning_forecast_risk:
                            app_state.is_lightning_forecast_risk = False
                            print(f"\n{get_timestamp()} [雷予報解除] 大気の不安定度が下がり警戒ラインを通過したため、スリープ動作の昇格を解除しました。")
                            send_notifications(
                                config,
                                f"🌤️ **[{pc_name}] 【落雷予兆警戒モード解除】**\n"
                                f"大気の不安定度（雷エネルギー）が警戒ラインを下回ったため、スリープ動作の自動昇格（ハイバネート化）を解除し、通常運用へ復帰しました。\n\n"
                                f"⚠️ ※CAPE数値はまだ完全には下がり切っていません。引き続き最新の雷情報や天候の急変にご注意ください。",
                                is_weather_alert=True,
                                weather_title="🌤️ 落雷予兆警戒モード解除 (CLEAR)"
                            )
                    else:
                        app_state.is_lightning_forecast_risk = False
                    
                    if is_thunder:
                        if not app_state.lightning_alert_active:
                            app_state.lightning_alert_active = True
                            hib_mode = get_auto_hibernate_mode(lightning_cfg)
                            should_auto_hibernate = (
                                hib_mode == "always" or 
                                (hib_mode == "state2_only" and state == 2)
                            )
                            
                            loc_info = f"\n📍 検知位置: {loc_desc}" if loc_desc else ""
                            clear_info = f"\n🌤️ **解除見込み:** {clear_time_info}" if clear_time_info else ""
                            
                            if should_auto_hibernate:
                                mode_reason = "always (常時自動)" if hib_mode == "always" else "state2_only (消灯/放置中自動)"
                                print(f"\n{get_timestamp()} [落雷自動退避] ⚡ {loc_desc or '端末周辺'}で大気超不安定（落雷警戒）が検出されたため、auto_hibernate設定 ({mode_reason}) に従い「休止状態（ハイバネート）」へ問答無用で移行します！({thunder_msg} | {clear_time_info})")
                                send_notifications(
                                    config,
                                    f"⚡ **[{pc_name}] 【落雷自動退避通知】**\n"
                                    f"登録地点の周辺で大気の状態が極めて不安定（落雷警戒）です！{loc_info}{clear_info}\n\n"
                                    f"⚡ `auto_hibernate: \"{hib_mode}\"` 設定に従い、PCおよびデータを雷サージから保護するため直ちに「休止状態（ハイバネート）」へ自動移行します。",
                                    is_weather_alert=True,
                                    weather_title="⚡️ 落雷警報アラート (大気超不安定 DANGER)"
                                )
                                time.sleep(3.0) # 通知送信完了待ち
                                go_to_sleep(hibernate=True)
                            else:
                                print(f"\n{get_timestamp()} [落雷警報] ⚡ {loc_desc or '端末周辺'}で大気超不安定（落雷警戒）が検出されました！({thunder_msg} | {clear_time_info})")
                                send_notifications(
                                    config,
                                    f"⚡ **[{pc_name}] 【落雷警報アラート】**\n"
                                    f"登録地点の周辺で大気の状態が極めて不安定（落雷が警戒されます）！{loc_info}{clear_info}\n\n"
                                    f"雷サージからPCおよびデータを保護するため、休止状態（ハイバネート）に移行しますか？\n"
                                    f"「1」または「h」と返信すると、直ちに休止状態（ハイバネート）を予約・実行します。（または /sleep hibernate）",
                                    is_weather_alert=True,
                                    weather_title="⚡️ 大気超不安定・落雷警戒アラート (WARNING)"
                                )
                    else:
                        if app_state.lightning_alert_active:
                            app_state.lightning_alert_active = False
                            print(f"\n{get_timestamp()} [落雷警報解除] 端末周辺の大気不安定・落雷警報が解除されました。")
                            send_notifications(
                                config,
                                f"🌤️ **[{pc_name}] 【落雷警報解除通知】**\n"
                                f"端末周辺の大気不安定・落雷警戒が解除されました。通常スリープ運用へ全自動復帰しました。",
                                is_weather_alert=True,
                                weather_title="🌤️ 落雷警報アラート解除 (CLEAR)"
                            )

            # 状態遷移 (State 変更) が発生した時だけ、通信統計データを初期化する
            if state != last_state:
                interval_speeds.clear()
                last_state = state

            # 常にネットワーク速度を更新しておく（正確な差分計測のため）
            speed = net_monitor.get_speed()
            
            # 設定を毎ループ再読み込み（稼働中に設定変更できるようにする）
            config = load_config()

            # ===== Parsec 疎通検知 ＆ 自動モニター点灯・画面維持 =====
            is_parsec_active, parsec_clients = parsec_monitor.poll(config)
            if is_parsec_active:
                if not was_parsec_active or state != 0:
                    clients_str = ", ".join(sorted(parsec_clients)) if parsec_clients else "client"
                    if state == 2:
                        turn_on_monitor()
                    restore_original_power_scheme()
                    state = 0
                    low_net_start_time = None
                    low_net_standby_start_time = None
                    is_retrying = False
                    retry_start_time = None
                    has_sent_10min_warning = False
                    extended_standby_limit = 0
                    app_state.force_power_mode = None
                    with app_state.state_lock:
                        app_state.telegram_extend_streak = 0
                    media_force_on_until = 0
                    app_state.current_media_force_until = 0.0
                    timed_port_first_active_time = None
                    timed_port_notified_expired = False
                    state2_mid_net_first_reset_time = None
                    state2_mid_net_notified_expired = False
                    print(f"\n{get_timestamp()} [Parsec連動] 🖥️ Parsec 接続検知 ({clients_str}) のためモニターを点灯し、通常状態 (State 0) を維持します。")
                last_wakeup_time = time.time()
                was_parsec_active = True
            elif was_parsec_active:
                was_parsec_active = False
                last_wakeup_time = time.time()
                print(f"\n{get_timestamp()} [Parsec連動] 🔌 Parsec 全クライアント切断を検知したため、通常の省電力・スリープ監視へ戻ります。")

            # グローバル通信ステータスの毎ループリアルタイム同期
            margin_kbs = config.get("dynamic_network_margin_kbs", 20.0)
            app_state.current_net_baseline_speed = net_monitor.get_baseline_speed()
            app_state.current_net_dynamic_limit = net_monitor.get_dynamic_threshold(margin_kbs)
            
            # ===== 大容量ダウンロード / 高通信完了通知判定 (download_completion_notification) =====
            dl_notify_cfg = config.get("download_completion_notification", {})
            if isinstance(dl_notify_cfg, dict) and dl_notify_cfg.get("enabled", False):
                high_limit = float(dl_notify_cfg.get("threshold_kbs", config.get("high_network_limit_kbs", 625.0)))
                min_dur_sec = float(dl_notify_cfg.get("min_duration_seconds", 600))
                trig_cond = str(dl_notify_cfg.get("trigger_condition", "state2_only")).lower()

                if speed >= high_limit:
                    if high_net_session_start_time is None:
                        high_net_session_start_time = time.monotonic()
                        high_net_session_max_speed = speed
                    else:
                        high_net_session_max_speed = max(high_net_session_max_speed, speed)
                    high_net_session_drop_start_time = None
                else:
                    if high_net_session_start_time is not None:
                        if high_net_session_drop_start_time is None:
                            high_net_session_drop_start_time = time.monotonic()
                        elif time.monotonic() - high_net_session_drop_start_time >= 10.0: # 10秒間の連続収束確認で完了判定
                            session_duration = high_net_session_drop_start_time - high_net_session_start_time
                            if session_duration >= min_dur_sec:
                                should_notify = (trig_cond != "state2_only") or (state == 2)
                                if should_notify:
                                    dur_min = int(session_duration // 60)
                                    dur_sec = int(session_duration % 60)
                                    max_mbps = (high_net_session_max_speed * 8.0) / 1024.0
                                    dl_msg = (
                                        f"📥 **[{pc_name}] 大容量通信 / ダウンロード完了**\n"
                                        f"·継続時間: {dur_min} 分 {dur_sec} 秒\n"
                                        f"·最高速度: {high_net_session_max_speed / 1024.0:.1f} MB/s ({max_mbps:.1f} Mbps)\n"
                                        f"·現在の状態: 高トラフィックが収束したため、放置スリープ監視へ復帰します。"
                                    )
                                    send_discord_notification(config.get("discord_webhook_url"), dl_msg)
                                    send_telegram_notification(config.get("telegram_bot_token"), config.get("telegram_chat_id"), dl_msg)
                                    print(f"\n{get_timestamp()} [通知] 大容量ダウンロード/高トラフィック完了通知を送信しました (継続: {dur_min}分{dur_sec}秒)")
                            high_net_session_start_time = None
                            high_net_session_max_speed = 0.0
                            high_net_session_drop_start_time = None
            
            # 物理的な無操作時間（キーボード・マウス）を取得
            physical_idle = get_idle_duration()
            current_time = time.time()
            physical_active_time = current_time - physical_idle

            # ===== 【機能】アクティブウィンドウのメディアファイルおよび登録タイトル検知 =====
            current_title = get_active_window_title()
            has_media = any(ext in current_title for ext in media_extensions)
            
            # config.json に登録された点灯延長対象タイトルのキーワード判定
            keep_awake_kw = config.get("keep_awake_window_titles", [])
            has_custom_kw = False
            custom_duration = 600.0 # デフォルト10分 (600秒)
            matched_key = ""
            
            for item in keep_awake_kw:
                if not item:
                    continue
                item_str = str(item).strip()
                if ":" in item_str:
                    parts = item_str.split(":", 1)
                    kw = parts[0].strip().lower()
                    try:
                        duration = float(parts[1].strip()) * 60.0
                    except ValueError:
                        duration = 600.0
                else:
                    kw = item_str.lower()
                    duration = 600.0
                
                if kw and kw in current_title:
                    has_custom_kw = True
                    custom_duration = duration
                    matched_key = kw
                    break # 最初に一致したものの設定を適用

            if has_media and not matched_key:
                # メディア拡張子でマッチした場合
                matched_key = "media_extension"

            if has_media or has_custom_kw:
                # ユーザーが一度消化した登録条件（キーワード/タイトル）に含まれておらず、かつ前回の検知から変わった瞬間にのみタイマーを設定
                is_expired = (matched_key in media_expired_titles) or (current_title in media_expired_titles)
                if current_title != last_detected_media_title and not is_expired:
                    last_detected_media_title = current_title
                    last_detected_media_key = matched_key
                    # 指定された延長時間（秒）をセット
                    target_duration = 600.0 if has_media else custom_duration
                    media_force_on_until = time.time() + target_duration
                    app_state.current_media_force_until = media_force_on_until
                    key_label = f" (キー: {matched_key})" if matched_key else ""
                    print(f"\n{get_timestamp()} [登録条件検知] 強制点灯対象{key_label}（...{current_title[-40:]}）のオープンを検知しました。{int(target_duration // 60)}分間 ({int(target_duration)}秒) の強制点灯モードに入ります。")
            elif media_force_on_until == 0:
                # 強制点灯モード中でない時のみ前回のタイトル記憶をクリア
                last_detected_media_title = ""

            # ===== 高速消灯・サーバモードにおける直接遷移判定 =====
            mode_val = get_server_mode_type(config)
            is_server_active = False
            if mode_val == "always":
                is_server_active = True
            elif mode_val == "desktop":
                is_server_active = is_desktop_active()

            # desktopモードの場合は、デスクトップ表示（アクティブウィンドウなし）を検知した瞬間に
            # 無操作時間の経過を待たずに、直接通信監視状態（State 1）へ移行してカウントを開始する
            if state == 0 and mode_val == "desktop" and is_desktop_active() and not is_parsec_active:
                state = 1
                low_net_start_time = time.monotonic()
                print(f"\n{get_timestamp()} [状態遷移] デスクトップ表示（サーバモード）を検知したため、直接「通信監視状態（State 1）」から開始します。")

            # ===== 各状態における動的しきい値の設定 =====
            if is_server_active:
                limit_sec = 30
                net_check_duration = 30
                raw_standby_limit = config.get("server_mode_standby_delay_seconds", 600) # 設定値から動的取得
            else:
                limit_sec = config['idle_limit_seconds']
                net_check_duration = config['network_check_duration_seconds']
                raw_standby_limit = config.get("standby_after_monitor_off_seconds", 0)

            # 雷警戒・雷予報モード中の State 2 スリープ遅延個別自動適用 (extended_standby_on_alert)
            ext_alert_cfg = config.get("lightning_protection", {}).get("extended_standby_on_alert", {})
            if isinstance(ext_alert_cfg, dict) and ext_alert_cfg.get("enabled", True):
                if app_state.is_lightning_forecast_risk or app_state.lightning_alert_active:
                    raw_standby_limit = ext_alert_cfg.get("standby_seconds", 1200)

            # 一時的な延長がセットされている場合は、それを最優先する
            if extended_standby_limit > 0:
                app_state.standby_limit = extended_standby_limit
            else:
                app_state.standby_limit = raw_standby_limit

            # ===== 【メディア強制点灯モード処理】 =====
            is_media_forced = (time.time() < media_force_on_until and media_force_on_until > 0)
            if is_media_forced:
                # 対象ウィンドウが閉じられた（非アクティブ状態が連続 5 秒継続）かを判定
                if not (has_media or has_custom_kw):
                    if media_title_absent_start_time is None:
                        media_title_absent_start_time = time.time()
                    elif time.time() - media_title_absent_start_time >= 5.0: # 一時的切り替えではない本物のクローズ
                        print(f"\n{get_timestamp()} [状態遷移] 対象ウィンドウが閉じられた（5秒間不在）ため、強制点灯モードを即座にキャンセルして通常監視（State 0）へ復帰します。")
                        media_force_on_until = 0
                        app_state.current_media_force_until = 0.0
                        last_detected_media_title = ""
                        last_detected_media_key = ""
                        media_title_absent_start_time = None
                        state = 0
                        last_wakeup_time = time.time()
                        net_monitor.get_speed()
                        continue
                else:
                    media_title_absent_start_time = None # 対象タイトルが存在している間はクローズタイマーをリセット

                # 強制点灯中は監視タイマーの基点を現在にし続ける
                last_wakeup_time = time.time()
                app_state.current_state_num = 0
                app_state.current_idle_sec = 0.0
                app_state.current_net_speed = speed
                app_state.current_net_median_speed = speed
                app_state.current_net_max_speed = speed
                app_state.current_low_net_sec = 0.0
                app_state.current_media_force_until = media_force_on_until
                app_state.current_status_reason = "🎬 メディア/登録タイトル再生中"
                
                # GPUステータスの更新
                gpu_limit = config.get("gpu_limit_percent", 0)
                gpu_procs = config.get("gpu_protect_processes", [])
                gpu_min_vram_mb = config.get("gpu_protect_min_vram_mb", 500)
                gpu_util, gpu_protect_active = get_gpu_status(gpu_procs, min_vram_mb=gpu_min_vram_mb)
                app_state.current_gpu_util = gpu_util
                
                mode_status = f" | 予約: {app_state.force_power_mode.upper() if app_state.force_power_mode else 'なし'}"
                print(f"\r{get_timestamp()} [メディア強制点灯中] 残り時間: {int(media_force_on_until - current_time)}秒 | 通信: {speed:.1f} KB/s{mode_status}  ", end="", flush=True)
                continue
            elif media_force_on_until > 0:
                # ちょうど指定時間が満了した瞬間
                if last_detected_media_title:
                    media_expired_titles.add(last_detected_media_title)
                if last_detected_media_key:
                    media_expired_titles.add(last_detected_media_key)
                tag_label = last_detected_media_key if last_detected_media_key else (last_detected_media_title[-30:] if last_detected_media_title else "")
                print(f"\n{get_timestamp()} [ガード記録] 登録条件（{tag_label}）の強制点灯を消化したため、操作復帰まで連続再反応を防止ガードします。")
                media_force_on_until = 0 # タイマーをクリア
                app_state.current_media_force_until = 0.0
                last_detected_media_title = ""
                last_detected_media_key = ""
                state = 1 # 直接「通信監視状態 (State 1)」へ遷移！
                low_net_start_time = time.monotonic() # 通信量の監視を開始
                # 無操作時間はすでに満了しているものとして偽装（ダミー時刻セット）
                last_wakeup_time = time.time() - config['idle_limit_seconds']
                print(f"\n{get_timestamp()} [状態遷移] メディア強制点灯時間が終了しました。放置の可能性があるため、通信監視状態（State 1）へダイレクト移行します。")
                continue
            else:
                app_state.current_media_force_until = 0.0

            # 物理入力(KB/マウス/コントローラー)の時刻と、モニター復帰時刻の最も新しいものを最終アクティブ時間とする
            effective_active_time = max(physical_active_time, last_wakeup_time, last_controller_input_time)
            idle_sec = current_time - effective_active_time
            
            # 現在の低通信継続時間の計算および State 内での継続的な通信速度統計（中央値・最高）の集計
            if state in (1, 2) and ((state == 1 and low_net_start_time is not None) or (state == 2 and low_net_standby_start_time is not None)):
                interval_speeds.append(speed)
                median_sp = calculate_median(interval_speeds)
                max_sp = max(interval_speeds) if interval_speeds else speed
                
                if state == 1:
                    app_state.current_low_net_sec = time.monotonic() - low_net_start_time
                else:
                    app_state.current_low_net_sec = time.monotonic() - low_net_standby_start_time
            else:
                median_sp = speed
                max_sp = speed
                app_state.current_low_net_sec = 0.0

            app_state.current_net_median_speed = median_sp
            app_state.current_net_max_speed = max_sp

            # GPUステータスおよびWASAPIオーディオセッション測定
            gpu_limit = config.get("gpu_limit_percent", 0)
            gpu_procs = config.get("gpu_protect_processes", [])
            gpu_min_vram_mb = config.get("gpu_protect_min_vram_mb", 500)
            gpu_util, gpu_protect_active = get_gpu_status(gpu_procs, min_vram_mb=gpu_min_vram_mb)
            app_state.current_gpu_util = gpu_util
            
            # CPU使用率測定 (psutil)
            try:
                current_cpu_util = psutil.cpu_percent(interval=None)
            except Exception:
                current_cpu_util = 0.0

            # WASAPI オーディオセッション・Windows Update 適用プロセスは State 2 (消灯中) のみ監視して無駄な呼び出しを省く
            if state == 2:
                is_audio_active = is_audio_session_active()
                is_win_update_active, win_update_procs = check_windows_update_active(config)
            else:
                is_audio_active = False
                is_win_update_active, win_update_procs = False, []

            # 判定状態(current_status_reason)の動的算出（Telegram/コンソール共通）
            is_gpu_busy_with_python = (gpu_limit > 0 and gpu_util >= gpu_limit and gpu_protect_active)
            high_net_limit = config.get("high_network_limit_kbs", 625.0)
            normal_net_limit = net_monitor.get_dynamic_threshold(config.get("dynamic_network_margin_kbs", 20.0))

            # ===== AI生成・処理完了通知判定 (ai_completion_notification) =====
            ai_notify_cfg = config.get("ai_completion_notification", {})
            if isinstance(ai_notify_cfg, dict) and ai_notify_cfg.get("enabled", False):
                min_ai_dur = float(ai_notify_cfg.get("min_duration_seconds", 30))
                ai_trig_cond = str(ai_notify_cfg.get("trigger_condition", "always")).lower()
                use_toast = ai_notify_cfg.get("desktop_toast", True)
                ai_debounce = float(ai_notify_cfg.get("debounce_seconds", 15.0)) # ステップ間の誤通知防止デバウンス (初期値15秒)

                if is_gpu_busy_with_python:
                    if ai_session_start_time is None:
                        ai_session_start_time = time.monotonic()
                        ai_session_max_gpu = gpu_util
                    else:
                        ai_session_max_gpu = max(ai_session_max_gpu, gpu_util)
                    ai_session_drop_start_time = None
                else:
                    if ai_session_start_time is not None:
                        if ai_session_drop_start_time is None:
                            ai_session_drop_start_time = time.monotonic()
                        elif time.monotonic() - ai_session_drop_start_time >= ai_debounce: # 設定秒数の連続判定解除で完了確定
                            session_dur = ai_session_drop_start_time - ai_session_start_time
                            if session_dur >= min_ai_dur:
                                should_ai_notify = (ai_trig_cond != "state2_only") or (state == 2)
                                if should_ai_notify:
                                    dur_min = int(session_dur // 60)
                                    dur_sec = int(session_dur % 60)
                                    dur_str = f"{dur_min} 分 {dur_sec} 秒" if dur_min > 0 else f"{dur_sec} 秒"
                                    ai_msg = (
                                        f"🤖 **[{pc_name}] AI生成・処理完了**\n"
                                        f"·処理時間: {dur_str}\n"
                                        f"·最高GPU負荷: {int(ai_session_max_gpu)} %\n"
                                        f"·現在の状態: AI処理が完了したため、通常監視へ復帰します。"
                                    )
                                    send_discord_notification(config.get("discord_webhook_url"), ai_msg)
                                    send_telegram_notification(config.get("telegram_bot_token"), config.get("telegram_chat_id"), ai_msg)
                                    if use_toast:
                                        send_windows_desktop_notification(f"🤖 {pc_name} - AI処理完了", f"AI生成・処理が完了しました (処理時間: {dur_str} / 最高GPU: {int(ai_session_max_gpu)}%)")
                                    print(f"\n{get_timestamp()} [通知] AI生成・処理完了通知を送信しました (所要時間: {dur_str})")
                            ai_session_start_time = None
                            ai_session_max_gpu = 0.0
                            ai_session_drop_start_time = None

            # ゲームGPU判定の閾値（GPU使用率30%以上を「ゲーム等のGPU使用放置」とみなす）
            game_gpu_threshold = config.get("game_gpu_threshold_percent", 30)

            # ===== 【電源プロファイル昇格制御: 優先判定ピラミッド (CPU高負荷 / AI利用 > ゲーム中)】 =====
            p_cfg = config.get("power_plan_control", {})
            is_cpu_heavy = False
            
            if p_cfg.get("enabled", False):
                # 1. CPU高負荷判定 (アプローチ A)
                cpu_thresh = p_cfg.get("cpu_heavy_threshold_percent", 80)
                cpu_dur_limit = p_cfg.get("cpu_heavy_duration_seconds", 5)
                
                if p_cfg.get("high_performance_on_cpu", False):
                    if current_cpu_util >= cpu_thresh:
                        if cpu_heavy_start_time is None:
                            cpu_heavy_start_time = time.monotonic()
                        elif time.monotonic() - cpu_heavy_start_time >= cpu_dur_limit:
                            is_cpu_heavy = True
                    else:
                        cpu_heavy_start_time = None
                else:
                    cpu_heavy_start_time = None

                is_ai_active = p_cfg.get("high_performance_on_ai", False) and is_gpu_busy_with_python
                is_game_active = (state == 0) and p_cfg.get("ultimate_on_game", False) and (gpu_util >= game_gpu_threshold and not gpu_protect_active)

                # 🥇 第 1 優先: CPU高負荷 (アプローチ A) または AI利用中
                if is_cpu_heavy or is_ai_active:
                    game_gpu_idle_start_time = None
                    if is_ai_active:
                        ai_gpu_idle_start_time = None
                    if not app_state.is_ai_plan_applied and not app_state.is_cpu_plan_applied:
                        high_guid = get_power_scheme_by_keyword("高パフォーマンス")
                        if high_guid and set_power_scheme(high_guid):
                            if is_cpu_heavy:
                                app_state.is_cpu_plan_applied = True
                                app_state.is_ai_plan_applied = False
                                tag = f"CPU高負荷 (CPU: {current_cpu_util:.1f}% {cpu_dur_limit}秒継続)"
                            else:
                                app_state.is_ai_plan_applied = True
                                app_state.is_cpu_plan_applied = False
                                tag = f"AI利用 (Python GPU: {gpu_util}%)"
                            app_state.is_power_saver_applied = False
                            app_state.is_ultimate_plan_applied = False
                            print(f"\n{get_timestamp()} [電源プロファイル昇格] {tag} を検知したため、「高パフォーマンス」へ自動切り替えました。")

                # 🥈 第 2 優先: ゲーム中判定 (GPU 30%以上)
                elif is_game_active:
                    ai_gpu_idle_start_time = None
                    cpu_heavy_start_time = None
                    if not app_state.is_ultimate_plan_applied:
                        ult_guid = get_power_scheme_by_keyword("究極") or get_power_scheme_by_keyword("高パフォーマンス")
                        if ult_guid and set_power_scheme(ult_guid):
                            app_state.is_ultimate_plan_applied = True
                            app_state.is_power_saver_applied = False
                            app_state.is_ai_plan_applied = False
                            app_state.is_cpu_plan_applied = False
                            print(f"\n{get_timestamp()} [電源プロファイル昇格] ゲーム稼働 (GPU: {gpu_util}%) を検知したため、「究極のパフォーマンス」へ自動切り替えました。")

                # 🥉 復帰判定 (ヒステリシス考慮)
                else:
                    if app_state.is_cpu_plan_applied:
                        if cpu_heavy_start_time is None:
                            cpu_heavy_start_time = time.monotonic()
                        elif time.monotonic() - cpu_heavy_start_time >= 5.0:
                            restore_original_power_scheme()
                            cpu_heavy_start_time = None
                    elif app_state.is_ai_plan_applied:
                        ai_cooldown = float(p_cfg.get("ai_plan_cooldown_seconds", 180.0))
                        if ai_gpu_idle_start_time is None:
                            ai_gpu_idle_start_time = time.monotonic()
                        elif time.monotonic() - ai_gpu_idle_start_time >= ai_cooldown:
                            restore_original_power_scheme()
                            ai_gpu_idle_start_time = None
                    elif app_state.is_ultimate_plan_applied:
                        if game_gpu_idle_start_time is None:
                            game_gpu_idle_start_time = time.monotonic()
                        elif time.monotonic() - game_gpu_idle_start_time >= 5.0:
                            restore_original_power_scheme()
                            game_gpu_idle_start_time = None

            if is_parsec_active:
                app_state.current_status_reason = "🖥️ Parsec接続中 (画面点灯維持)"
            elif is_win_update_active:
                app_state.current_status_reason = f"🔄 Windows Update 稼働中 ({', '.join(win_update_procs)})"
            elif is_cpu_heavy:
                app_state.current_status_reason = f"🏗️ CPU高負荷処理中 (CPU: {current_cpu_util:.1f}%)"
            elif is_gpu_busy_with_python:
                app_state.current_status_reason = f"🤖 AI利用中 (Python GPU: {gpu_util}%)"
            elif is_audio_active and state == 2:
                app_state.current_status_reason = "🎙️ 通話/音声ストリーム検知中 (スリープ保護)"
            elif speed >= high_net_limit:
                app_state.current_status_reason = f"📡 ゲーム配信中 (高トラフィック: {speed:.1f} KB/s)"
            elif state == 2 and speed > normal_net_limit:
                app_state.current_status_reason = f"🔄 パルス通信検知 ({speed:.1f} KB/s)"
            elif state == 2:
                if gpu_util >= game_gpu_threshold:
                    app_state.current_status_reason = "🎮 ゲーム放置中 (スリープ待機)"
                else:
                    app_state.current_status_reason = "💤 放置中 (スリープ待機)"
            elif state == 1:
                app_state.current_status_reason = "🔍 通信監視中 (低通信待機)"
            else:
                app_state.current_status_reason = "💻 通常稼働中"

            # グローバルステータスの更新
            app_state.current_state_num = state
            app_state.current_idle_sec = idle_sec
            app_state.current_net_speed = speed
            
            # 【共通の割り込み処理】長時間の無操作で強制モニターオフにする判定 (Parsec接続中は無効)
            force_off_limit = config.get("force_monitor_off_idle_seconds", 0)
            if state != 2 and force_off_limit > 0 and idle_sec >= force_off_limit and not is_parsec_active:
                print(f"\n{get_timestamp()} [実行] 長時間の無操作 ({idle_sec:.1f} 秒) を検知したため、通信状態を問わずモニターをオフにします。")
                turn_off_monitor()
                time.sleep(1.0) # 消灯時のシステムラグやマウスの微振動をやり過ごす
                state = 2
                last_mouse_x, last_mouse_y = get_mouse_position()
                low_net_standby_start_time = None
                state2_mid_net_first_reset_time = None
                state2_mid_net_notified_expired = False
                continue
            
            if state == 0:
                # 【通常状態】
                desktop_status = " (Parsec接続中)" if is_parsec_active else (" (サーバモード)" if is_server_active else "")
                mode_status = f" | 予約: {app_state.force_power_mode.upper() if app_state.force_power_mode else 'なし'}"
                print(f"\r{get_timestamp()} [稼働中] 無操作時間: {idle_sec:.1f}/{limit_sec}秒{desktop_status} | 通信速度: {speed:.1f} KB/s{mode_status}  ", end="", flush=True)
                
                # ===== 【電源プロファイル昇格制御: 優先判定ピラミッドにより一元管理】 =====
                pass

                # 操作がない時間がしきい値を超えたら、通信監視状態に遷移
                if idle_sec >= limit_sec and not is_parsec_active:
                    state = 1
                    low_net_start_time = None
                    print(f"\n{get_timestamp()} [状態遷移] 無操作時間（{limit_sec}秒）を超えました。ネットワーク通信量の監視を開始します。")

            elif state == 1:
                # 【通信監視状態】
                # スリープ復帰直後の猶予期間中か判定
                is_grace_period = (time.time() < wakeup_grace_until)
                
                if is_grace_period:
                    # 猶予期間中：ユーザーが本当に手でマウスを動かしたかを追跡
                    curr_x, curr_y = get_mouse_position()
                    dx = abs(curr_x - wakeup_mouse_x)
                    dy = abs(curr_y - wakeup_mouse_y)
                    limit_px = config.get("wakeup_mouse_distance_px", 100)
                    
                    if dx >= limit_px or dy >= limit_px:
                        # 猶予期間中に「100px以上の本物の移動」を一度でも検知したらフラグON
                        user_active_during_grace = True
                        
                    print(f"\r{get_timestamp()} [復帰猶予中] 残り猶予: {int(wakeup_grace_until - time.time())}秒 | 操作検知: {'あり' if user_active_during_grace else 'なし'}  ", end="", flush=True)
                else:
                    # 猶予期間が終了した瞬間（または通常の遷移フェーズ）の分岐処理
                    if wakeup_grace_until > 0:
                        wakeup_grace_until = 0 # 1回だけ判定を実行するためにクリア
                        
                        # 判定基準:
                        # (a) 20秒の猶予期間内に、一度でも100px以上の意図的なマウス移動があったか
                        # (b) または、猶予終了時の直近の無操作時間がしきい値（デフォルト5秒）未満であるか
                        threshold_sec = config.get("wakeup_active_threshold_seconds", 5)
                        is_real_user_active = user_active_during_grace or (idle_sec < threshold_sec)
                        
                        if is_real_user_active:
                            print(f"\n{get_timestamp()} [状態遷移] 復帰猶予中に本物の操作を検知したため、通常監視（State 0）へ移行します。")
                            state = 0
                            media_expired_titles.clear()
                            last_wakeup_time = time.time()
                            net_monitor.get_speed()
                            # ユーザーが明示的に操作したため、一時予約は解除する
                            app_state.force_power_mode = None
                            extended_standby_limit = 0 # 復帰時は一時延長を解除
                            with app_state.state_lock:
                                app_state.telegram_extend_streak = 0
                            continue
                        else:
                            print(f"\n{get_timestamp()} [状態遷移] 復帰猶予中に操作ノイズ以外は検知されなかったため、モニターを消灯して消灯状態（State 2）へ移行します。")
                            turn_off_monitor()
                            time.sleep(1.0)
                            state = 2
                            last_mouse_x, last_mouse_y = get_mouse_position()
                            low_net_standby_start_time = None
                            state2_mid_net_first_reset_time = None
                            state2_mid_net_notified_expired = False
                            continue

                    # 通常のState 1：監視中にユーザーが操作を再開したら通常状態に戻る
                    if idle_sec < limit_sec:
                        state = 0
                        media_expired_titles.clear()
                        low_net_start_time = None
                        print(f"\n{get_timestamp()} [状態遷移] 操作を検知したため、通常監視に戻ります。")
                        extended_standby_limit = 0 # 復帰時は一時延長を解除
                        with app_state.state_lock:
                            app_state.telegram_extend_streak = 0
                        continue
                
                # ファイルダウンロード中であるかチェック
                is_downloading = is_downloading_active(downloads_dir)
                
                # ===== 【State 1 通信判定: 2段構え設計】 =====
                # 消灯前(State 1)は未登録動画の視聴を暗くさせないため、固定しきい値(network_limit_kbs) ＋ 移動中央値(Median) で通信を捕捉
                state1_net_limit = float(config.get("network_limit_kbs", 30.0))
                margin_kbs = float(config.get("dynamic_network_margin_kbs", 30.0))
                base_sp = net_monitor.get_baseline_speed()
                dynamic_net_limit = net_monitor.get_dynamic_threshold(margin_kbs)
                median_sp = net_monitor.get_median_speed()
                app_state.current_net_baseline_speed = base_sp
                app_state.current_net_dynamic_limit = dynamic_net_limit
                
                # 移動中央値(Median)が固定しきい値以下、または「ブラウザがファイルダウンロード中」の場合
                if median_sp <= state1_net_limit or is_downloading:
                    if low_net_start_time is None:
                        low_net_start_time = time.monotonic()
                    
                    elapsed_low_net = time.monotonic() - low_net_start_time
                    dl_status = " (ダウンロード検出中)" if is_downloading else ""
                    rem_sec_off = max(0, int(net_check_duration - elapsed_low_net))
                    rem_off_str = f"{rem_sec_off // 60}分{rem_sec_off % 60}秒" if rem_sec_off >= 60 else f"{rem_sec_off}秒"
                    print(f"\r{get_timestamp()} [通信監視中] 🌙 消灯まで残り {rem_off_str} | 中央通信: {median_sp:.1f} KB/s (判定上限: {state1_net_limit:.1f} KB/s){dl_status}  ", end="", flush=True)
                    
                    # 低通信の状態が指定時間続いたらモニター消灯
                    if elapsed_low_net >= net_check_duration:
                        print(f"\n{get_timestamp()} [実行] モニターをオフにします。")
                        turn_off_monitor()
                        time.sleep(1.0) # 消灯時のシステムラグやマウスの微振動をやり過ごす
                        state = 2
                        last_mouse_x, last_mouse_y = get_mouse_position()
                        low_net_standby_start_time = None # スタンバイ監視用タイマーを初期化
                        state2_mid_net_first_reset_time = None
                        state2_mid_net_notified_expired = False
                else:
                    # 通信量がしきい値を超えたら計測タイマーをリセット（動画バッファ通信等による点灯維持）
                    if low_net_start_time is not None:
                        print(f"\n{get_timestamp()} [情報] 通信量上昇（中央値 {median_sp:.1f} > 上限 {state1_net_limit:.1f} KB/s）を検知したため消灯タイマーをリセットし点灯維持します。")
                    low_net_start_time = None
                    print(f"\r{get_timestamp()} [通信監視中] 動画/通信検知中... | 中央通信: {median_sp:.1f} KB/s (判定上限: {state1_net_limit:.1f} KB/s)  ", end="", flush=True)

            elif state == 2:
                # 【消灯状態】
                # 1. マウスが大きく動かされたか（指定ピクセル以上）だけで復帰判定を行う（キー入力やクリックは除外）
                curr_x, curr_y = get_mouse_position()
                dx = abs(curr_x - last_mouse_x)
                dy = abs(curr_y - last_mouse_y)
                limit_px = config.get("wakeup_mouse_distance_px", 100)
                
                if dx >= limit_px or dy >= limit_px:
                    print(f"\n{get_timestamp()} [復帰] マウスの移動を検知しました。状態遷移（State 0）を行います。")
                    state = 0
                    media_expired_titles.clear() # 操作復帰によりメディア消化ガードを解除
                    restore_original_power_scheme() # 操作復帰時に元の電源プランへ安全に自動復元
                    last_wakeup_time = time.time() # 復帰した瞬間を基準時として記録
                    net_monitor.get_speed() # 復帰待ちの間の通信量をリセット
                    is_retrying = False # 操作復帰時にリトライフラグをクリア
                    retry_start_time = None
                    has_sent_10min_warning = False
                    app_state.force_power_mode = None # 操作復帰時は手動予約をクリアする
                    extended_standby_limit = 0 # 復帰時は一時延長を解除
                    with app_state.state_lock:
                        app_state.telegram_extend_streak = 0
                    timed_port_first_active_time = None
                    timed_port_notified_expired = False
                    state2_mid_net_first_reset_time = None
                    state2_mid_net_notified_expired = False
                    continue

                # 2. スタンバイ判定のためのネットワーク監視、GPU監視、ゲームサーバー保護およびオーディオセッション監視
                if app_state.standby_limit > 0:
                    gs_cfg = config.get("game_server_protection", {})
                    gs_enabled = isinstance(gs_cfg, dict) and gs_cfg.get("enabled", False)
                    gs_port_input = gs_cfg.get("ports", gs_cfg.get("port", 8211)) if isinstance(gs_cfg, dict) else 8211

                    tp_cfg = config.get("timed_port_protection", {})
                    tp_enabled = isinstance(tp_cfg, dict) and tp_cfg.get("enabled", False)
                    tp_ports = tp_cfg.get("ports", [993, 995]) if tp_enabled else []
                    tp_max_sec = float(tp_cfg.get("max_duration_seconds", 600))

                    # State 2 でソケットテーブル走査が必要な場合は 1 回だけ取得して使い回す
                    _shared_conns = None
                    if gs_enabled or (tp_enabled and tp_ports):
                        try:
                            _shared_conns = psutil.net_connections(kind='all')
                        except Exception:
                            _shared_conns = None

                    has_game_player, p_count, p_ports_str = check_game_server_port(gs_port_input, conns=_shared_conns) if gs_enabled else (False, 0, "")

                    # WSL SSH 保護 (Windows の TCP テーブルに WSL 接続は現れないため、ディストロ内の ss で判定)
                    wsl_cfg = config.get("wsl_ssh_protection", {})
                    wsl_enabled = isinstance(wsl_cfg, dict) and wsl_cfg.get("enabled", False)
                    has_wsl_ssh, wsl_ssh_count = check_wsl_ssh_active(wsl_cfg) if wsl_enabled else (False, 0)

                    # WSL GPU 保護 (WSL 内の GPU 稼働は Windows 側のプロセス別 VRAM で裏取りできないため、ディストロ内の nvidia-smi 総量で判定)
                    wsl_gpu_cfg = config.get("wsl_gpu_protection", {})
                    wsl_gpu_enabled = isinstance(wsl_gpu_cfg, dict) and wsl_gpu_cfg.get("enabled", False)
                    has_wsl_gpu, wsl_gpu_used_mb, wsl_gpu_util = check_wsl_gpu_active(wsl_gpu_cfg) if wsl_gpu_enabled else (False, 0, 0)

                    if (gs_enabled and has_game_player) or (wsl_enabled and has_wsl_ssh) or (wsl_gpu_enabled and has_wsl_gpu):
                        last_game_server_active_time = time.monotonic()
                        if has_game_player:
                            last_protection_source = "game"
                        elif has_wsl_ssh:
                            last_protection_source = "wsl"
                        else:
                            last_protection_source = "wsl_gpu"

                    is_gs_latched = (gs_enabled and has_game_player) or (wsl_enabled and has_wsl_ssh) or (wsl_gpu_enabled and has_wsl_gpu) or \
                        ((gs_enabled or wsl_enabled or wsl_gpu_enabled) and (time.monotonic() - last_game_server_active_time < 60.0))

                    margin_kbs = config.get("dynamic_network_margin_kbs", 20.0)
                    base_sp = net_monitor.get_baseline_speed()
                    dynamic_net_limit = net_monitor.get_dynamic_threshold(margin_kbs)
                    median_sp = net_monitor.get_median_speed()
                    
                    # 時限ポート保護判定 (timed_port_protection: 例 993, 995 メール吸い上げ等)
                    has_tp_conn = False
                    tp_ports_str = ""
                    if tp_enabled and tp_ports:
                        has_tp_conn, tp_count, tp_ports_str = check_remote_ports_active(tp_ports, conns=_shared_conns)

                    is_timed_port_expired = False
                    if tp_enabled and has_tp_conn:
                        if timed_port_first_active_time is None:
                            timed_port_first_active_time = time.monotonic()
                        elapsed_tp = time.monotonic() - timed_port_first_active_time
                        if elapsed_tp >= tp_max_sec:
                            is_timed_port_expired = True
                    else:
                        timed_port_first_active_time = None
                        timed_port_notified_expired = False

                    # 【入口フィルター & 最終フィルター】
                    # 1. 瞬間速度 speed 自体が指定秒数(初期値15秒)連続で動的上限を超えた時のみリセット（移動中央値の残像リセットを廃止）
                    # 2. high_net_limit 未満の一般中速通信のみで state2_mid_net_max_grace_seconds(初期値20分)以上引き止められた場合はスリープへ進める
                    _net_reset_dur = float(config.get("state2_net_reset_duration_seconds", 15))
                    _mid_net_grace = float(config.get("state2_mid_net_max_grace_seconds", 1200))
                    _f_res = evaluate_state2_network_filter(
                        speed=speed,
                        dynamic_net_limit=dynamic_net_limit,
                        high_net_limit=high_net_limit,
                        now_mono=time.monotonic(),
                        high_net_continue_start_time=high_net_continue_start_time,
                        mid_net_first_reset_time=state2_mid_net_first_reset_time,
                        has_tp_conn=has_tp_conn,
                        net_reset_duration_sec=_net_reset_dur,
                        mid_net_max_grace_sec=_mid_net_grace,
                    )
                    is_net_busy = _f_res["is_net_busy"]
                    high_net_continue_start_time = _f_res["high_net_continue_start_time"]
                    state2_mid_net_first_reset_time = _f_res["mid_net_first_reset_time"]
                    
                    # 消灯中に「ゲームサーバープレイヤー接続」「連続持続通信」または「WASAPI オーディオストリーム（通話等）」を検知した場合
                    if is_gs_latched or is_net_busy or is_audio_active:
                        if is_gs_latched:
                            # 保護セッション接続中：スリープ絶対無効化・タイマー即時リセット
                            if low_net_standby_start_time is not None:
                                if last_protection_source == "wsl" and not has_game_player:
                                    print(f"\n{get_timestamp()} [タイマーリセット] 🐧 WSL SSHセッション (接続数 {max(1, wsl_ssh_count)}) を検知したためスリープを絶対無効化・タイマーリセットしました。")
                                elif last_protection_source == "wsl_gpu" and not has_game_player:
                                    print(f"\n{get_timestamp()} [タイマーリセット] 🐧 WSL GPU稼働 (VRAM {wsl_gpu_used_mb}MB / 使用率 {wsl_gpu_util}%) を検知したためスリープを絶対無効化・タイマーリセットしました。")
                                else:
                                    p_disp_count = max(1, p_count)
                                    print(f"\n{get_timestamp()} [タイマーリセット] 🎮 ゲームサーバー接続中 (ポート: {p_ports_str} / 接続数 {p_disp_count}) を検知したためスリープを絶対無効化・タイマーリセットしました。")
                            low_net_standby_start_time = time.monotonic()
                            restore_original_power_scheme()
                            high_net_continue_start_time = None
                        elif is_audio_active:
                            # 通話/音声発生時は即時スリープタイマーリセット
                            if low_net_standby_start_time is not None:
                                print(f"\n{get_timestamp()} [タイマーリセット] 🎙️ 通話/音声ストリームを検知したためスリープタイマーをリセットしました。")
                            low_net_standby_start_time = time.monotonic()
                            restore_original_power_scheme()
                            high_net_continue_start_time = None
                        elif _f_res["should_reset_timer"]:
                            # 【時限ポート単独通信 ＆ 猶予満了判定】
                            # 条件: 時限ポート接続中 かつ 10分満了 かつ 高トラフィック(Steam等の別DL)ではない単独通信
                            is_timed_port_solo_expired = has_tp_conn and is_timed_port_expired and (speed < high_net_limit)
                            
                            if is_timed_port_solo_expired:
                                # メール吸い上げ単独の満了なので、スリープタイマーをリセットせずスリープ待機へ進める！
                                if not timed_port_notified_expired:
                                    print(f"\n{get_timestamp()} [時限猶予満了] ⏱️ 時限タスク単独通信 (ポート: {tp_ports_str}) の最大猶予時間 ({int(tp_max_sec)}秒) に達しました。単独処理のためスリープ待機へ移行します。")
                                    timed_port_notified_expired = True
                            else:
                                # 他の通信がある場合（高トラフィック >= high_net_limit）や、時限満了前・中速上限内はタイマーリセット
                                if low_net_standby_start_time is not None:
                                    if speed >= high_net_limit and is_timed_port_expired:
                                        print(f"\n{get_timestamp()} [タイマーリセット] 📡 高トラフィック ({speed:.1f} KB/s >= {high_net_limit:.1f} KB/s) を検知したため、別通信を最優先してスリープタイマーをリセットしました。")
                                    elif has_tp_conn and not is_timed_port_expired:
                                        rem_tp = max(0, int(tp_max_sec - (time.monotonic() - timed_port_first_active_time)))
                                        rem_tp_str = f"{rem_tp // 60}分{rem_tp % 60}秒" if rem_tp >= 60 else f"{rem_tp}秒"
                                        print(f"\n{get_timestamp()} [タイマーリセット] 📥 時限タスク通信 (ポート: {tp_ports_str} / 残り猶予: {rem_tp_str}) を検知したためスリープタイマーをリセットしました。")
                                    else:
                                        print(f"\n{get_timestamp()} [タイマーリセット] 🔄 連続持続通信 ({speed:.1f} > 上限 {dynamic_net_limit:.1f} KB/s [ベース{base_sp:.1f}+マージン{margin_kbs:.1f}]) を {int(_net_reset_dur)}秒間継続検知したためスリープタイマーをリセットしました。")
                                low_net_standby_start_time = time.monotonic()
                                restore_original_power_scheme()
                        elif _f_res["mid_net_expired"]:
                            if not state2_mid_net_notified_expired:
                                print(f"\n{get_timestamp()} [ノイズ通信上限] ⏱️ 中速バックグラウンド通信 (< {high_net_limit:.1f} KB/s) による延長上限 ({int(_mid_net_grace)}秒) に達しました。スリープ待機へ移行します。")
                                state2_mid_net_notified_expired = True
                    else:
                        high_net_continue_start_time = None

                    # ファイルダウンロード中であるかチェック
                    is_downloading = is_downloading_active(downloads_dir)
                    
                    # スリープ禁止時間帯（モニター消灯のみ）かチェック
                    is_no_sleep = is_no_sleep_time(config.get("no_sleep_start_hour"), config.get("no_sleep_end_hour"))
                    
                    # 【スリープを許可する条件】
                    # ※高トラフィック(speed >= high_net_limit: Steam等のゲームDL)や Windows Update 適用中は絶対にスリープさせない！
                    allow_sleep = (not is_gpu_busy_with_python) and (speed < high_net_limit) and (not is_downloading) and (not is_no_sleep) and (not is_audio_active) and (not is_win_update_active)
                    
                    # ===== 【電源プロファイル制御: 非対称ヒステリシス完全放置消灯 ＆ 自動化タスク省電力固定】 =====
                    p_cfg = config.get("power_plan_control", {})
                    if p_cfg.get("enabled", False) and p_cfg.get("power_saver_on_idle_monitor_off", True):
                        bg_saver_limit = p_cfg.get("auto_background_saver_seconds", 60)
                        
                        # 1. 低通信が5秒以上継続した場合に「省電力」へ切り替え
                        # ※ AI高パフォーマンス適用中(is_ai_plan_applied: 3分クールダウン中含む)は絶対に省電力へ落とさない！
                        if allow_sleep and speed <= normal_net_limit and not app_state.is_ai_plan_applied:
                            low_dur = (time.monotonic() - low_net_standby_start_time) if low_net_standby_start_time else 0.0
                            if low_dur >= 5.0 and not app_state.is_power_saver_applied:
                                saver_guid = get_power_scheme_by_keyword("省電力")
                                if saver_guid and set_power_scheme(saver_guid):
                                    app_state.is_power_saver_applied = True
                                    background_net_continue_start_time = None
                                    print(f"\n{get_timestamp()} [電源プロファイル切替] 完全放置消灯 (5秒低通信継続) を検知したため、「省電力」プロファイルへ一時切り替えました。")
                        
                        # 2. 消灯放置中に通信が発生しバランスに戻った後、無操作のまま通信が N 秒(初期値60秒)継続した場合
                        # ➔ 「Windows Update/バックグラウンド通信等の自動化タスク」と判定し、再び「省電力」プロファイルへ自動移行！
                        elif bg_saver_limit > 0 and (not is_audio_active) and (not is_gpu_busy_with_python) and (not app_state.is_ai_plan_applied) and speed > normal_net_limit:
                            if background_net_continue_start_time is None:
                                background_net_continue_start_time = time.monotonic()
                            elif time.monotonic() - background_net_continue_start_time >= bg_saver_limit:
                                if not app_state.is_power_saver_applied:
                                    saver_guid = get_power_scheme_by_keyword("省電力")
                                    if saver_guid and set_power_scheme(saver_guid):
                                        app_state.is_power_saver_applied = True
                                        print(f"\n{get_timestamp()} [電源プロファイル最適化] 自動化タスク (バックグラウンド通信 {int(bg_saver_limit)}秒継続) を検知したため、「省電力」プロファイルへ自動移行しました。")
                        else:
                            background_net_continue_start_time = None

                        if not allow_sleep and not app_state.is_ai_plan_applied:
                            restore_original_power_scheme()
                    
                    # 【リretry中の10分継続警告チェック】
                    if is_retrying and retry_start_time is not None and not has_sent_10min_warning:
                        elapsed_retry = time.monotonic() - retry_start_time
                        if elapsed_retry >= 600.0:  # 10分
                            send_notifications(
                                config,
                                f"⚠️ **[{pc_name}]** スリープのリトライが10分以上継続しています。Windows Updateや他の常駐アプリ（DontSleep等）によってスリープが阻害されている可能性があります。"
                            )
                            has_sent_10min_warning = True
                            print(f"\n{get_timestamp()} [警告] リトライが10分継続したため、警告通知を送信しました。")
                    
                    if allow_sleep:
                        if low_net_standby_start_time is None:
                            low_net_standby_start_time = time.monotonic()
                        
                        elapsed_low_net_standby = time.monotonic() - low_net_standby_start_time
                        state_label = "🎮 ゲーム放置中" if gpu_util >= game_gpu_threshold else "💤 放置中"
                        rem_sec_st = max(0, int(app_state.standby_limit - elapsed_low_net_standby))
                        rem_st_str = f"{rem_sec_st // 60}分{rem_sec_st % 60}秒" if rem_sec_st >= 60 else f"{rem_sec_st}秒"
                        print(f"\r{get_timestamp()} [消灯中] {state_label} (💤 スリープまで残り {rem_st_str}) | 通信: {median_sp:.1f} KB/s | GPU: {gpu_util}%  ", end="", flush=True)
                        
                        # スリープ状態での終了時、予約ログを出力
                        if app_state.force_power_mode:
                            print(f" (予約適用: {app_state.force_power_mode.upper()})", end="", flush=True)
                        
                        # スリープ監視時間経過でシステムをサスペンド/ハイバネート
                        if elapsed_low_net_standby >= app_state.standby_limit:
                            # スリープか休止状態かの最終決定
                            if app_state.force_power_mode == "hibernate":
                                use_hibernate = True
                                mode_desc = "手動予約「休止状態 (ハイバネート)」"
                            elif app_state.force_power_mode == "sleep":
                                use_hibernate = False
                                mode_desc = "手動予約「スタンバイ (スリープ)」"
                            elif app_state.is_lightning_forecast_risk:
                                use_hibernate = True
                                fc_hours = config.get("lightning_protection", {}).get("forecast_protection", {}).get("lookahead_hours", 3)
                                mode_desc = f"雷予報連動 (直近{fc_hours}時間内) により、「休止状態（自動昇格）」"
                            else:
                                use_hibernate = False
                                mode_desc = "通常動作「スタンバイ (スリープ)」"
                            
                            mode_name = "休止状態 (ハイバネート)" if use_hibernate else "スタンバイ (スリープ)"
                            pending_sec = config.get("sleep_pending_seconds", 30)
                            
                            canceled = False
                            cancel_reason = ""
                            
                            # リトライ時ではない場合のみ、スマホへスリープ予告通知と猶予時間の監視を行う
                            if not is_retrying:
                                print(f"\n{get_timestamp()} [スリープ予告] {pending_sec}秒後にシステムを {mode_name} に移行します。({mode_desc})")
                                
                                wol_link_url = config.get("wol_url", "").strip()
                                wol_msg_part = ""
                                if wol_link_url:
                                    wol_msg_part = f"\n\n🔗 **[Wake on LAN 遠隔起動リンク]**\nPCを起こしたくなった場合は以下をタップ:\n{wol_link_url}"
                                    
                                # スリープ決定時点の電源プロファイル（プラン）表記
                                p_cfg_det = config.get("power_plan_control", {})
                                if p_cfg_det.get("enabled", False):
                                    if app_state.is_power_saver_applied:
                                        plan_det_str = "🍃 省電力 (一時自動切替中)"
                                    else:
                                        orig_name = app_state.original_power_plan_name or "通常プラン"
                                        plan_det_str = f"⚡ {orig_name} (通常運用中)"
                                else:
                                    _, det_act_name = get_active_power_scheme()
                                    plan_det_str = f"⚡ {det_act_name or '通常プラン'} (自動切替: オフ)"

                                # オートハイバネート・雷警戒有効時のみ、今後の CAPE 予報リストをメッセージに付与する
                                cape_12h_part = ""
                                if app_state.is_lightning_forecast_risk or app_state.lightning_alert_active:
                                    try:
                                        res_w = check_lightning_alert(lightning_cfg, lookahead_hours=fc_hours)
                                        h_capes_12 = res_w[8] if len(res_w) >= 9 else []
                                        if h_capes_12:
                                            cape_lines = []
                                            c_thresh = float(lightning_cfg.get("cape_threshold", 2500))
                                            for t_str, c_val in h_capes_12:
                                                badge = f"🚨 (警戒{c_thresh:.0f}超)" if c_val >= c_thresh else ("🟡 (注意1000超)" if c_val >= 1000 else "🟢 (平穏)")
                                                cape_lines.append(f"・`{t_str}` ➔ `{c_val:.0f} J/kg` {badge}")
                                            cape_12h_part = "\n\n📊 **今後12時間の雷エネルギー (CAPE) 予報:**\n" + "\n".join(cape_lines)
                                    except Exception:
                                        pass

                                # スリープ決定時点のState 2詳細ステータス文字列を作成
                                margin_kbs = float(config.get("dynamic_network_margin_kbs", config.get("network_limit_kbs", 30.0)))
                                base_sp = net_monitor.get_baseline_speed()
                                dyn_limit = net_monitor.get_dynamic_threshold(margin_kbs)
                                dyn_limit_str = f"{dyn_limit:.1f} KB/s (ベース {base_sp:.1f} + マージン {margin_kbs:.1f} KB/s)"

                                gs_cfg_det = config.get("game_server_protection", {})
                                gs_en_det = isinstance(gs_cfg_det, dict) and gs_cfg_det.get("enabled", False)
                                gs_port_det_in = gs_cfg_det.get("ports", gs_cfg_det.get("port", 8211)) if isinstance(gs_cfg_det, dict) else 8211
                                if gs_en_det:
                                    has_p_det, p_c_det, p_s_det = check_game_server_port(gs_port_det_in)
                                    gs_det_str = f"🎮 接続あり ({p_c_det}名 / ポート: {p_s_det})" if has_p_det else f"💤 接続なし (ポート: {p_s_det})"
                                else:
                                    gs_det_str = "オフ"

                                status_details_msg = (
                                    f"📊 **[決定時のステータス]**\n"
                                    f"·判定: `{app_state.current_status_reason}`\n"
                                    f"·電源プラン: `{plan_det_str}`\n"
                                    f"·通信速度: 中央値 {median_sp:.1f} KB/s (最高: {max_sp:.1f} KB/s)\n"
                                    f"·動的通信上限: `{dyn_limit_str}`\n"
                                    f"·ゲームサーバ保護: `{gs_det_str}`\n"
                                    f"·GPU使用率: {gpu_util} %\n"
                                    f"·電源予約: `{app_state.force_power_mode.upper() if app_state.force_power_mode else 'なし'}`"
                                )

                                weather_clear_msg = cape_12h_part

                                with app_state.state_lock:
                                    _next_ext_min = calculate_telegram_extend_seconds(app_state.telegram_extend_streak + 1) // 60
                                send_notifications(
                                    config,
                                    f"🔔 **[{pc_name}] まもなく {mode_name} に移行します。**\n"
                                    f"({mode_desc})\n\n"
                                    f"{status_details_msg}{weather_clear_msg}\n\n"
                                    f"{pending_sec}秒以内に下の「延長」ボタンをタップ（または何か文字・数字を送信）すると、移行を一時的に{_next_ext_min}分間延長（モニター消灯状態維持）します。{wol_msg_part}",
                                    telegram_reply_markup=build_sleep_pending_reply_markup(wol_link_url, extend_minutes=_next_ext_min)
                                )
                                
                                # 猶予期間中の割り込み（操作検知）の監視
                                start_pending_time = time.time()
                                monitor_off_input_time_before = get_last_input_time_raw()
                                
                                # グローバル割り込み受付フラグの初期化
                                app_state.is_sleep_pending = True
                                app_state.telegram_extend_request = False
                                protect_recheck_last = 0.0
                                protect_recheck_first = True
                                protect_detail = ""
                                
                                while time.time() - start_pending_time < pending_sec:
                                    # 1. 物理デバイスでの操作検知
                                    current_input = get_last_input_time_raw()
                                    if current_input != monitor_off_input_time_before:
                                        canceled = True
                                        cancel_reason = "physical"
                                        break
                                    
                                    # 2. Telegramからの「なんでも1文字入力」によるスリープ延長割り込み検知
                                    if app_state.telegram_extend_request:
                                        canceled = True
                                        cancel_reason = "telegram"
                                        break

                                    # Parsec 接続が検知されたら即座に予告を中止して画面を点ける
                                    _p_act_p, _ = parsec_monitor.poll(config)
                                    if _p_act_p:
                                        canceled = True
                                        cancel_reason = "parsec"
                                        break

                                    # 3. 保護条件の再評価 (5秒間隔): 予告開始後に発生した接続・処理もスリープを止める
                                    if time.monotonic() - protect_recheck_last >= 5.0:
                                        protect_recheck_last = time.monotonic()
                                        try:
                                            _gs_cfg_p = config.get("game_server_protection", {})
                                            _gs_en_p = isinstance(_gs_cfg_p, dict) and _gs_cfg_p.get("enabled", False)
                                            _gs_in_p = _gs_cfg_p.get("ports", _gs_cfg_p.get("port", 8211)) if isinstance(_gs_cfg_p, dict) else 8211
                                            _has_gs_p, _, _ = check_game_server_port(_gs_in_p) if _gs_en_p else (False, 0, "")
                                            _wsl_cfg_p = config.get("wsl_ssh_protection", {})
                                            _wsl_en_p = isinstance(_wsl_cfg_p, dict) and _wsl_cfg_p.get("enabled", False)
                                            _has_wsl_p, _wsl_c_p = check_wsl_ssh_active(_wsl_cfg_p, force=protect_recheck_first) if _wsl_en_p else (False, 0)
                                            _wsl_gpu_cfg_p = config.get("wsl_gpu_protection", {})
                                            _wsl_gpu_en_p = isinstance(_wsl_gpu_cfg_p, dict) and _wsl_gpu_cfg_p.get("enabled", False)
                                            _has_wsl_gpu_p, _wsl_gpu_used_p, _wsl_gpu_util_p = check_wsl_gpu_active(_wsl_gpu_cfg_p, force=protect_recheck_first) if _wsl_gpu_en_p else (False, 0, 0)
                                            protect_recheck_first = False
                                            _gpu_p, _gpu_act_p = get_gpu_status(config.get("gpu_protect_processes", []), min_vram_mb=config.get("gpu_protect_min_vram_mb", 500))
                                            _gpu_busy_p = (config.get("gpu_limit_percent", 0) > 0 and _gpu_p >= config.get("gpu_limit_percent", 0) and _gpu_act_p)
                                            _has_wu_p, _wu_procs_p = check_windows_update_active(config)
                                            if _has_gs_p:
                                                protect_detail = "ゲームサーバ/リモート接続 (ポート保護)"
                                            elif _has_wsl_p:
                                                protect_detail = "WSL SSHセッション (リモート接続)"
                                            elif _has_wsl_gpu_p:
                                                protect_detail = f"WSL GPU稼働 (VRAM {_wsl_gpu_used_p}MB / 使用率 {_wsl_gpu_util_p}%)"
                                            elif _has_wu_p:
                                                protect_detail = f"Windows Update稼働 ({', '.join(_wu_procs_p)})"
                                            elif _gpu_busy_p:
                                                protect_detail = f"AI利用 (Python GPU: {_gpu_p}%)"
                                            elif is_downloading_active(downloads_dir):
                                                protect_detail = "ファイルダウンロード"
                                            elif is_audio_session_active():
                                                protect_detail = "通話/音声ストリーム"
                                            else:
                                                protect_detail = ""
                                        except Exception:
                                            protect_detail = ""
                                    if protect_detail:
                                        canceled = True
                                        cancel_reason = "protection"
                                        break
                                        
                                    time.sleep(0.5) # 0.5秒おきに操作チェック
                                
                                # 警告期間終了
                                app_state.is_sleep_pending = False
                                
                                if canceled:
                                    if cancel_reason == "telegram":
                                        # Telegramによる延長：画面は暗いまま、連続延長回数に応じて 10分→15分→20分... と段階延長する！
                                        with app_state.state_lock:
                                            _cur_streak = max(1, app_state.telegram_extend_streak)
                                            app_state.telegram_extend_request = False
                                        extended_standby_limit = calculate_telegram_extend_seconds(_cur_streak)
                                        _ext_min = extended_standby_limit // 60
                                        print(f"\n{get_timestamp()} [延長] Telegramからの割り込みを受信したため、スリープを{_ext_min}分間延長します（連続{_cur_streak}回目）。モニター消灯状態は維持されます。")
                                        state = 2 # 消灯を維持
                                        low_net_standby_start_time = time.monotonic() # タイマーのリセット
                                        is_retrying = False
                                        retry_start_time = None
                                        has_sent_10min_warning = False
                                        continue
                                    elif cancel_reason == "protection":
                                        # 保護条件によるキャンセル：消灯を維持し、待機タイマーだけリセット (次周回で通常判定に合流)
                                        print(f"\n{get_timestamp()} [キャンセル] 猶予期間中に保護条件 ({protect_detail}) を検知したため、スリープを中止しました。モニター消灯状態は維持されます。")
                                        state = 2 # 消灯を維持
                                        low_net_standby_start_time = time.monotonic() # タイマーのリセット
                                        is_retrying = False
                                        retry_start_time = None
                                        has_sent_10min_warning = False
                                        continue
                                    elif cancel_reason == "parsec":
                                        print(f"\n{get_timestamp()} [Parsec連動] 猶予期間中に Parsec 接続を検知したため、スリープを中止してモニターをONに戻します。")
                                        turn_on_monitor()
                                        state = 0
                                        last_wakeup_time = time.time()
                                        was_parsec_active = True
                                        net_monitor.get_speed()
                                        is_retrying = False
                                        retry_start_time = None
                                        has_sent_10min_warning = False
                                        app_state.force_power_mode = None
                                        extended_standby_limit = 0
                                        with app_state.state_lock:
                                            app_state.telegram_extend_streak = 0
                                        continue
                                    else:
                                        # 物理デバイス操作によるキャンセル：通常画面に復帰
                                        print(f"\n{get_timestamp()} [キャンセル] 猶予時間中に操作を検知したため、スリープを中止しました。モニターをONに戻します。")
                                        turn_on_monitor()
                                        state = 0
                                        last_wakeup_time = time.time()
                                        net_monitor.get_speed()
                                        send_notifications(
                                            config,
                                            f"🟢 **[{pc_name}]** 操作を検知したため、スリープ移行をキャンセルしました。通常稼働に戻ります。"
                                        )
                                        is_retrying = False
                                        retry_start_time = None
                                        has_sent_10min_warning = False
                                        app_state.force_power_mode = None # 一時予約を解除
                                        extended_standby_limit = 0
                                        with app_state.state_lock:
                                            app_state.telegram_extend_streak = 0
                                        continue
                            
                            print(f"{get_timestamp()} [実行] システムを {mode_name} にします。")
                            
                            # 復帰直後は「消灯状態（State 2）」から開始するように設定
                            state = 2 
                            low_net_standby_start_time = None
                            extended_standby_limit = 0
                            
                            # スリープに入る直前の物理時刻と現在時刻を記録
                            sleep_call_time = time.time()
                            sleep_start_dt = datetime.datetime.now()
                             
                            # スリープに入る直前にユーザーの元の電源プランへ完全復元
                            restore_original_power_scheme()

                            sleep_success = go_to_sleep(hibernate=use_hibernate)
                             
                            # ===== ここからスリープ復帰後の処理 =====
                            # 復帰した直後, ネットワークモニターをリセット
                            time.sleep(2)
                            net_monitor.get_speed()
                             
                            # 復帰時の入力状態とマウス位置を上書き記録
                            last_mouse_x, last_mouse_y = get_mouse_position()
                            
                            # 実際にどのくらいスリープしていたか（経過時間）を計算
                            sleep_duration = time.time() - sleep_call_time
                            
                            if (not sleep_success) or sleep_duration < 15.0:
                                # 15秒未満で戻ってきた ➔ スリープ失敗（保存確認ダイアログ等のブロック）、または即時誤復帰！
                                print(f"\n{get_timestamp()} [警告] スリープの移行に失敗した（またはダイアログ等でブロックされた）ため、30秒後に再試行します。")
                                
                                if not is_retrying:
                                    retry_start_time = time.time()
                                    has_sent_10min_warning = False
                                    
                                is_retrying = True # リトライフラグをON
                                low_net_standby_start_time = time.monotonic() - (app_state.standby_limit - 30)
                            else:
                                # 15秒以上経って戻ってきた ➔ 本物のスリープ成功＆正常復帰！
                                # スリープ/休止が実行されたため、連続延長カウントも必ずリセットする
                                with app_state.state_lock:
                                    app_state.telegram_extend_streak = 0
                                # ※復帰直後は「通信監視状態（State 1）」から開始し、指定秒数監視後に分岐させる
                                print(f"\n{get_timestamp()} [情報] スリープから復帰しました。通信監視状態（State 1）から再開します。")
                                turn_on_monitor() # プログラムの意思で点灯させるため維持
                                
                                # スリープの開始、終了時刻、および睡眠実績時間を計算して通知
                                sleep_end_dt = datetime.datetime.now()
                                duration_seconds = int(sleep_duration)
                                hours = duration_seconds // 3600
                                minutes = (duration_seconds % 3600) // 60
                                
                                duration_str = ""
                                if hours > 0:
                                    duration_str += f"{hours}時間"
                                duration_str += f"{minutes}分"
                                if hours == 0 and minutes == 0:
                                    duration_str = f"{duration_seconds}秒"
                                    
                                send_notifications(
                                    config,
                                    f"🟢 **[{pc_name}]** スリープから正常に復帰しました。\n"
                                    f"·スリープ開始: {sleep_start_dt.strftime('%m/%d %H:%M:%S')}\n"
                                    f"·スリープ解除: {sleep_end_dt.strftime('%m/%d %H:%M:%S')}\n"
                                    f"·スリープ時間: {duration_str}"
                                )
                                
                                state = 1
                                # 復帰猶予ガード時間の設定
                                grace_sec = config.get("wakeup_mouse_grace_seconds", 20)
                                wakeup_grace_until = time.time() + grace_sec
                                user_active_during_grace = False
                                wakeup_mouse_x, wakeup_mouse_y = get_mouse_position()
                                
                                last_wakeup_time = time.time()
                                is_retrying = False # リretryフラグをOFF
                                retry_start_time = None
                                has_sent_10min_warning = False
                                # 通常通りタイマーをリセット
                                low_net_standby_start_time = None
                                
                                # 復帰成功時に手動予約を自動クリア
                                app_state.force_power_mode = None
                    else:
                        # 通信量上昇、GPU高負荷、ダウンロード中、またはスリープ禁止時間帯によるリセット
                        if low_net_standby_start_time is not None:
                            if is_no_sleep:
                                print(f"\n{get_timestamp()} [情報] スリープ禁止時間帯のためスリープタイマーをリセットします。")
                            elif is_audio_active:
                                print(f"\n{get_timestamp()} [情報] 🎙️ 通話/音声ストリーム検知中のためスリープタイマーをリセットします。")
                            elif is_win_update_active:
                                print(f"\n{get_timestamp()} [情報] 🔄 Windows Update 稼働中 ({', '.join(win_update_procs)}) のためスリープタイマーをリセットします。")
                            elif is_gpu_busy_with_python:
                                print(f"\n{get_timestamp()} [情報] 🤖 AI利用中 (Python GPU: {gpu_util}%) を検知したためスリープタイマーをリセットします。")
                            elif is_downloading:
                                print(f"\n{get_timestamp()} [情報] ファイルダウンロード中を検知したためスリープタイマーをリセットします。")
                            elif speed >= high_net_limit:
                                print(f"\n{get_timestamp()} [情報] 📡 ゲーム配信中 (高トラフィック: {speed:.1f} KB/s) を検知したためスリープタイマーをリセットします。")
                        low_net_standby_start_time = None
                        
                        if is_no_sleep:
                            print(f"\r{get_timestamp()} [モニターOFF] スリープ禁止時間帯(モニター消灯のみ維持)... | 通信: {speed:.1f} KB/s  ", end="", flush=True)
                        elif is_audio_active:
                            print(f"\r{get_timestamp()} [モニターOFF] 🎙️ 通話/音声ストリーム検知中 (スリープ保護) | 通信: {speed:.1f} KB/s  ", end="", flush=True)
                        elif is_win_update_active:
                            print(f"\r{get_timestamp()} [モニターOFF] 🔄 Windows Update 稼働中 ({', '.join(win_update_procs)}) | スリープ保護  ", end="", flush=True)
                        elif is_gpu_busy_with_python:
                            print(f"\r{get_timestamp()} [モニターOFF] 🤖 AI利用中 (Python GPU: {gpu_util}%) | 通信: {speed:.1f} KB/s  ", end="", flush=True)
                        elif has_tp_conn and not is_timed_port_expired:
                            rem_tp = max(0, int(tp_max_sec - (time.monotonic() - timed_port_first_active_time)))
                            rem_tp_str = f"{rem_tp // 60}分{rem_tp % 60}秒" if rem_tp >= 60 else f"{rem_tp}秒"
                            print(f"\r{get_timestamp()} [モニターOFF] 📥 時限タスク通信中 (残り猶予: {rem_tp_str}) | 通信: {speed:.1f} KB/s  ", end="", flush=True)
                        elif has_tp_conn and is_timed_port_expired and speed >= high_net_limit:
                            print(f"\r{get_timestamp()} [モニターOFF] 📡 別通信検知中 (高トラフィック: {speed:.1f} KB/s) | スリープ保護  ", end="", flush=True)
                        elif is_downloading:
                            print(f"\r{get_timestamp()} [モニターOFF] ファイルダウンロード中... | 通信: {speed:.1f} KB/s  ", end="", flush=True)
                        elif speed >= high_net_limit:
                            print(f"\r{get_timestamp()} [モニターOFF] 📡 ゲーム配信中 (高トラフィック: {speed:.1f} KB/s) | 通信待機  ", end="", flush=True)
                        else:
                            print(f"\r{get_timestamp()} [モニターOFF] 通信待機中... | 通信: {speed:.1f} KB/s | GPU: {gpu_util}%  ", end="", flush=True)

        except KeyboardInterrupt:
            print("\n監視プログラムを終了しました。")
            turn_on_monitor()
            break
        except Exception as e:
            # 例外で監視そのものが終了しないよう、一時状態をリセットしてループを継続する
            print(f"\n{get_timestamp()} [重大エラー] 予期せぬ例外が発生しました。監視ループを継続します: {e}")
            app_state.is_sleep_pending = False
            app_state.telegram_extend_request = False
            # 念のため電源プランだけは元のプランへ復元する（モニター状態は状態遷移側に委ねる）
            restore_original_power_scheme()
            time.sleep(3.0)

if __name__ == "__main__":
    main()
