# Dual Sleeper (English)

[🌐 日本語 (Japanese)](README.md) | **English**

> **Dual Sleeper** is a **context-aware power management application** that intelligently controls monitor screen-off and system sleep based on the user's real-time activities and behavior in front of the PC.

Simply double-click `run.bat` to launch. It automatically manages screen dimming, system sleep, and emergency hibernation during nearby lightning storms for AI workstations, gaming PCs, and remote servers.

No complex installation or account registration required. It runs quietly in the background, automatically detecting user idleness, unlisted video streaming, game server connections, voice calls, AI training, heavy CPU tasks (including Windows Update), and nearby lightning activity.

---

## 🌟 Key Features & Use Cases

1. **Two-Tier Network Architecture (State 1 & State 2)**
   * **State 1 (Screen On / Pre-Off):** Protects active unlisted video streams (TVer, NicoNico, web players) using a fixed threshold (`network_limit_kbs`: 30.0 KB/s) and moving median filter to prevent unexpected screen dimming.
   * **State 2 (Screen Off / Standby Wait):** Applies a dynamic baseline + margin (`dynamic_network_margin_kbs`: 30.0 KB/s) to absorb background cloud sync noise and smoothly transition to system sleep.
2. **3-Second Debouncing Filter**
   * Sub-second pulse noise (<3 seconds) is 100% ignored. Only sustained activity (>=3 seconds, such as Immich photo browsing or file transfers) resets the sleep countdown.
3. **Game Server Protection (`game_server_protection`)**
   * Monitors active external client connections on target ports (e.g., Palworld `8211`, Minecraft `25565`, Immich `2283`) over WAN, Tailscale, or LAN.
   * **Players Connected (>=1):** Absolutely blocks system sleep (keeps timer reset).
   * **All Players Disconnected (0):** Automatically resumes standby countdown and sleeps after 5 minutes.
4. **AI, CPU & Windows Update Protection**
   * Prevents system sleep while NVIDIA GPUs are running AI processes (`python.exe`, `llama-server`) with >=4GB VRAM.
   * Protects system sleep during heavy CPU tasks (>=80% CPU usage) such as video encoding, compilation, and **Windows Update installation (`TiWorker.exe`)**.
5. **WASAPI Audio & Large Download Protection**
   * Keeps the system awake during active voice calls (Discord, LINE, Zoom) via Windows Core Audio API.
   * Detects temporary download files (`.crdownload`, `.part`) to delay sleep until downloads complete.
6. **Lightning & Heavy Rain Protection (Open-Meteo Integration)**
   * Automatically escalates standby to **Hibernation (S4: Power Off)** when lightning, heavy rain, or high CAPE index is detected near your location while away.
7. **Download Completion Notifications**
   * Automatically sends Discord / Telegram alerts when high-traffic sessions (>=10 mins) settle down while in screen-off State 2.
8. **AI Completion Desktop & Mobile Alerts**
   * Triggers Windows native desktop toast popups (when active) and mobile alerts (when away) as soon as heavy AI tasks (ComfyUI, PyTorch >=30s) complete.

---

## 🚀 Quick Start

1. **Download & Clone**
   * **New Installation:** `git clone -b experiment https://github.com/OKPN/dual-sleeper.git` (or download ZIP).
   * **Update Existing:** Run `git pull` inside the folder.
2. **Run**
   * Double-click **`run.bat`** (Embedded Python 3.11 included; no Python installation needed).
3. **Check Network Speed**
   * Leave the PC untouched for a moment to observe your baseline network speed (`Median KB/s`) in the console.
4. **Enjoy Automated Protection**
   * Runs in the background with zero setup required out of the box!

---

## 📚 Detailed Documentation (Docs)

* 🌩️ **[Lightning Protection Guide](docs/lightning_protection.md)**  
  Google Maps coordinate setup, auto-hibernation configuration, and weather reports.
