# -*- coding: utf-8 -*-
"""外部通知・Telegram Bot・気象予報。

dual_sleeper.py から逐語移動したモジュール。共有状態は ds_state.app_state
経由で参照する。
"""
import base64
import html
import json
import math
import os
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

from ds_config import get_computer_name, load_config, parse_location, parse_location_info, save_config
from ds_monitors import check_game_server_port, check_wsl_gpu_active, check_wsl_ssh_active, format_speed_age, format_window_label
from ds_power import get_active_power_scheme
from ds_config import get_server_mode_type
from ds_state import app_state, get_timestamp, _warn_throttled

def calculate_telegram_extend_seconds(streak_count, base_sec=600, step_sec=300, max_sec=1800):
    """State 2 連続延長回数に応じたスリープ延長秒数を返す (10分, 15分, 20分... 最大30分)。"""
    n = max(1, int(streak_count))
    sec = int(base_sec) + (n - 1) * int(step_sec)
    if max_sec > 0:
        sec = min(sec, int(max_sec))
    return sec


def send_discord_notification(webhook_url, message):
    """DiscordのWebhookにメッセージを送信します。"""
    if not webhook_url:
        return
    
    payload = json.dumps({"content": message}).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=payload,
        headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"}
    )
    try:
        # タイムアウトを15秒に設定して送信
        with urllib.request.urlopen(req, timeout=15):
            pass
    except Exception as e:
        print(f"\n{get_timestamp()} [警告] Discord通知の送信に失敗しました: {e}")


def send_telegram_notification(bot_token, chat_id, message, reply_markup=None):
    """TelegramのBot APIを使ってメッセージを送信します。"""
    if not bot_token or not chat_id:
        return
        
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload_dict = {
        "chat_id": chat_id,
        "text": message,
        "parse_mode": "Markdown"
    }
    if reply_markup:
        payload_dict["reply_markup"] = reply_markup
    payload = json.dumps(payload_dict).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"}
    )
    try:
        # タイムアウトを15秒に設定して送信（ネットワーク遅延に対応）
        with urllib.request.urlopen(req, timeout=15):
            pass
    except Exception as e:
        print(f"\n{get_timestamp()} [警告] Telegram通知の送信に失敗しました: {e}")


def answer_telegram_callback_query(bot_token, callback_query_id, text=""):
    """Telegramインラインボタン押下時のコールバック応答を返します。"""
    if not bot_token or not callback_query_id:
        return
    url = f"https://api.telegram.org/bot{bot_token}/answerCallbackQuery"
    payload_dict = {"callback_query_id": callback_query_id}
    if text:
        payload_dict["text"] = text
    req = urllib.request.Request(
        url,
        data=json.dumps(payload_dict).encode("utf-8"),
        headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=10):
            pass
    except Exception as e:
        print(f"\n{get_timestamp()} [警告] Telegramコールバック応答の送信に失敗しました: {e}")


def build_sleep_pending_reply_markup(wol_link_url="", extend_minutes=10):
    """スリープ予告通知用のTelegramインラインキーボードを生成します。"""
    ext_m = max(1, int(extend_minutes))
    buttons = [[{"text": f"⏳ スリープを{ext_m}分延長する", "callback_data": "extend_sleep"}]]
    url = str(wol_link_url or "").strip()
    if url.startswith(("http://", "https://")):
        buttons.append([{"text": "🔗 PCを遠隔起動 (WoL)", "url": url}])
    return {"inline_keyboard": buttons}


def send_windows_desktop_notification(title: str, message: str):
    """Windows 10 / 11 のデスクトップ画面右下にトースト通知（ポップアップ）を表示します。"""
    if os.name != 'nt':
        return
    try:
        t_xml = html.escape(title if title else "Dual Sleeper")
        # マークダウン装飾などの除去と改行整理
        clean_msg = message.replace("**", "").replace("`", "").replace("📍 ", "").replace("⚡ ", "")
        m_xml = html.escape(clean_msg)
        
        xml_str = f'<toast><visual><binding template="ToastGeneric"><text>{t_xml}</text><text>{m_xml}</text></binding></visual></toast>'
        
        # Windows標準登録済みの PowerShell AppID を指定してサイレント破棄を防止
        app_id = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
        
        ps_script = (
            '[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null\n'
            '[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null\n'
            '$x = New-Object Windows.Data.Xml.Dom.XmlDocument\n'
            f"$x.LoadXml('{xml_str}')\n"
            '$t = [Windows.UI.Notifications.ToastNotification]::new($x)\n'
            f'[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("{app_id}").Show($t)\n'
        )
        encoded_ps = base64.b64encode(ps_script.encode('utf-16le')).decode('utf-8')
        
        subprocess.run(
            ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-EncodedCommand', encoded_ps],
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
            timeout=5
        )
    except Exception as e:
        print(f"\n{get_timestamp()} [警告] Windowsデスクトップ通知の送信に失敗しました: {e}")


def send_notifications(config, message, is_weather_alert=False, weather_title=None, telegram_reply_markup=None, telegram_message=None):
    """設定されているすべての通知サービス（Discord, Telegram, Windowsデスクトップ通知）にメッセージを送信します。"""
    # Discord
    webhook_url = config.get("discord_webhook_url", "")
    if webhook_url:
        send_discord_notification(webhook_url, message)
        
    # Telegram (telegram_message が明示された場合はボタンと重複する生URL等を省いた文面を送れる)
    bot_token = config.get("telegram_bot_token", "")
    chat_id = config.get("telegram_chat_id", "")
    if bot_token and chat_id:
        tg_body = telegram_message if telegram_message is not None else message
        send_telegram_notification(bot_token, chat_id, tg_body, reply_markup=telegram_reply_markup)

    # Windows デスクトップトースト通知 (desktop_notification: "weather_only", "all", "off")
    desktop_setting = config.get("desktop_notification", "weather_only")
    if desktop_setting == "all" or (desktop_setting == "weather_only" and is_weather_alert):
        title = weather_title if weather_title else ("⚡️ 気象・落雷アラート" if is_weather_alert else "💤 Dual Sleeper 通知")
        send_windows_desktop_notification(title, message)


