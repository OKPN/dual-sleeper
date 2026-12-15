"""未ログオン見張り: 起動後、誰もログオンしないままならスリープさせる。

dual_sleeper 本体はユーザーのデスクトップセッションで動くため、再起動後に
ログオン画面で止まると本体が存在せず、PC が起きたままになる。その穴を
埋める小さな見張りで、タスクスケジューラの「システム起動時」トリガーから
SYSTEM 権限・pythonw (無窓) で起動される想定。

- 1分おきにログオン済みセッションの有無を確認する
- ログオンが確認できたら即終了する (以降は dual 本体の担当)
- Windows Update の後処理 (TrustedInstaller / TiWorker) が動いている間は
  猶予を延長する (更新作業中に寝かせない)。ただし上限4時間
- 猶予 (既定30分) を過ぎても未ログオンならスリープさせる

このタスクを削除すると、未ログオン時の自動スリープだけが無くなる。
ログオン後の dual 本体の動作には影響しない。
"""
import ctypes
import os
import sys
import time
from ctypes import wintypes

CHECK_INTERVAL_SEC = 60.0       # 確認間隔: 1分
GRACE_SEC = 1800.0              # 未ログオンのまま寝かせるまでの猶予: 30分
MAX_WAIT_SEC = 4 * 3600.0       # 更新延長込みの上限: 4時間
UPDATE_PROCESSES = {"trustedinstaller.exe", "tiworker.exe"}

_LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prelogon_watchdog.log")


def log(message):
    try:
        with open(_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except OSError:
        pass


def decide(elapsed_sec, logged_on, update_active, grace_sec=GRACE_SEC, max_wait_sec=MAX_WAIT_SEC):
    """次の行動を返す: 'exit' (ログオン済み) / 'sleep' / 'extend' (更新中) / 'wait'。"""
    if logged_on:
        return "exit"
    if elapsed_sec >= max_wait_sec:
        return "sleep"
    if elapsed_sec >= grace_sec:
        return "extend" if update_active else "sleep"
    return "wait"


class _WtsSessionInfo(ctypes.Structure):
    _fields_ = [
        ("SessionId", wintypes.DWORD),
        ("pWinStationName", wintypes.LPWSTR),
        ("State", ctypes.c_int),
    ]


def has_logged_on_session():
    """ログオン済みユーザーセッション (session 0 以外でユーザー名あり) があるか。"""
    wts = ctypes.windll.wtsapi32
    sessions = ctypes.POINTER(_WtsSessionInfo)()
    count = wintypes.DWORD(0)
    if not wts.WTSEnumerateSessionsW(None, 0, 1, ctypes.byref(sessions), ctypes.byref(count)):
        return False
    try:
        for i in range(count.value):
            info = sessions[i]
            # State: WTSActive=0, WTSConnected=1, WTSDisconnected=4
            if info.SessionId == 0 or info.State not in (0, 1, 4):
                continue
            buf = wintypes.LPWSTR()
            size = wintypes.DWORD(0)
            # WTSUserName = 5
            if wts.WTSQuerySessionInformationW(None, info.SessionId, 5, ctypes.byref(buf), ctypes.byref(size)):
                try:
                    if buf.value:
                        return True
                finally:
                    wts.WTSFreeMemory(buf)
        return False
    finally:
        wts.WTSFreeMemory(sessions)


def update_in_progress():
    """Windows Update の後処理プロセスが居るか (psutil は python_embed 同梱)。"""
    try:
        import psutil
    except ImportError:
        return False
    for proc in psutil.process_iter(["name"]):
        try:
            if (proc.info.get("name") or "").lower() in UPDATE_PROCESSES:
                return True
        except Exception:
            continue
    return False


def go_to_sleep():
    """SeShutdownPrivilege を有効化してスリープさせる。"""
    advapi32 = ctypes.windll.advapi32
    kernel32 = ctypes.windll.kernel32

    class Luid(ctypes.Structure):
        _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]

    class TokenPrivileges(ctypes.Structure):
        _fields_ = [("PrivilegeCount", wintypes.DWORD), ("Luid", Luid), ("Attributes", wintypes.DWORD)]

    token = wintypes.HANDLE()
    # TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY = 0x0020 | 0x0008
    if advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0028, ctypes.byref(token)):
        luid = Luid()
        if advapi32.LookupPrivilegeValueW(None, "SeShutdownPrivilege", ctypes.byref(luid)):
            priv = TokenPrivileges(1, luid, 0x00000002)  # SE_PRIVILEGE_ENABLED
            advapi32.AdjustTokenPrivileges(token, False, ctypes.byref(priv), 0, None, None)
        kernel32.CloseHandle(token)
    return bool(ctypes.windll.powrprof.SetSuspendState(0, 0, 0))


def main():
    # 二重起動防止 (名前付きミューテックス)
    mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Global\\DualSleeperPrelogonWatchdog")
    if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        return 0
    _ = mutex

    start = time.monotonic()
    deadline = start + GRACE_SEC
    log("watchdog start")
    while True:
        elapsed = time.monotonic() - start
        logged_on = has_logged_on_session()
        action = decide(elapsed, logged_on, update_in_progress())
        if action == "exit":
            log(f"logon detected after {elapsed:.0f}s; exit")
            return 0
        if action == "sleep" and time.monotonic() >= deadline:
            log(f"no logon for {elapsed:.0f}s; sleeping")
            go_to_sleep()
            return 0
        if action == "extend":
            deadline = time.monotonic() + CHECK_INTERVAL_SEC
            log(f"update in progress at {elapsed:.0f}s; extending grace")
        time.sleep(CHECK_INTERVAL_SEC)


if __name__ == "__main__":
    sys.exit(main())
