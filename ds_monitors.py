# -*- coding: utf-8 -*-
"""各種センサー・保護判定・フィルター (GPU/ポート/WSL/Parsec/音声等)。

dual_sleeper.py から逐語移動したモジュール。
"""
import collections
import ctypes
import os
import psutil
import re
import socket
import subprocess
import time

from ds_power import GUID, _com_release
from ds_state import _warn_throttled

def is_audio_session_active():
    """
    Windows Core Audio API (WASAPI) を ctypes 経由で呼び出し、
    現在スピーカーまたはマイクでアクティブな音声セッション（Discord/LINE等の通話・音声再生）が存在するか判定します。
    COM インターフェースは IUnknown::Release で解放し、CoInitialize と CoUninitialize を必ず対にします。
    """
    enumerator = ctypes.c_void_p()
    com_initialized = False
    try:
        # COM初期化
        ctypes.windll.ole32.CoInitialize(None)
        com_initialized = True

        CLSID_MMDeviceEnumerator = GUID(0xBCDE0380, 0x1DED, 0x467C, (ctypes.c_ubyte * 8)(0x96, 0xC7, 0x4D, 0x61, 0x16, 0x09, 0x71, 0x35))
        IID_IMMDeviceEnumerator = GUID(0xA95664D2, 0x9614, 0x4F35, (ctypes.c_ubyte * 8)(0xA7, 0x46, 0xDE, 0x8D, 0xB6, 0x36, 0x17, 0xE6))
        IID_IAudioSessionManager2 = GUID(0x77AA99A0, 0x1BD6, 0x484F, (ctypes.c_ubyte * 8)(0x8B, 0xC7, 0x2C, 0x65, 0x4C, 0x9A, 0x9B, 0x6F))

        # COM クラスインスタンス作成
        hr = ctypes.windll.ole32.CoCreateInstance(
            ctypes.byref(CLSID_MMDeviceEnumerator),
            None,
            1, # CLSCTX_INPROC_SERVER
            ctypes.byref(IID_IMMDeviceEnumerator),
            ctypes.byref(enumerator)
        )
        if hr != 0 or not enumerator:
            return False

        # VTBL 経由で IMMDeviceEnumerator::GetDefaultAudioEndpoint を呼び出し
        # eRender = 0 (スピーカー/出力), eCapture = 1 (マイク/入力), eConsole = 0
        # GetDefaultAudioEndpoint is at index 4 in IMMDeviceEnumerator vtable
        enum_vtable = ctypes.cast(enumerator, ctypes.POINTER(ctypes.c_void_p))[0]
        get_default_endpoint = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(
            ctypes.cast(enum_vtable, ctypes.POINTER(ctypes.c_void_p))[4]
        )

        # スピーカー(0) と マイク(1) の両方をチェック
        is_active = False
        for flow_type in (0, 1):
            device = ctypes.c_void_p()
            hr = get_default_endpoint(enumerator, flow_type, 0, ctypes.byref(device))
            if hr == 0 and device:
                # IMMDevice::Activate -> IAudioSessionManager2 (index 3 in IMMDevice vtable)
                dev_vtable = ctypes.cast(device, ctypes.POINTER(ctypes.c_void_p))[0]
                activate = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(GUID), ctypes.c_ulong, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(
                    ctypes.cast(dev_vtable, ctypes.POINTER(ctypes.c_void_p))[3]
                )
                session_mgr = ctypes.c_void_p()
                hr_act = activate(device, ctypes.byref(IID_IAudioSessionManager2), 1, None, ctypes.byref(session_mgr))

                if hr_act == 0 and session_mgr:
                    # IAudioSessionManager2::GetSessionEnumerator (index 5 in IAudioSessionManager2 vtable)
                    mgr_vtable = ctypes.cast(session_mgr, ctypes.POINTER(ctypes.c_void_p))[0]
                    get_session_enum = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(
                        ctypes.cast(mgr_vtable, ctypes.POINTER(ctypes.c_void_p))[5]
                    )
                    session_enum = ctypes.c_void_p()
                    hr_enum = get_session_enum(session_mgr, ctypes.byref(session_enum))

                    if hr_enum == 0 and session_enum:
                        # IAudioSessionEnumerator::GetCount (index 3)
                        enum_vt = ctypes.cast(session_enum, ctypes.POINTER(ctypes.c_void_p))[0]
                        get_count = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))(
                            ctypes.cast(enum_vt, ctypes.POINTER(ctypes.c_void_p))[3]
                        )
                        get_session = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(
                            ctypes.cast(enum_vt, ctypes.POINTER(ctypes.c_void_p))[4]
                        )

                        count = ctypes.c_int(0)
                        if get_count(session_enum, ctypes.byref(count)) == 0:
                            for idx in range(count.value):
                                session_ctrl = ctypes.c_void_p()
                                if get_session(session_enum, idx, ctypes.byref(session_ctrl)) == 0 and session_ctrl:
                                    # IAudioSessionControl::GetState (index 3 in IAudioSessionControl vtable)
                                    ctrl_vt = ctypes.cast(session_ctrl, ctypes.POINTER(ctypes.c_void_p))[0]
                                    get_state = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))(
                                        ctypes.cast(ctrl_vt, ctypes.POINTER(ctypes.c_void_p))[3]
                                    )
                                    state_val = ctypes.c_int(0)
                                    if get_state(session_ctrl, ctypes.byref(state_val)) == 0:
                                        # AudioSessionStateActive = 1
                                        if state_val.value == 1:
                                            is_active = True
                                    _com_release(session_ctrl)
                                    if is_active:
                                        break
                        _com_release(session_enum)
                    _com_release(session_mgr)
                _com_release(device)
            if is_active:
                break
        return is_active
    except Exception as e:
        _warn_throttled("is_audio_session_active", f"音声セッション判定に失敗しました (保護は無効として扱います): {e}")
        return False
    finally:
        _com_release(enumerator)
        if com_initialized:
            try:
                ctypes.windll.ole32.CoUninitialize()
            except Exception:
                pass


