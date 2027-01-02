# -*- coding: utf-8 -*-
"""LightPress Windows Explorer shell integration.

Features
--------
1. Context menu registration:
   - Preferred on Windows 11: top-level menu (next to Bandizip / 7-Zip MSIX entries)
     using a developer-mode loose-registered sparse package with a native
     IContextMenu COM extension. Does NOT install any root certificate and does NOT
     require administrator rights. Requires Developer Mode (already on here); if
     unavailable, falls back to a classic cascading context menu.
   - Classic fallback: HKCU\\Software\\Classes\\*\\shell\\LightPress with SubCommands
     (works without Developer Mode; appears under "Show more options" on Win11).
   - Always cleans legacy LightPressCompress / LightPressExtract keys.

2. Right-click actions (CLI entry `--shell-extract <mode> ... -- <files...>`):
   - here   : 解压到此处
   - smart  : 智能解压到此处
   - sub    : 解压到 <名称>\\
   - dialog : 解压到其他文件夹...
   (`用 LightPress 打开` uses existing `--extract <file>` main-window path.)

3. Headless mode for tests / automation:
   `--shell-extract <mode> --no-ui [--dest DIR] [--conflict rename] [--password PW] [--report FILE] -- FILES...`
"""
import base64
import json
import os
import queue
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time

PKG_NAME = 'LightPress.ShellExt'
CLSID_STR = '6A071550-4495-4C51-9D13-EC907A9C3D73'
APP_REG_KEY = r'Software\LightPress'
CLASSIC_BASE = r'Software\Classes\*\shell'
LEGACY_VERBS = ('LightPressCompress', 'LightPressExtract')
SUPPORTED_EXTS = ('.zpg', '.zp', '.pak', '.zip', '.7z')
APPLIES_TO = ('System.FileExtension:=.zpg OR System.FileExtension:=.zp OR '
              'System.FileExtension:=.pak OR System.FileExtension:=.zip OR System.FileExtension:=.7z')
CW = 0x08000000 if sys.platform == 'win32' else 0

INVALID_WIN_CHARS = '<>:"/\\|?*'
RESERVED_NAMES = {'con', 'prn', 'aux', 'nul', 'con', 'clock$'}
for _i in range(1, 10):
    RESERVED_NAMES.add('com%d' % _i)
    RESERVED_NAMES.add('lpt%d' % _i)


def _here():
    if getattr(sys, 'frozen', False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _onedir_root():
    """Directory that contains LightPress.exe (or would serve as ExternalLocation)."""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return _here()


def _is_win11():
    if sys.platform != 'win32':
        return False
    try:
        return sys.getwindowsversion().build >= 22000
    except Exception:
        return False


def _ps_escape(s):
    return str(s).replace("'", "''")


_KILL_OUR_DLLHOST = (
    "$clsidTag = '%s'\n"
    "Get-CimInstance Win32_Process -Filter \"Name = 'dllhost.exe'\" -ErrorAction SilentlyContinue | "
    "Where-Object { $_.CommandLine -and $_.CommandLine.ToUpper().Contains($clsidTag) } | "
    "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }\n"
    "Start-Sleep -Milliseconds 150\n"
) % CLSID_STR.upper()


def _run_ps(body, timeout=35):
    if sys.platform != 'win32':
        return False, 'Windows only'
    ps = ("$ProgressPreference = 'SilentlyContinue'\n"
          "$ConfirmPreference = 'None'\n"
          + body)
    enc = base64.b64encode(ps.encode('utf-16-le')).decode('ascii')
    try:
        p = subprocess.run(
            ['powershell.exe', '-NoLogo', '-NoProfile', '-NonInteractive',
             '-ExecutionPolicy', 'Bypass', '-EncodedCommand', enc],
            input=b'', capture_output=True, timeout=timeout, creationflags=CW)
    except subprocess.TimeoutExpired:
        return False, 'powershell timeout'
    except Exception as ex:
        return False, str(ex)[:200]
    raw = (p.stdout or b'') + b'\n' + (p.stderr or b'')
    if raw.count(b'\x00') > max(1, len(raw) * 0.15):
        txt = raw.decode('utf-16-le', 'replace')
    else:
        txt = raw.decode('utf-8', 'replace')
        if '' in txt and raw:
            try:
                txt = raw.decode('gbk')
            except Exception:
                pass
    return p.returncode == 0, txt


def _reg_read(name):
    if sys.platform != 'win32':
        return None
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APP_REG_KEY, 0, winreg.KEY_READ) as k:
            v, _ = winreg.QueryValueEx(k, name)
            return v
    except OSError:
        return None


def _reg_write(mapping):
    if sys.platform != 'win32':
        return
    import winreg
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, APP_REG_KEY, 0,
                                winreg.KEY_SET_VALUE) as k:
            for name, val in mapping.items():
                winreg.SetValueEx(k, name, 0, winreg.REG_SZ, str(val))
    except OSError:
        pass


def _del_tree(root, path):
    if sys.platform != 'win32':
        return
    import winreg
    try:
        with winreg.OpenKey(root, path, 0, winreg.KEY_ALL_ACCESS) as k:
            while True:
                try:
                    sub = winreg.EnumKey(k, 0)
                except OSError:
                    break
                _del_tree_sub(k, sub)
    except OSError:
        pass
    try:
        winreg.DeleteKey(root, path)
    except OSError:
        pass


def _del_tree_sub(parent_key, name):
    import winreg
    try:
        with winreg.OpenKey(parent_key, name, 0, winreg.KEY_ALL_ACCESS) as sk:
            while True:
                try:
                    sub = winreg.EnumKey(sk, 0)
                except OSError:
                    break
                _del_tree_sub(sk, sub)
    except OSError:
        pass
    try:
        winreg.DeleteKey(parent_key, name)
    except OSError:
        pass


def _notify_shell_changed():
    if sys.platform != 'win32':
        return
    try:
        import ctypes
        # SHCNE_ASSOCCHANGED = 0x08000000, SHCNF_IDLIST = 0x0000
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)
    except Exception:
        pass


def _clean_legacy_verbs():
    _del_tree_sub_cache = None
    if sys.platform != 'win32':
        return
    import winreg
    for v in LEGACY_VERBS:
        _del_tree(winreg.HKEY_CURRENT_USER, CLASSIC_BASE + '\\' + v)


def _packaged_com_registered():
    """Check HKCU PackagedCom Package entries for LightPress.ShellExt (pure winreg, <1ms)."""
    if sys.platform != 'win32':
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Classes\PackagedCom\Package') as k:
            i = 0
            while True:
                try:
                    name = winreg.EnumKey(k, i)
                except OSError:
                    break
                if name.lower().startswith(PKG_NAME.lower() + '_'):
                    return True
                i += 1
    except OSError:
        pass
    return False


