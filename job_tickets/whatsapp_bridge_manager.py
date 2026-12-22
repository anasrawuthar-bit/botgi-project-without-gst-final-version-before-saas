import logging
import os
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import urlparse

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

BRIDGE_DIR = Path(settings.BASE_DIR) / 'whatsapp_bridge'
PID_FILE = Path(settings.BASE_DIR) / '.tmp_whatsapp_bridge_pid'
LOG_FILE = Path(settings.BASE_DIR) / '.tmp_whatsapp_bridge.log'
ERR_LOG_FILE = Path(settings.BASE_DIR) / '.tmp_whatsapp_bridge.err.log'
DEFAULT_BRIDGE_URL = 'http://127.0.0.1:3001'
LOCAL_HOSTS = {'127.0.0.1', 'localhost', '::1'}


def _read_pid() -> int | None:
    try:
        raw_pid = PID_FILE.read_text(encoding='utf-8').strip()
        return int(raw_pid) if raw_pid else None
    except (OSError, ValueError):
        return None


def _write_pid(pid: int) -> None:
    PID_FILE.write_text(str(pid), encoding='utf-8')


def _remove_pid() -> None:
    try:
        PID_FILE.unlink()
    except FileNotFoundError:
        pass


def _process_is_running(pid: int | None) -> bool:
    if not pid:
        return False

    if os.name == 'nt':
        completed = subprocess.run(
            ['tasklist', '/FI', f'PID eq {pid}', '/FO', 'CSV', '/NH'],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return str(pid) in (completed.stdout or '')

    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _settings_base_url(settings_obj=None) -> str:
    raw_url = ''
    if settings_obj is not None:
        raw_url = (getattr(settings_obj, 'bridge_base_url', '') or '').strip()
    raw_url = raw_url or os.environ.get('WA_BRIDGE_BASE_URL', '') or DEFAULT_BRIDGE_URL
    if raw_url.startswith('http://') or raw_url.startswith('https://'):
        return raw_url.rstrip('/')
    return f"http://{raw_url}".rstrip('/')


def _is_local_bridge_url(base_url: str) -> bool:
    parsed = urlparse(base_url)
    return (parsed.hostname or '').lower() in LOCAL_HOSTS


def can_manage_bridge(settings_obj=None) -> bool:
    return (getattr(settings_obj, 'delivery_method', 'bridge') == 'bridge'
            and _is_local_bridge_url(_settings_base_url(settings_obj))
            and _bridge_port(settings_obj) == '3001')


def _bridge_port(settings_obj=None) -> str:
    parsed = urlparse(_settings_base_url(settings_obj))
    if parsed.port:
        return str(parsed.port)
    return '443' if parsed.scheme == 'https' else '80'


def _bridge_is_reachable(settings_obj=None) -> bool:
    try:
        response = requests.get(f"{_settings_base_url(settings_obj)}/api/health", timeout=1.5)
    except requests.RequestException:
        return False
    return response.ok


def bridge_process_snapshot(settings_obj=None) -> dict:
    pid = _read_pid()
    return {
        'manageable': can_manage_bridge(settings_obj),
        'pid': pid,
        'running': _process_is_running(pid),
        'reachable': _bridge_is_reachable(settings_obj),
        'base_url': _settings_base_url(settings_obj),
    }


def _cleanup_chrome_locks(settings_obj=None) -> None:
    if os.name == 'nt':
        try:
            ps_cmd = (
                "Get-CimInstance Win32_Process | "
                "Where-Object { ($_.CommandLine -like '*botgi_whatsapp_auth*' -or $_.Path -like '*puppeteer*chrome*') -and $_.Name -eq 'chrome.exe' } | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
            )
            subprocess.run(['powershell', '-NoProfile', '-Command', ps_cmd], capture_output=True, timeout=10)
        except Exception:
            pass

    client_id = os.environ.get('WA_CLIENT_ID', 'botgi_default')
    auth_root = Path(os.environ.get('WA_AUTH_ROOT') or (Path.home() / '.botgi_whatsapp_auth'))
    session_dir = auth_root / f'session-{client_id}'
    for lock_name in ['lockfile', 'DevToolsActivePort', 'SingletonLock', 'SingletonCookie', 'SingletonSocket']:
        lock_file = session_dir / lock_name
        try:
            if lock_file.exists():
                lock_file.unlink()
        except OSError:
            pass


def _kill_port_owner(port: int = 3001) -> None:
    if os.name == 'nt':
        try:
            ps_cmd = f"(Get-NetTCPConnection -LocalPort {port} -ErrorAction SilentlyContinue).OwningProcess | Select-Object -Unique"
            completed = subprocess.run(['powershell', '-NoProfile', '-Command', ps_cmd], capture_output=True, text=True, timeout=5)
            for line in (completed.stdout or '').splitlines():
                line = line.strip()
                if line.isdigit() and int(line) > 0:
                    subprocess.run(['taskkill', '/PID', line, '/T', '/F'], capture_output=True, timeout=5)
        except Exception:
            pass


def start_bridge(settings_obj=None) -> dict:
    if not can_manage_bridge(settings_obj):
        return {
            'ok': False,
            'started': False,
            'error': 'Bridge URL is not local, so Django will not manage that process.',
            'process': bridge_process_snapshot(settings_obj),
        }

    if _bridge_is_reachable(settings_obj):
        return {
            'ok': True,
            'started': False,
            'message': 'Bridge is already reachable.',
            'process': bridge_process_snapshot(settings_obj),
        }

    _cleanup_chrome_locks()

    server_js = BRIDGE_DIR / 'server.js'
    node_modules = BRIDGE_DIR / 'node_modules'
    if not server_js.exists():
        return {
            'ok': False,
            'started': False,
            'error': 'WhatsApp bridge server component is missing.',
            'process': bridge_process_snapshot(settings_obj),
        }
    if not node_modules.exists():
        return {
            'ok': False,
            'started': False,
            'error': 'WhatsApp bridge dependencies are not installed on the system.',
            'process': bridge_process_snapshot(settings_obj),
        }

    node_exe = shutil.which('node')
    if not node_exe:
        return {
            'ok': False,
            'started': False,
            'error': 'Node.js was not found in PATH.',
            'process': bridge_process_snapshot(settings_obj),
        }

    auth_root = Path.home() / '.botgi_whatsapp_auth'
    env = os.environ.copy()
    env.setdefault('WA_BRIDGE_PORT', _bridge_port(settings_obj))
    env.setdefault('WA_CLIENT_ID', 'botgi_default')
    env.setdefault('WA_HEADLESS', 'true')
    env.setdefault('WA_AUTH_ROOT', str(auth_root))
    bridge_secret = (getattr(settings_obj, 'bridge_api_secret', '') or '').strip() if settings_obj is not None else ''
    if bridge_secret:
        env.setdefault('WA_BRIDGE_SECRET', bridge_secret)

    creationflags = 0
    if os.name == 'nt':
        creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0) | getattr(subprocess, 'DETACHED_PROCESS', 0)

    stdout = os.open(str(LOG_FILE), os.O_WRONLY | os.O_CREAT | os.O_APPEND)
    stderr = os.open(str(ERR_LOG_FILE), os.O_WRONLY | os.O_CREAT | os.O_APPEND)
    try:
        process = subprocess.Popen(
            [node_exe, 'server.js'],
            cwd=str(BRIDGE_DIR),
            env=env,
            stdout=stdout,
            stderr=stderr,
            creationflags=creationflags,
            close_fds=(os.name != 'nt'),
        )
    finally:
        os.close(stdout)
        os.close(stderr)

    _write_pid(process.pid)
    # Wait up to 12 seconds for the Node HTTP server to start listening on /api/health
    deadline = time.monotonic() + 12.0
    while time.monotonic() < deadline:
        if _bridge_is_reachable(settings_obj):
            break
        if process.poll() is not None:
            break
        time.sleep(0.5)

    logger.info('Started WhatsApp bridge process pid=%s', process.pid)
    return {
        'ok': True,
        'started': True,
        'message': 'Bridge process started.',
        'process': bridge_process_snapshot(settings_obj),
    }