def _parse_nvidia_pmon_output(output):
    """nvidia-smi pmon 出力から各エントリ [(pid, type_str, sm_pct, cmd_lower)] を返す。"""
    if not output:
        return []
    entries = []
    col_map = None
    for line in output.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("#"):
            hdr = s.lstrip("#").strip().split()
            if "pid" in hdr and "sm" in hdr and "command" in hdr:
                col_map = {name: idx for idx, name in enumerate(hdr)}
            continue
        parts = s.split()
        if col_map:
            idx_pid = col_map.get("pid", 1)
            idx_type = col_map.get("type", 2)
            idx_sm = col_map.get("sm", 3)
            idx_cmd = col_map.get("command", len(parts) - 1)
        else:
            if len(parts) < 5:
                continue
            idx_pid, idx_type, idx_sm, idx_cmd = 1, 2, 3, len(parts) - 1
        if len(parts) <= max(idx_pid, idx_type, idx_sm, idx_cmd):
            continue
        try:
            pid = int(parts[idx_pid])
        except ValueError:
            continue
        type_str = parts[idx_type].upper()
        sm_raw = parts[idx_sm]
        try:
            sm_pct = int(sm_raw)
        except ValueError:
            sm_pct = 0
        cmd_lower = os.path.basename(parts[idx_cmd].replace("\\", "/")).lower()
        entries.append((pid, type_str, sm_pct, cmd_lower))
    return entries


def _query_nvidia_pmon_output():
    """nvidia-smi pmon -c 1 -s u の出力文字列を取得する。"""
    try:
        return subprocess.check_output(
            ["nvidia-smi", "pmon", "-c", "1", "-s", "u"],
            shell=True,
            stderr=subprocess.DEVNULL,
            timeout=5,
        ).decode("utf-8", errors="replace").strip()
    except Exception:
        return ""


def get_gpu_status(protect_processes, min_vram_mb=500):
    """
    NVIDIA GPUの使用率(%) と、現在GPUを使用している保護対象プロセスの有無を判定します。
    保護対象プロセス(python等)が実際に指定VRAM(初期値: 500MB)以上を消費しているか、
    WDDM等でVRAMがN/A(0)の場合は pmon のSM使用率またはプロセス展開メモリを確認して保護を有効化します。
    戻り値: (gpu_utilization_percent, is_protect_process_active)
    """
    gpu_util = 0
    protect_active = False
    
    if not protect_processes:
        return 0, False
        
    try:
        # 1. GPU使用率を取得
        util_output = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
            shell=True,
            stderr=subprocess.DEVNULL
        ).decode("utf-8").strip()
        gpu_util = int(util_output)
        
        # 2. 現在GPUを使用しているプロセス名およびVRAM使用量(used_memory)を取得
        proc_output = subprocess.check_output(
            ["nvidia-smi", "--query-compute-apps=process_name,used_memory", "--format=csv,noheader,nounits"],
            shell=True,
            stderr=subprocess.DEVNULL
        ).decode("utf-8").strip()
        
        pmon_entries = None  # 必要時のみ 1 回遅延取得

        if proc_output:
            for line in proc_output.splitlines():
                line_str = line.strip()
                if not line_str:
                    continue
                parts = [p.strip() for p in line_str.split(",")]
                if len(parts) >= 2:
                    active_p = parts[0]
                    try:
                        used_mem_mb = int(parts[1])
                    except ValueError:
                        used_mem_mb = 0
                    
                    active_filename = os.path.basename(active_p.replace("\\", "/")).lower()
                    a_target = active_filename[:-4] if active_filename.endswith(".exe") else active_filename
                    a_normalized = a_target.replace("-", "_")
                    
                    # 判定補助: WDDM等でused_mem_mbがN/A(0)の場合、pmon SM稼働率 または RAM/コミット消費をチェック
                    def is_process_actively_consuming(target_name, target_stem):
                        nonlocal pmon_entries
                        if used_mem_mb >= min_vram_mb:
                            return True
                        # 1) nvidia-smi pmon による SM 使用率確認 (ACE Music 等 rss が小さい worker も捕捉)
                        if pmon_entries is None:
                            pmon_entries = _parse_nvidia_pmon_output(_query_nvidia_pmon_output())
                        for _pid, _ptype, _sm, _cmd in pmon_entries:
                            _cmd_stem = _cmd[:-4] if _cmd.endswith(".exe") else _cmd
                            if _cmd == target_name or _cmd_stem == target_stem or target_stem.startswith(_cmd_stem):
                                if _sm >= 10 or (_ptype == "C" and _sm >= 5):
                                    return True
                        # 2) psutil で実プロセスの RSS (1.5GB以上) または仮想コミット VMS (4GB以上) を確認
                        try:
                            for proc in psutil.process_iter(['name', 'memory_info']):
                                if proc.info['name'] and proc.info['name'].lower() == target_name:
                                    mi = proc.info['memory_info']
                                    rss_mb = mi.rss / (1024 * 1024)
                                    vms_mb = getattr(mi, 'vms', 0) / (1024 * 1024)
                                    if rss_mb >= 1500 or vms_mb >= 4000:
                                        return True
                        except Exception:
                            pass
                        return False

                    # 1. 設定リストとの完全一致・表記揺れ一致（※危険な部分一致 a_target in p_target を排除）
                    for protect_p in protect_processes:
                        p_name_lower = protect_p.lower()
                        p_target = p_name_lower[:-4] if p_name_lower.endswith(".exe") else p_name_lower
                        p_normalized = p_target.replace("-", "_")
                        
                        is_match = (a_target == p_target or a_normalized == p_normalized or 
                                    (len(p_target) >= 4 and p_target in a_target))
                        if is_match:
                            if is_process_actively_consuming(active_filename, a_target):
                                protect_active = True
                                break
                    
                    # 2. LM Studio / llama.cpp などのローカルAI計算エンジンのスマート自動認識 (常駐エディタ関連を除外)
                    if not protect_active:
                        ai_kw_list = ["lmstudio", "lm-studio", "llama-server", "llama_server"]
                        if any(kw == a_target or kw in a_target for kw in ai_kw_list):
                            if is_process_actively_consuming(active_filename, a_target):
                                protect_active = True

                    if protect_active:
                        break
    except Exception:
        # nvidia-smiが実行できない環境では0%とみなし、保護も無効とする
        pass
        
    return gpu_util, protect_active


