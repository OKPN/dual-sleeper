# -*- coding: utf-8 -*-
"""Dual Sleeper 共有状態 (AppState) と共通ユーティリティ。

main の状態マシン、Telegram ワーカー、ホットキー、電源プラン復元など
複数スレッド/モジュールから触られる可変状態は、モジュールグローバルの
値コピー (from x import var) でズレないよう、この AppState インスタンス
(app_state) に一元化する。初期値は分割前のモジュールグローバルと同一。
"""
import datetime
import threading
import time


class AppState:
    """スレッド間で共有される可変状態。"""

    def __init__(self):
        # 電源プロファイル管理
        self.state_lock = threading.Lock()
        self.original_power_plan_guid = None
        self.original_power_plan_name = None
        self.is_power_saver_applied = False
        self.is_ultimate_plan_applied = False
        self.is_ai_plan_applied = False
        self.is_cpu_plan_applied = False
        # グローバルステータス (Telegram リモートスレッド共有用)
        self.force_power_mode = None
        self.current_state_num = 0
        self.current_idle_sec = 0.0
        self.current_net_speed = 0.0
        self.current_net_median_speed = 0.0
        self.current_net_max_speed = 0.0
        self.current_net_max_age_sec = None  # 直近窓内の最高速度サンプルの経過秒
        self.current_net_window_sec = 300.0  # 中央値・最高の集計窓 (standby設定連動、既定5分)
        self.current_net_baseline_speed = 0.0
        self.current_net_dynamic_limit = 20.0
        self.current_low_net_sec = 0.0
        self.current_gpu_util = 0
        self.current_media_force_until = 0.0
        self.current_status_reason = "通常"
        self.telegram_offset = 0
        # Telegram 割り込みスリープ延長
        self.is_sleep_pending = False
        self.telegram_extend_request = False
        self.telegram_extend_streak = 0
        # 落雷保護警戒
        self.lightning_alert_active = False
        self.is_lightning_forecast_risk = False
        # HyperKey 即時消灯トリガー
        self.hotkey_state2_triggered = False
        self.last_hotkey_time = 0.0
        # スタンバイ移行までの秒数 (main が設定値で上書きする。初期値は従来の既定 300)
        self.standby_limit = 300


app_state = AppState()
state = app_state  # 別名 (main のローカル変数 state と衝突する箇所では app_state を使う)


def get_timestamp():
    """現在の時刻を [MM/DD HH:MM:SS] フォーマットの文字列で返します。"""
    return datetime.datetime.now().strftime("[%m/%d %H:%M:%S]")


# 同じ警告を繰り返し出さないための抑制付き警告ログ (ポーリング系の失敗用)
_LAST_WARN_LOG = {}


def _warn_throttled(key, message, interval=600.0):
    """key ごとに interval 秒に1回だけ警告を出す。失敗が続いてもログを洪水にしない。"""
    now = time.time()
    if now - _LAST_WARN_LOG.get(key, 0.0) < interval:
        return
    _LAST_WARN_LOG[key] = now
    print(f"\n{get_timestamp()} [警告] {message}")