def stop_bridge(settings_obj=None) -> dict:
    if not can_manage_bridge(settings_obj):
        return {'ok': False, 'error': 'Only the local QR bridge can be managed.'}
    pid = _read_pid()
    if pid and _process_is_running(pid):
        if os.name == 'nt':
            subprocess.run(['taskkill', '/PID', str(pid), '/T', '/F'], capture_output=True, text=True, timeout=15)
        else:
            os.kill(pid, 15)
            time.sleep(1)
            if _process_is_running(pid):
                os.kill(pid, 9)

    try:
        port = int(_bridge_port(settings_obj))
    except (TypeError, ValueError):
        port = 3001
    _kill_port_owner(port)
    _cleanup_chrome_locks(settings_obj)
    time.sleep(0.4)
    _remove_pid()
    return {'ok': True, 'stopped': True, 'message': 'Bridge process stopped.'}


def clear_bridge_session(settings_obj=None) -> dict:
    if not can_manage_bridge(settings_obj):
        return {'ok': False, 'error': 'Only the local QR bridge can be managed.'}
    _cleanup_chrome_locks(settings_obj)
    client_id = os.environ.get('WA_CLIENT_ID', 'botgi_default')
    auth_root = Path(os.environ.get('WA_AUTH_ROOT') or (Path.home() / '.botgi_whatsapp_auth'))
    session_dir = auth_root / f'session-{client_id}'
    for _ in range(3):
        if not session_dir.exists():
            break
        shutil.rmtree(session_dir, ignore_errors=True)
        if session_dir.exists():
            time.sleep(0.5)
    # Also clean legacy dir if it exists
    legacy_dir = BRIDGE_DIR / '.wwebjs_auth' / f'session-{client_id}'
    shutil.rmtree(legacy_dir, ignore_errors=True)
    return {'ok': True, 'cleared': True, 'session_dir': str(session_dir)}


def restart_bridge(settings_obj=None, *, clear_session: bool = False) -> dict:
    stop_result = stop_bridge(settings_obj)
    if clear_session:
        clear_bridge_session(settings_obj)
    start_result = start_bridge(settings_obj)
    return {
        'ok': bool(start_result.get('ok')),
        'stop': stop_result,
        'start': start_result,
        'process': bridge_process_snapshot(settings_obj),
        'error': start_result.get('error', ''),
    }


def ensure_bridge_running(settings_obj=None) -> dict:
    if not can_manage_bridge(settings_obj):
        return {'ok': False, 'error': 'Only the local QR bridge can be managed.'}
    if _bridge_is_reachable(settings_obj):
        return bridge_process_snapshot(settings_obj)
    start_bridge(settings_obj)
    return bridge_process_snapshot(settings_obj)


def _read_tail(path: Path, tail_lines: int = 80) -> str:
    try:
        if not path.exists():
            return ''
        lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
        return '\n'.join(lines[-tail_lines:])
    except OSError:
        return ''


def get_bridge_logs(settings_obj=None, tail_lines: int = 80) -> dict:
    return {
        'stdout': _read_tail(LOG_FILE, tail_lines=tail_lines),
        'stderr': _read_tail(ERR_LOG_FILE, tail_lines=tail_lines),
        'process': bridge_process_snapshot(settings_obj),
    }