def calculate_distance_km(lat1, lon1, lat2, lon2):
    """
    2点間の緯度・経度から大円距離(km)を算出します (Haversine formula)。
    """
    try:
        R = 6371.0  # 地球の平均半径 (km)
        phi1, phi2 = math.radians(lat1), math.radians(lat2)
        d_phi = math.radians(lat2 - lat1)
        d_lam = math.radians(lon2 - lon1)
        
        a = math.sin(d_phi / 2.0)**2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lam / 2.0)**2
        c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
        return R * c
    except Exception:
        return 0.0


def calculate_bearing_deg(lat1, lon1, lat2, lon2):
    """
    地点1から見た地点2の方位角(0-360度)を計算します。
    """
    try:
        phi1, phi2 = math.radians(lat1), math.radians(lat2)
        d_lam = math.radians(lon2 - lon1)
        y = math.sin(d_lam) * math.cos(phi2)
        x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(d_lam)
        return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0
    except Exception:
        return None


def calculate_bearing_16(lat1, lon1, lat2, lon2):
    """
    地点1(端末)から見た地点2(気象観測ポイント)の方角を16方位("北西", "南南西"など)で返します。
    """
    try:
        bearing = calculate_bearing_deg(lat1, lon1, lat2, lon2)
        if bearing is None:
            return ""
        
        directions = [
            "北", "北北東", "北東", "東北東",
            "東", "東南東", "南東", "南南東",
            "南", "南南西", "南西", "西南西",
            "西", "西北西", "北西", "北北西"
        ]
        index = int((bearing + 11.25) / 22.5) % 16
        return directions[index]
    except Exception:
        return ""


_ADDRESS_CACHE = {}


def get_address_from_coords(lat, lon):
    """
    緯度経度から大まかな日本語住所(都道府県・市区町村)を取得・キャッシュします。
    """
    if lat is None or lon is None:
        return ""
        
    try:
        cache_key = (round(float(lat), 3), round(float(lon), 3))
        if cache_key in _ADDRESS_CACHE:
            return _ADDRESS_CACHE[cache_key]
    except Exception:
        cache_key = None
        
    address_str = ""
    # 1. BigDataCloud API (高速・高精度)
    url = f"https://api.bigdatacloud.net/data/reverse-geocode-client?latitude={lat}&longitude={lon}&localityLanguage=ja"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "DualSleeper/1.0"})
        with urllib.request.urlopen(req, timeout=5) as response:
            if response.status == 200:
                data = json.loads(response.read().decode("utf-8"))
                sub = data.get("principalSubdivision", "")
                city = data.get("city", "") or data.get("locality", "")
                if sub and city:
                    address_str = f"{sub} {city}"
                elif sub:
                    address_str = sub
                elif city:
                    address_str = city
    except Exception:
        pass
        
    # 2. フォールバック (Nominatim OpenStreetMap)
    if not address_str:
        url_nom = f"https://nominatim.openstreetmap.org/reverse?format=json&lat={lat}&lon={lon}&zoom=10&accept-language=ja"
        try:
            req = urllib.request.Request(url_nom, headers={"User-Agent": "DualSleeper/1.0"})
            with urllib.request.urlopen(req, timeout=5) as response:
                if response.status == 200:
                    data = json.loads(response.read().decode("utf-8"))
                    addr_info = data.get("address", {})
                    sub = addr_info.get("province", "") or addr_info.get("state", "")
                    city = addr_info.get("city", "") or addr_info.get("town", "") or addr_info.get("suburb", "")
                    if sub and city:
                        address_str = f"{sub} {city}"
                    elif sub:
                        address_str = sub
                    elif city:
                        address_str = city
        except Exception:
            pass
            
    if not address_str:
        _warn_throttled("get_address_from_coords", "住所の取得に失敗しました (BigDataCloud / Nominatim とも応答なし)")
    # 取得できた場合のみキャッシュする (失敗時は次回チェックで再試行する)
    if address_str and cache_key is not None:
        _ADDRESS_CACHE[cache_key] = address_str
    return address_str


WMO_WEATHER_MAP = {
    0: "☀️ 快晴", 1: "🌤️ 晴れ", 2: "⛅ 一部曇り", 3: "☁️ 曇り",
    45: "🌫️ 霧", 48: "🌫️ 着氷性の霧",
    51: "🚿 弱い小雨", 53: "🚿 小雨", 55: "🚿 強い小雨",
    56: "❄️ 着氷性の弱い小雨", 57: "❄️ 着氷性の強い小雨",
    61: "☔ 弱い雨", 63: "☔ 雨", 65: "☔ 強い雨 (豪雨)",
    66: "❄️ 着氷性の弱い雨", 67: "❄️ 着氷性の強い雨",
    71: "❄️ 弱い雪", 73: "❄️ 雪", 75: "❄️ 強い雪 (大雪)", 77: "❄️ 霧雪",
    80: "🌧️ にわか雨", 81: "🌧️ 強いにわか雨", 82: "🌧️ 激しいにわか雨",
    85: "🌨️ 弱いにわか雪", 86: "🌨️ 強いにわか雪",
    95: "⚡ 雷雨", 96: "⚡ 雹(ひょう)を伴う雷雨", 99: "⚡ 激しい雷雨"
}