def is_enabled():
    """Fast local check for whether context menu is currently active."""
    if sys.platform != 'win32' or os.environ.get('LIGHTPRESS_NO_SHELL_SYNC') == '1':
        return False
    import winreg
    if _reg_read('ShellMenuEnabled') != '1':
        return False
    mode = _reg_read('ShellMenuMode')
    if mode == 'msix':
        return _packaged_com_registered()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, CLASSIC_BASE + r'\LightPress', 0, winreg.KEY_READ):
            return True
    except OSError:
        return False


def _gui_launch_prefix():
    """Classic verb command prefix (exe plus script for non-frozen runs)."""
    if getattr(sys, 'frozen', False):
        exe = os.path.abspath(sys.executable)
        return '"%s"' % exe, exe, exe
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'lightpress_gui.py')
    prefix = '"%s" "%s"' % (os.path.abspath(sys.executable), script)
    icon = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'assets', 'lp', 'logo.ico')
    return prefix, icon, ''


def _install_classic_menu():
    import winreg
    _remove_classic_menu()
    prefix, icon, exe_for_reg = _gui_launch_prefix()
    _clean_legacy_verbs()
    base = CLASSIC_BASE + r'\LightPress'
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, base, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, 'MUIVerb', 0, winreg.REG_SZ, 'LightPress')
            winreg.SetValueEx(k, '', 0, winreg.REG_SZ, 'LightPress')
            winreg.SetValueEx(k, 'Icon', 0, winreg.REG_SZ, icon)
            winreg.SetValueEx(k, 'SubCommands', 0, winreg.REG_SZ, '')
            winreg.SetValueEx(k, 'AppliesTo', 0, winreg.REG_SZ, APPLIES_TO)
            winreg.SetValueEx(k, 'Position', 0, winreg.REG_SZ, 'Top')

        items = [
            ('01_here', '解压到此处', '--shell-extract here -- "%%1"'),
            ('02_smart', '智能解压到此处', '--shell-extract smart -- "%%1"'),
            ('03_sub', '解压到同名文件夹\\', '--shell-extract sub -- "%%1"'),
            ('04_dialog', '解压到其他文件夹...', '--shell-extract dialog -- "%%1"'),
            ('05_open', '用 LightPress 打开', '--extract "%%1"'),
        ]
        for sub, label, args in items:
            sk_path = base + r'\shell\\' + sub
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, sk_path, 0, winreg.KEY_SET_VALUE) as sk:
                winreg.SetValueEx(sk, 'MUIVerb', 0, winreg.REG_SZ, label)
                winreg.SetValueEx(sk, 'Icon', 0, winreg.REG_SZ, icon)
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, sk_path + r'\command', 0, winreg.KEY_SET_VALUE) as ck:
                winreg.SetValueEx(ck, '', 0, winreg.REG_SZ, prefix + ' ' + args)
        return True
    except OSError:
        return False


def _remove_classic_menu():
    if sys.platform != 'win32':
        return
    import winreg
    _del_tree(winreg.HKEY_CURRENT_USER, CLASSIC_BASE + r'\LightPress')


def _payload_source_dir():
    cands = []
    if getattr(sys, 'frozen', False):
        mp = getattr(sys, '_MEIPASS', None)
        if mp:
            cands.append(os.path.join(mp, 'shell_ext_payload'))
    here = _here()
    cands.append(os.path.join(here, 'shell_ext', 'payload'))
    cands.append(os.path.join(here, 'shell_ext'))  # already deployed
    repo_shell = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'shell_ext'))
    cands.append(os.path.join(repo_shell, 'payload'))
    for d in cands:
        if d and os.path.isfile(os.path.join(d, 'lp_shell_ext.dll')) and \
                os.path.isfile(os.path.join(d, 'AppxManifest.xml')):
            return d
    return None


def _deploy_payload_to_ext(ext_loc):
    """Place lp_shell_ext.dll, Assets and AppxManifest.xml into <ext_loc>\\shell_ext."""
    src = _payload_source_dir()
    dst_dir = os.path.join(ext_loc, 'shell_ext')
    dst_assets = os.path.join(dst_dir, 'Assets')
    if src is None:
        # Already deployed in ext_loc\shell_ext itself?
        if os.path.isfile(os.path.join(dst_dir, 'lp_shell_ext.dll')) and \
                os.path.isfile(os.path.join(dst_dir, 'AppxManifest.xml')):
            return True
        return False
    os.makedirs(dst_assets, exist_ok=True)

    def copy_if_diff(s, d):
        if not os.path.isfile(s):
            return
        if os.path.isfile(d):
            try:
                if os.path.getsize(s) == os.path.getsize(d):
                    with open(s, 'rb') as f1, open(d, 'rb') as f2:
                        if f1.read() == f2.read():
                            return
            except OSError:
                pass
        shutil.copyfile(s, d)

    try:
        copy_if_diff(os.path.join(src, 'AppxManifest.xml'), os.path.join(dst_dir, 'AppxManifest.xml'))
        # DLL may be locked by a lingering COM host; kill only our surrogate first via taskkill helper below.
        try:
            copy_if_diff(os.path.join(src, 'lp_shell_ext.dll'), os.path.join(dst_dir, 'lp_shell_ext.dll'))
        except OSError:
            _run_ps(_KILL_OUR_DLLHOST, timeout=10)
            time.sleep(0.2)
            copy_if_diff(os.path.join(src, 'lp_shell_ext.dll'), os.path.join(dst_dir, 'lp_shell_ext.dll'))
        s_assets = os.path.join(src, 'Assets')
        if os.path.isdir(s_assets):
            for fn in os.listdir(s_assets):
                if fn.lower().endswith('.png'):
                    copy_if_diff(os.path.join(s_assets, fn), os.path.join(dst_assets, fn))
        for fn in ('storelogo.png', 'Square44x44Logo.png', 'Square150x150Logo.png'):
            assert os.path.isfile(os.path.join(dst_assets, fn)), 'missing asset ' + fn
        assert os.path.isfile(os.path.join(dst_dir, 'lp_shell_ext.dll'))
        return True
    except Exception:
        return False