* 📱 **[Notifications & Remote Control Guide](docs/notifications_remote.md)**  
  Discord Webhook, Telegram Bot commands (`/status`, 1-second response), and Web WoL (CloudWaker) one-tap wake-up links.
* ⚡ **[Power Plan Control Guide](docs/power_plan_control.md)**  
  Dynamic switching between Power Saver (idle), Ultimate Performance (gaming), and High Performance (AI / CPU).
* 🎮 **[Game Server Protection Guide](docs/game_server_protection.md)**  
  Port monitoring settings for single or multiple ports over Tailscale and LAN.

---

## ⚙️ Configuration Reference (`config.json`)

| Category | Parameter | Default | Unit | Description |
| :--- | :--- | :--- | :--- | :--- |
| **Idle** | `idle_limit_seconds` | `300` | sec | Physical inactivity time before screen off (5 min). |
| | `network_check_duration_seconds` | `30` | sec | Network speed monitoring window duration. |
| | `check_interval_seconds` | `5` | sec | Main loop polling interval. |
| | `standby_after_monitor_off_seconds` | `300` | sec | Standby delay after screen turns off (5 min). |
| | `force_monitor_off_idle_seconds` | `900` | sec | Forced screen off timeout for long idle (15 min). |
| | `force_sleep_on_dialog` | `false` | bool | Force sleep if save confirmation dialog rejects sleep. |
| | `no_sleep_start_hour` / `end_hour` | `0` / `0` | hour | Time window to completely block sleep and monitor off (0=disabled). |
| **Network** | `network_limit_kbs` | `30.0` | KB/s | **State 1** fixed network limit for unlisted video stream protection. |
| | `dynamic_network_margin_kbs` | `30.0` | KB/s | **State 2** margin added above dynamic baseline network speed. |
| | `high_network_limit_kbs` | `625.0` | KB/s | High-traffic threshold for streaming (5 Mbps equivalent). |
| | `state2_net_reset_duration_seconds` | `15` | sec | Consecutive seconds instantaneous speed must exceed limit in **State 2** to reset standby (spike filter). |
| | `state2_mid_net_max_grace_seconds` | `1200` | sec | Max extension cap in **State 2** for mid-speed background traffic below `high_network_limit_kbs` (20 min; 0=unlimited). |
| **Game Server**| `game_server_protection.enabled` | `false` | bool | Enable active port connection protection (Palworld, Minecraft, etc.). |
| | `game_server_protection.ports` | `[8211, 2283]` | array/int | Target port list to physically monitor active player connections. |
| **Timed Task** | `timed_port_protection.enabled` | `false` | bool | Maximum grace period for background tasks (email fetch, etc.). |
| | `timed_port_protection.ports` | `[993, 995]` | list | Remote destination port list (POP3s: 995, IMAPs: 993, etc.). |
| | `timed_port_protection.max_duration_seconds` | `600` | sec | Max allowance duration after screen-off (10 mins; forces sleep only when solo, prioritizes normal rules if other traffic exists). |
| **Parsec Wake** | `parsec_wake_protection.enabled` | `false` | bool | Automatically turn on monitor & keep awake while a Parsec client is connected; return to normal idle monitoring on disconnect. |
| | `parsec_wake_protection.log_path` | `C:\ProgramData\Parsec\log.txt` | path | Path to Parsec host log file. |
| | `parsec_wake_protection.stale_timeout_seconds` | `60` | sec | Inactivity timeout for cleaning up abnormal disconnects. |
| **WU Protect** | `windows_update_protection.enabled` | `true` | bool | Dedicated guard blocking sleep while Windows Update installer processes (`TiWorker.exe`, etc.) are active (enabled by default). |
| | `windows_update_protection.processes` | `["tiworker.exe", ...]` | list | Target Windows Update executable names to monitor. |
| | `windows_update_protection.min_cpu_delta_seconds` | `0.05` | sec | Minimum CPU time delta per cycle to consider active. |
| **WSL Protect** | `wsl_ssh_protection.enabled` | `false` | bool | Block sleep while an external SSH session to the WSL distro is established (disabled by default; only queries running distros, never starts a stopped one). |
| | `wsl_ssh_protection.distro` / `port` | `"Ubuntu-Server-24.04"` / `2222` | string/int | Target distro name and SSH port. |
| | `wsl_gpu_protection.enabled` | `false` | bool | Block sleep while WSL GPU usage (VRAM/utilization) is at or above thresholds (disabled by default). |
| | `wsl_gpu_protection.min_vram_mb` / `min_util_percent` | `4000` / `40` | MB/% | Minimum WSL GPU VRAM usage and utilization to consider active. |
| **Notifications**| `discord_webhook_url` | `""` | URL | Discord Webhook URL for one-way alerts. |
| | `telegram_bot_token` / `chat_id` | `""` / `""` | string | Telegram Bot Token and Chat ID for remote control and alerts. |
| | `wol_url` | `""` | URL | Web WoL (CloudWaker) one-tap wake-up URL. |
| | `download_completion_notification.enabled` | `false` | bool | Send alert when large downloads complete. |
| | `download_completion_notification.min_duration_seconds` | `600` | sec | Minimum traffic duration threshold (e.g. 10 min). |
| | `download_completion_notification.trigger_condition` | `"state2_only"` | string | Trigger condition (`"state2_only"` while idle/screen-off, `"always"`). |
| | `ai_completion_notification.enabled` | `false` | bool | Send alert when AI generation/inference completes. |
| | `ai_completion_notification.min_duration_seconds` | `30` | sec | Minimum AI processing duration threshold (30 sec). |
| | `ai_completion_notification.trigger_condition` | `"always"` | string | Trigger condition (`"always"`, `"state2_only"`). |
| | `ai_completion_notification.desktop_toast` | `true` | bool | Display Windows native desktop toast notification. |
| | `ai_completion_notification.debounce_seconds` | `15` | sec | Continuous idle duration required before confirming AI completion (avoids false alerts between steps). |
| | `sleep_pending_seconds` | `30` | sec | Pre-sleep countdown warning display duration. |
| | `desktop_notification` | `"weather_only"` | string | Windows native toast notifications (`"off"`, `"weather_only"`, `"all"`). |
| **Wakeup** | `wakeup_mouse_distance_px` | `100` | px | Pixel distance threshold to ignore mouse micro-vibrations on wake. |
| | `wakeup_mouse_grace_seconds` | `20` | sec | Grace period to ignore OS internal noise right after waking up. |
| | `wakeup_active_threshold_seconds` | `5` | sec | Continuous user activity duration needed to mark active post-wake. |
| **Power Plan** | `power_plan_control.enabled` | `false` | bool | Dynamic Windows Power Scheme switching (Power Saver / High Performance). |
| | `power_plan_control.default_power_plan` | `""` | string | Explicit restore power plan (e.g. `"Balanced"`, `""` for auto + saver guard). |
| | `power_plan_control.cpu_heavy_threshold_percent` | `80` | % | CPU load threshold for Windows Update / video encoding protection. |
| | `power_plan_control.cpu_heavy_duration_seconds` | `5` | sec | Sustained CPU load duration required to trigger CPU protection. |
| | `power_plan_control.power_saver_on_idle_monitor_off` | `true` | bool | Auto-switch to "Power Saver" plan when screen turns off in State 2. |
| | `power_plan_control.ultimate_on_game` | `true` | bool | Elevate to "Ultimate Performance" plan during GPU gaming. |
| | `power_plan_control.high_performance_on_ai` | `true` | bool | Elevate to "High Performance" plan during AI inference/training. |
| | `power_plan_control.high_performance_on_cpu` | `true` | bool | Elevate to "High Performance" plan during heavy CPU load. |
| | `power_plan_control.ai_plan_cooldown_seconds` | `180` | sec | Cooldown duration to maintain High Performance post-AI (3 mins, prevents transient voltage drops). |
| | `power_plan_control.hibernate_after_standby_seconds` | `0` | sec | After this many seconds in standby, the power plan itself (HIBERNATEIDLE) promotes the system to hibernate. Applied at startup to the managed plans (original / Power Saver / High Performance / Ultimate). 0 = unmanaged. |
| **Lightning** | `lightning_protection.enabled` | `false` | bool | Emergency auto-hibernation during nearby lightning/storm alerts. |
| | `lightning_protection.location` | `"35.681236, 139.767125"` | lat,lon | Google Maps coordinates for Open-Meteo weather scans (Tokyo Station). |
| | `lightning_protection.auto_hibernate` | `"state2_only"` | string | Auto-hibernate triggers (`"state2_only"`, `"always"`, `"off"`). |
| **GPU Protect**| `gpu_protect_processes` | `["python.exe", ...]` | list | Target GPU executable names to protect from sleep. |
| | `gpu_protect_min_vram_mb` | `4000` | MB | Minimum VRAM consumption threshold to confirm active AI process. |
| | `gpu_limit_percent` | `40` | % | GPU usage threshold to prevent sleep during protected processes. |
| | `game_gpu_threshold_percent` | `30` | % | GPU usage threshold to detect 3D gaming activity. |
| | `keep_awake_window_titles` | `["youtube:20", ...]`| list | Window title keywords and keep-awake durations (in minutes). |
| **Server Mode**| `server_mode` | `"off"` | string | High-speed screen-off server mode (`"off"`, `"desktop"`, `"always"`). |
| | `server_mode_standby_delay_seconds` | `600` | sec | Standby delay after screen off in server mode. |