def check_lightning_alert(lat_or_cfg, lon=None, lookahead_hours=3):
    """
    Open-Meteo API を叩いて指定された緯度・経度(または config)の現在の天気、今後の雷予報、および雷解除予想時刻をチェックします。
    戻り値: (is_thunder_now, weather_code_desc, location_info_str, is_thunder_forecast, forecast_desc, clear_time_info, max_now_cape, max_fc_cape, hourly_capes_12h)
    """
    is_addr_mode = False
    addr_display = ""
    
    if isinstance(lat_or_cfg, dict):
        lat, lon, is_addr_mode, addr_display = parse_location_info(lat_or_cfg)
    elif isinstance(lat_or_cfg, str):
        lat, lon, is_addr_mode, addr_display = parse_location_info({"location": lat_or_cfg})
    else:
        lat = lat_or_cfg
        # lon は引数の lon をそのまま使用
        
    if lat is None or lon is None:
        return False, "位置情報未設定", "", False, "位置情報未設定", ""
        
    # 自地点 (lat, lon) を中心とする基本 3x3 (9マス) を完全キープ
    # 外輪から【外西16k, 外西南西18k, 深西27k, 外南17k】へ最適配置した全13マス
    lat_offsets = [
        0.0,                                       # 0: 中心(自地点)
        0.05, -0.05,  0.00,  0.00,  0.05,  0.05, -0.05, -0.05, # 1-8: 基本3x3周囲8マス (北, 南, 東, 西, 北東, 北西, 南東, 南西)
        0.00, -0.08,  0.00, -0.15                   # 9-12: 外西(16k), 外西南西(18k), 深西(27k), 外南(17k)
    ]
    lon_offsets = [
        0.0,                                       # 0: 中心(自地点)
        0.00,  0.00,  0.06, -0.06,  0.06, -0.06,  0.06, -0.06, # 1-8: 基本3x3周囲8マス
       -0.18, -0.18, -0.30,  0.00                   # 9-12: 外西, 外西南西, 深西, 外南
    ]
    
    lats_str = ",".join([f"{(lat + d):.5f}" for d in lat_offsets])
    lons_str = ",".join([f"{(lon + d):.5f}" for d in lon_offsets])
    
    url = f"https://api.open-meteo.com/v1/forecast?latitude={lats_str}&longitude={lons_str}&current=weather_code,precipitation&hourly=weather_code,precipitation,cape&forecast_hours=12&timezone=Asia%2FTokyo"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "DualSleeper/1.0"}
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            if response.status == 200:
                raw_data = json.loads(response.read().decode("utf-8"))
                data_list = raw_data if isinstance(raw_data, list) else [raw_data]
                
                center_data = data_list[0]
                current = center_data.get("current", {})
                code = current.get("weather_code", -1)
                
                # 時系列インデックスを取得
                hourly_times = center_data.get("hourly", {}).get("time", [])
                current_time_str = current.get("time", "")
                start_idx = 0
                if current_time_str and len(current_time_str) >= 13:
                    match_prefix = current_time_str[:13]
                    for i, t in enumerate(hourly_times):
                        if t.startswith(match_prefix):
                            start_idx = i
                            break
                            
                # 自地点観測グリッドの情報
                res_lat = center_data.get("latitude", lat)
                res_lon = center_data.get("longitude", lon)
                
                dist_km = calculate_distance_km(lat, lon, res_lat, res_lon)
                bearing = calculate_bearing_16(lat, lon, res_lat, res_lon)
                
                if is_addr_mode:
                    display_title = addr_display or "指定地域"
                    if dist_km < 0.1 or not bearing:
                        loc_desc = f"【{display_title}】 (気象観測点: 地区中心付近)"
                    else:
                        loc_desc = f"【{display_title}】 (気象観測点: 地区中心より【{bearing} 約 {dist_km:.1f} km】地点)"
                else:
                    addr_str = get_address_from_coords(lat, lon)
                    addr_prefix = f"【{addr_str}】" if addr_str else ""
                    if dist_km < 0.1 or not bearing:
                        loc_desc = f"{addr_prefix} (気象観測点: 端末直近エリア)".strip()
                    else:
                        loc_desc = f"{addr_prefix} (気象観測点: 端末から【{bearing} 約 {dist_km:.1f} km】地点)".strip()

                # -------------------------------------------------------------
                # ⚡️ 【CAPE (雷エネルギー) ✕ 降水量 ✕ 傾き急上昇の精密計算】
                # -------------------------------------------------------------
                max_now_cape = 0.0
                max_now_prec = 0.0
                
                fc_end_idx = min(start_idx + max(1, lookahead_hours) + 1, len(hourly_times))
                max_fc_cape = 0.0
                max_fc_prec = 0.0
                max_cape_slope = 0.0
                
                for item in data_list:
                    h_capes = item.get("hourly", {}).get("cape", [])
                    h_precs = item.get("hourly", {}).get("precipitation", [])
                    
                    if start_idx < len(h_capes):
                        now_c = h_capes[start_idx] or 0.0
                        now_p = h_precs[start_idx] or 0.0
                        if now_c > max_now_cape: max_now_cape = now_c
                        if now_p > max_now_prec: max_now_prec = now_p
                        
                    fc_capes = h_capes[start_idx : fc_end_idx]
                    fc_precs = h_precs[start_idx : fc_end_idx]
                    
                    for c_val in fc_capes:
                        if c_val and c_val > max_fc_cape:
                            max_fc_cape = c_val
                            
                    for p_val in fc_precs:
                        if p_val and p_val > max_fc_prec:
                            max_fc_prec = p_val
                            
                    if len(fc_capes) >= 2:
                        slope = (fc_capes[-1] or 0.0) - (fc_capes[0] or 0.0)
                        if slope > max_cape_slope:
                            max_cape_slope = slope

                cape_thresh = 2500.0
                if isinstance(lat_or_cfg, dict):
                    try:
                        cape_thresh = float(lat_or_cfg.get("cape_threshold", 2500))
                    except (ValueError, TypeError):
                        cape_thresh = 2500.0

                # 自地点 (中心 center_data) の CAPE と 降水量を個別抽出
                center_h_capes = center_data.get("hourly", {}).get("cape", [])
                center_h_precs = center_data.get("hourly", {}).get("precipitation", [])
                center_now_cape = (center_h_capes[start_idx] or 0.0) if start_idx < len(center_h_capes) else 0.0
                center_now_prec = (center_h_precs[start_idx] or 0.0) if start_idx < len(center_h_precs) else 0.0
                center_now_wcode = center_data.get("current", {}).get("weather_code", -1)

                # 1. 実況雷判定 (is_thunder_now: 自地点ピンポイントのみを参照！)
                is_wmo_thunder_now_center = (center_now_wcode in (95, 96, 99))
                is_thunder_now = (
                    is_wmo_thunder_now_center or 
                    (center_now_cape >= cape_thresh and center_now_prec >= 5.0)
                )

                # 2. 予兆・予報警戒判定 (is_thunder_forecast: 大気が超不安定で、かつ「雨」を伴う場合のみ厳密に発動)
                is_wmo_thunder_fc = any(
                    any(c in (95, 96, 99) for c in item.get("hourly", {}).get("weather_code", [])[start_idx:fc_end_idx])
                    for item in data_list
                )
                
                # 雨系WMOコード (小雨, 雨, 豪雨, にわか雨, 雷雨) ※単なる曇り(2,3)や霧(45,48)は完全除外！
                rain_wmo_codes = {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}
                
                # 予報対象時間内に「雨が降る(降水量 >= 0.1mm/h)」または「雨系の天気」が含まれているか厳密チェック
                has_rain_forecast = (max_fc_prec >= 0.1) or any(
                    any(c in rain_wmo_codes for c in item.get("hourly", {}).get("weather_code", [])[start_idx:fc_end_idx])
                    for item in data_list
                )

                is_thunder_forecast = (
                    is_wmo_thunder_fc or
                    (max_fc_cape >= cape_thresh and has_rain_forecast) or
                    (max_now_cape >= cape_thresh and has_rain_forecast) or
                    (max_fc_cape >= 1000.0 and max_cape_slope >= 800.0 and has_rain_forecast)
                )

                # 3. メッセージ生成
                w_name = WMO_WEATHER_MAP.get(code, f"コード {code}")
                
                if is_thunder_now:
                    weather_desc = f"{w_name} ⚡️(現地で雷雨発生中 DANGER)"
                    forecast_desc = f"⚡️ 現地で雷雨発生中 (降水量 {max_now_prec:.1f}mm / CAPE {max_now_cape:.0f} J/kg)"
                elif is_thunder_forecast:
                    weather_desc = f"{w_name} (大気不安定: CAPE {max_now_cape:.0f} J/kg)"
                    if max_cape_slope >= 800.0:
                        slope_str = f" / 3時間で+{max_cape_slope:.0f}急上昇"
                    else:
                        slope_str = ""
                    forecast_desc = f"⚡️ 今後{lookahead_hours}時間以内に大気が極めて不安定化・落雷警戒 (最大CAPE {max_fc_cape:.0f} J/kg{slope_str})"
                else:
                    weather_desc = w_name
                    forecast_desc = f"🌤️ 周辺エリアすべて雷危険なし (CAPE: {max_fc_cape:.0f} J/kg 平穏)"
                
                # 解除時刻の算出 (自地点 center_data の CAPE が警戒しきい値 cape_thresh を下回る予定時刻)
                clear_time_info = ""
                if is_thunder_now or is_thunder_forecast:
                    last_danger_idx = -1
                    center_h_capes_all = center_data.get("hourly", {}).get("cape", [])
                    scan_end = min(start_idx + 12, len(center_h_capes_all))
                    for i in range(start_idx, scan_end):
                        if (center_h_capes_all[i] or 0) >= cape_thresh:
                            if i > last_danger_idx:
                                last_danger_idx = i
                                    
                    if last_danger_idx != -1:
                        clear_idx = last_danger_idx + 1
                        if clear_idx < len(hourly_times):
                            t_raw = hourly_times[clear_idx]
                            t_str = t_raw.split("T")[1][:5] if "T" in t_raw else t_raw
                            diff_hours = clear_idx - start_idx
                            hours_desc = "まもなく" if diff_hours <= 0 else f"約 {diff_hours} 時間後"
                            clear_time_info = f"`{t_str}` 頃（{hours_desc}）に警戒数値 (`{cape_thresh:.0f} J/kg`) を下回り解除となる見込みです。"
                        else:
                            clear_time_info = f"今後12時間以上、警戒数値 (`{cape_thresh:.0f} J/kg`) を超える大気不安定が継続する見込みです。"

                # 今後12時間の CAPE 予報リストの抽出
                hourly_capes_12h = []
                for i in range(start_idx, min(start_idx + 12, len(hourly_times))):
                    t_raw = hourly_times[i]
                    t_str = t_raw.split("T")[1][:5] if "T" in t_raw else t_raw
                    c_val = center_data.get("hourly", {}).get("cape", [])[i] or 0.0
                    hourly_capes_12h.append((t_str, c_val))

                return is_thunder_now, weather_desc, loc_desc, is_thunder_forecast, forecast_desc, clear_time_info, max_now_cape, max_fc_cape, hourly_capes_12h
    except Exception as e:
        return False, f"取得エラー: {e}", "", False, f"取得エラー: {e}", "", 0.0, 0.0, []
        
    return False, "データなし", "", False, "データなし", "", 0.0, 0.0, []