def set_context_menu_enabled(on, exe_path=None, force_mode=None):
    """Enable or disable the Explorer context menu.

    Returns (ok, mode, detail): mode is 'msix', 'classic' or 'off'.
    `exe_path` overrides ExePath for COM mode (must be a real executable path).
    """
    if sys.platform != 'win32' or os.environ.get('LIGHTPRESS_NO_SHELL_SYNC') == '1':
        return False, 'off', 'disabled by environment'
    import winreg

    _clean_legacy_verbs()

    if not on:
        # Unregister loose MSIX package (if any) and remove classic keys.
        _run_ps(_KILL_OUR_DLLHOST +
                "Get-AppxPackage -Name '%s' -ErrorAction SilentlyContinue | "
                "Remove-AppxPackage -Confirm:$false -ErrorAction SilentlyContinue\n" % PKG_NAME,
                timeout=25)
        _remove_classic_menu()
        _reg_write({'ShellMenuEnabled': '0', 'ShellMenuMode': '', 'ExtLocation': ''})
        _notify_shell_changed()
        return True, 'off', ''

    # Determine real LightPress.exe path for the COM handler's CreateProcessW launch.
    reg_exe = exe_path
    if not reg_exe:
        if getattr(sys, 'frozen', False):
            reg_exe = os.path.abspath(sys.executable)
        else:
            reg_exe = ''
            # Source run without frozen exe: use classic menu so python + script path are passed.
            prefix, icon, _ = _gui_launch_prefix()
            ok = _install_classic_menu()
            if ok:
                _reg_write({'ExePath': os.path.abspath(sys.executable), 'ShellMenuEnabled': '1',
                            'ShellMenuMode': 'classic', 'ExtLocation': ''})
                _notify_shell_changed()
                return True, 'classic', ''
            return False, 'off', 'registry write failed'

    ext_loc = os.path.dirname(os.path.abspath(reg_exe))
    want_msix = (force_mode == 'msix') or (force_mode is None and _is_win11())

    if want_msix and _deploy_payload_to_ext(ext_loc):
        manifest_path = os.path.join(ext_loc, 'shell_ext', 'AppxManifest.xml')
        body = (
            _KILL_OUR_DLLHOST +
            "try { Get-AppxPackage -Name '%s' -ErrorAction SilentlyContinue | "
            "Remove-AppxPackage -Confirm:$false -ErrorAction Stop } catch {}\n"
            "Add-AppxPackage -Register '%s' -ExternalLocation '%s' -Confirm:$false -ErrorAction Stop\n"
            "$p = Get-AppxPackage -Name '%s' -ErrorAction Stop\n"
            "if ($p.Status.ToString() -eq 'Ok') { Write-Output 'LP_MSIX_OK' } else { throw ('bad status: ' + $p.Status) }\n"
        ) % (PKG_NAME, _ps_escape(manifest_path), _ps_escape(ext_loc), PKG_NAME)
        ok, out = _run_ps(body, timeout=40)
        if ok and 'LP_MSIX_OK' in out:
            _remove_classic_menu()
            _reg_write({'ExePath': reg_exe, 'ShellMenuEnabled': '1',
                        'ShellMenuMode': 'msix', 'ExtLocation': ext_loc})
            _notify_shell_changed()
            return True, 'msix', ''

    # Fallback: classic cascading menu (works under Show more options on Win11)
    _run_ps(_KILL_OUR_DLLHOST +
            "Get-AppxPackage -Name '%s' -ErrorAction SilentlyContinue | "
            "Remove-AppxPackage -Confirm:$false -ErrorAction SilentlyContinue\n" % PKG_NAME,
            timeout=20)
    ok = _install_classic_menu()
    if ok:
        _reg_write({'ExePath': reg_exe, 'ShellMenuEnabled': '1',
                    'ShellMenuMode': 'classic', 'ExtLocation': ext_loc})
        _notify_shell_changed()
        return True, 'classic', 'msix unavailable; classic menu installed'
    return False, 'off', 'context menu registration failed'


def sync_startup(settings_dict=None):
    """Fast startup sync when context menu is enabled (updates moved OneDir paths)."""
    if sys.platform != 'win32':
        return
    if _reg_read('ShellMenuEnabled') != '1':
        return
    cur_exe = os.path.abspath(sys.executable) if getattr(sys, 'frozen', False) else ''
    reg_exe = _reg_read('ExePath') or ''
    if cur_exe and os.path.normcase(cur_exe) != os.path.normcase(reg_exe):
        _reg_write({'ExePath': cur_exe})
    mode = _reg_read('ShellMenuMode')
    if mode == 'msix' and cur_exe:
        cur_dir = os.path.dirname(cur_exe)
        ext = _reg_read('ExtLocation') or ''
        if os.path.normcase(os.path.abspath(ext or 'x:\\')) != os.path.normcase(cur_dir):
            # ExternalLocation changed (user moved OneDir folder); re-register in background.
            threading.Thread(target=lambda: set_context_menu_enabled(True, cur_exe),
                             daemon=True, name='lp-shell-sync').start()
    _clean_legacy_verbs()


# ---------------------------------------------------------------------------
# Shell extraction runner
# ---------------------------------------------------------------------------

def safe_folder_name(stem, fallback='解压文件'):
    s = str(stem or '')
    for ch in INVALID_WIN_CHARS:
        s = s.replace(ch, '_')
    s = ''.join(ch for ch in s if ord(ch) >= 32).strip().rstrip('.').strip()
    if not s:
        s = fallback
    if s.lower() in RESERVED_NAMES:
        s = '_' + s
    return s[:100]


def archive_stem(path):
    name = os.path.basename(path.rstrip('\\/'))
    stem, _ext = os.path.splitext(name)
    return safe_folder_name(stem or name)


def _top_names(entries):
    top_dirs = set()
    top_files = set()
    for e in (entries or ()):
        name = str(e.get('name') or '').replace('\\', '/').strip('/')
        parts = [p for p in name.split('/') if p and p != '.']
        if not parts:
            continue
        if len(parts) == 1 and not e.get('dir'):
            top_files.add(parts[0])
        else:
            top_dirs.add(parts[0])
    return top_dirs, top_files


def _unique_dir(base):
    if not os.path.exists(base):
        return base
    try:
        if os.path.isdir(base) and not any(os.scandir(base)):
            return base
    except OSError:
        pass
    i = 1
    while True:
        cand = '%s (%d)' % (base, i)
        if not os.path.exists(cand):
            return cand
        i += 1


def compute_target(mode, src, entries, dialog_dest=None, batch_count=1):
    """Return (dst_dir, is_dedicated_dir)."""
    parent = os.path.dirname(os.path.abspath(src))
    stem = archive_stem(src)
    if mode == 'here':
        return parent, False
    if mode == 'sub':
        return os.path.join(parent, stem), True
    if mode == 'dialog':
        base = dialog_dest or parent
        if batch_count > 1:
            return os.path.join(base, stem), True
        return base, False
    # smart
    top_dirs, top_files = _top_names(entries)
    if entries is not None and len(top_dirs) == 1 and len(top_files) == 0:
        return parent, False
    return _unique_dir(os.path.join(parent, stem)), True