---

## ❓ Frequently Asked Questions (Q&A)

### Q. How to change the screen dimming timer?
**A.** Modify `"idle_limit_seconds"` (in seconds) in `config.json`. For example, set `"idle_limit_seconds": 600` for 10 minutes.

### Q. How to change the sleep countdown timer after screen off?
**A.** Modify `"standby_after_monitor_off_seconds"` (in seconds) in `config.json`.

### Q. How to keep the screen awake for specific applications?
**A.** Add window title keywords to `"keep_awake_window_titles"` in `config.json` (e.g. `["youtube:20", "obs:360"]`).

### Q. How to prevent sleep during specific GPU applications?
**A.** Add executable names to `"gpu_protect_processes"` in `config.json` (e.g. `["python.exe", "sd-webui.exe"]`).

---

## 🧩 For Developers: Module Layout

The codebase is split by responsibility (launch is unchanged: `run.bat` -> `dual_sleeper.py`).

| File | Role |
| :--- | :--- |
| `dual_sleeper.py` | State machine (State 0/1/2, sleep pending) + compatibility facade re-exporting legacy symbols |
| `ds_state.py` | Shared cross-thread state `AppState` (`app_state`) and common utilities |
| `ds_power.py` | Power schemes, HIBERNATEIDLE, Win32 input/monitor/sleep control, hotkey |
| `ds_config.py` | Config load/save (JSONC comment preserving), location/time utilities |
| `ds_monitors.py` | GPU/port/WSL/Parsec/audio/Windows Update protection checks |
| `ds_notify.py` | Discord/Telegram/desktop notifications, weather, Telegram worker |

Tests: `python -m unittest tests/test_dual_sleeper.py` (never touches the real `config.json`).

## Credits & License

* **Project Lead / Developer:** OKPN
* **AI Co-Developer:** [Google Antigravity](https://deepmind.google/) (Google DeepMind)
* **License:** Distributed under the [MIT License](LICENSE). Copyright (c) 2026 OKPN.
* **Weather API:** Weather data provided by [Open-Meteo.com](https://open-meteo.com/) ([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/))