_LOCAL_IP_CACHE = {"ips": None, "time": 0.0}


def get_local_ip_set():
    """自PCが所有するすべてのIPアドレス（127.0.0.1、LAN IP、Tailscale IP等）を安全に動的取得します。
    psutil.net_if_addrs() が 1 回あたり約 7 ms と比較的高コストで毎イテレーション呼ばれるため、
    30 秒間はキャッシュを返す。IP 構成の変更が反映されるまで最大 30 秒の遅延があるが、
    陳腐化した除外リストは「寝かせない」側に倒れるため保護判定上の実害はない。"""
    now = time.monotonic()
    if _LOCAL_IP_CACHE["ips"] is not None and now - _LOCAL_IP_CACHE["time"] < 30.0:
        return set(_LOCAL_IP_CACHE["ips"])
    ips = {"127.0.0.1", "0.0.0.0", "::1", "::", "*:*", "0.0.0.0:0", "localhost"}
    try:
        hostname = socket.gethostname()
        for ip in socket.gethostbyname_ex(hostname)[2]:
            ips.add(ip.strip())
    except Exception:
        pass
    try:
        for iface, addrs in psutil.net_if_addrs().items():
            for addr in addrs:
                if addr.address:
                    clean_ip = addr.address.split('%')[0].strip()
                    ips.add(clean_ip)
    except Exception:
        pass
    _LOCAL_IP_CACHE["ips"] = ips
    _LOCAL_IP_CACHE["time"] = now
    return set(ips)


def check_game_server_port(ports_input, conns=None):
    """指定された1つまたは複数のポートに外部からのアクティブな接続が存在するか判定します（自PC自身からの接続は全自動で除外）。"""
    if ports_input is None:
        return False, 0, ""

    # 数値、文字列、またはリストをリスト構造に統一
    if isinstance(ports_input, (int, str)):
        raw_list = [ports_input]
    elif isinstance(ports_input, list):
        raw_list = ports_input
    else:
        return False, 0, ""

    target_ports = set()
    for p in raw_list:
        try:
            target_ports.add(int(p))
        except (ValueError, TypeError):
            pass

    if not target_ports:
        return False, 0, ""

    ports_str = ", ".join(str(p) for p in sorted(target_ports))
    active_count = 0
    my_ips = get_local_ip_set()

    # 1. psutil によるソケット検査 (TCP/UDP)
    #    TCP は ESTABLISHED のみを実接続と数える (TIME_WAIT 等の残骸は数えない)。
    #    UDP に接続状態の概念はないため、状態 NONE のソケットは従来どおり数える。
    psutil_completed = False
    try:
        if conns is None:
            conns = psutil.net_connections(kind='all')
        for c in conns:
            if c.laddr and c.laddr.port in target_ports:
                conn_status = getattr(c, "status", None)
                if conn_status not in (None, "ESTABLISHED", "NONE"):
                    continue
                r_ip = None
                if c.raddr and hasattr(c.raddr, 'ip'):
                    r_ip = str(c.raddr.ip)
                elif c.raddr and isinstance(c.raddr, tuple) and len(c.raddr) >= 1:
                    r_ip = str(c.raddr[0])

                if r_ip:
                    clean_r_ip = r_ip.split('%')[0].strip()
                    if clean_r_ip not in my_ips:
                        active_count += 1
        psutil_completed = True
        if active_count > 0:
            return True, active_count, ports_str
    except Exception:
        pass

    # 2. netstat -ano フォールバック (psutil が例外で失敗した場合のみ実行。TCP は ESTABLISHED のみ数える)
    if not psutil_completed:
        try:
            output = subprocess.check_output("netstat -ano", shell=True, text=True, encoding='cp932', errors='ignore')
            for line in output.splitlines():
                parts = line.split()
                if len(parts) >= 3:
                    proto = parts[0].upper()
                    if proto == "TCP" and (len(parts) < 4 or parts[3].upper() != "ESTABLISHED"):
                        continue
                    local_addr = parts[1]
                    foreign_addr = parts[2]
                    for p_num in target_ports:
                        # ローカルポート判定 (:2283 や :8211 など)
                        if local_addr.endswith(f":{p_num}") or f":{p_num} " in f"{local_addr} ":
                            if foreign_addr:
                                f_ip = foreign_addr.rsplit(':', 1)[0].replace('[', '').replace(']', '').strip()
                                if f_ip not in my_ips and not any(foreign_addr.startswith(prefix) for prefix in ("127.0.0.1", "0.0.0.0", "[::]", "*:*", "0.0.0.0:0")):
                                    active_count += 1
            if active_count > 0:
                return True, active_count, ports_str
        except Exception as e:
            _warn_throttled("port_check_netstat", f"ポート接続判定に失敗しました (psutil / netstat とも失敗、保護は無効として扱います): {e}")

    return False, 0, ports_str


