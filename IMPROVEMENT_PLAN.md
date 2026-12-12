# Dual Sleeper 改善・リファクタリング計画書

作成日: 2026-12-12  
対象リポジトリ: `c:\Users\admin1\dev\dual_sleeper`  
対象ブランチ: `experiment`

---

## 0. 作業前ルール（必読・厳守）

1. **ブランチ運用:**
   - すべての変更は **`experiment`** ブランチ上で行うこと。
   - `main` ブランチへのマージ・プッシュは、全テスト通過後にユーザーへ確認・承認を得てから行うこと。
2. **動作環境と互換性の維持:**
   - ユーザーの実運用起動は `run.bat` 経由の **`.\python_embed\python.exe dual_sleeper.py`** である。
   - 既存のシステム Python (`python -m unittest tests/test_dual_sleeper.py`) だけでなく、**`.\python_embed\python.exe` でもインポートおよび起動が通ること** を必ず確認する（`python_embed` は標準ライブラリの一部が削られている場合があるため、新規標準ライブラリ追加時は実機確認必須）。
3. **機密・ローカルファイルの保護:**
   - `config.json` にはユーザーのトークンや位置情報が含まれるため、Git へコミットしないこと（変更が必要な場合は `config.json.example` を更新）。
   - `.bat` / `.cmd` ファイルを編集する場合は、必ず **CRLF (`\r\n`)** を維持すること。
4. **稼働中プロセスへの配慮:**
   - 作業完了後、実機で稼働中の `dual_sleeper.py` プロセスを再起動するかどうかはユーザーの指示に従うか、明示確認すること。

---

## Phase 1: クリーンアップ ＆ 品質・警告ゼロ化（低リスク）

### 1-1. テストの `ResourceWarning` 解消
- **対象:** `tests/test_dual_sleeper.py`（123行目・138行目付近）
- **内容:** `out = open(self.config_path, encoding="utf-8").read()` を `with open(self.config_path, encoding="utf-8") as f: out = f.read()` に修正し、ファイルディスクリプタのクローズ漏れをなくす。
- **完了条件:** `python -m unittest tests/test_dual_sleeper.py` 実行時に `ResourceWarning` が 0 件になること。

### 1-2. 例外処理の可視化見直し
- **対象:** `dual_sleeper.py` 内の `except Exception: pass`
- **内容:** 意図的な無音フォールバック（`nvidia-smi` 不在環境など）は維持しつつ、設定保存や外部 API / `powercfg` 等の失敗が原因追跡を妨げる箇所について、過剰なノイズにならない範囲で警告ログまたはデバッグ情報の整理を行う。

---

## Phase 2: `dual_sleeper.py` の段階的モジュール分割（保守性向上）

現在 `dual_sleeper.py`（約 4,500 行）1 ファイルに全機能が集中しているため、責務ごとにモジュール分割する。  
**重要:** `tests/test_dual_sleeper.py` は `dual_sleeper` モジュールから直接関数・クラスを参照しているため、**分割後も `dual_sleeper.py` 側で元の公開シンボルを再エクスポート（ファサード互換）し、既存テストのインポートを壊さないこと。**

### 分割構成案

1. **`ds_config.py`（設定・テキスト・幾何ユーティリティ）**
   - `load_config`, `save_config`, `_parse_jsonc_text`
   - `parse_location`, `parse_location_info`, `get_auto_hibernate_mode`, `get_server_mode_type`, `is_no_sleep_time`
   - `get_downloads_folder`, `is_downloading_active`, `calculate_median`

2. **`ds_power.py`（電源プラン・Win32 入力/画面/スリープ制御）**
   - `get_active_power_scheme`, `get_power_scheme_by_keyword`, `set_power_scheme`, `restore_original_power_scheme`
   - `_parse_hibernate_idle_ac`, `get_hibernate_idle_seconds`, `set_hibernate_idle_seconds`, `collect_hibernate_idle_targets`, `ensure_hibernate_idle`
   - `turn_off_monitor`, `turn_on_monitor`, `go_to_sleep`
   - `get_idle_duration`, `get_last_input_time_raw`, `get_mouse_position`, `get_active_window_title`, `is_desktop_active`, `check_controller_activity`
   - `hotkey_worker`

3. **`ds_monitors.py`（各種センサー・保護判定・フィルター）**
   - `NetworkMonitor`
   - `get_gpu_status`, `get_local_ip_set`, `check_game_server_port`, `check_remote_ports_active`
   - `check_wsl_ssh_active`, `_parse_ss_established`, `check_wsl_gpu_active`, `_parse_wsl_gpu_output`
   - `ParsecMonitor`, `_parse_parsec_log_line`
   - `check_windows_update_active`, `is_audio_session_active`
   - `evaluate_state2_network_filter`

4. **`ds_notify.py`（外部通知・Telegram Bot・気象予報）**
   - `send_discord_notification`, `send_telegram_notification`, `answer_telegram_callback_query`, `send_windows_desktop_notification`, `send_notifications`
   - `build_sleep_pending_reply_markup`, `calculate_telegram_extend_seconds`, `_handle_telegram_callback_query`, `telegram_worker`
   - `get_address_from_coords`, `check_lightning_alert`, `get_weather_report`

5. **`dual_sleeper.py`（状態マシン本体 ＋ 互換ファサード）**
   - 上記モジュール群からのシンボル再エクスポート
   - `main()` の状態遷移ループ（State 0 / State 1 / State 2 / `sleep_pending`）

### 分割時の注意事項
- 共有状態（`state_lock`, `is_sleep_pending`, `telegram_extend_request`, `telegram_extend_streak`, `original_power_plan_guid` 等）は、モジュール間で循環参照や値のズレ（`from x import var` による値コピー）が起きないよう、専用の `AppState` コンテキストオブジェクトまたは明確なゲッター/セッター経由で扱うこと。
- **1モジュール分割するごとに必ず全ユニットテストを実行** し、テストが通る状態を保ったまま段階的に進めること。

---

## Phase 3: 最終検証 ＆ リリース整理

1. **単体テストの完全通過確認:**
   - `python -m unittest tests/test_dual_sleeper.py` で全 62 件（＋新規追加テスト）が `OK` かつ警告ゼロであること。
2. **組み込み Python スモークテスト:**
   - `.\python_embed\python.exe -c "import dual_sleeper; cfg = dual_sleeper.load_config(); print('OK', len(cfg))"` がエラーなく通ること。
3. **ドキュメント整合確認:**
   - `README.md`、`README_EN.md`、`config.json.example` に記載の設定項目が最新実装と一致しているか確認する。
4. **Git 整理:**
   - `experiment` ブランチへコミット・プッシュし、ユーザー確認後に `main` へマージしてリリースを同期する。