def _list_entries(G, src, kind, pw):
    if kind in ('zip', '7z'):
        fn = G.get('_sysarchive_list_detail')
        if fn:
            entries, _enc = fn(src, kind, pw or '', timeout=60)
            return entries
        la = G.get('list_archive')
        return la(src, pw or '') if la else None
    la = G.get('list_archive')
    return la(src, pw or '') if la else None


def _merge_extracted_tree(G, src_root, dst_root, rel, policy, state):
    """Merge files extracted into temporary dir into dst_root honoring policy."""
    safe_parts_fn = G['_safe_entry_parts']
    prep_dir = G['_prepare_dir_safe']
    safe_target = G['_safe_target_path']
    uniq = G['_unique_path_plain']
    is_rep = G.get('_is_reparse') or (lambda p: False)

    srcp = os.path.join(src_root, rel)
    if is_rep(srcp):
        return 0
    try:
        parts = safe_parts_fn(rel)
    except ValueError:
        return 0
    if not parts:
        return 0
    try:
        target = safe_target(dst_root, parts)
    except ValueError:
        return 0

    if os.path.isdir(srcp):
        os.makedirs(dst_root, exist_ok=True)
        prep_dir(dst_root, parts)
        written = 0
        try:
            names = sorted(os.listdir(srcp))
        except OSError:
            return 0
        for n in names:
            if state['cancel_ev'].is_set():
                break
            child_rel = '/'.join(parts + [n])
            written += _merge_extracted_tree(G, src_root, dst_root, child_rel, policy, state)
        return written

    if policy == 'skip' and os.path.lexists(target):
        return 0
    if policy == 'rename' and os.path.lexists(target):
        target = uniq(target)
    prep_dir(dst_root, parts[:-1])
    os.makedirs(os.path.dirname(target), exist_ok=True)
    # Move via temp file in target dir then atomic replace so existing files are never half-written.
    if os.path.lexists(target) and policy == 'overwrite':
        tmp_t = os.path.join(os.path.dirname(target), '.lightpress-m-%d.tmp' % os.getpid())
        if os.path.exists(tmp_t):
            try:
                os.remove(tmp_t)
            except OSError:
                pass
        shutil.move(srcp, tmp_t)
        os.replace(tmp_t, target)
    else:
        shutil.move(srcp, target)
    try:
        return os.path.getsize(target)
    except OSError:
        return 0


def _extract_once(G, src, kind, dst, policy, pw, state, on_prog):
    """Extract one archive. Returns (ok, cancelled, wrong_pw, out_bytes, error_msg)."""
    cancel_ev = state['cancel_ev']
    os.makedirs(dst, exist_ok=True)

    if kind in ('zip', '7z'):
        entries = _list_entries(G, src, kind, pw) or []
        sel_size = sum(int(e.get('size', 0) or 0) for e in entries if not e.get('dir'))
        payload = {
            'op': 'extract', 'kind': kind, 'src': src, 'dst': dst,
            'pw': pw or '', 'selection': None, 'conflict': policy,
            'keep_structure': True, 'entries': entries, 'sel_size': sel_size,
        }
        proc = None
        healthy = False
        state['procs'].add(proc) if False else None
        try:
            proc = G['_sa_pool_acquire']()
            with state['lock']:
                state['procs'].add(proc)
            done_frame, healthy, cancelled = G['_sa_run_frame'](
                proc, payload,
                on_prog=lambda d, t: on_prog(d, t),
                is_cancelled=lambda: cancel_ev.is_set(),
                timeout=600.0)
            rc = proc.poll()
            if cancelled or cancel_ev.is_set():
                return False, True, False, 0, 'cancelled'
            if done_frame is not None and done_frame.get('ok') and proc.poll() is None:
                return True, False, False, int(done_frame.get('out', 0) or 0), ''
            err = str((done_frame or {}).get('error') or '解压失败')
            drc = int(done_frame.get('rc', 0) or 0) if done_frame else 0
            if drc == 0 and rc:
                drc = rc
            low = err.lower()
            wrong_pw = (drc == -10 or 'password' in low or 'passphrase' in low or
                        (G['is_encrypted'](src) and not cancel_ev.is_set()))
            return False, False, wrong_pw, 0, err[:200]
        except Exception as ex:
            return False, cancel_ev.is_set(), False, 0, str(ex)[:200]
        finally:
            if proc is not None:
                with state['lock']:
                    state['procs'].discard(proc)
                G['_sa_pool_release'](proc, healthy and proc.poll() is None)
            # Clean leftover worker partial tmp files on failure
            try:
                tag = '.lightpress-p-%d-' % (proc.pid if proc is not None else -1)
                for r_dir, _, fs in os.walk(dst):
                    for fn in fs:
                        if fn.startswith('.lightpress-p-') and fn.endswith('.tmp') and tag in fn:
                            try:
                                os.unlink(os.path.join(r_dir, fn))
                            except OSError:
                                pass
            except Exception:
                pass

    # Private formats (core / pack)
    name = G['CORE_NAME'] if kind == 'core' else G['PACK_NAME']
    exe = G['find_exe'](name)
    if not exe:
        return False, False, False, 0, '未找到内置压缩引擎（%s）' % name

    tmp = tempfile.mkdtemp(prefix='.lightpress-shtmp-', dir=dst)
    proc = None
    t0 = time.perf_counter()
    rc = -1
    log_tail = []
    cancelled = False
    try:
        proc = subprocess.Popen(
            [exe, 'd', src, tmp, '-y'],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding='utf-8', errors='replace',
            creationflags=CW, bufsize=1, env=G['child_env'](pw or ''))
        with state['lock']:
            state['procs'].add(proc)
        try:
            for raw in proc.stdout:
                if cancel_ev.is_set():
                    cancelled = True
                    G['_sa_kill_quiet'](proc)
                    break
                line = raw.rstrip('\r\n')
                if line.startswith('PROG '):
                    f = line.split()
                    if len(f) >= 3:
                        try:
                            d, t = int(f[1]), int(f[2])
                            if t > 0:
                                on_prog(d, t)
                        except ValueError:
                            pass
                    continue
                if line.strip():
                    log_tail.append(line)
                    if len(log_tail) > 12:
                        log_tail.pop(0)
            rc = proc.wait(timeout=60)
        except Exception:
            if proc.poll() is None:
                G['_sa_kill_quiet'](proc)
            rc = proc.poll()
    finally:
        with state['lock']:
            state['procs'].discard(proc)
        if proc is not None and proc.poll() is None:
            G['_sa_kill_quiet'](proc)

    if cancelled or cancel_ev.is_set():
        shutil.rmtree(tmp, ignore_errors=True)
        G['cleanup_tmp'](dst)
        return False, True, False, 0, 'cancelled'

    if rc != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        G['cleanup_tmp'](dst)
        err = ' '.join(log_tail)[-200:] or ('引擎退出码 %s' % rc)
        low = err.lower()
        wrong_pw = bool(G['is_encrypted'](src)) or ('password' in low or 'pass' in low or 'auth' in low)
        return False, False, wrong_pw, 0, err

    # Merge extracted items from tmp into dst
    try:
        top_items = sorted(os.listdir(tmp))
    except OSError:
        top_items = []
    out_bytes = 0
    try:
        for rel in top_items:
            if cancel_ev.is_set():
                return False, True, False, 0, 'cancelled'
            out_bytes += _merge_extracted_tree(G, tmp, dst, rel, policy, state)
    except Exception as ex:
        shutil.rmtree(tmp, ignore_errors=True)
        return False, cancel_ev.is_set(), False, out_bytes, '写入目标目录失败: %s' % str(ex)[:120]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        G['cleanup_tmp'](dst)
    if out_bytes == 0:
        # Allow valid archives with only empty dirs or empty files to succeed if tmp produced entries
        pass
    return True, False, False, out_bytes, ''