def check_remote_ports_active(ports_input, conns=None):
    """指定された1つまたは複数のリモート（外部宛先）ポート（例: 993, 995）へのアクティブなTCP接続が存在するか判定します。"""
    if ports_input is None:
        return False, 0, ""

    if isinstance(ports_input, (int, str)):
        raw_list = [ports_input]
    elif isinstance(ports_input, list):
        raw_list = ports_input
    else:
        return False, 0, ""

    target_ports = set()
    for p in raw_list:
        try:
            target_ports.add(int(p))
        except (ValueError, TypeError):
            pass

    if not target_ports:
        return False, 0, ""

    ports_str = ", ".join(str(p) for p in sorted(target_ports))
    active_count = 0

    # 1. psutil によるソケット検査 (TCP)
    psutil_completed = False
    try:
        if conns is None:
            conns = psutil.net_connections(kind='tcp')
        for c in conns:
            if getattr(c, "status", None) == 'ESTABLISHED' and c.raddr:
                r_port = None
                if hasattr(c.raddr, 'port'):
                    r_port = c.raddr.port
                elif isinstance(c.raddr, tuple) and len(c.raddr) >= 2:
                    r_port = c.raddr[1]
                if r_port in target_ports:
                    active_count += 1
        psutil_completed = True
        if active_count > 0:
            return True, active_count, ports_str
    except Exception:
        pass

    # 2. netstat -ano のフォールバック解析 (psutil が例外で失敗した場合のみ実行)
    if not psutil_completed:
        try:
            output = subprocess.check_output("netstat -ano", shell=True, text=True, encoding='cp932', errors='ignore')
            for line in output.splitlines():
                if "ESTABLISHED" in line.upper():
                    parts = line.split()
                    if len(parts) >= 3:
                        foreign_addr = parts[2]
                        for p_num in target_ports:
                            if foreign_addr.endswith(f":{p_num}"):
                                active_count += 1
            if active_count > 0:
                return True, active_count, ports_str
        except Exception as e:
            _warn_throttled("port_check_netstat", f"ポート接続判定に失敗しました (psutil / netstat とも失敗、保護は無効として扱います): {e}")

    return False, 0, ports_str


_WSL_SSH_CACHE = {"time": 0.0, "valid": False, "active": False, "count": 0}


_WSL_GPU_CACHE = {"time": 0.0, "valid": False, "active": False, "used_mb": 0, "util": 0}


def _parse_ss_established(output, target_port):
    """`ss -tn` の出力から、対象ローカルポートへの外部 ESTABLISHED セッション数を数えます (純粋関数)。
    state フィルタ付きの ss 出力には State 列が無く (Recv-Q 始まり・4フィールド)、
    フィルタなしでは State 列が付く (5フィールド) ため、両形式に対応する。
    相手IPがループバックの行は数えない (Windows SSH からの踏み台接続はポート22側で既に保護されるため)。"""
    count = 0
    if not output:
        return 0
    for line in output.splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0][0].isdigit():
            # State 列なし: Recv-Q Send-Q Local Peer
            if len(parts) < 4:
                continue
            local_addr, peer_addr = parts[2], parts[3]
        else:
            # State 列あり: State Recv-Q Send-Q Local Peer
            if len(parts) < 5:
                continue
            if parts[0] not in ("ESTAB", "ESTABLISHED"):
                continue
            local_addr, peer_addr = parts[3], parts[4]
        if local_addr.rsplit(":", 1)[-1] != str(target_port):
            continue
        peer_ip = peer_addr.rsplit(":", 1)[0].strip("[]").split("%")[0]
        if peer_ip in ("127.0.0.1", "::1"):
            continue
        count += 1
    return count


def _query_wsl_ss_output(distro):
    """WSL ディストロ内の `ss -tn state established` 出力を wsl.exe 経由で取得します。
    ディストロが起動していない場合は None を返す (問い合わせ自体でディストロを起動してしまう
    副作用を避けるため、先に `wsl.exe --list --running` で起動中であることを確認する)。失敗時も None。"""
    if os.name != "nt":
        return None
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        listed = subprocess.run(["wsl.exe", "--list", "--running"], capture_output=True, timeout=10, creationflags=flags)
        raw = listed.stdout or b""
        running_text = raw.decode("utf-16le", errors="ignore")
        if distro not in running_text:
            running_text = raw.decode(errors="ignore")
        if distro not in running_text:
            return None
        result = subprocess.run(["wsl.exe", "-d", distro, "--", "ss", "-tn", "state", "established"],
                                capture_output=True, timeout=10, creationflags=flags)
        return (result.stdout or b"").decode(errors="ignore")
    except Exception as e:
        _warn_throttled("query_wsl_ss", f"WSL SSH セッション判定に失敗しました (保護は無効として扱います): {e}")
        return None