def get_weather_report(config):
    """
    Open-Meteo API を叩いて、現在の天気、気温、雷エネルギー(CAPE)、落雷実況、今後12時間のCAPE予報リストをフォーマットした Telegram 用 Markdown 文字列を返します。
    """
    lightning_cfg = config.get("lightning_protection", {})
    if not isinstance(lightning_cfg, dict):
        return "❌ 位置情報が未設定です。config.json の lightning_protection を確認してください。"
        
    lat, lon = parse_location(lightning_cfg)
    if lat is None or lon is None:
        return "❌ 位置情報が未設定です。config.json の location を確認してください。"
        
    fc_cfg = lightning_cfg.get("forecast_protection", {})
    fc_hours = fc_cfg.get("lookahead_hours", 3) if isinstance(fc_cfg, dict) else 3
    
    # check_lightning_alert の判定を100%そのまま使用
    res = check_lightning_alert(lightning_cfg, lookahead_hours=fc_hours)
    is_now, weather_desc, loc_desc = res[0], res[1], res[2]
    forecast_desc, clear_info_str = res[4], res[5]
    now_cape = res[6] if len(res) >= 7 else 0.0
    fc_cape = res[7] if len(res) >= 8 else 0.0
    hourly_capes_12h = res[8] if len(res) >= 9 else []
    
    # 気温・降水量の取得
    url = f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}&current=temperature_2m,precipitation&timezone=Asia%2FTokyo"
    temp_str = "不明"
    prec_str = ""
    weather_str = weather_desc
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "DualSleeper/1.0"})
        with urllib.request.urlopen(req, timeout=10) as response:
            if response.status == 200:
                data = json.loads(response.read().decode("utf-8"))
                current = data.get("current", {})
                temp = current.get("temperature_2m", None)
                temp_str = f"{temp} °C" if temp is not None else "不明"
                prec = current.get("precipitation", 0.0)
                if prec is not None and prec > 0.0:
                    prec_str = f" 🌧️ (降水量: `{prec:.1f} mm/h`)"
    except Exception:
        pass
        
    thunder_status_str = "⚡️ **現地で雷雨発生中！ (DANGER)**" if is_now else "☀️ **雷なし (NORMAL)**"
    
    cape_thresh = float(lightning_cfg.get("cape_threshold", 2500))
    
    # CAPE雷エネルギーの評価テキスト
    if now_cape >= cape_thresh:
        cape_status_str = f"`{now_cape:.0f} J/kg` 🚨 **(極度に不安定: 警戒{cape_thresh:.0f}以上)**"
    elif now_cape >= 1000:
        cape_status_str = f"`{now_cape:.0f} J/kg` 🟡 **(やや不安定: 注意)**"
    else:
        cape_status_str = f"`{now_cape:.0f} J/kg` 🟢 **(平穏・安全)**"
        
    # 今後12時間の CAPE 予報リスト作成
    cape_list_lines = []
    for t_str, c_val in hourly_capes_12h:
        if c_val >= cape_thresh:
            badge = f"🚨 (警戒{cape_thresh:.0f}超)"
        elif c_val >= 1000:
            badge = "🟡 (注意1000超)"
        else:
            badge = "🟢 (平穏)"
        cape_list_lines.append(f"・`{t_str}` ➔ `{c_val:.0f} J/kg` {badge}")
        
    cape_12h_block = "\n".join(cape_list_lines) if cape_list_lines else "・データ取得なし"
    
    pc_name = get_computer_name()
    report = (
        f"🌩️ **[{pc_name}] 現在の天気・防災レポート**\n"
        f"📍 **観測地点:** {loc_desc}\n"
        f"{thunder_status_str}\n"
        f"🌤️ **天候:** {weather_str}{prec_str}\n"
        f"🌡️ **気温:** `{temp_str}`\n"
        f"⚡ **雷エネルギー (CAPE):** {cape_status_str}\n"
        f"📈 **今後{fc_hours}時間の最大CAPE:** `{fc_cape:.0f} J/kg`\n\n"
        f"📊 **今後12時間の雷エネルギー (CAPE) 予報:**\n"
        f"{cape_12h_block}"
    )
    if forecast_desc:
        report += f"\n\n🔮 **雷予報:** {forecast_desc}"
    if clear_info_str:
        report += f"\n🕐 **解除見込み:** {clear_info_str}"
    return report