# ---------------------------------------------------------------------------
# Small modal dialogs (password / conflict) & progress window
# ---------------------------------------------------------------------------

def _set_dpi_and_icon(root, G):
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass
    try:
        ico = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'assets', 'lp', 'logo.ico')
        if not os.path.isfile(ico):
            mp = getattr(sys, '_MEIPASS', None)
            if mp:
                ico = os.path.join(mp, 'assets', 'lp', 'logo.ico')
        if os.path.isfile(ico):
            root.iconbitmap(ico)
        elif getattr(sys, 'frozen', False):
            root.iconbitmap(os.path.abspath(sys.executable))
    except Exception:
        pass


def _modal_choice(root, title, heading, lines, buttons):
    """Show a modal dialog with custom buttons. Returns selected key or None.

    buttons: list of (key, label, is_primary)
    """
    import tkinter as tk
    res = {'val': None}
    win = tk.Toplevel(root)
    win.title(title)
    win.resizable(False, False)
    win.configure(bg='#f5f6f8')
    win.transient(root)
    win.attributes('-topmost', True)
    try:
        win.iconbitmap(root.wm_iconbitmap() or '')
    except Exception:
        pass

    f_head = ('Microsoft YaHei UI', 11, 'bold')
    f_txt = ('Microsoft YaHei UI', 10)
    tk.Label(win, text=heading, font=f_head, bg='#f5f6f8', fg='#1f2329',
             anchor='w', justify='left', wraplength=460, padx=20).pack(fill='x', pady=(18, 6))
    for ln in lines:
        tk.Label(win, text=ln, font=f_txt, bg='#f5f6f8', fg='#4b5563',
                 anchor='w', justify='left', wraplength=460, padx=20).pack(fill='x', pady=2)

    entry = None
    if '__entry__' in buttons:
        # special inline password entry marker not used; handled separately
        pass

    bf = tk.Frame(win, bg='#f5f6f8')
    bf.pack(fill='x', side='bottom', padx=20, pady=(18, 18))

    def choose(k):
        res['val'] = k
        win.destroy()

    win.protocol('WM_DELETE_WINDOW', lambda: choose(None))
    win.bind('<Escape>', lambda e: choose(None))

    ordered = list(buttons)
    for key, label, primary in reversed(ordered):
        b = tk.Button(bf, text=label, font=f_txt, padx=14, pady=6,
                      cursor='hand2', relief='flat', borderwidth=0,
                      bg='#2f7cf6' if primary else '#e8ebf2',
                      fg='#ffffff' if primary else '#1f2329',
                      activebackground='#2468d6' if primary else '#dde2ec',
                      command=lambda kk=key: choose(kk))
        b.pack(side='right', padx=(8, 0))

    win.update_idletasks()
    # Center over root / screen
    try:
        w, h = win.winfo_reqwidth(), win.winfo_reqheight()
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        win.geometry('+%d+%d' % (max(0, (sw - w) // 2), max(0, (sh - h) // 2 - 40)))
    except Exception:
        pass
    win.grab_set()
    win.wait_window()
    return res['val']


def _modal_password(root, archive_name, attempt_note='', default_pw=''):
    import tkinter as tk
    res = {'val': None}
    win = tk.Toplevel(root)
    win.title('输入解压密码 - LightPress')
    win.resizable(False, False)
    win.configure(bg='#f5f6f8')
    win.transient(root)
    win.attributes('-topmost', True)

    tk.Label(win, text='压缩包已加密，请输入解压密码', font=('Microsoft YaHei UI', 11, 'bold'),
             bg='#f5f6f8', fg='#1f2329', anchor='w', padx=20).pack(fill='x', pady=(18, 6))
    sub = '文件：' + archive_name
    if attempt_note:
        sub = attempt_note + '\n' + sub
    tk.Label(win, text=sub, font=('Microsoft YaHei UI', 9),
             bg='#f5f6f8', fg='#6b7280', anchor='w', justify='left', wraplength=420, padx=20).pack(fill='x')

    ent = tk.Entry(win, font=('Microsoft YaHei UI', 11), show='●', width=38,
                   relief='solid', borderwidth=1, highlightthickness=0)
    ent.pack(padx=20, pady=14, ipady=5)
    if default_pw:
        ent.insert(0, default_pw)

    bf = tk.Frame(win, bg='#f5f6f8')
    bf.pack(fill='x', side='bottom', padx=20, pady=(0, 18))

    def ok(e=None):
        v = ent.get()
        res['val'] = v
        win.destroy()

    def cancel():
        res['val'] = None
        win.destroy()

    ent.bind('<Return>', ok)
    win.bind('<Escape>', lambda e: cancel())
    win.protocol('WM_DELETE_WINDOW', cancel)

    tk.Button(bf, text='确定', font=('Microsoft YaHei UI', 10), padx=18, pady=6,
              cursor='hand2', relief='flat', bg='#2f7cf6', fg='#ffffff',
              activebackground='#2468d6', command=ok).pack(side='right', padx=(8, 0))
    tk.Button(bf, text='取消', font=('Microsoft YaHei UI', 10), padx=18, pady=6,
              cursor='hand2', relief='flat', bg='#e8ebf2', fg='#1f2329',
              command=cancel).pack(side='right')

    win.update_idletasks()
    w, h = win.winfo_reqwidth(), win.winfo_reqheight()
    sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
    win.geometry('+%d+%d' % (max(0, (sw - w) // 2), max(0, (sh - h) // 2 - 40)))
    win.grab_set()
    ent.focus_force()
    win.wait_window()
    return res['val']


def run_shell_extract(G, argv):
    """Entry point for `--shell-extract <mode> [options] -- files...`."""
    try:
        idx = argv.index('--shell-extract')
    except ValueError:
        return 2
    rest = argv[idx + 1:]
    mode = rest[0] if rest else ''
    if mode not in ('here', 'smart', 'sub', 'dialog'):
        return 2
    rest = rest[1:]

    opts = {'dest': '', 'conflict': None, 'password': '', 'no_ui': False, 'report': ''}
    files = []
    i = 0
    while i < len(rest):
        a = rest[i]
        if a == '--':
            files.extend(rest[i + 1:])
            break
        elif a == '--no-ui':
            opts['no_ui'] = True
            i += 1
        elif a in ('--dest', '--conflict', '--password', '--report') and i + 1 < len(rest):
            key = a[2:]
            opts[key] = rest[i + 1]
            i += 2
        elif a.startswith('--') and not os.path.exists(a):
            # Unknown flag before -- : skip safely
            i += 1
        else:
            files.append(a)
            i += 1

    files = [os.path.abspath(f) for f in files if f and os.path.isfile(os.path.abspath(f))]
    # Keep only supported archive-looking files (archive_kind also probes content)
    filtered = []
    for f in files:
        ext = os.path.splitext(f)[1].lower()
        if ext in SUPPORTED_EXTS or G['archive_kind'](f):
            filtered.append(f)
    files = filtered

    no_ui = bool(opts['no_ui'])
    conflict_opt = opts['conflict'] if opts['conflict'] in ('overwrite', 'rename', 'skip') else None

    def write_report(data):
        rp = opts['report']
        if not rp:
            return
        try:
            os.makedirs(os.path.dirname(os.path.abspath(rp)), exist_ok=True)
            tmp = rp + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, rp)
        except Exception:
            pass

    if not files:
        data = {'ok': False, 'cancelled': True, 'mode': mode, 'error': 'no_valid_archives', 'results': []}
        write_report(data)
        if not no_ui:
            import tkinter as tk
            from tkinter import messagebox
            r = tk.Tk()
            r.withdraw()
            try:
                messagebox.showwarning('LightPress', '未选择可识别的压缩包（支持 ZPG / ZP / PAK / ZIP / 7z）。', parent=r)
            finally:
                r.destroy()
        return 0 if opts['report'] or True else 2

    if no_ui:
        return _run_batch_headless(G, mode, files, opts, conflict_opt, write_report)
    return _run_batch_ui(G, mode, files, opts, conflict_opt)


def _archive_pw_need(G, src, kind):
    if kind in ('zip', '7z'):
        try:
            entries, enc = G['_sysarchive_list_detail'](src, kind, '', timeout=30)
            return entries is None and enc, entries
        except Exception:
            pass
    if G['is_encrypted'](src):
        entries = _list_entries(G, src, kind, '')
        return entries is None, entries
    entries = _list_entries(G, src, kind, '')
    return False, entries


def _run_batch_headless(G, mode, files, opts, conflict_opt, write_report):
    results = []
    policy = conflict_opt or 'rename'
    dialog_dest = opts['dest']
    if mode == 'dialog' and not dialog_dest:
        data = {'ok': False, 'mode': mode, 'error': 'dialog mode requires --dest with --no-ui', 'results': []}
        write_report(data)
        return 2

    state = {'cancel_ev': threading.Event(), 'procs': set(), 'lock': threading.Lock()}
    for src in files:
        t0 = time.perf_counter()
        kind = G['archive_kind'](src)
        if not kind:
            results.append({'src': src, 'ok': False, 'error': 'unsupported archive', 'rc': -1})
            continue
        pw = opts['password'] or ''
        entries = _list_entries(G, src, kind, pw) if kind in ('zip', '7z') else None
        if mode == 'smart' and kind not in ('zip', '7z'):
            entries = _list_entries(G, src, kind, pw)
        dst, _ded = compute_target(mode, src, entries, dialog_dest, len(files))
        ok, cancelled, wrong_pw, out_b, err = _extract_once(
            G, src, kind, dst, policy, pw, state, lambda d, t: None)
        results.append({
            'src': src, 'dst': dst, 'kind': kind, 'ok': bool(ok), 'out': out_b,
            'elapsed': round(time.perf_counter() - t0, 4), 'error': err,
            'cancelled': bool(cancelled), 'wrong_pw': bool(wrong_pw),
        })
    all_ok = bool(results) and all(r.get('ok') for r in results)
    write_report({'ok': all_ok, 'mode': mode, 'results': results})
    return 0 if all_ok else 1


def _run_batch_ui(G, mode, files, opts, conflict_opt):
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    _set_dpi_and_icon(root, G)
    root.title('LightPress 解压')
    root.withdraw()

    dialog_dest = opts['dest']
    if mode == 'dialog' and not dialog_dest:
        init_dir = os.path.dirname(files[0])
        root.attributes('-topmost', True)
        d = filedialog.askdirectory(title='选择解压到的文件夹', initialdir=init_dir, parent=root)
        root.attributes('-topmost', False)
        if not d:
            root.destroy()
            return 0
        dialog_dest = os.path.abspath(d)

    # Initial password discovery for archives clearly marked encrypted
    passwords = {}
    pre_entries = {}
    for src in files:
        kind = G['archive_kind'](src) or ''
        enc_flag = G['is_encrypted'](src)
        entries = None
        if kind in ('zip', '7z'):
            try:
                e0, enc0 = G['_sysarchive_list_detail'](src, kind, '', timeout=20)
                if e0 is not None:
                    entries = e0
                if enc0:
                    enc_flag = True
            except Exception:
                pass
        pre_entries[src] = entries
        if enc_flag and not opts['password']:
            pw = _modal_password(root, os.path.basename(src))
            if pw is None:
                # User cancelled password prompt for this file -> skip it.
                passwords[src] = None
            else:
                passwords[src] = pw
                if mode == 'smart':
                    pre_entries[src] = _list_entries(G, src, kind, pw)
        else:
            passwords[src] = opts['password'] or ''

    active_files = [f for f in files if passwords.get(f) is not None]
    if not active_files:
        root.destroy()
        return 0

    # Compute initial target directories
    plans = []
    for src in active_files:
        kind = G['archive_kind'](src) or ''
        dst, ded = compute_target(mode, src, pre_entries.get(src), dialog_dest, len(active_files))
        plans.append({'src': src, 'kind': kind, 'dst': dst, 'ded': ded,
                      'entries': pre_entries.get(src), 'pw': passwords[src]})

    policy = conflict_opt or 'rename'
    if conflict_opt is None:
        # Detect collisions at destinations -> offer user a choice (never silently overwrite).
        clash = False
        for p in plans:
            dst = p['dst']
            if not os.path.exists(dst):
                continue
            if p['ded']:
                try:
                    if any(os.scandir(dst)):
                        clash = True
                except OSError:
                    pass
            else:
                td, tf = _top_names(p['entries'])
                tops = list(td | tf)
                if not tops:
                    if any(os.scandir(dst)):
                        clash = True
                else:
                    for t in tops:
                        if os.path.lexists(os.path.join(dst, t)):
                            clash = True
                            break
            if clash:
                break
        if clash:
            c = _modal_choice(
                root, '同名文件处理 - LightPress', '目标位置已有同名文件或文件夹',
                ['请选择解压时如何处理这些同名项目（本次批量的所有压缩包都会按此规则执行）。'],
                [('rename', '自动重命名（推荐）', True),
                 ('overwrite', '覆盖同名文件', False),
                 ('skip', '跳过同名文件', False),
                 (None, '取消', False)])
            if c is None:
                root.destroy()
                return 0
            policy = c

    # ------------------------------------------------------------------ progress window
    mode_titles = {
        'here': '解压到此处', 'smart': '智能解压', 'sub': '解压到同名文件夹', 'dialog': '解压到其他文件夹',
    }
    W, H = 520, 268
    root.geometry('%dx%d' % (W, H))
    root.resizable(False, False)
    root.configure(bg='#f5f6f8')

    BG = '#f5f6f8'
    CARD = '#ffffff'
    FG = '#1f2329'
    SUB = '#6b7280'
    ACCENT = '#2f7cf6'
    OKG = '#16a34a'
    ERR = '#dc2626'

    outer = tk.Frame(root, bg=BG, padx=18, pady=16)
    outer.pack(fill='both', expand=True)

    header_var = tk.StringVar(value='正在解压 · %s' % mode_titles.get(mode, '解压'))
    tk.Label(outer, textvariable=header_var, font=('Microsoft YaHei UI', 12, 'bold'),
             bg=BG, fg=FG, anchor='w').pack(fill='x')

    sub_var = tk.StringVar(value='准备解压 %d 个压缩包…' % len(plans))
    tk.Label(outer, textvariable=sub_var, font=('Microsoft YaHei UI', 10),
             bg=BG, fg=SUB, anchor='w').pack(fill='x', pady=(8, 6))

    cv = tk.Canvas(outer, width=W - 36, height=12, bg='#e5e9f2', highlightthickness=0, bd=0)
    cv.pack(fill='x')
    bar = cv.create_rectangle(0, 0, 0, 12, fill=ACCENT, width=0)

    stats_var = tk.StringVar(value='0%')
    tk.Label(outer, textvariable=stats_var, font=('Microsoft YaHei UI', 9),
             bg=BG, fg=SUB, anchor='w').pack(fill='x', pady=(6, 4))

    dest_var = tk.StringVar(value='目标：' + plans[0]['dst'])
    tk.Label(outer, textvariable=dest_var, font=('Microsoft YaHei UI', 9),
             bg=BG, fg=SUB, anchor='w').pack(fill='x')

    btn_row = tk.Frame(outer, bg=BG)
    btn_row.pack(fill='x', side='bottom')

    state = {
        'cancel_ev': threading.Event(), 'procs': set(), 'lock': threading.Lock(),
        'done': 0, 'total': 1, 'frac': 0.0, 'speed': 0.0,
        'idx': 0, 'cur_name': '', 'finished': False, 'results': [],
        'ui_calls': queue.Queue(), 'last_dst': plans[0]['dst'],
        'auto_close_at': None,
    }

    uiq = state['ui_calls']

    def call_ui(fn):
        ev = threading.Event()
        box = {'v': None}
        def wrap():
            try:
                box['v'] = fn()
            except Exception:
                box['v'] = None
            finally:
                ev.set()
        uiq.put(wrap)
        while not ev.wait(0.1):
            try:
                alive = bool(root.winfo_exists()) and not state.get('destroyed')
            except Exception:
                alive = False
            if not alive:
                break
        return box['v']

    def pump_ui():
        try:
            while True:
                job = uiq.get_nowait()
                job()
        except queue.Empty:
            pass
        if not state.get('destroyed'):
            root.after(50, pump_ui)

    def destroy_win():
        state['destroyed'] = True
        try:
            root.destroy()
        except Exception:
            pass

    def on_cancel():
        state['cancel_ev'].set()
        with state['lock']:
            procs = list(state['procs'])
        for p in procs:
            try:
                G['_sa_kill_quiet'](p)
            except Exception:
                pass
        try:
            cancel_btn.config(text='正在取消…', state='disabled')
        except Exception:
            pass

    def open_dst():
        d = state.get('last_dst') or (plans[0]['dst'] if plans else '')
        # For shared parent dirs open parent; still valid directory
        try:
            if os.path.isdir(d):
                os.startfile(d)
            else:
                os.startfile(os.path.dirname(d))
        except Exception:
            pass

    cancel_btn = tk.Button(btn_row, text='取消', font=('Microsoft YaHei UI', 10), padx=18, pady=6,
                           cursor='hand2', relief='flat', bg='#e8ebf2', fg=FG,
                           activebackground='#dde2ec', command=on_cancel)
    cancel_btn.pack(side='right')

    def on_close():
        if state['finished']:
            destroy_win()
        else:
            on_cancel()
            destroy_win()

    root.protocol('WM_DELETE_WINDOW', on_close)
    root.bind('<Motion>', lambda e: state.update({'auto_close_at': None}))
    root.attributes('-topmost', True)
    root.deiconify()
    root.lift()
    root.after(1500, lambda: root.attributes('-topmost', False))

    t_start = [time.perf_counter()]
    rate_hist = [[time.perf_counter(), 0]]

    def make_progress_cb(weight_base, weight_span, idx, total):
        def cb(d, t):
            frac = max(0.0, min(1.0, float(d) / max(1.0, float(t))))
            overall = (weight_base + weight_span * frac) / max(1, total)
            now = time.perf_counter()
            state['frac'] = overall
            state['done'] = d
            state['total'] = max(1, t)
            state['idx'] = idx
            dt = now - t_start[0]
            if dt > 0.2:
                state['speed'] = (weight_base * max(1, t) + d) / max(0.001, dt)
        return cb

    def worker():
        weights = []
        for p in plans:
            e = p.get('entries') or []
            w = sum(int(x.get('size', 0) or 0) for x in e if not x.get('dir'))
            weights.append(max(1, w))
        tot_w = sum(weights)
        weight_base = 0

        for idx, p in enumerate(plans):
            if state['cancel_ev'].is_set():
                break
            src = p['src']
            kind = p['kind'] or G['archive_kind'](src) or ''
            pw = p['pw']
            dst = p['dst']
            policy_cur = policy

            attempt = 0
            while True:
                state['cur_name'] = os.path.basename(src)
                state['frac'] = (weight_base / max(1, tot_w))
                cb = make_progress_cb(weight_base, weights[idx], idx, tot_w)

                ok, cancelled, wrong_pw, out_b, err = _extract_once(G, src, kind, dst, policy_cur, pw, state, cb)

                if ok:
                    state['results'].append({'src': src, 'dst': dst, 'ok': True, 'out': out_b})
                    state['last_dst'] = dst
                    break
                if cancelled or state['cancel_ev'].is_set():
                    state['results'].append({'src': src, 'dst': dst, 'ok': False, 'cancelled': True})
                    state['cancel_ev'].set()
                    break

                attempt += 1
                if wrong_pw and attempt < 4 and not state['cancel_ev'].is_set():
                    note = '密码错误，请重新输入' if attempt > 1 else '密码错误或解压受密码保护'
                    new_pw = call_ui(lambda s=src, n=note: _modal_password(root, os.path.basename(s), n))
                    if new_pw is None or new_pw == '':
                        state['results'].append({'src': src, 'dst': dst, 'ok': False, 'error': '密码未提供或错误'})
                        break
                    pw = new_pw
                    p['pw'] = pw
                    if mode == 'smart':
                        ent2 = _list_entries(G, src, kind, pw)
                        dst2, ded2 = compute_target(mode, src, ent2, dialog_dest, len(plans))
                        p['dst'] = dst2
                        p['ded'] = ded2
                        dst = dst2
                        state['last_dst'] = dst
                    continue

                state['results'].append({'src': src, 'dst': dst, 'ok': False, 'error': err or '解压失败'})
                break

            weight_base += weights[idx]
            state['frac'] = (weight_base / max(1, tot_w))

        state['finished'] = True

    th = threading.Thread(target=worker, daemon=True, name='lp-shell-extract-worker')
    th.start()
    root.after(50, pump_ui)

    def fmt_speed(b):
        b = max(0.0, float(b or 0))
        if b > 1024 * 1024:
            return '%.1f MB/s' % (b / (1024 * 1024))
        if b > 1024:
            return '%.0f KB/s' % (b / 1024)
        return '%.0f B/s' % b

    t_start[0] = time.perf_counter()
    done_bytes_acc = [0]

    def tick():
        if state.get('destroyed'):
            return
        frac = max(0.0, min(1.0, state['frac']))
        if state['finished']:
            frac = 1.0 if all(r.get('ok') for r in state['results']) and state['results'] else frac
        try:
            cv.coords(bar, 0, 0, (W - 36) * frac, 12)
        except Exception:
            pass

        if not state['finished']:
            cur_idx = min(len(plans), state['idx'] + 1)
            sub_var.set('正在解压（%d/%d）：%s' % (cur_idx, len(plans), state['cur_name'] or os.path.basename(plans[0]['src'])))
            pct = int(frac * 100)
            stats_var.set('%d%%   ·   %s   ·   已处理 %s' % (pct, fmt_speed(state['speed']), human_short(state['done'])))
            dst_now = ''
            if 0 <= state['idx'] < len(plans):
                dst_now = plans[state['idx']]['dst']
            dest_var.set('目标：' + _shorten_mid(dst_now, 58))
            root.after(80, tick)
            return

        # Finished
        results = state['results']
        n_ok = sum(1 for r in results if r.get('ok'))
        n_fail = sum(1 for r in results if not r.get('ok') and not r.get('cancelled'))
        cancelled = state['cancel_ev'].is_set() and n_ok == 0

        cancel_btn.destroy()
        b_open = tk.Button(btn_row, text='打开文件夹', font=('Microsoft YaHei UI', 10), padx=16, pady=6,
                           cursor='hand2', relief='flat', bg='#e8ebf2', fg=FG, command=open_dst)
        b_open.pack(side='right', padx=(0, 8))
        b_close = tk.Button(btn_row, text='关闭', font=('Microsoft YaHei UI', 10), padx=18, pady=6,
                            cursor='hand2', relief='flat', bg=ACCENT, fg='#ffffff', command=destroy_win)
        b_close.pack(side='right')

        if n_fail == 0 and not state['cancel_ev'].is_set():
            cv.itemconfig(bar, fill=OKG)
            header_var.set('解压完成')
            sub_var.set('已解压 %d 个压缩包（%s）。' % (n_ok, mode_titles.get(mode, '解压')))
            stats_var.set('同名文件已按「%s」规则处理' % {'rename': '自动重命名保留', 'skip': '跳过', 'overwrite': '覆盖'}.get(policy, policy))
            if state['results']:
                dest_var.set('保存位置：' + _shorten_mid(results[-1].get('dst', ''), 56))
            state['auto_close_at'] = time.time() + 8.0
            auto_tick()
        elif cancelled:
            cv.itemconfig(bar, fill='#9ca3af')
            header_var.set('已取消')
            sub_var.set('操作已取消（已完成 %d 个）。' % n_ok)
            stats_var.set('')
            dest_var.set('')
        else:
            cv.itemconfig(bar, fill=ERR)
            header_var.set('解压未完成' if n_ok == 0 else '部分压缩包解压失败')
            bad = next((r for r in results if not r.get('ok')), None)
            err_txt = (bad.get('error') or '未知错误') if bad else ''
            sub_var.set('成功 %d 个，失败 %d 个' % (n_ok, n_fail))
            stats_var.set('原因：' + _shorten_mid(err_txt, 58))
            dest_var.set('保存位置：' + _shorten_mid(state.get('last_dst', ''), 56))

    def auto_tick():
        if state.get('destroyed') or not state.get('auto_close_at'):
            return
        rem = int(round(state['auto_close_at'] - time.time()))
        if rem <= 0:
            destroy_win()
            return
        b_txt = '自动关闭 %ds' % rem
        # Update close button label to show countdown without extra widgets
        for w in btn_row.winfo_children():
            if isinstance(w, tk.Button) and w.cget('bg') == ACCENT:
                try:
                    w.config(text='关闭（%d）' % rem)
                except Exception:
                    pass
        root.after(1000, auto_tick)

    root.after(80, tick)
    root.mainloop()
    # Close libarchive pooled workers cleanly on exit
    try:
        close_pool = G.get('_sa_pool_close_all')
        if close_pool:
            close_pool()
    except Exception:
        pass
    return 0


def _human_short(b):
    b = max(0, float(b or 0))
    if b >= 1024 * 1024 * 1024:
        return '%.2f GB' % (b / (1024 ** 3))
    if b >= 1024 * 1024:
        return '%.1f MB' % (b / (1024 ** 2))
    if b >= 1024:
        return '%.1f KB' % (b / 1024)
    return '%d B' % int(b)


human_short = _human_short


def _shorten_mid(s, limit=58):
    s = str(s or '')
    if len(s) <= limit:
        return s
    half = (limit - 3) // 2
    return s[:half] + '...' + s[-(limit - 3 - half):]