def check_wsl_ssh_active(wsl_cfg, force=False):
    """WSL ディストロの sshd への外部セッションが確立しているか判定します。
    mirrored networking 越しの WSL 接続は Windows の TCP テーブルに一切現れないため
    check_game_server_port では検知できず、ディストロ自身の ss を読むこの判定が唯一の経路。
    wsl.exe 起動コスト (実測: ガード+問い合わせで約136 ms) を避けるため、結果は
    poll_interval_seconds (既定60秒) の間キャッシュする (force=True で再問い合わせ)。
    陳腐化した肯定的結果は「寝かせない」側に倒れるため、保護判定上の実害はない。
    戻り値: (active: bool, count: int)"""
    if not isinstance(wsl_cfg, dict) or not wsl_cfg.get("enabled", False):
        return False, 0
    distro = str(wsl_cfg.get("distro", "Ubuntu-Server-24.04"))
    try:
        port = int(wsl_cfg.get("port", 2222))
    except (TypeError, ValueError):
        port = 2222
    try:
        interval = float(wsl_cfg.get("poll_interval_seconds", 60))
    except (TypeError, ValueError):
        interval = 60.0
    interval = max(5.0, interval)

    now = time.monotonic()
    if not force and _WSL_SSH_CACHE["valid"] and now - _WSL_SSH_CACHE["time"] < interval:
        return _WSL_SSH_CACHE["active"], _WSL_SSH_CACHE["count"]

    output = _query_wsl_ss_output(distro)
    count = _parse_ss_established(output, port) if output is not None else 0
    active = count > 0
    _WSL_SSH_CACHE["time"] = now
    _WSL_SSH_CACHE["valid"] = True
    _WSL_SSH_CACHE["active"] = active
    _WSL_SSH_CACHE["count"] = count
    return active, count


def _parse_wsl_gpu_output(output):
    """ディストロ内 nvidia-smi の `--query-gpu=memory.used,utilization.gpu --format=csv,noheader,nounits`
    出力 (例: "10314, 99") から (VRAM使用量MB, GPU使用率%) を取り出します。解釈できない場合は None。"""
    if not output:
        return None
    for line in output.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 2:
            continue
        try:
            return int(float(parts[0])), int(float(parts[1]))
        except ValueError:
            continue
    return None


def _query_wsl_gpu_output(distro):
    """WSL ディストロ内の nvidia-smi から GPU 使用量 (VRAM MB / 使用率 %) の CSV 出力を取得します。
    _query_wsl_ss_output と同じガード (起動中ディストロにのみ問い合わせる) を使うため、
    停止中のディストロを起動してしまう副作用はありません。失敗時は None。
    WSL 内の nvidia-smi は /usr/lib/wsl/lib/nvidia-smi (ドライバ shim) が正道で PATH 上に
    無い環境が多いため、絶対パスを優先し、空応答なら PATH 経由にもフォールバックします。"""
    if os.name != "nt":
        return None
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        listed = subprocess.run(["wsl.exe", "--list", "--running"], capture_output=True, timeout=10, creationflags=flags)
        raw = listed.stdout or b""
        running_text = raw.decode("utf-16le", errors="ignore")
        if distro not in running_text:
            running_text = raw.decode(errors="ignore")
        if distro not in running_text:
            return None
        query = ["--query-gpu=memory.used,utilization.gpu", "--format=csv,noheader,nounits"]
        result = subprocess.run(["wsl.exe", "-d", distro, "--", "/usr/lib/wsl/lib/nvidia-smi"] + query,
                                capture_output=True, timeout=10, creationflags=flags)
        text = (result.stdout or b"").decode(errors="ignore")
        if not text.strip():
            result = subprocess.run(["wsl.exe", "-d", distro, "--", "nvidia-smi"] + query,
                                    capture_output=True, timeout=10, creationflags=flags)
            text = (result.stdout or b"").decode(errors="ignore")
        return text
    except Exception as e:
        _warn_throttled("query_wsl_gpu", f"WSL GPU 使用量の判定に失敗しました (保護は無効として扱います): {e}")
        return None


def check_wsl_gpu_active(wsl_cfg, force=False):
    """WSL ディストロ内で GPU が本格稼働しているか判定します。
    WSL プロセスの VRAM 消費は Windows 側 nvidia-smi では N/A となり get_gpu_status の
    プロセス別裏取りが成立しないため、ディストロ側 nvidia-smi の総量で判定します。
    VRAM だけでは「モデルを載せたままアイドル」の常駐プロセスまで保護してしまうため、
    使用率との AND を条件にします。このディストロは AI 専用であり、GB 単位の VRAM を
    確保しながら計算し続けているのは AI ワークロードだけです。
    check_wsl_ssh_active と同じく結果は poll_interval_seconds の間キャッシュします。
    戻り値: (active: bool, used_vram_mb: int, gpu_util_percent: int)"""
    if not isinstance(wsl_cfg, dict) or not wsl_cfg.get("enabled", False):
        return False, 0, 0
    distro = str(wsl_cfg.get("distro", "Ubuntu-Server-24.04"))
    try:
        min_vram_mb = int(wsl_cfg.get("min_vram_mb", 4000))
    except (TypeError, ValueError):
        min_vram_mb = 4000
    try:
        min_util = int(wsl_cfg.get("min_util_percent", 40))
    except (TypeError, ValueError):
        min_util = 40
    try:
        interval = float(wsl_cfg.get("poll_interval_seconds", 60))
    except (TypeError, ValueError):
        interval = 60.0
    interval = max(5.0, interval)

    now = time.monotonic()
    if not force and _WSL_GPU_CACHE["valid"] and now - _WSL_GPU_CACHE["time"] < interval:
        return _WSL_GPU_CACHE["active"], _WSL_GPU_CACHE["used_mb"], _WSL_GPU_CACHE["util"]

    parsed = _parse_wsl_gpu_output(_query_wsl_gpu_output(distro))
    used_mb, util = parsed if parsed is not None else (0, 0)
    active = used_mb >= min_vram_mb and util >= min_util
    _WSL_GPU_CACHE["time"] = now
    _WSL_GPU_CACHE["valid"] = True
    _WSL_GPU_CACHE["active"] = active
    _WSL_GPU_CACHE["used_mb"] = used_mb
    _WSL_GPU_CACHE["util"] = util
    return active, used_mb, util