def _handle_telegram_callback_query(bot_token, chat_id, pc_name, cb):
    """Telegramインラインボタン押下時のコールバックイベントを処理します。"""
    if not isinstance(cb, dict):
        return
    cb_msg = cb.get("message") or {}
    sender_chat_id = str((cb_msg.get("chat") or {}).get("id", "") or (cb.get("from") or {}).get("id", ""))
    if sender_chat_id != str(chat_id):
        return

    cb_id = cb.get("id", "")
    cb_data = cb.get("data", "")
    if cb_data == "extend_sleep":
        if app_state.is_sleep_pending:
            with app_state.state_lock:
                if not app_state.telegram_extend_request:
                    app_state.telegram_extend_streak += 1
                app_state.telegram_extend_request = True
                cur_streak = app_state.telegram_extend_streak
            ext_min = calculate_telegram_extend_seconds(cur_streak) // 60
            answer_telegram_callback_query(bot_token, cb_id, f"⏳ スリープ移行を{ext_min}分間延長しました！(連続{cur_streak}回目)")
            reply_text = f"🟢 **[{pc_name}]** スリープ移行を一時的に **{ext_min}分間** 延長しました。(連続{cur_streak}回目 / モニター消灯状態維持)"
            print(f"\n{get_timestamp()} [リモート設定] Telegramの延長ボタンが押されたため、スリープ移行を{ext_min}分間延長します（連続{cur_streak}回目）。")
            send_telegram_notification(bot_token, chat_id, reply_text)
        else:
            answer_telegram_callback_query(bot_token, cb_id, "ℹ️ すでに延長済み、または予告期間が終了しています。")