_PARSEC_CONN_RE = re.compile(
    r"^\[\w\s+\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\]\s+(.+?)\s+(connected|disconnected)\.\s*$"
)


def _parse_parsec_log_line(line):
    """Parsec ホストログの 1 行から ('connected'|'disconnected', client_id) を返す。該当しない行は None。"""
    if not line:
        return None
    m = _PARSEC_CONN_RE.match(line.strip())
    if not m:
        return None
    return m.group(2), m.group(1).strip()


def _is_parsec_process_running():
    """parsecd.exe が実行中かどうかを返す。"""
    try:
        for proc in psutil.process_iter(["name"]):
            name = proc.info.get("name")
            if name and "parsec" in name.lower():
                return True
    except Exception:
        pass
    return False


class ParsecMonitor:
    """Parsec ホストログ (log.txt) の末尾追記を監視してクライアント疎通状態を追跡する。"""

    def __init__(self, process_checker=None):
        self._initialized = False
        self._log_path = None
        self._offset = 0
        self._active_clients = set()
        self._last_activity_mono = 0.0
        self._last_proc_check_mono = 0.0
        self._process_checker = process_checker or _is_parsec_process_running

    def _reset_state(self):
        self._active_clients.clear()
        self._offset = 0
        self._last_activity_mono = 0.0

    def _apply_lines(self, text):
        any_line = False
        for line in text.splitlines():
            if line.strip():
                any_line = True
            parsed = _parse_parsec_log_line(line)
            if parsed:
                event, client = parsed
                if event == "connected":
                    self._active_clients.add(client)
                elif event == "disconnected":
                    self._active_clients.discard(client)
        return any_line

    def poll(self, cfg):
        """現在の Parsec 接続状態 (active: bool, clients: set[str]) を返す。"""
        p_cfg = cfg.get("parsec_wake_protection", {}) if isinstance(cfg, dict) else {}
        if not isinstance(p_cfg, dict) or not p_cfg.get("enabled", False):
            self._initialized = False
            self._reset_state()
            return False, set()

        log_path = str(p_cfg.get("log_path", r"C:\ProgramData\Parsec\log.txt") or r"C:\ProgramData\Parsec\log.txt")
        try:
            stale_sec = float(p_cfg.get("stale_timeout_seconds", 60))
        except (TypeError, ValueError):
            stale_sec = 60.0

        if log_path != self._log_path:
            self._log_path = log_path
            self._initialized = False
            self._reset_state()

        now_mono = time.monotonic()

        try:
            st = os.stat(log_path)
            file_size = st.st_size
            file_mtime = st.st_mtime
        except OSError:
            self._reset_state()
            self._initialized = True
            return False, set()

        # 初回またはログローテーション(サイズ縮小)時は末尾チャンクから現在状態を復元
        if not self._initialized or file_size < self._offset:
            self._reset_state()
            read_start = max(0, file_size - 131072)  # 最大128KB
            try:
                with open(log_path, "rb") as f:
                    f.seek(read_start)
                    chunk = f.read().decode("utf-8", errors="replace")
                    self._offset = f.tell()
                if read_start > 0:
                    # 途中行を切り捨てる
                    nl_idx = chunk.find("\n")
                    if nl_idx != -1:
                        chunk = chunk[nl_idx + 1:]
                self._apply_lines(chunk)
                # 起動時点で前回のログが古すぎる、またはParsec未起動なら残骸とみなしてクリア
                if self._active_clients:
                    age_sec = max(0.0, time.time() - file_mtime)
                    if (stale_sec > 0 and age_sec >= stale_sec) or not self._process_checker():
                        self._active_clients.clear()
                    else:
                        self._last_activity_mono = now_mono
                self._initialized = True
            except OSError:
                self._reset_state()
                return False, set()
        elif file_size > self._offset:
            try:
                with open(log_path, "rb") as f:
                    f.seek(self._offset)
                    chunk = f.read().decode("utf-8", errors="replace")
                    self._offset = f.tell()
                if self._apply_lines(chunk):
                    self._last_activity_mono = now_mono
            except OSError:
                pass

        # 異常終了(disconnected. 未出力)に対するセーフティガード
        if self._active_clients:
            if now_mono - self._last_proc_check_mono >= 5.0:
                self._last_proc_check_mono = now_mono
                if not self._process_checker():
                    self._active_clients.clear()
            if self._active_clients and stale_sec > 0 and self._last_activity_mono > 0:
                if now_mono - self._last_activity_mono >= stale_sec:
                    age_sec = max(0.0, time.time() - file_mtime)
                    if age_sec >= stale_sec:
                        self._active_clients.clear()

        return bool(self._active_clients), set(self._active_clients)


_WIN_UPDATE_CPU_SAMPLES = {}


_DEFAULT_WIN_UPDATE_PROCS = ("tiworker.exe", "trustedinstaller.exe", "mousocoreworker.exe")


def check_windows_update_active(cfg=None, process_iter_fn=None):
    """Windows Update の適用・インストール系プロセスがアクティブに動作中か判定します。

    対象プロセスが存在し、初回検出または前回確認時から一定以上のCPU時間(min_cpu_delta_seconds)を
    消費している場合のみ (True, [プロセス名リスト]) を返します。
    """
    wu_cfg = cfg.get("windows_update_protection", {}) if isinstance(cfg, dict) else {}
    if isinstance(wu_cfg, dict) and not wu_cfg.get("enabled", True):
        _WIN_UPDATE_CPU_SAMPLES.clear()
        return False, []

    raw_procs = wu_cfg.get("processes", _DEFAULT_WIN_UPDATE_PROCS) if isinstance(wu_cfg, dict) else _DEFAULT_WIN_UPDATE_PROCS
    if not isinstance(raw_procs, (list, tuple)):
        raw_procs = _DEFAULT_WIN_UPDATE_PROCS
    targets = {str(p).strip().lower() for p in raw_procs if str(p).strip()}
    if not targets:
        _WIN_UPDATE_CPU_SAMPLES.clear()
        return False, []

    try:
        min_delta = float(wu_cfg.get("min_cpu_delta_seconds", 0.05)) if isinstance(wu_cfg, dict) else 0.05
    except (TypeError, ValueError):
        min_delta = 0.05
    min_delta = max(0.0, min_delta)

    iter_fn = process_iter_fn or psutil.process_iter
    seen_pids = set()
    active_names = []
    seen_names = set()

    try:
        for proc in iter_fn(["pid", "name", "cpu_times"]):
            info = proc.info if hasattr(proc, "info") else proc
            name = (info.get("name") or "").strip()
            name_lower = name.lower()
            if name_lower not in targets:
                continue
            pid = info.get("pid")
            ct = info.get("cpu_times")
            if pid is None or ct is None:
                continue
            cpu_total = float(getattr(ct, "user", 0.0)) + float(getattr(ct, "system", 0.0))
            seen_pids.add(pid)
            prev_cpu = _WIN_UPDATE_CPU_SAMPLES.get(pid)
            _WIN_UPDATE_CPU_SAMPLES[pid] = cpu_total

            is_active_proc = (prev_cpu is None) or ((cpu_total - prev_cpu) >= min_delta)
            if is_active_proc and name_lower not in seen_names:
                seen_names.add(name_lower)
                active_names.append(name)
    except Exception:
        pass

    # 終了したPIDのサンプルを削除
    for stale_pid in list(_WIN_UPDATE_CPU_SAMPLES.keys()):
        if stale_pid not in seen_pids:
            _WIN_UPDATE_CPU_SAMPLES.pop(stale_pid, None)

    return bool(active_names), active_names


def evaluate_state2_network_filter(
    speed,
    dynamic_net_limit,
    high_net_limit,
    now_mono,
    high_net_continue_start_time,
    mid_net_first_reset_time,
    has_tp_conn=False,
    net_reset_duration_sec=15.0,
    mid_net_max_grace_sec=1200.0,
):
    """State 2 における一般通信スパイク除外(入口)＆中速通信タイムアウト天井(出口)を判定する。

    戻り値 dict:
      - is_net_busy: bool (瞬間速度 speed が動的上限を超えているか)
      - high_net_continue_start_time: float | None
      - mid_net_first_reset_time: float | None
      - should_reset_timer: bool (タイマーをリセットすべきか)
      - mid_net_expired: bool (中速通信の延長上限に達したか)
      - high_traffic_override: bool (high_net_limit 以上で通常保護優先)
    """
    is_net_busy = speed > dynamic_net_limit
    if not is_net_busy:
        return {
            "is_net_busy": False,
            "high_net_continue_start_time": None,
            "mid_net_first_reset_time": mid_net_first_reset_time,
            "should_reset_timer": False,
            "mid_net_expired": False,
            "high_traffic_override": False,
        }

    if high_net_continue_start_time is None:
        high_net_continue_start_time = now_mono

    required_dur = 3.0 if has_tp_conn else max(0.0, float(net_reset_duration_sec))
    if (now_mono - high_net_continue_start_time) < required_dur:
        return {
            "is_net_busy": True,
            "high_net_continue_start_time": high_net_continue_start_time,
            "mid_net_first_reset_time": mid_net_first_reset_time,
            "should_reset_timer": False,
            "mid_net_expired": False,
            "high_traffic_override": False,
        }

    # 625 KB/s 以上の高トラフィックはタイムアウト天井の適用外（常に保護）
    if speed >= high_net_limit:
        return {
            "is_net_busy": True,
            "high_net_continue_start_time": high_net_continue_start_time,
            "mid_net_first_reset_time": mid_net_first_reset_time,
            "should_reset_timer": True,
            "mid_net_expired": False,
            "high_traffic_override": True,
        }

    # 一般の中速通信 (< high_net_limit) かつ時限ポートでない場合のタイムアウト天井チェック
    if not has_tp_conn and mid_net_max_grace_sec > 0:
        if mid_net_first_reset_time is None:
            mid_net_first_reset_time = now_mono
        if (now_mono - mid_net_first_reset_time) >= mid_net_max_grace_sec:
            return {
                "is_net_busy": True,
                "high_net_continue_start_time": high_net_continue_start_time,
                "mid_net_first_reset_time": mid_net_first_reset_time,
                "should_reset_timer": False,
                "mid_net_expired": True,
                "high_traffic_override": False,
            }

    return {
        "is_net_busy": True,
        "high_net_continue_start_time": high_net_continue_start_time,
        "mid_net_first_reset_time": mid_net_first_reset_time,
        "should_reset_timer": True,
        "mid_net_expired": False,
        "high_traffic_override": False,
    }