def telegram_worker(bot_token, chat_id, pc_name):
    """Telegramのロングポーリング受信を専門に行う非同期ワーカースレッドです。"""
    
    if not bot_token or not chat_id:
        return
        
    print(f"{get_timestamp()} [システム] Telegramリモート受信スレッドを起動しました。(ロングポーリング監視)")
    
    # 起動時の古い過去ログを処理しないよう、最新のupdate_idを取得してoffsetを初期化
    # (offset=-1 は最新1件だけを返す。limit:1 は未確認キューの最古を返すため使わない)
    try:
        url = f"https://api.telegram.org/bot{bot_token}/getUpdates"
        req = urllib.request.Request(
            url,
            data=json.dumps({"offset": -1, "timeout": 0}).encode("utf-8"),
            headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=10) as response:
            res_data = json.loads(response.read().decode("utf-8"))
            if res_data.get("ok") and res_data.get("result"):
                app_state.telegram_offset = res_data["result"][-1]["update_id"] + 1
    except Exception as e:
        print(f"{get_timestamp()} [警告] Telegram の初期 offset 取得に失敗しました (古い更新を処理する可能性があります): {e}")

    while True:
        try:
            url = f"https://api.telegram.org/bot{bot_token}/getUpdates"
            payload = {
                "offset": app_state.telegram_offset,
                "timeout": 30, # 30秒間Telegramサーバー側で接続を維持（ロングポーリング）
                "allowed_updates": ["message", "callback_query"]
            }
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"}
            )
            # タイムアウトは接続維持時間(30秒)より少し長めの40秒を設定
            with urllib.request.urlopen(req, timeout=40) as response:
                res_data = json.loads(response.read().decode("utf-8"))
                if not res_data.get("ok"):
                    time.sleep(5)
                    continue
                    
                for update in res_data.get("result", []):
                    app_state.telegram_offset = update["update_id"] + 1
                    cb = update.get("callback_query")
                    if cb:
                        _handle_telegram_callback_query(bot_token, chat_id, pc_name, cb)
                        continue
                    message = update.get("message")
                    if not message:
                        continue
                        
                    # セキュリティ：登録されたあなたのChat IDからのメッセージのみ処理する
                    sender_chat_id = str(message.get("chat", {}).get("id", ""))
                    if sender_chat_id != str(chat_id):
                        continue
                        
                    text = message.get("text", "").strip()
                    if not text:
                        continue
                        
                    # ===== スリープ警告中の割り込み処理 =====
                    if app_state.is_sleep_pending:
                        with app_state.state_lock:
                            if not app_state.telegram_extend_request:
                                app_state.telegram_extend_streak += 1
                            app_state.telegram_extend_request = True
                            cur_streak = app_state.telegram_extend_streak
                        ext_min = calculate_telegram_extend_seconds(cur_streak) // 60
                        reply_text = f"🟢 **[{pc_name}]** スリープ移行を一時的に **{ext_min}分間** 延長しました。(連続{cur_streak}回目 / モニター消灯状態維持)"
                        print(f"\n{get_timestamp()} [リモート設定] Telegramから割り込み入力を受信したため、スリープ移行を{ext_min}分間延長します（連続{cur_streak}回目）。")
                        send_telegram_notification(bot_token, chat_id, reply_text)
                        continue

                    # 通常時のコマンド解析 (大文字小文字を区別せず前置部分を取得)
                    text_lower = text.lower()
                    text_parts = text_lower.split()
                    cmd = text_parts[0]
                    
                    reply_text = ""
                    
                    # 1. sleep コマンドのハンドリング (トグル化)
                    if cmd in ("/sleep", "sleep"):
                        # 電源予約のトグルマップ (None -> sleep -> hibernate -> None)
                        next_power_modes = {
                            None: "sleep",
                            "sleep": "hibernate",
                            "hibernate": None
                        }
                        
                        # 引数が直接指定されている場合は優先適用
                        with app_state.state_lock:
                            if len(text_parts) > 1:
                                sub_cmd = text_parts[1]
                                if sub_cmd in ("sleep", "s"):
                                    app_state.force_power_mode = "sleep"
                                elif sub_cmd in ("hibernate", "h"):
                                    app_state.force_power_mode = "hibernate"
                                elif sub_cmd in ("cancel", "c", "off", "none"):
                                    app_state.force_power_mode = None
                                else:
                                    app_state.force_power_mode = "invalid"
                            else:
                                # 引数なしはトグル
                                app_state.force_power_mode = next_power_modes.get(app_state.force_power_mode, None)
                            
                        if app_state.force_power_mode == "invalid":
                            reply_text = f"❌ **[{pc_name}]** 無効な予約モードです。`sleep` とだけ送信して切り替えてください。"
                        else:
                            mode_labels = {
                                "sleep": "強制スタンバイ (スリープ)",
                                "hibernate": "強制休止状態 (ハイバネート)",
                                None: "予約なし (通常動作)"
                            }
                            next_labels = {
                                "sleep": "強制休止状態 (ハイバネート)",
                                "hibernate": "予約なし (解除)",
                                None: "強制スタンバイ (スリープ)"
                            }
                            reply_text = (
                                f"🟢 **[{pc_name}] 電源予約設定**\n"
                                f"電源予約を `{mode_labels[app_state.force_power_mode]}` に変更しました。\n\n"
                                f"※次回 `sleep` と送信すると、次のモード (`{next_labels[app_state.force_power_mode]}`) に切り替わります。"
                            )
                            print(f"\n{get_timestamp()} [リモート予約] Telegramから電源予約変更を受信: {str(app_state.force_power_mode).upper()}")
                    
                    # 2. status コマンドのハンドリング（中央値・最高通信速度の表示拡張）
                    elif cmd in ("/status", "status"):
                        state_names = {0: "通常状態 (State 0)", 1: "通信監視中 (State 1)", 2: "消灯中 (State 2)"}
                        state_str = state_names.get(app_state.current_state_num, "不明")
                        
                        mode_labels = {
                            "sleep": "強制スタンバイ (スリープ)",
                            "hibernate": "強制休止状態 (ハイバネート)",
                            None: "なし (通常動作)"
                        }
                        mode_str = mode_labels.get(app_state.force_power_mode, "なし")
                        
                        config_tmp = load_config()
                        server_mode_val = get_server_mode_type(config_tmp)
                        server_labels = {
                            "off": "オフ (通常運用)",
                            "desktop": "デスクトップ時のみ有効",
                            "always": "常時適用"
                        }
                        server_str = server_labels.get(server_mode_val, "オフ")
                        
                        # 強制点灯状態の文字列生成
                        now_t = time.time()
                        if now_t < app_state.current_media_force_until and app_state.current_media_force_until > 0:
                            rem_sec = int(app_state.current_media_force_until - now_t)
                            media_str = f"有効 (残り {rem_sec} 秒)"
                        else:
                            media_str = "なし"
                        
                        # 通信速度テキスト（中央値・最高表示）
                        if app_state.current_state_num in (1, 2) and app_state.current_low_net_sec > 0:
                            net_str = f"直近{format_window_label(app_state.current_net_window_sec)} 中央値 {app_state.current_net_median_speed:.1f} KB/s (最高: {app_state.current_net_max_speed:.1f} KB/s、{format_speed_age(app_state.current_net_max_age_sec)})"
                        else:
                            net_str = f"{app_state.current_net_speed:.1f} KB/s (瞬間値)"
                        
                        # 落雷警戒ステータス
                        if app_state.lightning_alert_active:
                            lightning_status_str = "⚡️ 落雷発生中！ (DANGER)"
                        elif app_state.is_lightning_forecast_risk:
                            lightning_status_str = "⚡️ autoハイバネート待機中 (WARNING)"
                        else:
                            lightning_status_str = "☀️ 通常 (NORMAL)"
                        
                        # 電源プロファイル（プラン）ステータスの動的生成
                        p_cfg_status = config_tmp.get("power_plan_control", {})
                        active_guid_now, active_name_now = get_active_power_scheme()
                        disp_plan_name = active_name_now or app_state.original_power_plan_name or "通常プラン"
                        
                        if p_cfg_status.get("enabled", False):
                            if app_state.is_power_saver_applied:
                                power_plan_str = f"🍃 {disp_plan_name} (省電力切替中)"
                            elif app_state.is_ultimate_plan_applied:
                                power_plan_str = f"🎮 {disp_plan_name} (ゲーム昇格中)"
                            elif app_state.is_ai_plan_applied:
                                power_plan_str = f"🤖 {disp_plan_name} (AI昇格中)"
                            else:
                                power_plan_str = f"⚡ {disp_plan_name} (通常運用中)"
                        else:
                            power_plan_str = f"⚡ {disp_plan_name} (自動切替: オフ)"

                        # 残りカウントダウン時間のフォーマット生成
                        rem_sec = 0
                        if app_state.current_state_num == 2:
                            # State 2 (消灯中): スリープ/休止までの残り時間
                            st_limit = app_state.standby_limit
                            rem_sec = max(0, int(st_limit - app_state.current_low_net_sec))
                            rem_label = "スリープまで残り"
                        elif app_state.current_state_num == 1:
                            # State 1 (通信監視中): 低通信確認が完了して消灯するまでの残り時間
                            chk_dur = config_tmp.get("network_check_duration_seconds", 30)
                            rem_sec = max(0, int(chk_dur - app_state.current_low_net_sec))
                            rem_label = "消灯まで残り"
                        else:
                            # State 0 (通常状態): 無操作判定時間までの残り ＋ 通信監視時間 (30秒) の総残り時間
                            idle_lim = config_tmp.get("idle_limit_seconds", 120)
                            chk_dur = config_tmp.get("network_check_duration_seconds", 30)
                            rem_sec = max(0, int(max(0, idle_lim - app_state.current_idle_sec) + chk_dur))
                            rem_label = "消灯まで残り"
                            
                        if rem_sec >= 60:
                            rem_time_str = f"`{rem_sec // 60}分{rem_sec % 60}秒`"
                        else:
                            rem_time_str = f"`{rem_sec}秒`"

                        margin_kbs = float(config_tmp.get("dynamic_network_margin_kbs", config_tmp.get("network_limit_kbs", 30.0)))
                        base_sp = float(app_state.current_net_baseline_speed)
                        calc_limit = max(margin_kbs, base_sp + margin_kbs)
                        dyn_limit_str = f"{calc_limit:.1f} KB/s (ベース {base_sp:.1f} + マージン {margin_kbs:.1f} KB/s)"

                        gs_cfg = config_tmp.get("game_server_protection", {})
                        gs_enabled = isinstance(gs_cfg, dict) and gs_cfg.get("enabled", False)
                        gs_port_input = gs_cfg.get("ports", gs_cfg.get("port", 8211)) if isinstance(gs_cfg, dict) else 8211
                        if gs_enabled:
                            has_player, p_count, p_str = check_game_server_port(gs_port_input)
                            if has_player:
                                game_srv_str = f"🎮 接続あり ({p_count}名 / ポート: {p_str})"
                            else:
                                game_srv_str = f"💤 接続なし (ポート: {p_str})"
                        else:
                            game_srv_str = "オフ"

                        wsl_cfg_s = config_tmp.get("wsl_ssh_protection", {})
                        if isinstance(wsl_cfg_s, dict) and wsl_cfg_s.get("enabled", False):
                            has_wsl_s, wsl_c_s = check_wsl_ssh_active(wsl_cfg_s)
                            wsl_srv_str = f"🐧 接続あり ({wsl_c_s}件)" if has_wsl_s else "💤 接続なし"
                        else:
                            wsl_srv_str = "オフ"

                        wsl_gpu_cfg_s = config_tmp.get("wsl_gpu_protection", {})
                        if isinstance(wsl_gpu_cfg_s, dict) and wsl_gpu_cfg_s.get("enabled", False):
                            has_wsl_gpu_s, wsl_gpu_used_s, wsl_gpu_util_s = check_wsl_gpu_active(wsl_gpu_cfg_s)
                            wsl_gpu_str = f"🐧 稼働中 (VRAM {wsl_gpu_used_s}MB / {wsl_gpu_util_s}%)" if has_wsl_gpu_s else f"💤 稼働なし (VRAM {wsl_gpu_used_s}MB / {wsl_gpu_util_s}%)"
                        else:
                            wsl_gpu_str = "オフ"

                        reply_text = (
                            f"📊 **[{pc_name}] 現在のステータス**\n"
                            f"·状態: {state_str}\n"
                            f"·判定: `{app_state.current_status_reason}`\n"
                            f"·電源プラン: `{power_plan_str}`\n"
                            f"·無操作時間: {app_state.current_idle_sec:.1f} 秒\n"
                            f"·通信速度: {net_str}\n"
                            f"·動的通信上限: `{dyn_limit_str}`\n"
                            f"·{rem_label}: {rem_time_str}\n"
                            f"·GPU使用率: {app_state.current_gpu_util} %\n"
                            f"·ゲームサーバ保護: `{game_srv_str}`\n"
                            f"·WSL SSH保護: `{wsl_srv_str}`\n"
                            f"·WSL GPU保護: `{wsl_gpu_str}`\n"
                            f"·落雷: `{lightning_status_str}`\n"
                            f"·強制点灯: `{media_str}`\n"
                            f"·電源予約: `{mode_str}`\n"
                            f"·サーバモード: `{server_str}`"
                        )
                    
                    # 3. server コマンドのハンドリング
                    elif cmd in ("/server", "server"):
                        config = load_config()
                        current_mode = get_server_mode_type(config)
                        
                        # トグル遷移の定義 (off -> desktop -> always -> off)
                        next_modes = {
                            "off": "desktop",
                            "desktop": "always",
                            "always": "off"
                        }
                        
                        if len(text_parts) > 1:
                            sub_cmd = text_parts[1]
                            if sub_cmd in ("off", "desktop", "always"):
                                next_mode = sub_cmd
                            else:
                                next_mode = None
                        else:
                            next_mode = next_modes.get(current_mode, "off")
                            
                        if next_mode:
                            config["server_mode"] = next_mode
                            save_config(config)
                            
                            mode_labels = {
                                "off": "オフ (通常運用)",
                                "desktop": "デスクトップ時のみ有効",
                                "always": "常時適用"
                            }
                            
                            reply_text = (
                                f"⚙️ **[{pc_name}] サーバモード設定**\n"
                                f"サーバモードを `{mode_labels[next_mode]}` に変更・保存しました。\n\n"
                                f"※次回 `server` と単体で送信すると、次のモード (`{mode_labels[next_modes[next_mode]]}`) に切り替わります。"
                            )
                            print(f"\n{get_timestamp()} [リモート設定] Telegramからサーバモード変更を受信: {next_mode.upper()}")
                        else:
                            reply_text = f"❌ **[{pc_name}]** 無効なモードです。`off`, `desktop`, `always` から選択するか、`server` とだけ送信して切り替えてください。"
                    
                    # 3.5 雷警報への即応ハンドリング (警報通知で案内している「1」/「h」単独返信)
                    #     警報発令中・予報警戒中のみ有効。通常時の誤入力では予約しない
                    elif cmd in ("1", "h") and (app_state.lightning_alert_active or app_state.is_lightning_forecast_risk):
                        with app_state.state_lock:
                            app_state.force_power_mode = "hibernate"
                        reply_text = (
                            f"⚡ **[{pc_name}] 休止状態（ハイバネート）予約を受け付けました**\n"
                            f"落雷警報への応答として、電源予約を `強制休止状態 (ハイバネート)` に設定しました。"
                        )
                        print(f"\n{get_timestamp()} [リモート予約] Telegramの即応返信 ({cmd}) により休止状態を予約しました。")

                    # 4. weather コマンドのハンドリング
                    elif cmd in ("/weather", "weather", "tenki", "/tenki"):
                        config_tmp = load_config()
                        reply_text = get_weather_report(config_tmp)
                        print(f"\n{get_timestamp()} [リモート情報] Telegramから天気レポート要求を受信")
                    
                    # 5. 無効な入力（その他のメッセージ）に対するヘルプ自動応答 (古いコマンドは削除)
                    else:
                        reply_text = (
                            f"💡 **[{pc_name}] コマンドヘルプ**\n"
                            f"送信するたびに状態が切り替わるトグル式コマンドが便利です。\n\n"
                            f"📌 **トグルコマンド (送信するたびに順次切替)**\n"
                            f"· `sleep` : 電源予約の切替\n"
                            f"  (予約なし ➔ 強制スリープ ➔ 強制休止状態)\n"
                            f"· `server`: サーバモードの切替\n"
                            f"  (オフ ➔ デスクトップのみ ➔ 常時適用)\n\n"
                            f"📌 **通常コマンド**\n"
                            f"· `status` : 現在の稼働状況を確認する\n"
                            f"· `weather`: 現在の天気・気温・落雷情報を確認する"
                        )
                        
                    if reply_text:
                        send_telegram_notification(bot_token, chat_id, reply_text)
                        
        except Exception as e:
            # ネット切断等の一時的な例外は5秒後に再試行。警告は抑制付きで最大10分に1回だけ出す
            _warn_throttled("telegram_worker", f"Telegram 受信ループでエラーが発生しました (再試行を継続します): {e}")
            time.sleep(5)