def speed_window_seconds_from_standby(standby_sec):
    """通信速度の集計窓を standby_after_monitor_off_seconds に連動させる。

    休止決定の判断区間そのものを窓にするのが筋だが、極端な設定でも
    中央値がブレたり最高が古くなりすぎたりしないよう 1〜30分に収める。
    無効値 (0 以下・非数値) は既定の5分。
    """
    try:
        sec = float(standby_sec)
    except (TypeError, ValueError):
        return 300.0
    if sec <= 0:
        return 300.0
    return min(1800.0, max(60.0, sec))


def format_window_label(window_sec):
    """集計窓の長さを「5分」「1分30秒」「45秒」表記にする。"""
    sec = max(0, int(round(float(window_sec))))
    if sec < 60:
        return f"{sec}秒"
    if sec % 60 == 0:
        return f"{sec // 60}分"
    return f"{sec // 60}分{sec % 60}秒"


def format_speed_age(age_sec):
    """最高速度サンプルの経過秒を「約N秒前 / 約N分前」表記にする。"""
    if age_sec is None:
        return "時刻不明"
    age = max(0, int(round(age_sec)))
    if age < 60:
        return f"約{age}秒前"
    return f"約{age // 60}分前"


class SpeedWindow:
    """直近 window_sec 秒だけを保持する通信速度サンプルの窓。

    以前は State 入場からの全サンプルで中央値・最高を出していたため、
    延長や保護で State 2 が長引くほど「最高」が何十分も前の値になり、
    表示の有用度が落ちていた。窓は standby 設定 (既定5分) に連動させ、
    中央値・最高とも「最近の通信」を表すようにする。最高サンプルの経過秒も返す。
    """

    def __init__(self, window_sec=300.0):
        self.window_sec = float(window_sec)
        self.samples = collections.deque()  # (monotonic時刻, KB/s)

    def clear(self):
        self.samples.clear()

    def _prune(self, now):
        cutoff = now - self.window_sec
        while self.samples and self.samples[0][0] < cutoff:
            self.samples.popleft()

    def add(self, now, speed):
        self.samples.append((float(now), float(speed)))
        self._prune(now)

    def stats(self, now):
        """(中央値, 最高, 最高サンプルの経過秒) を返す。サンプル無しは (0, 0, None)。"""
        self._prune(now)
        if not self.samples:
            return 0.0, 0.0, None
        speeds = sorted(sp for _, sp in self.samples)
        n = len(speeds)
        mid = n // 2
        median = speeds[mid] if n % 2 == 1 else (speeds[mid - 1] + speeds[mid]) / 2.0
        max_time, max_speed = max(self.samples, key=lambda item: item[1])
        return median, max_speed, max(0.0, float(now) - max_time)


class NetworkMonitor:
    def __init__(self):
        self.last_io_by_nic = self._get_filtered_io()
        self.last_time = time.monotonic()
        self.speed_history = [] # 直近の通信速度サンプルの履歴
        self.baseline_speed = 5.0 # 自動計測された平常時バックグラウンド通信量 (KB/s)

    def _get_filtered_io(self):
        """Tailscaleなどの特定アダプターを除外した、全体の送受信バイト数の合計を返します。"""
        try:
            io_dict = psutil.net_io_counters(pernic=True)
            total_sent = 0
            total_recv = 0
            for nic_name, io in io_dict.items():
                if "tailscale" in nic_name.lower():
                    continue
                total_sent += io.bytes_sent
                total_recv += io.bytes_recv
            return {"bytes_sent": total_sent, "bytes_recv": total_recv}
        except Exception:
            try:
                io = psutil.net_io_counters()
                return {"bytes_sent": io.bytes_sent, "bytes_recv": io.bytes_recv}
            except Exception:
                return {"bytes_sent": 0, "bytes_recv": 0}

    def get_speed(self):
        """前回の呼び出しからの平均通信速度（KB/s）を計算し、動的ベースラインと履歴を更新します。"""
        current_io = self._get_filtered_io()
        current_time = time.monotonic()
        elapsed = current_time - self.last_time
        
        if elapsed <= 0:
            return 0.0
        
        sent = current_io["bytes_sent"] - self.last_io_by_nic["bytes_sent"]
        recv = current_io["bytes_recv"] - self.last_io_by_nic["bytes_recv"]
        total_kb = (sent + recv) / 1024.0
        speed = total_kb / elapsed
        
        self.last_io_by_nic = current_io
        self.last_time = current_time

        # 直近7サンプル（約35秒分）の通信速度を保持
        self.speed_history.append(speed)
        if len(self.speed_history) > 7:
            self.speed_history.pop(0)

        # 動的ベースラインの自動学習: 下位サンプル（最小2つ）の平均を「平常時バックグラウンド通信量」とする
        sorted_h = sorted(self.speed_history)
        if sorted_h:
            num_low = max(1, len(sorted_h) // 3)
            low_samples = sorted_h[:num_low]
            self.baseline_speed = sum(low_samples) / float(len(low_samples))
        else:
            self.baseline_speed = speed

        return speed

    def get_median_speed(self):
        """直近サンプルの中央値（Median）を算出。1〜2秒の単発パルス通信を完全消去します。"""
        if not self.speed_history:
            return 0.0
        sorted_h = sorted(self.speed_history)
        return sorted_h[len(sorted_h) // 2]

    def get_baseline_speed(self):
        """自動測定された現在の平常時バックグラウンド通信量（ベースライン速度）を返します。"""
        return self.baseline_speed

    def get_dynamic_threshold(self, margin_kbs=20.0):
        """自動測定された平常時ベースライン + マージン(初期値: 20.0 KB/s)の動的しきい値を返します。マージン自身が最低下限となります。"""
        m = float(margin_kbs)
        return max(m, self.baseline_speed + m)
