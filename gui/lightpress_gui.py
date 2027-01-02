#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""轻压 LightPress —— lightpress GPU 分支的图形界面（浅灰毛玻璃定版设计）。

  python lightpress_gui.py              打开窗口
  python lightpress_gui.py --selftest   无窗口自检（查找引擎并跑真实归档）

驱动原生引擎 zfuse-core.exe（.zpg / .zp 归档，五个等级）与 zfuse-pack.exe（.pak 仅打包）；
引擎二进制文件名与接口参数为兼容性契约保留，产品名为 LightPress。
口令只通过环境变量传给原生引擎子进程。设置与历史记录保存在 %APPDATA%/LightPress/。
界面按 1785x1034 设计稿坐标绘制，按窗口大小等比缩放。
"""
import os, sys, time, math, json, glob, shutil, tempfile, subprocess, threading, queue, random, ctypes, struct
# --------------------------------------------------------------------------- ZIP/7z worker 极速通道
# 以下函数仅依赖标准库与系统 archiveint.dll，置于 tkinter / PIL 导入之前；
# worker 子进程在 import 图像库与 GUI 框架之前即开始干活，且常驻复用。
_LA_DLL = None
_SA_IFREG = 0o100000

_SA_IFDIR = 0o040000

_SA_OK = 0

_SA_EOF = 1

_SA_WARN = -20

_SA_RESERVED = ({'CON', 'PRN', 'AUX', 'NUL', 'CONIN$', 'CONOUT$'}
                | {'COM%d' % i for i in range(1, 10)}
                | {'LPT%d' % i for i in range(1, 10)})

_SA_WIN_FORBIDDEN = set('<>:"|?*')


def _sa_path_size(p):
    total = 0
    if os.path.isdir(p):
        for r, _, fs in os.walk(p):
            for f in fs:
                try:
                    total += os.path.getsize(os.path.join(r, f))
                except OSError:
                    pass
    else:
        try:
            total = os.path.getsize(p)
        except OSError:
            total = 0
    return total

def _sysarchive_worker_main():
    """Resident worker loop: handles multiple requests over fd 0/1 until stdin EOF or 'shutdown'."""
    while True:
        try:
            hdr = _w_read_exact(0, 4)
        except Exception:
            return 0
        n = struct.unpack('>I', hdr)[0]
        if n <= 0 or n > 64 * 1024 * 1024:
            return 2
        try:
            req = json.loads(_w_read_exact(0, n).decode('utf-8'))
        except Exception:
            return 2
        op = req.get('op')
        if op == 'ping':
            _w_send({'t': 'pong'})
            continue
        if op == 'shutdown':
            return 0
        try:
            la = _get_la()
            if op == 'list':
                _worker_list(la, req)
            elif op == 'compress':
                _worker_compress(la, req)
            elif op == 'extract':
                _worker_extract(la, req)
            else:
                _w_send({'t': 'done', 'ok': False, 'rc': -99, 'error': 'unknown op'})
        except Exception as ex:
            try:
                _w_send({'t': 'done', 'kind': 'extract' if op == 'extract' else 'compress',
                         'ok': False, 'rc': -88, 'error': str(ex)[:200]})
            except Exception:
                return 2
    return 0

def _win_lp(p):
    """Windows extended-length path so >260 char paths work with Python file APIs."""
    if sys.platform != 'win32':
        return p
    p = os.path.abspath(p)
    if p.startswith('\\\\?\\'):
        return p
    if p.startswith('\\\\'):
        return '\\\\?\\UNC\\' + p[2:]
    return '\\\\?\\' + p

def _safe_entry_parts(name):
    """Return clean relative path segment list, None to skip, or raise ValueError if unsafe.
    Accepts harmless '.' segments (e.g. ./foo.txt produced by tar/bsdtar) by ignoring them.
    """
    if not isinstance(name, str) or not name or len(name) > 60000:
        raise ValueError('bad length or type')
    for ch in name:
        o = ord(ch)
        if o < 32 or o == 127 or ch in _SA_WIN_FORBIDDEN:
            raise ValueError('forbidden char')
        if 0xD800 <= o <= 0xDFFF:
            raise ValueError('lone surrogate')
    if name[0] in ('/', '\\'):
        raise ValueError('absolute path')
    parts = []
    for seg in name.replace('\\', '/').split('/'):
        if seg in ('', '.'):
            continue
        if seg == '..' or seg[-1] in ('.', ' '):
            raise ValueError('unsafe segment')
        if seg.split('.')[0].upper() in _SA_RESERVED:
            raise ValueError('reserved device name')
        parts.append(seg)
    return parts or None

def _is_reparse(p):
    try:
        st = os.lstat(_win_lp(p))
        if sys.platform != 'win32':
            import stat as _stat_mod
            return _stat_mod.S_ISLNK(st.st_mode)
        return bool(getattr(st, 'st_file_attributes', 0) & 0x400)
    except OSError:
        return False

def _unique_path_plain(p):
    base, ext = os.path.splitext(p)
    i = 1
    while True:
        cand = '%s (%d)%s' % (base, i, ext)
        if not os.path.exists(_win_lp(cand)):
            return cand
        i += 1
        if i > 100000:
            raise ValueError('too many conflicts')

def _prepare_dir_safe(out_root_abs, rel_parts):
    """Create parent directories for rel_parts inside out_root_abs, rejecting reparse points."""
    cur = out_root_abs
    for seg in rel_parts:
        cur = os.path.join(cur, seg)
        lp = _win_lp(cur)
        if os.path.lexists(lp):
            if _is_reparse(cur):
                raise ValueError('reparse point in parent path')
            if not os.path.isdir(lp):
                os.unlink(lp)
        else:
            os.mkdir(lp)
    return cur

def _display_clean(name):
    """Make a string safe for Tk display and JSON transport (no lone surrogates)."""
    if not isinstance(name, str):
        return ''
    return ''.join(ch for ch in name if not (0xD800 <= ord(ch) <= 0xDFFF))

def _get_la():
    global _LA_DLL
    if _LA_DLL is not None:
        return _LA_DLL
    import ctypes
    import ctypes.util
    is_win = (sys.platform == 'win32')
    la = None
    if is_win:
        la = ctypes.CDLL(os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32', 'archiveint.dll'))
    else:
        names = []
        if sys.platform == 'darwin':
            names += ['libarchive.2.dylib', 'libarchive.dylib', '/usr/lib/libarchive.2.dylib']
        else:
            names += ['libarchive.so.13', 'libarchive.so.12', 'libarchive.so']
            try:
                found = ctypes.util.find_library('archive')
                if found:
                    names.append(found)
            except Exception:
                pass
        for nm in names:
            try:
                la = ctypes.CDLL(nm)
                break
            except OSError:
                continue
        if la is None:
            raise RuntimeError('System libarchive library not found (install libarchive on this system)')
    cvp, ci, csz, ci64 = ctypes.c_void_p, ctypes.c_int, ctypes.c_size_t, ctypes.c_int64
    cb = ctypes.c_char_p
    cw = ctypes.c_wchar_p if is_win else ctypes.c_char_p
    # Suffix for string arguments/returns: _w on Windows (UTF-16), plain UTF-8 char* on POSIX
    sfx = '_w' if is_win else ''
    path_arg = cw if is_win else cb

    def P(name, rest, args, optional=False):
        f = getattr(la, name, None)
        if f is None:
            if optional:
                return None
            raise AttributeError('libarchive symbol missing: ' + name)
        f.restype = rest
        f.argtypes = args
        return f

    ns = {}
    ns['version'] = P('archive_version_string', cb, [])
    ns['r_new'] = P('archive_read_new', cvp, [])
    ns['r_free'] = P('archive_read_free', ci, [cvp])
    ns['r_zip'] = P('archive_read_support_format_zip', ci, [cvp])
    ns['r_7z'] = P('archive_read_support_format_7zip', ci, [cvp])
    ns['r_filter_all'] = P('archive_read_support_filter_all', ci, [cvp])
    ns['r_open'] = P('archive_read_open_filename' + sfx, ci, [cvp, path_arg, csz])
    ns['r_next'] = P('archive_read_next_header', ci, [cvp, ctypes.POINTER(cvp)])
    ns['r_data'] = P('archive_read_data', ci64, [cvp, cvp, csz])
    ns['r_data_skip'] = P('archive_read_data_skip', ci, [cvp])
    ns['r_add_pw'] = P('archive_read_add_passphrase', ci, [cvp, cb])
    ns['r_err'] = P('archive_error_string', cb, [cvp])
    ns['r_has_enc'] = P('archive_read_has_encrypted_entries', ci, [cvp])

    ns['w_new'] = P('archive_write_new', cvp, [])
    ns['w_free'] = P('archive_write_free', ci, [cvp])
    ns['w_zip'] = P('archive_write_set_format_zip', ci, [cvp])
    ns['w_7z'] = P('archive_write_set_format_7zip', ci, [cvp])
    ns['w_filter_none'] = P('archive_write_add_filter_none', ci, [cvp])
    ns['w_opt'] = P('archive_write_set_format_option', ci, [cvp, cb, cb, cb])
    ns['w_pw'] = P('archive_write_set_passphrase', ci, [cvp, cb])
    ns['w_open'] = P('archive_write_open_filename' + sfx, ci, [cvp, path_arg])
    ns['w_header'] = P('archive_write_header', ci, [cvp, cvp])
    ns['w_data'] = P('archive_write_data', ci64, [cvp, cvp, csz])
    ns['w_finish'] = P('archive_write_finish_entry', ci, [cvp])
    ns['w_close'] = P('archive_write_close', ci, [cvp])

    ns['e_new'] = P('archive_entry_new', cvp, [])
    ns['e_free'] = P('archive_entry_free', None, [cvp])
    ns['e_path_w'] = P('archive_entry_pathname' + sfx, cw if is_win else cb, [cvp])
    ns['e_cpath_w'] = P('archive_entry_copy_pathname' + sfx, None, [cvp, path_arg])
    ns['e_size'] = P('archive_entry_size', ci64, [cvp])
    ns['e_ssize'] = P('archive_entry_set_size', None, [cvp, ci64])
    ns['e_ftype'] = P('archive_entry_filetype', ctypes.c_uint, [cvp])
    ns['e_sftype'] = P('archive_entry_set_filetype', None, [cvp, ctypes.c_uint])
    ns['e_sperm'] = P('archive_entry_set_perm', None, [cvp, ctypes.c_uint])
    ns['e_smtime'] = P('archive_entry_set_mtime', None, [cvp, ci64, ctypes.c_long])
    ns['e_enc_data'] = P('archive_entry_is_data_encrypted', ci, [cvp])
    ns['e_enc_meta'] = P('archive_entry_is_metadata_encrypted', ci, [cvp])
    ns['e_symlink_w'] = P('archive_entry_symlink' + sfx, cw if is_win else cb, [cvp])
    ns['e_hardlink_w'] = P('archive_entry_hardlink' + sfx, cw if is_win else cb, [cvp])
    _LA_DLL = ns
    return ns


def _la_in(s):
    """Input string for libarchive: wide str on Windows, UTF-8 bytes on POSIX."""
    if sys.platform == 'win32':
        return _win_lp(s)
    return os.fspath(s).encode('utf-8', 'surrogateescape')


def _la_rel(s):
    """Entry pathname for libarchive (never mangles relative separators with _win_lp)."""
    if sys.platform == 'win32':
        return s
    return s.encode('utf-8', 'surrogateescape')


def _la_out(v):
    """Output string from libarchive -> Python str (or None)."""
    if v is None:
        return None
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).decode('utf-8', 'surrogateescape')
    return v

def _w_write_all(fd, data):
    view = memoryview(data)
    while view:
        n = os.write(fd, view)
        view = view[n:]

def _w_read_exact(fd, n):
    chunks = []
    left = n
    while left > 0:
        b = os.read(fd, left)
        if not b:
            raise EOFError('pipe closed')
        chunks.append(b)
        left -= len(b)
    return b''.join(chunks)

def _w_send(msg):
    raw = json.dumps(msg, ensure_ascii=True).encode('ascii')
    _w_write_all(1, struct.pack('>I', len(raw)) + raw)

def _w_err_text(la, a):
    try:
        b = la['r_err'](a) or b''
        return b.decode('utf-8', errors='replace')[:300]
    except Exception:
        return 'archive error'

def _worker_add_pw_candidates(la, a, pw):
    if not pw:
        return
    cands = []
    for enc in ('utf-8', 'mbcs'):
        try:
            b = pw.encode(enc)
        except Exception:
            continue
        if b and b not in cands:
            cands.append(b)
    for b in cands:
        la['r_add_pw'](a, b)

def _smart_zip_names(src):
    """Return list aligned with ZIP central directory (infolist order) of recovered display names.
    For entries without UTF-8 flag, recover raw bytes from cp437 and sniff UTF-8 -> GBK -> CP437.
    None entries mean skip in listing but preserve index alignment with libarchive order.
    Returns None if zipfile cannot open central directory (caller falls back to libarchive names).
    """
    import zipfile as _zf_sa
    try:
        out = []
        with _zf_sa.ZipFile(_win_lp(src), 'r') as zf:
            for info in zf.infolist():
                if info.flag_bits & 0x800:
                    disp = info.filename
                else:
                    try:
                        raw = info.orig_filename.encode('cp437')
                    except UnicodeEncodeError:
                        out.append(None)
                        continue
                    if all(b < 0x80 for b in raw):
                        disp = raw.decode('ascii')
                    else:
                        disp = None
                        for enc in ('utf-8', 'gbk'):
                            try:
                                cand = raw.decode(enc, errors='strict')
                                disp = cand
                                break
                            except UnicodeDecodeError:
                                continue
                        if disp is None:
                            try:
                                disp = raw.decode('cp437')
                            except Exception:
                                out.append(None)
                                continue
                # sanitize for display & matching: keep clean posix path without trailing slash
                clean = (disp or '').replace('\\', '/')
                parts = []
                bad = False
                for seg in clean.split('/'):
                    if seg in ('', '.'):
                        continue
                    try:
                        _safe_entry_parts(seg)
                    except ValueError:
                        # Keep raw display string if it has special chars for listing visibility,
                        # extraction still runs strict path safety on full path.
                        pass
                    parts.append(seg)
                norm = '/'.join(parts)
                if clean.startswith('/'):
                    # Preserve leading slash for strict rejection by _safe_entry_parts on extraction
                    norm = '/' + norm
                out.append(norm if norm else None)
        return out
    except Exception:
        return None


def _worker_list(la, req):
    kind = req['kind']
    src = req['src']
    pw = req.get('pw', '')
    a = la['r_new']()
    if not a:
        _w_send({'t': 'list_done', 'ok': False, 'need_pw': True})
        return
    smart_names = _smart_zip_names(src) if kind == 'zip' else None
    try:
        la['r_filter_all'](a)
        if kind == 'zip':
            la['r_zip'](a)
        else:
            la['r_7z'](a)
        _worker_add_pw_candidates(la, a, pw)
        rc = la['r_open'](a, _la_in(src), 10240)
        if rc != _SA_OK:
            _w_send({'t': 'list_done', 'ok': False, 'need_pw': True})
            return
        out = []
        any_enc = False
        chunk = []
        ep = ctypes.c_void_p()
        pw_failed = False
        l_idx = 0
        while True:
            rc = la['r_next'](a, ctypes.byref(ep))
            if rc == _SA_EOF:
                break
            if rc < _SA_OK and rc != _SA_WARN:
                err = (_w_err_text(la, a) or '').lower()
                pw_failed = ('passphrase' in err or 'password' in err or 'encrypt' in err)
                _w_send({'t': 'list_done', 'ok': False, 'need_pw': True, 'err': err[:120]})
                return
            raw_name = _la_out(la['e_path_w'](ep))
            if smart_names is not None and l_idx < len(smart_names):
                sn = smart_names[l_idx]
                raw_name = sn if sn is not None else ''
            l_idx += 1
            ft = la['e_ftype'](ep)
            sz = int(la['e_size'](ep) or 0)
            enc_d = la['e_enc_data'](ep)
            enc_m = la['e_enc_meta'](ep)
            if enc_d or enc_m:
                any_enc = True
            is_d = (ft == _SA_IFDIR) or (raw_name or '').replace('\\', '/').endswith('/')
            clean_full = (raw_name or '').replace('\\', '/')
            if is_d:
                clean = _display_clean(clean_full.rstrip('/'))
            else:
                clean = _display_clean(clean_full)
            if clean:
                chunk.append({'dir': bool(is_d), 'size': 0 if is_d else max(0, sz),
                              'name': clean, 'raw_name': clean_full.rstrip('/') if is_d else clean_full})
                if len(chunk) >= 500:
                    _w_send({'t': 'list_chunk', 'chunk': chunk})
                    chunk = []
            # Drain data of non-dir unencrypted entry so corruption & password are verified!
            # For listing speed, skip full data read (CRC check happens on extraction).
            if not is_d and not enc_d and not enc_m:
                la['r_data_skip'](a)
        if chunk:
            _w_send({'t': 'list_chunk', 'chunk': chunk})
            chunk = []
        has_enc_entries = la['r_has_enc'](a)
        if has_enc_entries == 1:
            any_enc = True
        _w_send({'t': 'list_done', 'ok': True, 'encrypted': bool(any_enc)})
    except Exception as ex:
        _w_send({'t': 'list_done', 'ok': False, 'need_pw': False, 'err': str(ex)[:200]})
    finally:
        la['r_free'](a)

def _worker_compress(la, req):
    fmt = req['target_fmt']
    src, dst, pw = req['src'], req['dst'], req.get('pw', '')
    level = str(req.get('level', '5'))
    clevel = {'1': '1', '2': '3', '3': '5', '4': '7', '5': '9'}.get(level, '5')
    tmp_out = req['tmp_out']
    t_start = time.perf_counter()
    orig_total = max(0, int(req.get('orig', 0)))
    if orig_total <= 0:
        orig_total = max(1, _sa_path_size(src))
    a = la['w_new']()
    ok = False
    rc = -1
    err_msg = ''
    out_size = 0
    try:
        os.makedirs(_win_lp(os.path.dirname(os.path.abspath(tmp_out)) or '.'), exist_ok=True)
        la['w_filter_none'](a)
        if fmt == 'zip':
            la['w_zip'](a)
            la['w_opt'](a, b'zip', b'hdrcharset', b'UTF-8')
            la['w_opt'](a, b'zip', b'compression-level', clevel.encode('ascii'))
            if pw:
                la['w_opt'](a, b'zip', b'encryption', b'traditional')
                la['w_pw'](a, pw.encode('utf-8'))
        else:
            la['w_7z'](a)
            la['w_opt'](a, b'7zip', b'compression', b'lzma2')
            la['w_opt'](a, b'7zip', b'compression-level', clevel.encode('ascii'))

        if os.path.exists(tmp_out):
            os.unlink(_win_lp(tmp_out))
        if la['w_open'](a, _la_in(tmp_out)) != _SA_OK:
            err_msg = 'open output failed'
        else:
            # Enumerate entries
            src_clean = src.rstrip('\\/')
            parent = os.path.dirname(src_clean) or '.'
            item_name = os.path.basename(src_clean) or src
            file_jobs = []
            dirs_jobs = []
            if os.path.isdir(_win_lp(src_clean)):
                root_walk = _win_lp(os.path.abspath(src_clean))
                for r, ds, fs in os.walk(root_walk):
                    keep_ds = []
                    for d in ds:
                        dp = os.path.join(r, d)
                        if not _is_reparse(dp):
                            keep_ds.append(d)
                    ds[:] = keep_ds
                    rel_d = os.path.relpath(r, root_walk).replace(os.sep, '/')
                    drel = item_name if rel_d == '.' else (item_name + '/' + rel_d)
                    try:
                        _safe_entry_parts(drel)
                        dirs_jobs.append((drel, st_mtime_safe(r), True))
                    except ValueError:
                        pass
                    for fn in fs:
                        fp = os.path.join(r, fn)
                        if _is_reparse(fp):
                            continue
                        try:
                            st = os.stat(_win_lp(fp))
                        except OSError:
                            continue
                        rel_in_root = os.path.relpath(os.path.join(r, fn), root_walk).replace(os.sep, '/')
                        rel = item_name + '/' + rel_in_root
                        try:
                            _safe_entry_parts(rel)
                        except ValueError:
                            continue
                        file_jobs.append((rel, fp, st.st_size, st.st_mtime))
            else:
                try:
                    st = os.stat(_win_lp(src_clean))
                except OSError as ex:
                    raise RuntimeError('source not readable: %s' % ex)
                rel = item_name
                try:
                    _safe_entry_parts(rel)
                except ValueError as ex:
                    raise RuntimeError('source name unsupported: %s' % ex)
                file_jobs.append((rel, os.path.abspath(src_clean), st.st_size, st.st_mtime))

            # Emit parent directories first (sorted so parents precede children)
            dirs_jobs = sorted(set((d[0], d[1], d[2]) for d in dirs_jobs), key=lambda x: x[0].count('/'))
            done_bytes = 0
            last_emit = 0.0
            e = la['e_new']()
            failed = False
            try:
                for drel, mtime, _ in dirs_jobs:
                    # Only write directory entry if there are files or it's the root dir
                    la['e_cpath_w'](e, _la_rel(drel))
                    la['e_sftype'](e, _SA_IFDIR)
                    la['e_sperm'](e, 0o755)
                    la['e_smtime'](e, int(mtime), 0)
                    la['e_ssize'](e, 0)
                    hrc = la['w_header'](a, e)
                    if hrc < _SA_OK and hrc != _SA_WARN:
                        failed = True
                        err_msg = 'write dir header failed: ' + drel[:80]
                        break
                    la['w_finish'](a)
                if not failed:
                    for rel, fullp, fsize, mtime in sorted(file_jobs, key=lambda x: x[0]):
                        la['e_cpath_w'](e, _la_rel(rel))
                        la['e_sftype'](e, _SA_IFREG)
                        la['e_sperm'](e, 0o644)
                        la['e_smtime'](e, int(mtime), 0)
                        la['e_ssize'](e, fsize)
                        hrc = la['w_header'](a, e)
                        if hrc < _SA_OK and hrc != _SA_WARN:
                            failed = True
                            err_msg = 'write header failed: ' + rel[:80]
                            break
                        try:
                            rw_buf = ctypes.create_string_buffer(262144)
                            with open(_win_lp(fullp), 'rb') as f:
                                while True:
                                    blen = f.readinto(rw_buf)
                                    if not blen:
                                        break
                                    wn = la['w_data'](a, ctypes.byref(rw_buf), blen)
                                    if wn != blen:
                                        failed = True
                                        err_msg = 'write data short write'
                                        break
                                    done_bytes += blen
                                    now = time.perf_counter()
                                    if now - last_emit >= 0.05:
                                        last_emit = now
                                        _w_send({'t': 'prog', 'done': done_bytes, 'total': max(1, orig_total)})
                        except OSError as ex:
                            failed = True
                            err_msg = 'read source failed: %s' % str(ex)[:120]
                            break
                        la['w_finish'](a)
                        if failed:
                            break
                if not failed:
                    if la['w_close'](a) != _SA_OK:
                        failed = True
                        err_msg = 'close archive failed'
            finally:
                la['e_free'](e)

            if not failed:
                rc = 0
                # Atomic move tmp_out -> dst
                dst_lp = _win_lp(dst)
                try:
                    os.replace(_win_lp(tmp_out), dst_lp)
                    ok = True
                    out_size = os.path.getsize(dst_lp)
                    _w_send({'t': 'prog', 'done': max(1, orig_total), 'total': max(1, orig_total)})
                except OSError as ex:
                    ok = False
                    err_msg = 'replace dst failed: %s' % str(ex)[:120]
                    rc = -2
            else:
                ok = False
    except Exception as ex:
        ok = False
        err_msg = str(ex)[:300]
    finally:
        try:
            la['w_free'](a)
        except Exception:
            pass
    if not ok:
        try:
            if os.path.exists(_win_lp(tmp_out)):
                os.unlink(_win_lp(tmp_out))
        except OSError:
            pass
    _w_send({'t': 'done', 'ok': bool(ok), 'rc': rc if not ok else 0, 'dst': dst,
             'orig': orig_total, 'out': out_size if ok else 0,
             'elapsed': time.perf_counter() - t_start, 'error': err_msg})

def st_mtime_safe(p):
    try:
        return int(os.stat(_win_lp(p)).st_mtime)
    except OSError:
        return int(time.time())

def _safe_target_path(out_root_abs, parts):
    dst = os.path.abspath(os.path.join(out_root_abs, *parts))
    try:
        if os.path.commonpath([dst, out_root_abs]) != out_root_abs:
            raise ValueError('outside output root')
    except ValueError:
        raise ValueError('outside output root')
    return dst

def _worker_extract(la, req):
    kind = req['kind']
    src, out = req['src'], req['dst']
    pw = req.get('pw', '')
    sel = req.get('selection')
    policy = req.get('conflict', 'overwrite')
    keep = req.get('keep_structure', True)
    entries_hint = req.get('entries') or []
    total_hint = int(req.get('sel_size', 0) or 0)
    t_start = time.perf_counter()
    out_root_abs = os.path.abspath(out)
    try:
        os.makedirs(_win_lp(out_root_abs), exist_ok=True)
    except OSError:
        _w_send({'t': 'done', 'kind': 'extract', 'ok': False, 'rc': -1, 'dst': out,
                 'out': 0, 'elapsed': 0.0, 'error': 'cannot create output directory'})
        return

    sel_norm = None
    sel_prefixes = ()
    if sel is not None:
        sel_norm = set()
        prefs = []
        for sname in sel:
            try:
                p = _safe_entry_parts(sname)
                if p:
                    pn = '/'.join(p)
                    sel_norm.add(pn)
                    prefs.append(pn)
            except ValueError:
                continue
        sel_prefixes = tuple(p + '/' for p in prefs)

    a = la['r_new']()
    ok = False
    rc = 0
    err_msg = ''
    skipped_unsafe = 0
    copied_bytes = 0
    expected_total = max(0, total_hint)
    cur_tmp = None
    last_emit = 0.0
    last_disk_check = 0.0
    files_extracted = 0
    local_failed = 0
    last_local_err = ''
    seq_no = 0
    seen_regular = 0
    skipped_policy = 0
    smart_names = _smart_zip_names(src) if kind == 'zip' else None
    try:
        la['r_filter_all'](a)
        if kind == 'zip':
            la['r_zip'](a)
        else:
            la['r_7z'](a)
        _worker_add_pw_candidates(la, a, pw)
        if la['r_open'](a, _la_in(src), 10240) != _SA_OK:
            err_msg = 'open archive failed (wrong password or damaged)'
            _w_send({'t': 'done', 'kind': 'extract', 'ok': False, 'rc': -10, 'dst': out,
                     'out': 0, 'elapsed': time.perf_counter() - t_start, 'error': err_msg})
            la['r_free'](a)
            return
        if expected_total <= 0 and sel is None and entries_hint:
            expected_total = sum(int(e.get('size', 0)) for e in entries_hint if not e.get('dir'))

        ep = ctypes.c_void_p()
        buf = ctypes.create_string_buffer(262144)
        e_idx = 0
        while True:
            rc_h = la['r_next'](a, ctypes.byref(ep))
            if rc_h == _SA_EOF:
                break
            if rc_h < _SA_OK and rc_h != _SA_WARN:
                err_msg = 'header read error: ' + _w_err_text(la, a)
                rc = rc_h if rc_h != 0 else -25
                break

            raw_name = _la_out(la['e_path_w'](ep))
            if smart_names is not None and e_idx < len(smart_names) and smart_names[e_idx] is not None:
                raw_name = smart_names[e_idx]
            e_idx += 1
            ft = la['e_ftype'](ep)
            fsize = max(0, int(la['e_size'](ep) or 0))
            symlink_p = _la_out(la['e_symlink_w'](ep))
            hardlink_p = _la_out(la['e_hardlink_w'](ep))

            if symlink_p or hardlink_p or (ft not in (_SA_IFREG, _SA_IFDIR)):
                skipped_unsafe += 1
                la['r_data_skip'](a)
                err_msg = 'unsupported link/special entry blocked'
                rc = -22
                break

            clean_posix = (raw_name or '').replace('\\', '/')
            is_dir = (ft == _SA_IFDIR) or clean_posix.endswith('/')
            try:
                parts = _safe_entry_parts(clean_posix.rstrip('/') if is_dir else clean_posix)
            except ValueError:
                skipped_unsafe += 1
                la['r_data_skip'](a)
                err_msg = 'unsafe entry path blocked'
                rc = -21
                break
            if parts is None:
                la['r_data_skip'](a)
                continue

            norm_rel = '/'.join(parts)
            if sel_norm is not None:
                matched = (norm_rel in sel_norm) or any(norm_rel.startswith(pref) for pref in sel_prefixes)
                if not matched:
                    la['r_data_skip'](a)
                    continue
            if not is_dir:
                seen_regular += 1
            if expected_total <= 0:
                expected_total += 0 if is_dir else fsize

            if is_dir:
                try:
                    _safe_target_path(out_root_abs, parts)
                    _prepare_dir_safe(out_root_abs, parts)
                except (ValueError, OSError):
                    skipped_unsafe += 1
                    la['r_data_skip'](a)
                    err_msg = 'unsafe directory target blocked'
                    rc = -21
                    break
                la['r_data_skip'](a)
                continue

            target_parts = parts if keep else parts[-1:]
            target_path = _safe_target_path(out_root_abs, target_parts)
            if os.path.lexists(_win_lp(target_path)):
                if policy == 'skip':
                    skipped_policy += 1
                    la['r_data_skip'](a)
                    continue
                if policy == 'rename':
                    target_path = _unique_path_plain(target_path)
            try:
                _prepare_dir_safe(out_root_abs, target_parts[:-1])
            except (ValueError, OSError):
                la['r_data_skip'](a)
                local_failed += 1
                last_local_err = 'cannot create parent directory'
                continue

            target_existed = os.path.lexists(_win_lp(target_path))
            if target_existed and _is_reparse(target_path):
                try:
                    os.unlink(_win_lp(target_path))
                except OSError:
                    pass
                target_existed = False

            seq_no += 1
            if target_existed:
                cur_tmp = os.path.join(os.path.dirname(target_path),
                                       '.lightpress-p-%d-%d.tmp' % (os.getpid(), seq_no))
            else:
                cur_tmp = target_path

            if target_existed and os.path.exists(_win_lp(cur_tmp)):
                try:
                    os.unlink(_win_lp(cur_tmp))
                except OSError:
                    pass

            entry_ok = True
            data_error = False
            entry_written = 0
            try:
                with open(_win_lp(cur_tmp), 'wb') as f:
                    while True:
                        n = la['r_data'](a, buf, len(buf))
                        if n == 0:
                            break
                        if n < 0:
                            entry_ok = False
                            data_error = True
                            rc = int(n) if n != 0 else -20
                            err_msg = 'data/CRC/password error on entry: ' + _w_err_text(la, a)
                            break
                        f.write(buf.raw[:n])
                        entry_written += n
                if entry_ok and fsize and entry_written != fsize:
                    entry_ok = False
                    data_error = True
                    rc = -23
                    err_msg = 'entry size mismatch (truncated data)'
            except OSError as ex:
                entry_ok = False
                last_local_err = str(ex)[:150]

            if entry_ok:
                if target_existed:
                    try:
                        os.replace(_win_lp(cur_tmp), _win_lp(target_path))
                    except OSError as ex:
                        entry_ok = False
                        last_local_err = str(ex)[:150]
                if entry_ok:
                    cur_tmp = None
                    copied_bytes += entry_written
                    files_extracted += 1
                    now = time.perf_counter()
                    if now - last_emit >= 0.04:
                        last_emit = now
                        _w_send({'t': 'prog', 'done': copied_bytes,
                                 'total': max(1, max(expected_total, copied_bytes))})
                    if now - last_disk_check >= 0.5:
                        last_disk_check = now
                        try:
                            free_b = shutil.disk_usage(out_root_abs).free
                            if free_b < 200 * 1024 * 1024:
                                data_error = True
                                rc = -28
                                err_msg = 'insufficient disk space guard triggered'
                        except Exception:
                            pass

            if not entry_ok:
                victim = cur_tmp
                cur_tmp = None
                try:
                    if victim and os.path.exists(_win_lp(victim)):
                        os.unlink(_win_lp(victim))
                except OSError:
                    pass
                if data_error:
                    if rc == 0:
                        rc = -20
                    break
                local_failed += 1
                continue

            if rc != 0 or err_msg:
                if rc == 0:
                    rc = -20
                break

        produced_or_skipped = (files_extracted + skipped_policy) > 0
        cd_non_empty = (len(smart_names) > 0) if (kind == 'zip' and smart_names is not None) else False
        if sel_norm is not None and len(sel_norm) > 0:
            selection_ok = produced_or_skipped
        else:
            selection_ok = (not cd_non_empty) if (seen_regular == 0 and not produced_or_skipped) else produced_or_skipped
        ok = (rc == 0 and not err_msg and skipped_unsafe == 0 and local_failed == 0 and selection_ok)
        if local_failed and not err_msg:
            err_msg = ('%d files failed local write (last: %s)' % (local_failed, last_local_err))[:200]
            rc = -24
        if not ok and rc == 0:
            rc = -20
        if ok:
            _w_send({'t': 'prog', 'done': max(expected_total, copied_bytes),
                     'total': max(1, max(expected_total, copied_bytes))})
    except Exception as ex:
        ok = False
        err_msg = str(ex)[:300]
    finally:
        try:
            if cur_tmp and cur_tmp != target_path and os.path.exists(_win_lp(cur_tmp)):
                os.unlink(_win_lp(cur_tmp))
            elif cur_tmp and cur_tmp == target_path and not ok and os.path.exists(_win_lp(cur_tmp)):
                # cur_tmp is a direct newly-created file that was still open/failed
                os.unlink(_win_lp(cur_tmp))
        except OSError:
            pass
        try:
            la['r_free'](a)
        except Exception:
            pass
    _w_send({'t': 'done', 'kind': 'extract', 'ok': bool(ok), 'rc': 0 if ok else (rc if rc != 0 else -20),
             'dst': out, 'out': copied_bytes if ok else 0, 'elapsed': time.perf_counter() - t_start,
             'error': err_msg, 'skipped_unsafe': skipped_unsafe})


if '--sysarchive-worker' in sys.argv[1:] and __name__ == '__main__':
    raise SystemExit(_sysarchive_worker_main())


import tkinter as tk
from tkinter import filedialog
try:
    from PIL import Image, ImageTk, ImageDraw, ImageFilter
except Exception:  # 没有 Pillow 时退回纯色主题
    Image = None

# --------------------------------------------------------------------------- paths
def base_dir():
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


HERE = base_dir()
# 原生引擎接口文件名保持不变。ZPG L4 / L5 的编码版本可在压缩设置中选择。
CORE_NAME = 'zfuse-core.exe' if sys.platform == 'win32' else 'zfuse-core'
PACK_NAME = 'zfuse-pack.exe' if sys.platform == 'win32' else 'zfuse-pack'
CW = 0x08000000 if sys.platform == 'win32' else 0
APP_VERSION = '1.9.1'


def asset_path(name):
    """定位打包资源（源码模式与 PyInstaller onefile 都可用）。"""
    cands = []
    meipass = getattr(sys, '_MEIPASS', None)
    if meipass:
        cands += [os.path.join(meipass, 'assets', name), os.path.join(meipass, name)]
    cands += [os.path.join(HERE, 'assets', name), os.path.join(HERE, name)]
    for c in cands:
        if os.path.isfile(c):
            return c
    return None


# --------------------------------------------------------------------------- 设计稿常量
# 设计稿窗口 1785 x 1034（2048x1152 画布中的窗口区域），所有坐标以设计稿单位 DU 表示。
DU_W, DU_H = 1785.0, 1034.0
TITLE_H = 80.0
PAD_X = 120.0
CONTENT_TOP = 110.0
CARD_TOP = 467.0
CARD_BOT = 1007.0
LEFT_W = 936.0
RIGHT_X = 1091.0
RIGHT_W = 574.0
ROW_H = 81.5

def _default_font_family():
    if sys.platform == 'win32':
        return 'Microsoft YaHei UI'
    if sys.platform == 'darwin':
        return 'PingFang SC'
    return 'Noto Sans CJK SC'


FONT_FAMILY = _default_font_family()

THEMES = {
    'light': {
        'bg': '#e8ecf2',
        'titlebar': (255, 255, 255, 150),
        'titlebar_line': (208, 212, 219, 255),
        'card': (255, 255, 255, 208),
        'card_line': (255, 255, 255, 235),
        'card_shadow': (28, 40, 66, 42),
        'ink': '#1c1e1f',
        'ink2': '#4d535c',
        'muted': '#8b9099',
        'faint': '#aab0b8',
        'line': '#e2e5ea',
        'line_soft': '#eceef2',
        'accent': '#2f7bf6',
        'accent_d': '#1f6fe0',
        'accent_soft': '#e6efff',
        'green': '#32b660',
        'green_soft': '#e4f6ea',
        'red': '#e5484d',
        'red_soft': '#fdeceb',
        'amber': '#ef9f1c',
        'amber_soft': '#fdf3de',
        'btn_top': '#3b4046',
        'btn_bot': '#1b1c1f',
        'btn_top_hover': '#474d54',
        'btn_bot_hover': '#24262a',
        'btn_ghost': '#ffffff',
        'btn_ghost_line': '#dfe2e8',
        'btn_ghost_hover': '#f3f5f9',
        'seg_track': '#e7eaef',
        'seg_pill': '#ffffff',
        'seg_pill_shadow': (20, 30, 50, 46),
        'seg_ink': '#1c1e1f',
        'seg_muted': '#767c86',
        'field': '#f2f4f8',
        'field_line': '#e1e4ea',
        'field_focus': '#2f7bf6',
        'row_hover': (255, 255, 255, 170),
        'row_line': '#eceef2',
        'ring_track': '#e6e9ee',
        'progress_track': '#e6e9ee',
        'progress_fill': '#3d86ee',
        'pill_blue': '#e6efff',
        'pill_green': '#e4f6ea',
        'dim': (16, 20, 28, 96),
        'popup': '#ffffff',
        'popup_line': '#e6e9ee',
        'shadow': (18, 28, 48, 60),
        'traffic': ('#f46362', '#f4c14b', '#63d33f'),
    },
    'dark': {
        'bg': '#16181d',
        'titlebar': (38, 42, 52, 190),
        'titlebar_line': (58, 63, 74, 255),
        'card': (38, 42, 52, 190),
        'card_line': (70, 76, 90, 220),
        'card_shadow': (0, 0, 0, 90),
        'ink': '#eef0f4',
        'ink2': '#c3c8d1',
        'muted': '#8d94a1',
        'faint': '#6c7381',
        'line': '#343945',
        'line_soft': '#2b2f39',
        'accent': '#4d8ff8',
        'accent_d': '#2f7bf6',
        'accent_soft': '#1f2b40',
        'green': '#3fca6f',
        'green_soft': '#1d3327',
        'red': '#f0585c',
        'red_soft': '#3a2022',
        'amber': '#f0a93a',
        'amber_soft': '#3a2f1a',
        'btn_top': '#4a5160',
        'btn_bot': '#2b303b',
        'btn_top_hover': '#565e6f',
        'btn_bot_hover': '#343a47',
        'btn_ghost': '#2a2e38',
        'btn_ghost_line': '#3c424f',
        'btn_ghost_hover': '#333844',
        'seg_track': '#252932',
        'seg_pill': '#454b59',
        'seg_pill_shadow': (0, 0, 0, 90),
        'seg_ink': '#f2f4f8',
        'seg_muted': '#9aa1ae',
        'field': '#22262f',
        'field_line': '#343a46',
        'field_focus': '#4d8ff8',
        'row_hover': (255, 255, 255, 16),
        'row_line': '#2b2f39',
        'ring_track': '#2c313b',
        'progress_track': '#2c313b',
        'progress_fill': '#4d8ff8',
        'pill_blue': '#1f2b40',
        'pill_green': '#1d3327',
        'dim': (0, 0, 0, 150),
        'popup': '#22262f',
        'popup_line': '#343a46',
        'shadow': (0, 0, 0, 120),
        'traffic': ('#f46362', '#f4c14b', '#63d33f'),
    },
}

# --------------------------------------------------------------------------- 文案
I18N = {
    'app_name': {'zh': '轻压', 'en': 'LightPress'},
    'app_sub': {'zh': 'LightPress', 'en': 'LightPress'},
    'nav_compress': {'zh': '压缩', 'en': 'Compress'},
    'nav_extract': {'zh': '解压', 'en': 'Extract'},
    'nav_history': {'zh': '历史记录', 'en': 'History'},
    'nav_settings': {'zh': '设置', 'en': 'Settings'},

    'drop_title': {'zh': '拖拽文件或文件夹到此处', 'en': 'Drop files or folders here'},
    'drop_sub_a': {'zh': '也可以', 'en': 'or '},
    'drop_sub_link': {'zh': '点击选择文件', 'en': 'click to choose files'},
    'drop_sub_b': {'zh': '，支持 ZPG / ZP / PAK 归档', 'en': ', ZPG / ZP / PAK archives supported'},
    'drop_ready_title': {'zh': '松开鼠标添加文件', 'en': 'Release to add files'},
    'drop_busy': {'zh': '任务进行中，暂时不能添加', 'en': 'A task is running'},

    'file_list': {'zh': '文件列表', 'en': 'File list'},
    'items_badge': {'zh': '{n} 个项目', 'en': '{n} items'},
    'add_file': {'zh': '添加文件', 'en': 'Add files'},
    'add_folder': {'zh': '添加文件夹', 'en': 'Add folder'},
    'clear': {'zh': '清空', 'en': 'Clear'},
    'col_name': {'zh': '名称', 'en': 'Name'},
    'col_size': {'zh': '大小', 'en': 'Size'},
    'footer_items': {'zh': '共 {n} 个项目 · 合计 {size}', 'en': '{n} items · {size} total'},
    'footer_more': {'zh': '添加后可继续拖拽添加', 'en': 'You can keep dropping more'},
    'empty_list': {'zh': '还没有添加文件', 'en': 'No files added yet'},
    'empty_list_sub': {'zh': '把文件拖到上面的区域，或点击「添加文件」', 'en': 'Drop files above, or click Add files'},
    'scanning': {'zh': '正在统计…', 'en': 'Scanning…'},

    'set_title': {'zh': '压缩设置', 'en': 'Compression'},
    'fmt_label': {'zh': '压缩格式', 'en': 'Format'},
    'backend_label': {'zh': '计算后端', 'en': 'Backend'},
    'level_label': {'zh': '压缩等级', 'en': 'Level'},
    'pw_label': {'zh': '加密密码', 'en': 'Password'},
    'pw_ph': {'zh': '设置密码（可选）', 'en': 'Set a password (optional)'},
    'pw_on': {'zh': '已开启加密 · AES-256-CTR', 'en': 'Encryption on · AES-256-CTR'},
    'est_label': {'zh': '预计大小', 'en': 'Estimated size'},
    'est_value': {'zh': '约 {size}', 'en': 'about {size}'},
    'est_note': {'zh': '基于当前文件与 {level} 等级估算', 'en': 'Estimated from current files at {level}'},
    'est_note_fmt': {'zh': '基于当前文件与{level}等级估算 · {fmt}', 'en': 'Estimated at {level} · {fmt}'},
    'est_calc': {'zh': '正在估算…', 'en': 'Estimating…'},
    'est_none': {'zh': '—', 'en': '—'},
    'btn_compress': {'zh': '开始压缩', 'en': 'Compress'},
    'btn_compress_n': {'zh': '开始压缩 {n} 项', 'en': 'Compress {n} items'},

    'fmt_zpg': {'zh': 'ZPG', 'en': 'ZPG'},
    'fmt_zp': {'zh': 'ZP', 'en': 'ZP'},
    'fmt_pak': {'zh': 'PAK', 'en': 'PAK'},
    'fmt_zpg_d': {'zh': 'ZPG 增强格式', 'en': 'ZPG enhanced'},
    'fmt_zp_d': {'zh': 'ZP 原版格式', 'en': 'ZP original'},
    'fmt_pak_d': {'zh': 'PAK 仅打包', 'en': 'PAK store only'},
    'be_gpu': {'zh': 'GPU', 'en': 'GPU'},
    'be_cpu': {'zh': 'CPU', 'en': 'CPU'},
    'be_legacy': {'zh': '兼容', 'en': 'Legacy'},
    'lv1': {'zh': '极速', 'en': 'Fast'},
    'lv2': {'zh': '均衡', 'en': 'Balanced'},
    'lv3': {'zh': '高压缩', 'en': 'High'},
    'lv4': {'zh': '极限', 'en': 'Extreme'},
    'lv5': {'zh': '最优', 'en': 'Optimal'},
    'lv1_d': {'zh': '2 MB 块 · 哈希链 · 四路 Huffman · 最快', 'en': '2 MB blocks · hash chain · 4-way Huffman'},
    'lv2_d': {'zh': '2 MB 块 · BT4 · 区间编码', 'en': '2 MB blocks · BT4 · range coder'},
    'lv3_d': {'zh': '4 MB 块 · 4 MB 窗口', 'en': '4 MB blocks · 4 MB window'},
    'lv4_d': {'zh': '16 MB 块 · 16 MB 窗口 · BWT', 'en': '16 MB blocks · 16 MB window · BWT'},
    'lv5_d': {'zh': '4 MB 块 · 价格驱动最优解析 · BWT', 'en': '4 MB blocks · price-driven optimal parse · BWT'},

    'ex_title': {'zh': '解压设置', 'en': 'Extraction'},
    'ex_meta': {'zh': '{size} · 含 {n} 个文件', 'en': '{size} · {n} files'},
    'ex_open': {'zh': '已打开压缩包 · 可选择部分文件解压', 'en': 'Archive opened · pick files to extract'},
    'ex_change': {'zh': '更换压缩包', 'en': 'Change archive'},
    'ex_size': {'zh': '压缩包大小', 'en': 'Archive size'},
    'ex_content': {'zh': '压缩包内容', 'en': 'Contents'},
    'ex_files_badge': {'zh': '{n} 个文件', 'en': '{n} files'},
    'ex_select_all': {'zh': '全选', 'en': 'Select all'},
    'ex_deselect_all': {'zh': '取消全选', 'en': 'Deselect all'},
    'ex_to': {'zh': '解压到', 'en': 'Extract to'},
    'ex_choose': {'zh': '选择', 'en': 'Choose'},
    'ex_open_after': {'zh': '解压后打开所在文件夹', 'en': 'Open folder after extraction'},
    'ex_keep': {'zh': '保留目录结构', 'en': 'Keep folder structure'},
    'ex_conflict': {'zh': '文件冲突时', 'en': 'On conflict'},
    'ex_overwrite': {'zh': '覆盖', 'en': 'Overwrite'},
    'ex_skip': {'zh': '跳过', 'en': 'Skip'},
    'ex_rename': {'zh': '重命名', 'en': 'Rename'},
    'ex_est': {'zh': '预计解压后大小', 'en': 'Estimated extracted size'},
    'ex_est_note': {'zh': '基于已选 {n} 项文件估算', 'en': 'Based on {n} selected items'},
    'ex_btn': {'zh': '开始解压', 'en': 'Extract'},
    'ex_footer_sel': {'zh': '已选 {n} 项 · 合计 {size}', 'en': '{n} selected · {size}'},
    'ex_footer_unsel': {'zh': '未选文件不会被解压', 'en': 'Unselected files are skipped'},
    'ex_none': {'zh': '还没有打开压缩包', 'en': 'No archive opened'},
    'ex_none_sub': {'zh': '拖入 .zpg / .zp / .pak 归档，或点击选择', 'en': 'Drop a .zpg / .zp / .pak archive, or click to choose'},
    'ex_loading': {'zh': '正在读取压缩包…', 'en': 'Reading archive…'},
    'ex_not_archive': {'zh': '这不是 lightpress 归档', 'en': 'Not a lightpress archive'},
    'ex_encrypted': {'zh': '加密', 'en': 'Encrypted'},

    'pg_title_c': {'zh': '正在压缩', 'en': 'Compressing'},
    'pg_title_d': {'zh': '正在解压', 'en': 'Extracting'},
    'pg_to': {'zh': '正在压缩到 {dir}', 'en': 'Compressing to {dir}'},
    'pg_to_d': {'zh': '正在解压到 {dir}', 'en': 'Extracting to {dir}'},
    'pg_status_c': {'zh': '正在压缩…', 'en': 'Compressing…'},
    'pg_status_d': {'zh': '正在解压…', 'en': 'Extracting…'},
    'pg_status_pause': {'zh': '已暂停', 'en': 'Paused'},
    'pg_status_done': {'zh': '已完成', 'en': 'Done'},
    'pg_status_cancel': {'zh': '正在取消…', 'en': 'Cancelling…'},
    'pg_speed': {'zh': '压缩速度', 'en': 'Speed'},
    'pg_eta': {'zh': '剩余时间', 'en': 'Time left'},
    'pg_done': {'zh': '已处理', 'en': 'Processed'},
    'pg_eta_about': {'zh': '约 {t}', 'en': 'about {t}'},
    'pg_eta_none': {'zh': '—', 'en': '—'},
    'pg_footer_items': {'zh': '共 {n} 个项目 · 合计 {size}', 'en': '{n} items · {size} total'},
    'pg_footer_mode': {'zh': '{level} 等级 · {fmt} 格式', 'en': '{level} · {fmt}'},
    'pg_queue': {'zh': '任务队列', 'en': 'Task queue'},
    'pg_tasks': {'zh': '{n} 个任务', 'en': '{n} tasks'},
    'q_waiting': {'zh': '等待中', 'en': 'Waiting'},
    'q_running': {'zh': '进行中', 'en': 'Running'},
    'q_done': {'zh': '已完成', 'en': 'Done'},
    'q_failed': {'zh': '失败', 'en': 'Failed'},
    'q_cancelled': {'zh': '已取消', 'en': 'Cancelled'},
    'btn_pause': {'zh': '暂停', 'en': 'Pause'},
    'btn_resume': {'zh': '继续', 'en': 'Resume'},
    'btn_cancel': {'zh': '取消', 'en': 'Cancel'},
    'btn_background': {'zh': '后台运行', 'en': 'Run in background'},
    'btn_restore': {'zh': '显示主窗口', 'en': 'Show window'},
    'btn_back': {'zh': '返回', 'en': 'Back'},

    'h_month_c': {'zh': '本月压缩', 'en': 'Compressions this month'},
    'h_month_d': {'zh': '本月解压', 'en': 'Extractions this month'},
    'h_saved': {'zh': '共节省空间', 'en': 'Space saved'},
    'h_vs': {'zh': '较上月 {p}', 'en': 'vs last month {p}'},
    'h_saved_note': {'zh': '累计估算 · 基于压缩记录', 'en': 'Cumulative estimate from records'},
    'h_search': {'zh': '搜索文件名…', 'en': 'Search file names…'},
    'h_all': {'zh': '全部', 'en': 'All'},
    'h_compress': {'zh': '压缩', 'en': 'Compress'},
    'h_extract': {'zh': '解压', 'en': 'Extract'},
    'h_records': {'zh': '共 {n} 条记录', 'en': '{n} records'},
    'th_name': {'zh': '文件名', 'en': 'File name'},
    'th_type': {'zh': '类型', 'en': 'Type'},
    'th_orig': {'zh': '原始大小', 'en': 'Original'},
    'th_result': {'zh': '结果大小', 'en': 'Result'},
    'th_time': {'zh': '时间', 'en': 'Time'},
    'th_status': {'zh': '状态', 'en': 'Status'},
    'th_action': {'zh': '操作', 'en': 'Action'},
    'h_dir_missing': {'zh': '该文件夹已不存在（可能已被移动或删除）',
                      'en': 'Folder no longer exists (it may have been moved or deleted)'},
    'h_saved_to': {'zh': '保存至 {dir}', 'en': 'Saved to {dir}'},
    'h_clear': {'zh': '清空历史', 'en': 'Clear history'},
    'h_page': {'zh': '显示 {a}-{b}，共 {n} 条', 'en': 'Showing {a}-{b} of {n}'},
    'h_empty': {'zh': '还没有历史记录', 'en': 'No history yet'},
    'h_today': {'zh': '今天', 'en': 'Today'},
    'h_yesterday': {'zh': '昨天', 'en': 'Yesterday'},
    'h_status_done': {'zh': '已完成', 'en': 'Done'},
    'h_status_failed': {'zh': '失败', 'en': 'Failed'},

    's_general': {'zh': '通用', 'en': 'General'},
    's_compress': {'zh': '压缩', 'en': 'Compression'},
    's_extract': {'zh': '解压', 'en': 'Extraction'},
    's_appearance': {'zh': '外观', 'en': 'Appearance'},
    's_about': {'zh': '关于', 'en': 'About'},
    'g_title': {'zh': '通用设置', 'en': 'General settings'},
    'g_sub': {'zh': '控制应用的启动方式与常用行为', 'en': 'Control startup and common behaviour'},
    'g_autostart': {'zh': '开机自启', 'en': 'Start at login'},
    'g_autostart_sub': {'zh': '登录系统时自动启动轻压', 'en': 'Launch LightPress when you sign in'},
    'g_ctx': {'zh': '右键菜单集成', 'en': 'Context menu'},
    'g_ctx_sub': {'zh': '在文件右键菜单中显示压缩与解压', 'en': 'Show Compress / Extract in the file context menu'},
    'g_open_after': {'zh': '完成后打开文件夹', 'en': 'Open folder when done'},
    'g_open_after_sub': {'zh': '压缩或解压完成后自动打开保存文件夹', 'en': 'Open the output folder after a task finishes'},
    'co_out_label': {'zh': '输出位置', 'en': 'Output location'},
    'co_out_default': {'zh': '与源文件相同', 'en': 'Same folder as source'},
    'co_out_browse': {'zh': '修改…', 'en': 'Change…'},
    'co_out_reset': {'zh': '恢复默认', 'en': 'Reset'},
    'g_def_fmt': {'zh': '默认压缩格式', 'en': 'Default format'},
    'g_def_level': {'zh': '默认压缩等级', 'en': 'Default level'},
    'g_def_dir': {'zh': '默认保存位置', 'en': 'Default save location'},
    'g_change': {'zh': '更改…', 'en': 'Change…'},
    'g_theme': {'zh': '主题', 'en': 'Theme'},
    'theme_light': {'zh': '浅色', 'en': 'Light'},
    'theme_dark': {'zh': '深色', 'en': 'Dark'},
    'theme_system': {'zh': '跟随系统', 'en': 'Follow system'},
    'btn_restore_defaults': {'zh': '恢复默认', 'en': 'Restore defaults'},
    'btn_save': {'zh': '保存', 'en': 'Save'},
    'toast_saved': {'zh': '设置已保存', 'en': 'Settings saved'},
    'toast_copied': {'zh': '已复制', 'en': 'Copied'},

    'c_title': {'zh': '压缩设置', 'en': 'Compression settings'},
    'c_sub': {'zh': '压缩引擎的默认参数', 'en': 'Defaults for the compression engine'},
    'c_backend': {'zh': '默认计算后端', 'en': 'Default backend'},
    'c_threads': {'zh': '线程数', 'en': 'Threads'},
    'c_threads_auto': {'zh': '自动', 'en': 'Auto'},
    'c_engine': {'zh': '引擎模式', 'en': 'Engine mode'},
    'c_engine_core': {'zh': '压缩', 'en': 'Compress'},
    'c_engine_pack': {'zh': '仅打包', 'en': 'Pack only'},
    'c_zpg_v16': {'zh': '兼容 1.6 至 1.8 版 ZPG', 'en': 'Keep ZPG readable by versions 1.6 to 1.8'},
    'c_zpg_v16_sub': {'zh': '仅影响新建的 L4 和 L5 归档。开启后文件可能更大。',
                      'en': 'Applies to new L4 and L5 archives. Files may be larger.'},
    'zpg_current': {'zh': 'ZPG · 需用 1.9 或更新版解压', 'en': 'ZPG · Requires LightPress 1.9+'},
    'zpg_compatible': {'zh': 'ZPG · 兼容 1.6 至 1.8 版', 'en': 'ZPG · Compatible with 1.6 to 1.8'},
    'c_confirm_overwrite': {'zh': '覆盖已有归档前先确认', 'en': 'Ask before overwriting an archive'},

    'e_title': {'zh': '解压设置', 'en': 'Extraction settings'},
    'e_sub': {'zh': '解压的默认行为', 'en': 'Default extraction behaviour'},
    'e_confirm_merge': {'zh': '解压到非空目录前先确认', 'en': 'Ask before extracting into a non-empty folder'},

    'a_title': {'zh': '外观', 'en': 'Appearance'},
    'a_sub': {'zh': '主题与语言', 'en': 'Theme and language'},
    'a_language': {'zh': '语言', 'en': 'Language'},

    'ab_title': {'zh': '关于', 'en': 'About'},
    'ab_sub': {'zh': '版本与引擎信息', 'en': 'Version and engine info'},
    'ab_version': {'zh': '版本', 'en': 'Version'},
    'ab_engine': {'zh': '引擎', 'en': 'Engines'},
    'ab_gpu': {'zh': 'GPU', 'en': 'GPU'},
    'ab_gpu_ok': {'zh': '加速可用', 'en': 'Acceleration available'},
    'ab_gpu_none': {'zh': '加速不可用（使用 CPU）', 'en': 'Acceleration unavailable (using CPU)'},
    'ab_gpu_checking': {'zh': '检测中…', 'en': 'Checking...'},
    'ab_missing': {'zh': '未找到', 'en': 'Not found'},
    'ab_local': {'zh': '本地工具 · 无需登录', 'en': 'Local tool · no account needed'},
    'ab_star_t': {'zh': '喜欢轻压？欢迎到 GitHub 仓库点个 Star', 'en': 'Like LightPress? Give us a Star on GitHub'},
    'ab_star_go': {'zh': '去点 Star', 'en': 'Star on GitHub'},

    'pop_done_title': {'zh': '压缩完成', 'en': 'Compression complete'},
    'pop_done_title_d': {'zh': '解压完成', 'en': 'Extraction complete'},
    'pop_done_sub': {'zh': '已成功生成压缩文件', 'en': 'Archive created successfully'},
    'pop_done_sub_d': {'zh': '文件已解压到目标位置', 'en': 'Files extracted to the destination'},
    'pop_saved': {'zh': '保存在：{dir}', 'en': 'Saved to {dir}'},
    'pop_orig': {'zh': '原始大小', 'en': 'Original'},
    'pop_out': {'zh': '压缩后', 'en': 'Compressed'},
    'pop_out_d': {'zh': '解压后', 'en': 'Extracted'},
    'pop_saved_pct': {'zh': '节省 {p}%', 'en': 'Saved {p}%'},
    'pop_open_folder': {'zh': '打开文件夹', 'en': 'Open folder'},
    'pop_finish': {'zh': '完成', 'en': 'Done'},
    'pop_pw_title': {'zh': '输入密码', 'en': 'Enter password'},
    'pop_pw_sub': {'zh': '该压缩包已加密，请输入密码以继续解压', 'en': 'This archive is encrypted'},
    'pop_pw_ph': {'zh': '请输入密码', 'en': 'Enter password'},
    'pop_pw_hint': {'zh': '提示：密码错误时将无法解压', 'en': 'A wrong password will fail'},
    'pop_cancel': {'zh': '取消', 'en': 'Cancel'},
    'pop_ok': {'zh': '确定', 'en': 'OK'},
    'pop_extract': {'zh': '解压', 'en': 'Extract'},
    'pop_exists_title': {'zh': '文件已存在', 'en': 'File already exists'},
    'pop_exists_sub': {'zh': '目标位置已存在同名文件，您希望如何处理？', 'en': 'A file with the same name already exists'},
    'pop_exists_dest': {'zh': '{dir} / 解压结果', 'en': '{dir} / extracted'},
    'opt_overwrite': {'zh': '覆盖', 'en': 'Overwrite'},
    'opt_overwrite_sub': {'zh': '替换目标位置的现有文件', 'en': 'Replace the existing file'},
    'opt_skip': {'zh': '跳过', 'en': 'Skip'},
    'opt_skip_sub': {'zh': '保留现有文件，不解压此项', 'en': 'Keep the existing file'},
    'opt_rename': {'zh': '重命名', 'en': 'Rename'},
    'opt_rename_sub': {'zh': '为解压文件指定一个新名称', 'en': 'Give the extracted file a new name'},
    'pop_err_title': {'zh': '出错了', 'en': 'Something went wrong'},
    'pop_close': {'zh': '关闭', 'en': 'Close'},
    'pop_confirm_title': {'zh': '请确认', 'en': 'Please confirm'},

    't_folder': {'zh': '文件夹', 'en': 'Folder'},
    't_pdf': {'zh': 'PDF 文档', 'en': 'PDF document'},
    't_image': {'zh': '{ext} 图片', 'en': '{ext} image'},
    't_video': {'zh': '{ext} 视频', 'en': '{ext} video'},
    't_audio': {'zh': '{ext} 音频', 'en': '{ext} audio'},
    't_excel': {'zh': 'Excel 表格', 'en': 'Excel spreadsheet'},
    't_word': {'zh': 'Word 文档', 'en': 'Word document'},
    't_archive': {'zh': '压缩包', 'en': 'Archive'},
    't_text': {'zh': '文本文件', 'en': 'Text file'},
    't_code': {'zh': '源代码', 'en': 'Source code'},
    't_file': {'zh': '文件', 'en': 'File'},

    'err_no_engine': {'zh': '找不到引擎：{name}', 'en': 'Engine not found: {name}'},
    'err_failed': {'zh': '任务失败（退出码 {rc}）', 'en': 'Task failed (exit code {rc})'},
    'err_cancelled': {'zh': '已取消', 'en': 'Cancelled'},
    'err_need_items': {'zh': '请先添加要压缩的文件', 'en': 'Add files to compress first'},
    'err_need_archive': {'zh': '请先打开要解压的压缩包', 'en': 'Open an archive first'},
    'err_need_selection': {'zh': '请至少勾选一个文件', 'en': 'Select at least one file'},
    'err_not_archive': {'zh': '这不是 lightpress 归档（文件头不是 ZPK2/ZPK3/PACK1/PAK2）', 'en': 'Not a lightpress archive'},
    'err_overwrite': {'zh': '目标已存在：{dst}', 'en': 'Destination exists: {dst}'},
    'err_merge': {'zh': '目标目录非空：{dir}', 'en': 'Destination folder is not empty: {dir}'},
    'ask_overwrite': {'zh': '目标已存在：\n{dst}\n\n覆盖它吗？', 'en': '{dst} already exists. Overwrite?'},
    'ask_merge': {'zh': '目标目录非空：\n{dir}\n\n同名文件会被覆盖。继续吗？', 'en': '{dir} is not empty. Continue?'},
    'ask_cancel': {'zh': '任务还在进行，确定要退出吗？', 'en': 'A task is running. Quit anyway?'},
    'ask_clear_history': {'zh': '确定清空全部历史记录吗？', 'en': 'Clear all history records?'},
}

_current_lang = 'zh'


def set_language(lang):
    global _current_lang
    _current_lang = lang if lang in ('en', 'zh') else 'zh'


def tr(key, **kw):
    ent = I18N.get(key, {})
    s = ent.get(_current_lang) or ent.get('zh') or key
    if kw:
        try:
            return s.format(**kw)
        except Exception:
            return s
    return s


# --------------------------------------------------------------------------- 设置与历史
DEFAULT_SETTINGS = {
    'language': 'zh', 'level': '5', 'backend': 'gpu', 'threads': 0, 'engine': 'core',
    'confirm_overwrite': True, 'confirm_merge': True, 'recent': [], 'zpg_v16': False,
    'fmt': 'zpg', 'theme': 'light', 'open_after': False, 'autostart': False,
    'context_menu': False, 'out_dir': '', 'extract_dir': '', 'open_after_extract': False,
    'keep_structure': True, 'conflict': 'overwrite',
    # 广告：用户关闭过一次后永久不再弹（跨启动持久化）
    'ad_disabled': False, '_ad_recent_imgs': [],
    # 19.x 配置迁移标记：老配置里 open_after/open_after_extract 若为 True（旧默认），
    # 首次加载新版本时一次性改为 False（完成弹窗内保留“打开文件夹”按钮），避免任务完成后
    # 自动弹出资源管理器窗口让用户困惑；用户仍可在设置页重新打开该开关。
    '_cfg19_open_after': True,
}


_config_migrated = False


def _config_base_dir():
    if sys.platform == 'win32':
        return os.environ.get('APPDATA') or os.path.expanduser('~')
    if sys.platform == 'darwin':
        return os.path.join(os.path.expanduser('~'), 'Library', 'Application Support')
    return os.environ.get('XDG_CONFIG_HOME') or os.path.join(os.path.expanduser('~'), '.config')


def _migrate_legacy_config():
    """首次访问配置目录时，把旧 zfuse-dc / zfuse 目录中的配置与历史无损复制到新 LightPress 目录（不覆盖已有新文件）。"""
    global _config_migrated
    if _config_migrated:
        return
    _config_migrated = True
    if sys.platform != 'win32':
        return
    base = os.environ.get('APPDATA') or os.path.expanduser('~')
    new_dir = os.path.join(base, 'LightPress')
    for legacy_name in ('zfuse-dc', 'zfuse'):
        legacy_dir = os.path.join(base, legacy_name)
        if not os.path.isdir(legacy_dir) or os.path.normcase(legacy_dir) == os.path.normcase(new_dir):
            continue
        for fn in ('settings.json', 'history.json'):
            src = os.path.join(legacy_dir, fn)
            dst = os.path.join(new_dir, fn)
            try:
                if os.path.isfile(src) and not os.path.exists(dst):
                    os.makedirs(new_dir, exist_ok=True)
                    import shutil as _sh
                    _sh.copy2(src, dst)
            except Exception:
                pass


def settings_path():
    _migrate_legacy_config()
    return os.path.join(_config_base_dir(), 'LightPress', 'settings.json')


def history_path():
    _migrate_legacy_config()
    return os.path.join(_config_base_dir(), 'LightPress', 'history.json')


def load_settings():
    s = dict(DEFAULT_SETTINGS)
    try:
        with open(settings_path(), 'r', encoding='utf-8') as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            if raw.get('backend') in ('gpu', 'cpu', 'legacy'):
                s['backend'] = raw['backend']
            if raw.get('language') in ('en', 'zh'):
                s['language'] = raw['language']
            if str(raw.get('level')) in ('1', '2', '3', '4', '5'):
                s['level'] = str(raw['level'])
            try:
                t = int(raw.get('threads', 0))
                if 0 <= t <= 24:
                    s['threads'] = t
            except Exception:
                pass
            rec = raw.get('recent')
            if isinstance(rec, list):
                s['recent'] = [str(x) for x in rec if isinstance(x, str)][:10]
            if raw.get('engine') in ('core', 'pack'):
                s['engine'] = raw['engine']
            if raw.get('fmt') in ('zpg', 'zp', 'pak', 'zip', '7z'):
                s['fmt'] = raw['fmt']
            if raw.get('theme') in ('light', 'dark', 'system'):
                s['theme'] = raw['theme']
            if raw.get('conflict') in ('overwrite', 'skip', 'rename'):
                s['conflict'] = raw['conflict']
            for k in ('zpg_v16', 'confirm_overwrite', 'confirm_merge', 'open_after', 'autostart',
                      'context_menu', 'open_after_extract', 'keep_structure', 'ad_disabled'):
                s[k] = bool(raw.get(k, DEFAULT_SETTINGS[k]))
            _rec = raw.get('_ad_recent_imgs')
            if isinstance(_rec, list):
                s['_ad_recent_imgs'] = [str(x) for x in _rec][:8]
            for k in ('out_dir', 'extract_dir'):
                v = raw.get(k)
                s[k] = v if isinstance(v, str) else ''
            if not raw.get('_cfg19_open_after'):
                # 老版本配置的一次性迁移：完成弹窗已有“打开文件夹”按钮，
                # 不再自动弹出资源管理器窗口（用户可在设置页重新打开）
                s['open_after'] = False
                s['open_after_extract'] = False
                try:
                    save_settings(s)
                except Exception:
                    pass
    except Exception:
        pass
    if sys.platform == 'win32':
        try:
            import shell_integration
            s['context_menu'] = bool(shell_integration.is_enabled())
        except Exception:
            pass
    return s


def save_settings(s):
    p = settings_path()
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(s, f, ensure_ascii=False, indent=1)
        os.replace(tmp, p)
        return True
    except Exception:
        return False


def load_history():
    try:
        with open(history_path(), 'r', encoding='utf-8') as f:
            raw = json.load(f)
        if isinstance(raw, list):
            out = []
            for e in raw:
                if isinstance(e, dict) and e.get('name'):
                    try:
                        e['orig'] = int(e.get('orig', 0) or 0)
                        e['out'] = int(e.get('out', 0) or 0)
                        e['ts'] = float(e.get('ts', 0) or 0)
                    except (TypeError, ValueError):
                        continue
                    out.append(e)
            return out[:2000]
    except Exception:
        pass
    return []


def save_history(items):
    try:
        p = history_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(items[:2000], f, ensure_ascii=False, indent=1)
        os.replace(tmp, p)
        return True
    except Exception:
        return False


# --------------------------------------------------------------------------- 引擎对接
def find_exe(name):
    """先找 onefile 内嵌的引擎，再找 GUI 同目录；源码模式可用 ZFUSE_BIN。"""
    cands = []
    env = os.environ.get('LIGHTPRESS_BIN') or os.environ.get('ZFUSE_BIN')
    if getattr(sys, 'frozen', False):
        meipass = getattr(sys, '_MEIPASS', None)
        if meipass:
            cands.append(os.path.join(meipass, name))
        cands.append(os.path.join(HERE, name))
        exe_dir = os.path.dirname(sys.executable)
        cands.append(os.path.join(exe_dir, '..', 'Frameworks', name))
        cands.append(os.path.join(exe_dir, '..', 'Resources', name))
        cands.append(os.path.join(exe_dir, '_internal', name))
    else:
        if env:
            cands.append(os.path.join(env, name))
        cands.append(os.path.join(HERE, name))
        cands.append(os.path.join(HERE, '..', 'build', name))
        cands.append(os.path.join(HERE, 'build', name))
    for c in cands:
        if os.path.isfile(c):
            full = os.path.abspath(c)
            if sys.platform != 'win32':
                try:
                    if not os.access(full, os.X_OK):
                        os.chmod(full, 0o755)
                except OSError:
                    pass
            return full
    from shutil import which
    w = which(name)
    return os.path.abspath(w) if w else None


def kind_of_magic(head):
    """粗略前缀判断：ZPK2/ZPK3/ZPG1 -> core，PACK1/PAK2 -> pack。"""
    if head[:4] in (b'ZPK2', b'ZPK3', b'ZPG1'):
        return 'core'
    if head[:5] == b'PACK1' or head[:4] == b'PAK2':
        return 'pack'
    return None


def is_encrypted(path):
    try:
        with open(path, 'rb') as f:
            head = f.read(8)
    except OSError:
        return False
    if head[:4] in (b'PK\x03\x04', b'PK\x05\x06'):
        try:
            import zipfile
            with zipfile.ZipFile(path, 'r') as zf:
                return any(i.flag_bits & 1 for i in zf.infolist())
        except Exception:
            return bool(head[6] & 1)
    return head[:4] in (b'ZPK3', b'PAK2')


_kind_cache = {}


def _probe_core(path):
    core = find_exe(CORE_NAME)
    if not core:
        return None
    try:
        p = subprocess.run([core, 'probe', path], capture_output=True, timeout=20, creationflags=CW)
    except Exception:
        return None
    if p.returncode == 0:
        out = p.stdout.decode('utf-8', 'replace').strip()
        if out in ('ZPK2', 'ZPK3', 'ZPG1'):
            return 'core'
    return None


def archive_kind(path):
    """真实归档派发：PACK1/PAK2 看前缀；ZPK3 走 probe；普通 .zp 用 probe 读首帧。"""
    try:
        st = os.stat(path)
        key = (os.path.abspath(path), st.st_size, st.st_mtime_ns)
    except OSError:
        return None
    if key in _kind_cache:
        return _kind_cache[key]
    try:
        with open(path, 'rb') as f:
            head = f.read(8)
    except OSError:
        return None
    if head[:4] in (b'PK\x03\x04', b'PK\x05\x06'):
        _kind_cache[key] = 'zip'
        return 'zip'
    if head[:6] == b'7z\xbc\xaf\x27\x1c':
        _kind_cache[key] = '7z'
        return '7z'
    if head[:4] in (b'ZPK3', b'ZPG1'):
        # 这两个魔数本身就是 core 系格式，直接派发，省去一次 probe 子进程冷启动（拖包进解压页更快）
        kind = 'core'
    else:
        kind = kind_of_magic(head)
        if kind is None:
            kind = _probe_core(path)
    _kind_cache[key] = kind
    return kind


def cleanup_tmp(path):
    """清理为 path 留下的临时对象（例如强杀之后）。"""
    for pattern in ('.lightpress-tmp-*', '.zfuse-tmp-*'):  # 新命名 + 旧命名历史残留兼容清理
        for p in glob.glob(glob.escape(path) + pattern):
            try:
                if os.path.isdir(p):
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    os.remove(p)
            except OSError:
                pass


def child_env(pw):
    env = dict(os.environ)
    if pw:
        env['ZFUSE_PASS'] = pw
    else:
        env.pop('ZFUSE_PASS', None)
    return env


def build_cmd(prog, op, exe, src, dst, threads=None, level=None, flags=None):
    cmd = [exe, op, src, dst]
    if prog == 'core' and op == 'c':
        if threads:
            cmd.append(str(threads))
        if level:
            cmd.append(str(level))
    for f in (flags or []):
        cmd.append(f)
    return cmd


def human(n):
    try:
        n = float(n)
    except Exception:
        return '—'
    if n >= 1 << 30:
        return '%.2f GB' % (n / (1 << 30))
    if n >= 1 << 20:
        return '%.1f MB' % (n / (1 << 20))
    if n >= 1 << 10:
        return '%.1f KB' % (n / (1 << 10))
    return '%d B' % int(n)


def path_size(p):
    total = 0
    if os.path.isdir(p):
        for r, _, fs in os.walk(p):
            for f in fs:
                try:
                    total += os.path.getsize(os.path.join(r, f))
                except OSError:
                    pass
    else:
        try:
            total = os.path.getsize(p)
        except OSError:
            total = 0
    return total


def _system_tar_exe():
    """Windows 自带 bsdtar（libarchive），用于通用 ZIP/7z；原生 lightpress 引擎不受影响。"""
    if sys.platform == 'win32':
        cand = os.path.join(os.environ.get('SystemRoot', r'C:/Windows'), 'System32', 'tar.exe')
        if os.path.isfile(cand):
            return cand
    from shutil import which
    return which('tar') or 'tar'


def _zip_display_name(info):
    name = info.filename
    if not (info.flag_bits & 0x800):
        try:
            raw = name.encode('cp437')
            try:
                name = raw.decode('utf-8')
            except UnicodeDecodeError:
                name = raw.decode('mbcs' if sys.platform == 'win32' else 'utf-8', errors='replace')
        except Exception:
            pass
    return name


def _list_zip(path, pw=''):
    import zipfile
    try:
        out = []
        with zipfile.ZipFile(path, 'r') as zf:
            for info in zf.infolist():
                name = _zip_display_name(info)
                is_d = info.is_dir() or name.endswith('/')
                clean = name.rstrip('/') if is_d else name
                if not clean:
                    continue
                out.append({'dir': bool(is_d), 'size': 0 if is_d else int(info.file_size),
                            'name': clean})
        return out
    except Exception:
        return None


def _list_7z(path, pw=''):
    cmd = [_system_tar_exe()]
    if pw:
        cmd += ['--passphrase', pw]
    cmd += ['-tvf', path]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=120, creationflags=CW)
    except Exception:
        return None
    if p.returncode != 0:
        return None
    txt = p.stdout.decode('mbcs' if sys.platform == 'win32' else 'utf-8', errors='replace')
    out = []
    for ln in txt.splitlines():
        parts = ln.split(maxsplit=8)
        if len(parts) < 9 or len(parts[0]) < 2:
            continue
        mode = parts[0]
        try:
            sz = int(parts[4])
        except ValueError:
            sz = 0
        name = parts[8]
        is_d = mode.startswith('d') or name.endswith('/')
        clean = name.rstrip('/') if is_d else name
        if not clean:
            continue
        out.append({'dir': bool(is_d), 'size': 0 if is_d else sz, 'name': clean})
    return out


_list_cache = {}


_list_cache = {}
_list_disk_cache = {}
_list_disk_loaded = False
_LIST_DISK_MAX = 64


def _list_cache_disk_path():
    return os.path.join(_config_base_dir(), 'LightPress', 'list_cache.json')


def _list_cache_disk_load():
    """首次用到时载入磁盘列表缓存（历史里列过的包，再次拖入解压页秒开）。"""
    global _list_disk_loaded
    if _list_disk_loaded:
        return
    _list_disk_loaded = True
    try:
        with open(_list_cache_disk_path(), 'r', encoding='utf-8') as f:
            raw = json.load(f)
        if isinstance(raw, list):
            for it in raw[:256]:
                try:
                    k = (str(it['p']), int(it['s']), int(it['m']))
                    ent = it.get('e')
                    if isinstance(ent, list) and ent:
                        _list_disk_cache[k] = [{'dir': bool(e.get('dir')),
                                                'size': int(e.get('size', 0) or 0),
                                                'name': str(e.get('name', ''))}
                                               for e in ent if isinstance(e, dict)]
                except (KeyError, TypeError, ValueError):
                    continue
    except Exception:
        pass


def _list_cache_disk_store(key, entries):
    """异步把一次成功的列表写盘（仅无密码打开的包，绝不落盘密码）。"""
    if not entries:
        return
    _list_disk_cache[key] = list(entries)
    if len(_list_disk_cache) > _LIST_DISK_MAX:
        for old in list(_list_disk_cache.keys())[:-_LIST_DISK_MAX]:
            _list_disk_cache.pop(old, None)

    def _write():
        try:
            data = [{'p': k[0], 's': k[1], 'm': k[2], 'e': v}
                    for k, v in _list_disk_cache.items()]
            p = _list_cache_disk_path()
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tmp = p + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, p)
        except Exception:
            pass
    try:
        import threading as _th
        _th.Timer(0.5, _write).start()
    except Exception:
        pass


def list_archive(path, pw=''):
    """用引擎的 list 命令读出归档内容：[{dir, size, name}]。
    引擎对大包枚举需整体解码（GPU L5、2000 条约 4 秒），成功结果按
    路径+大小+mtime 记忆内存与磁盘缓存，重复拖入同一包即时显示。"""
    _list_cache_disk_load()
    kind = archive_kind(path)
    if kind in ('zip', '7z'):
        return _sysarchive_list_sync(path, kind, pw)
    if not kind:
        return None
    try:
        st = os.stat(path)
        ck = (os.path.abspath(path), st.st_size, st.st_mtime_ns)
    except OSError:
        ck = None
    if ck is not None:
        if ck in _list_cache:
            return _list_cache[ck]
        if (pw or '') == '' and ck in _list_disk_cache:
            ent = _list_disk_cache[ck]
            if len(_list_cache) < 64:
                _list_cache[ck] = ent
            return ent
    exe = find_exe(CORE_NAME if kind == 'core' else PACK_NAME)
    if not exe:
        return None
    try:
        p = subprocess.run([exe, 'list', path], capture_output=True, text=True,
                           encoding='utf-8', errors='replace', timeout=120,
                           creationflags=CW, env=child_env(pw))
    except Exception:
        return None
    if p.returncode != 0:
        return None
    out = []
    for line in (p.stdout or '').splitlines():
        if not line or line.startswith('#'):
            continue
        f = line.split('\t')
        if f[0] == 'D' and len(f) >= 2:
            out.append({'dir': True, 'size': 0, 'name': f[1]})
        elif f[0] == 'F' and len(f) >= 3:
            try:
                sz = int(f[1])
            except ValueError:
                sz = 0
            out.append({'dir': False, 'size': sz, 'name': f[2]})
    if ck is not None and len(_list_cache) < 64:
        _list_cache[ck] = out
        if (pw or '') == '':
            _list_cache_disk_store(ck, out)
    return out


def file_kind(path):
    """按扩展名给出 (图标名, 类型文案 key)。"""
    if os.path.isdir(path):
        return 'folder', 't_folder'
    ext = os.path.splitext(path)[1].lower().lstrip('.')
    if ext == 'pdf':
        return 'pdf', 't_pdf'
    if ext in ('png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp', 'svg', 'heic', 'tif', 'tiff'):
        return 'image', 't_image'
    if ext in ('mp4', 'mkv', 'mov', 'avi', 'wmv', 'flv', 'webm', 'm4v'):
        return 'video', 't_video'
    if ext in ('mp3', 'wav', 'flac', 'aac', 'ogg', 'm4a', 'wma'):
        return 'audio', 't_audio'
    if ext in ('xls', 'xlsx', 'xlsm', 'csv'):
        return 'excel', 't_excel'
    if ext in ('doc', 'docx', 'rtf'):
        return 'word', 't_word'
    if ext in ('zpg', 'zp', 'pak', 'zip', '7z', 'rar', 'tar', 'gz'):
        return 'archive', 't_archive'
    if ext in ('txt', 'md', 'log', 'ini', 'cfg', 'json', 'yaml', 'yml', 'xml'):
        return 'text', 't_text'
    if ext in ('c', 'h', 'cpp', 'hpp', 'py', 'js', 'ts', 'java', 'go', 'rs', 'cs', 'sh', 'ps1'):
        return 'code', 't_code'
    return 'file', 't_file'


# --------------------------------------------------------------------------- 无窗口自检
def _mask_personal_path(s, repl='~'):
    """脱敏路径中的用户配置目录（C:\\Users\\<账号> 等），避免界面截图/报告泄露本机用户名。"""
    if not s:
        return s
    import re as _re
    out = str(s)
    cands = []
    up = os.environ.get('USERPROFILE')
    if up:
        cands.append(up.rstrip('\\/'))
    try:
        h = os.path.expanduser('~').rstrip('\\/')
        if h and h != '~':
            cands.append(h)
    except Exception:
        pass
    for base in cands:
        if len(base) >= 5 and len(base) > 2 and base[1] == ':':
            for variant in {base, base.replace('\\', '/')}:
                out = _re.sub('(?i)' + _re.escape(variant) + r'(?=[\\/]|$)', repl, out)
    out = _re.sub(r'(?i)([A-Z]:[\\/])Users[\\/]([^\\/]+)',
                  lambda m: m.group(1) + 'Users' + ('/' if '/' in m.group(0)[2:] and '\\' not in m.group(0)[2:] else '\\') + '…',
                  out)
    return out


def selftest():
    """无窗口自检（固定英文）：定位引擎，并通过 GUI 的派发逻辑验证真实归档。"""
    core = find_exe(CORE_NAME)
    pack = find_exe(PACK_NAME)
    lines = [
        'base_dir   : %s' % _mask_personal_path(HERE, '~'),
        'LightPress Core : %s' % (_mask_personal_path(core, '~') if core else 'NOT FOUND'),
        'LightPress Pack : %s' % (_mask_personal_path(pack, '~') if pack else 'NOT FOUND'),
        'magic ZPK2 : %s' % kind_of_magic(b'ZPK2\x00\x00'),
        'magic ZPK3 : %s' % kind_of_magic(b'ZPK3\x00\x00'),
        'magic PACK1: %s' % kind_of_magic(b'PACK1\x00'),
        'magic PAK2 : %s' % kind_of_magic(b'PAK2\x00\x00'),
        'magic other: %s' % kind_of_magic(b'XXXXX'),
    ]
    ok = bool(core) and bool(pack)
    if ok:
        lines.append('cmd core c: %s' % _mask_personal_path(' '.join(build_cmd('core', 'c', core, 'SRC', 'OUT.zp', 8, 5)), '~'))
        lines.append('cmd core d: %s' % _mask_personal_path(' '.join(build_cmd('core', 'd', core, 'A.zp', 'OUTDIR')), '~'))
        lines.append('cmd pack c: %s' % _mask_personal_path(' '.join(build_cmd('pack', 'c', pack, 'SRC', 'OUT.pak')), '~'))
        lines.append('cmd pack d: %s' % _mask_personal_path(' '.join(build_cmd('pack', 'd', pack, 'A.pak', 'OUTDIR')), '~'))
        tmp = tempfile.mkdtemp(prefix='lightpress-selftest-')
        try:
            src = os.path.join(tmp, 'in')
            os.makedirs(os.path.join(src, 'sub'))
            open(os.path.join(src, 'a.txt'), 'wb').write(
                b'the quick brown fox jumps over the lazy dog 0123456789\n' * 4000)
            open(os.path.join(src, 'sub', 'b.bin'), 'wb').write(
                bytes((i * 37 + 11) & 0xFF for i in range(70000)))
            env = dict(os.environ)
            env.pop('ZFUSE_PASS', None)
            env.pop('ZFUSE_BIN', None)
            env.pop('LIGHTPRESS_BIN', None)
            env['ZFUSE_KDF_ITERS'] = '1000'

            def run_cmd(exe, args, extra=None):
                e = dict(env)
                if extra:
                    e.update(extra)
                return subprocess.run([exe] + args, capture_output=True, text=True,
                                      encoding='utf-8', errors='replace', env=e, timeout=120,
                                      creationflags=CW)

            want_a = open(os.path.join(src, 'a.txt'), 'rb').read()
            for lv in ('1', '2', '3', '4', '5'):
                zp = os.path.join(tmp, 'l%s.zp' % lv)
                r = run_cmd(core, ['c', src, zp, '2', lv])
                k = archive_kind(zp)
                lines.append('self plain L%s: rc=%d kind=%s' % (lv, r.returncode, k))
                if r.returncode != 0 or k != 'core':
                    ok = False
            accelerated = os.path.join(tmp, 'new.zpg')
            r = run_cmd(core, ['c', src, accelerated, '2', '5', '--gpu'])
            good = (r.returncode == 0 and archive_kind(accelerated) == 'core'
                    and run_cmd(core, ['test', accelerated]).returncode == 0)
            lines.append('enhanced archive dispatch: %s' % good)
            if not good:
                ok = False
            zp5 = os.path.join(tmp, 'l5.zp')
            od = os.path.join(tmp, 'out5')
            r = run_cmd(core, ['d', zp5, od])
            good = r.returncode == 0 and os.path.isfile(os.path.join(od, 'a.txt')) and \
                open(os.path.join(od, 'a.txt'), 'rb').read() == want_a
            lines.append('self plain L5 roundtrip: rc=%d ok=%s' % (r.returncode, good))
            if not good:
                ok = False
            zpe = os.path.join(tmp, 'e4.zp')
            r = run_cmd(core, ['c', src, zpe, '2', '4'],
                        extra={'ZFUSE_PASS': 'selftest-pw', 'ZFUSE_KDF_ITERS': '1000'})
            k = archive_kind(zpe)
            lines.append('self enc L4: rc=%d kind=%s' % (r.returncode, k))
            if r.returncode != 0 or k != 'core':
                ok = False
            ode = os.path.join(tmp, 'oute')
            r = run_cmd(core, ['d', zpe, ode], extra={'ZFUSE_PASS': 'selftest-pw'})
            good = r.returncode == 0 and os.path.isfile(os.path.join(ode, 'a.txt')) and \
                open(os.path.join(ode, 'a.txt'), 'rb').read() == want_a
            lines.append('self enc L4 roundtrip: rc=%d ok=%s' % (r.returncode, good))
            if not good:
                ok = False
            pakp = os.path.join(tmp, 'p.pak')
            r = run_cmd(pack, ['c', src, pakp])
            k = archive_kind(pakp)
            lines.append('self pack: rc=%d kind=%s' % (r.returncode, k))
            if r.returncode != 0 or k != 'pack':
                ok = False
            odp = os.path.join(tmp, 'outp')
            r = run_cmd(pack, ['d', pakp, odp])
            good = r.returncode == 0 and os.path.isfile(os.path.join(odp, 'a.txt')) and \
                open(os.path.join(odp, 'a.txt'), 'rb').read() == want_a
            lines.append('self pack roundtrip: rc=%d ok=%s' % (r.returncode, good))
            if not good:
                ok = False
            bad = os.path.join(tmp, 'bad.zp')
            open(bad, 'wb').write(b'not an archive')
            k = archive_kind(bad)
            lines.append('self garbage kind: %s' % k)
            if k is not None:
                ok = False
            ent = list_archive(pakp)
            lines.append('self list entries: %s' % (len(ent) if ent is not None else 'FAILED'))
            if not ent:
                ok = False
        except Exception as ex:
            lines.append('self error: %s' % ex)
            ok = False
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    lines.append('SELFTEST %s' % ('OK' if ok else 'FAILED'))
    text = '\n'.join(lines) + '\n'
    out = sys.stdout
    if out is not None:
        out.write(text)
        out.flush()
    else:
        with open(os.path.join(HERE, 'lightpress-selftest.txt'), 'w', encoding='utf-8') as f:
            f.write(text)
    return 0 if ok else 1


# --------------------------------------------------------------------------- 位图渲染
SS = 2  # 超采样倍数：PIL 的圆角/圆弧不做抗锯齿，先放大再缩小

ICON_FILES = {
    'logo': '01-logo.png', 'cloud': '02-云上传.png', 'folder': '03-文件夹.png',
    'pdf': '04-PDF.png', 'image': '05-图片.png', 'video': '06-视频.png',
    'excel': '07-Excel.png', 'word': '08-Word.png', 'zip': '09-压缩包ZIP.png',
    'box': '10-解压盒子.png', 'gear': '11-设置齿轮.png', 'lock': '12-密码锁.png',
    'compress': '13-压缩.png', 'extract': '14-解压.png', 'history': '15-历史记录.png',
    'search': '16-搜索.png', 'add': '17-添加文件.png', 'trash': '18-删除.png',
    'pause': '19-暂停.png', 'check': '20-完成对勾.png', 'eye': '21-查看.png',
    'openfolder': '22-打开文件夹.png', 'bolt': '23-闪电极速.png', 'diamond': '24-钻石极限.png',
}

BADGE_COLORS = {
    'zpg': (47, 123, 246), 'zp': (99, 102, 241), 'pak': (100, 116, 139),
    'zip': (47, 123, 246), 'rar': (124, 58, 237), '7z': (124, 58, 237),
    'tar': (100, 116, 139), 'gz': (100, 116, 139),
}


def _tk(c):
    """把颜色统一成 Tk 能接受的字符串（忽略 alpha）。"""
    if isinstance(c, str):
        return c
    if isinstance(c, (tuple, list)):
        return '#%02x%02x%02x' % (int(c[0]), int(c[1]), int(c[2]))
    return str(c)


def _hex(c):
    if isinstance(c, str):
        c = c.lstrip('#')
        return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))
    return tuple(c[:3])


def _rgba(c, a=255):
    if isinstance(c, str):
        c = _hex(c)
    if len(c) == 4:
        return tuple(c)
    return (c[0], c[1], c[2], a)


def _mix(c1, c2, t):
    a, b = _hex(c1) if not isinstance(c1, tuple) else c1[:3], _hex(c2) if not isinstance(c2, tuple) else c2[:3]
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def _ss(im, w, h):
    return im.resize((max(1, int(round(w))), max(1, int(round(h)))), Image.LANCZOS)


class Gfx:
    """PIL 渲染并缓存所有非文字元素：卡片、按钮、分段控件、进度、图标。"""

    def __init__(self):
        self.pil = {}
        self.photo = {}
        self._icons = {}
        self._bg_src = None

    # 干跑模式：只把 PIL 图算进缓存，不创建 Tk 图片（后台线程预热其它页面用）
    dry = False

    # ---------------------------------------------------------------- 基础圆角
    def rr_pil(self, w, h, r, fill=None, line=None, line_w=1.0, grad=None, shadow=None,
               shadow_blur=14, shadow_dy=6, shadow_pad=26, alpha=None):
        """只生成 PIL 图（不碰 Tk），可在线程里预热；算法与 rr 完全一致。"""
        w = max(1.0, float(w))
        h = max(1.0, float(h))
        r = max(0.0, min(float(r), w / 2, h / 2))
        pad = int(round(shadow_pad)) if shadow else 0
        key = ('rr', int(w), int(h), int(r), fill, line, round(line_w, 2), grad, shadow,
               shadow_blur, shadow_dy, pad, alpha)
        hit = self.pil.get(key)
        if hit is not None:
            return hit
        if len(self.pil) > 4000:
            self.pil.clear()
        W, H = int(round((w + 2 * pad) * SS)), int(round((h + 2 * pad) * SS))
        im = Image.new('RGBA', (W, H), (0, 0, 0, 0))
        if shadow:
            sh = Image.new('RGBA', (W, H), (0, 0, 0, 0))
            d = ImageDraw.Draw(sh)
            box = [pad * SS, (pad + shadow_dy) * SS, (pad + w - 1) * SS, (pad + h - 1 + shadow_dy) * SS]
            d.rounded_rectangle(box, r * SS, fill=_rgba(shadow))
            sh = sh.filter(ImageFilter.GaussianBlur(shadow_blur * SS / 2.0))
            im = Image.alpha_composite(im, sh)
        body = Image.new('RGBA', (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(body)
        box = [pad * SS, pad * SS, (pad + w - 1) * SS, (pad + h - 1) * SS]
        if grad:
            gw, gh = int(round(w * SS)), int(round(h * SS))
            g = Image.new('RGBA', (gw, gh))
            gd = ImageDraw.Draw(g)
            top, bot = _hex(grad[0]), _hex(grad[1])
            for y in range(gh):
                t = y / max(1, gh - 1)
                gd.line([(0, y), (gw, y)],
                        fill=(int(top[0] + (bot[0] - top[0]) * t),
                              int(top[1] + (bot[1] - top[1]) * t),
                              int(top[2] + (bot[2] - top[2]) * t), 255))
            mask = Image.new('L', (gw, gh), 0)
            ImageDraw.Draw(mask).rounded_rectangle([0, 0, gw - 1, gh - 1], r * SS, fill=255)
            g.putalpha(mask)
            body.alpha_composite(g, (pad * SS, pad * SS))
        elif fill is not None:
            d.rounded_rectangle(box, r * SS, fill=_rgba(fill))
        if line:
            d.rounded_rectangle(box, r * SS, outline=_rgba(line),
                                width=int(max(1, round(line_w * SS))))
        im = Image.alpha_composite(im, body)
        out = _ss(im, w + 2 * pad, h + 2 * pad)
        self.pil[key] = out
        return out

    def rr(self, w, h, r, fill=None, line=None, line_w=1.0, grad=None, shadow=None,
           shadow_blur=14, shadow_dy=6, shadow_pad=26, alpha=None):
        """返回 (PhotoImage, pad)。pad 是阴影外扩的像素数。"""
        w = max(1.0, float(w))
        h = max(1.0, float(h))
        r = max(0.0, min(float(r), w / 2, h / 2))
        pad = int(round(shadow_pad)) if shadow else 0
        key = ('rr', int(w), int(h), int(r), fill, line, round(line_w, 2), grad, shadow,
               shadow_blur, shadow_dy, pad, alpha)
        ph = self.photo.get(key)
        if ph is not None:
            return ph, pad
        out = self.rr_pil(w, h, r, fill, line, line_w, grad, shadow, shadow_blur,
                          shadow_dy, shadow_pad, alpha)
        if self.dry:
            return None, pad
        ph = ImageTk.PhotoImage(out)
        self.photo[key] = ph
        return ph, pad

    # ---------------------------------------------------------------- 虚线圆角框
    def dashed(self, w, h, r, color, width=2.0, dash=14.0, gap=10.0, phase=0.0, fill=None):
        w = max(2.0, float(w))
        h = max(2.0, float(h))
        r = max(0.0, min(float(r), w / 2, h / 2))
        key = ('dash', int(w), int(h), int(r), color, round(width, 1), round(dash, 1),
               round(gap, 1), round(phase, 1), fill)
        if not self.dry:
            ph = self.photo.get(key)
            if ph is not None:
                return ph
        hit = self.pil.get(key)
        if hit is not None:
            if self.dry:
                return None
            ph = ImageTk.PhotoImage(hit)
            self.photo[key] = ph
            return ph
        W, H = int(round(w * SS)), int(round(h * SS))
        im = Image.new('RGBA', (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        if fill is not None:
            d.rounded_rectangle([0, 0, W - 1, H - 1], r * SS, fill=_rgba(fill))
        pts = _rrect_path(W, H, r * SS)
        if pts:
            period = (dash + gap) * SS
            dash_len = dash * SS
            offset = (phase * SS) % period
            lw = int(max(1, round(width * SS)))
            col = _rgba(color)
            acc = 0.0
            for i in range(1, len(pts)):
                a, b = pts[i - 1], pts[i]
                seglen = math.hypot(b[0] - a[0], b[1] - a[1])
                if seglen <= 0:
                    continue
                # 把长线段切成小段逐段判断，否则整条边只会全亮或全灭
                steps = max(1, int(seglen / max(2.0, SS * 2.0)))
                for k in range(steps):
                    t0, t1 = k / steps, (k + 1) / steps
                    pos = (acc + seglen * t0 - offset) % period
                    if pos < dash_len:
                        d.line([(a[0] + (b[0] - a[0]) * t0, a[1] + (b[1] - a[1]) * t0),
                                (a[0] + (b[0] - a[0]) * t1, a[1] + (b[1] - a[1]) * t1)],
                               fill=col, width=lw)
                acc += seglen
        out = _ss(im, w, h)
        if len(self.pil) > 4000:
            self.pil.clear()
        self.pil[key] = out
        if self.dry:
            return None
        ph = ImageTk.PhotoImage(out)
        self.photo[key] = ph
        return ph

    # ---------------------------------------------------------------- 进度环
    def ring(self, size, pct, track, fill, width):
        if self.dry:
            return None
        size = max(8.0, float(size))
        key = ('ring', int(size), int(round(pct)), track, fill, round(width, 1))
        if key in self.photo:
            return self.photo[key]
        S = int(round(size * SS))
        im = Image.new('RGBA', (S, S), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        lw = int(max(2, round(width * SS)))
        box = [lw / 2.0, lw / 2.0, S - lw / 2.0 - 1, S - lw / 2.0 - 1]
        d.arc(box, 0, 360, fill=_rgba(track), width=lw)
        if pct > 0.05:
            d.arc(box, -90, -90 + 360.0 * min(100.0, pct) / 100.0, fill=_rgba(fill), width=lw)
        out = _ss(im, size, size)
        ph = ImageTk.PhotoImage(out)
        self.photo[key] = ph
        return ph

    # ---------------------------------------------------------------- 进度条
    def bar(self, w, h, pct, track, fill):
        if self.dry:
            return None
        w = max(4.0, float(w))
        h = max(2.0, float(h))
        key = ('bar', int(w), int(h), int(round(pct)), track, fill)
        if key in self.photo:
            return self.photo[key]
        W, H = int(round(w * SS)), int(round(h * SS))
        im = Image.new('RGBA', (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        r = H / 2.0
        d.rounded_rectangle([0, 0, W - 1, H - 1], r, fill=_rgba(track))
        fw = W * max(0.0, min(100.0, pct)) / 100.0
        if fw > 1:
            d.rounded_rectangle([0, 0, max(2, int(fw)), H - 1], r, fill=_rgba(fill))
        out = _ss(im, w, h)
        ph = ImageTk.PhotoImage(out)
        self.photo[key] = ph
        return ph

    # ---------------------------------------------------------------- 图标
    def _icon_src(self, name):
        src = self._icons.get(name)
        if src is not None:
            return src
        fn = ICON_FILES.get(name)
        p = asset_path(os.path.join('lp', 'icons', fn)) if fn else None
        if not p:
            return None
        try:
            src = Image.open(p).convert('RGBA')
        except Exception:
            return None
        # 图标源图四周留白很多，不裁边的话显示出来只有一半大
        bb = src.split()[3].getbbox()
        if bb:
            pad = 6
            bb = (max(0, bb[0] - pad), max(0, bb[1] - pad),
                  min(src.width, bb[2] + pad), min(src.height, bb[3] + pad))
            src = src.crop(bb)
        self._icons[name] = src
        return src

    def _fit_icon(self, src, px):
        scale = px / float(max(src.width, src.height))
        nw = max(1, int(round(src.width * scale)))
        nh = max(1, int(round(src.height * scale)))
        im = src.resize((nw, nh), Image.LANCZOS)
        out = Image.new('RGBA', (px, px), (0, 0, 0, 0))
        out.paste(im, ((px - nw) // 2, (px - nh) // 2), im)
        return out

    def icon(self, name, px):
        if self.dry:
            return None
        px = max(6, int(round(px)))
        key = ('icon', name, px)
        if key in self.photo:
            return self.photo[key]
        src = self._icon_src(name)
        if src is None:
            return None
        out = self._fit_icon(src, px)
        ph = ImageTk.PhotoImage(out)
        self.photo[key] = ph
        return ph

    def tint(self, name, px, color):
        """把线性图标整体染成指定颜色（用于选中态/深色主题）。"""
        if self.dry:
            return None
        px = max(6, int(round(px)))
        key = ('tint', name, px, color)
        if key in self.photo:
            return self.photo[key]
        src = self._icon_src(name)
        if src is None:
            return None
        im = self._fit_icon(src, px)
        # 线条图标内部是白色不透明填充，直接用 alpha 染色会变成实心块；
        # 改用“越暗越不透明”：白底变透明，深色线条染成目标色
        gray = im.convert('L')
        alpha = im.split()[3]
        a = Image.eval(gray, lambda v: 255 - v)
        a = Image.composite(a, Image.new('L', im.size, 0), alpha)
        solid = Image.new('RGBA', im.size, _rgba(color))
        solid.putalpha(a)
        ph = ImageTk.PhotoImage(solid)
        self.photo[key] = ph
        return ph

    # ---------------------------------------------------------------- 归档图标
    def archive_icon(self, ext, px):
        if self.dry:
            return None
        px = max(10, int(round(px)))
        ext = (ext or 'zip').lower()
        key = ('arch', ext, px)
        if key in self.photo:
            return self.photo[key]
        S = px * 4
        im = Image.new('RGBA', (S, S), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        stroke = (43, 52, 64, 255)
        lw = max(2, int(S * 0.045))
        x0, y0, x1, y1 = int(S * 0.16), int(S * 0.08), int(S * 0.84), int(S * 0.92)
        fold = int(S * 0.22)
        body = [(x0, y0), (x1 - fold, y0), (x1, y0 + fold), (x1, y1), (x0, y1)]
        d.polygon(body, fill=(255, 255, 255, 255))
        d.line(body + [body[0]], fill=stroke, width=lw, joint='curve')
        d.line([(x1 - fold, y0), (x1 - fold, y0 + fold), (x1, y0 + fold)], fill=stroke, width=lw)
        badge = _rgba(BADGE_COLORS.get(ext, (47, 123, 246)))
        bx0, by0 = int(S * 0.02), int(S * 0.40)
        bx1, by1 = int(S * 0.72), int(S * 0.68)
        d.rounded_rectangle([bx0, by0, bx1, by1], int(S * 0.05), fill=badge)
        try:
            from PIL import ImageFont
            fsize = int((by1 - by0) * 0.66)
            font = None
            for cand in ('arialbd.ttf', 'segoeuib.ttf', 'arial.ttf',
                             '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'):
                try:
                    font = ImageFont.truetype(cand, fsize)
                    break
                except Exception:
                    continue
            if font is None:
                font = ImageFont.load_default()
            label = ext.upper()[:4]
            tw = d.textlength(label, font=font)
            d.text(((bx0 + bx1) / 2 - tw / 2, (by0 + by1) / 2), label, font=font,
                   fill=(255, 255, 255, 255), anchor='lm')
        except Exception:
            pass
        out = im.resize((px, px), Image.LANCZOS)
        ph = ImageTk.PhotoImage(out)
        self.photo[key] = ph
        return ph

    # ---------------------------------------------------------------- 拖拽图标
    def drop_icon(self, px, color):
        if self.dry:
            return None
        px = max(10, int(round(px)))
        key = ('drop', px, color)
        if key in self.photo:
            return self.photo[key]
        S = px * 4
        im = Image.new('RGBA', (S, S), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        lw = max(2, int(S * 0.07))
        c = _rgba(color)
        cx = S / 2.0
        d.line([(cx, S * 0.20), (cx, S * 0.60)], fill=c, width=lw, joint='curve')
        d.line([(S * 0.35, S * 0.46), (cx, S * 0.62)], fill=c, width=lw, joint='curve')
        d.line([(S * 0.65, S * 0.46), (cx, S * 0.62)], fill=c, width=lw, joint='curve')
        x1, x2 = S * 0.25, S * 0.75
        y1, y2 = S * 0.56, S * 0.82
        r = S * 0.10
        d.line([(x1, y1), (x1, y2 - r)], fill=c, width=lw)
        d.line([(x2, y1), (x2, y2 - r)], fill=c, width=lw)
        d.arc([x1, y2 - 2 * r, x1 + 2 * r, y2], 90, 180, fill=c, width=lw)
        d.arc([x2 - 2 * r, y2 - 2 * r, x2, y2], 0, 90, fill=c, width=lw)
        d.line([(x1 + r, y2), (x2 - r, y2)], fill=c, width=lw)
        for ex, ey in [(cx, S * 0.20), (S * 0.35, S * 0.46), (S * 0.65, S * 0.46),
                       (x1, y1), (x2, y1)]:
            d.ellipse([ex - lw / 2, ey - lw / 2, ex + lw / 2, ey + lw / 2], fill=c)
        out = im.resize((px, px), Image.LANCZOS)
        ph = ImageTk.PhotoImage(out)
        self.photo[key] = ph
        return ph

    _FONT_FILES = None

    def _font_file(self, bold):
        if Gfx._FONT_FILES is None:
            cand = {
                False: [r'C:\Windows\Fonts\msyh.ttc', r'C:\Windows\Fonts\msyhl.ttc',
                        '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc'],
                True: [r'C:\Windows\Fonts\msyhbd.ttc',
                       '/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc'],
            }
            Gfx._FONT_FILES = {k: next((f for f in v if os.path.exists(f)), None)
                               for k, v in cand.items()}
        return Gfx._FONT_FILES.get(bool(bold)) or Gfx._FONT_FILES.get(False)

    def text_pil(self, s, px, bold, color):
        """只生成文字 PIL 图（不碰 Tk），可在线程里预热。返回 (pil, w, h) 或 None。"""
        px = max(9, int(round(px)))
        key = ('txt', s, px, bool(bold), color)
        hit = self.pil.get(key)
        if hit is not None:
            return hit
        fp = self._font_file(bold)
        if not fp:
            return None
        try:
            from PIL import ImageFont
            S = 2
            font = ImageFont.truetype(fp, px * S)
            d = ImageDraw.Draw(Image.new('RGBA', (8, 8)))
            bbox = d.textbbox((0, 0), s, font=font)
            w = max(1, bbox[2] - bbox[0])
            h = max(1, bbox[3] - bbox[1])
            im = Image.new('RGBA', (w + 2 * S, h + 2 * S), (0, 0, 0, 0))
            ImageDraw.Draw(im).text((S - bbox[0], S - bbox[1]), s, font=font,
                                    fill=_rgba(color))
            out = im.resize((max(1, round((w + 2 * S) / S)),
                             max(1, round((h + 2 * S) / S))), Image.LANCZOS)
            res = (out, out.width, out.height)
        except Exception:
            return None
        if len(self.pil) > 4000:
            self.pil.clear()
        self.pil[key] = res
        return res

    def text_image(self, s, px, bold, color):
        """文字渲染成缓存图片：画布 create_text 每处约 1ms，整页重绘是卡顿主因；
        图片贴图快约 40 倍，且自带抗锯齿。返回 (PhotoImage, w, h) 或 None。"""
        px = max(9, int(round(px)))
        key = ('txt', s, px, bool(bold), color)
        hit = self.photo.get(key)
        if hit is not None:
            return hit
        res = self.text_pil(s, px, bold, color)
        if res is None:
            return None
        pil, tw, th = res
        if self.dry:
            return None
        out = (ImageTk.PhotoImage(pil), tw, th)
        if len(self.photo) > 6000:
            self.photo.clear()
        self.photo[key] = out
        return out

    def circle(self, w, h, color):
        """抗锯齿椭圆图（画布 create_oval 无抗锯齿，边缘发毛）。"""
        if self.dry:
            return None
        w = max(2, int(round(w)))
        h = max(2, int(round(h)))
        key = ('circle', w, h, color)
        if key in self.photo:
            return self.photo[key]
        S = 4
        im = Image.new('RGBA', (w * S, h * S), (0, 0, 0, 0))
        ImageDraw.Draw(im).ellipse([0, 0, w * S - 1, h * S - 1], fill=_rgba(color))
        out = im.resize((w, h), Image.LANCZOS)
        ph = ImageTk.PhotoImage(out)
        self.photo[key] = ph
        return ph

    # ---------------------------------------------------------------- 背景
    def background_pil(self, w, h, dark=False):
        """只生成背景 PIL 图（不碰 Tk），可在线程里预热。"""
        w = max(2, int(round(w)))
        h = max(2, int(round(h)))
        key = ('bg', w, h, dark)
        hit = self.pil.get(key)
        if hit is not None:
            return hit
        if len(self.pil) > 4000:
            self.pil.clear()
        if self._bg_src is None:
            p = asset_path(os.path.join('lp', 'bg.png'))
            if p:
                try:
                    self._bg_src = Image.open(p).convert('RGB')
                except Exception:
                    self._bg_src = False
            else:
                self._bg_src = False
        if self._bg_src:
            src = self._bg_src
            scale = max(w / src.width, h / src.height)
            nw, nh = int(math.ceil(src.width * scale)), int(math.ceil(src.height * scale))
            im = src.resize((nw, nh), Image.LANCZOS)
            left = (nw - w) // 2
            top = (nh - h) // 2
            im = im.crop((left, top, left + w, top + h))
            if dark:
                # 底图是浅色的，深色主题必须压暗，否则白字落在白底上看不见
                im = Image.blend(im, Image.new('RGB', im.size, (16, 18, 24)), 0.94)
        else:
            im = Image.new('RGB', (w, h), (22, 24, 29) if dark else (232, 236, 242))
        self.pil[key] = im
        return im

    def background(self, w, h, dark=False):
        w = max(2, int(round(w)))
        h = max(2, int(round(h)))
        key = ('bg', w, h, dark)
        ph = self.photo.get(key)
        if ph is not None:
            return ph
        im = self.background_pil(w, h, dark)
        if self.dry:
            return None
        ph = ImageTk.PhotoImage(im)
        self.photo[key] = ph
        return ph


def _rrect_path(W, H, r):
    """返回圆角矩形周长上的点列（顺时针，从左上角圆弧结束处开始）。"""
    r = max(0.0, min(float(r), W / 2.0, H / 2.0))
    pts = []

    def arc(cx, cy, a0, a1, n=24):
        for i in range(n + 1):
            a = math.radians(a0 + (a1 - a0) * i / n)
            pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))

    def seg(x0, y0, x1, y1, n=1):
        for i in range(1, n + 1):
            t = i / n
            pts.append((x0 + (x1 - x0) * t, y0 + (y1 - y0) * t))

    if r <= 0.5:
        pts.append((0, 0))
        seg(0, 0, W, 0)
        seg(W, 0, W, H)
        seg(W, H, 0, H)
        seg(0, H, 0, 0)
        return pts
    pts.append((r, 0))
    seg(r, 0, W - r, 0)
    arc(W - r, r, -90, 0)
    seg(W, r, W, H - r)
    arc(W - r, H - r, 0, 90)
    seg(W - r, H, r, H)
    arc(r, H - r, 90, 180)
    seg(0, H - r, 0, r)
    arc(r, r, 180, 270)
    pts.append(pts[0])
    return pts


# --------------------------------------------------------------------------- 主窗口
ASPECT = DU_W / DU_H
MIN_W, MAX_W = 960.0, 3200.0


class _NullCanvas:
    """干跑用的假画布：吞掉所有绘制调用，只为在后台线程里把图片算进缓存。"""

    def __init__(self, w, h):
        self._w = w
        self._h = h

    def winfo_width(self):
        return self._w

    def winfo_height(self):
        return self._h

    def find_all(self):
        return ()

    def __getattr__(self, name):
        return lambda *a, **k: None


def _gpu_state_token(lines):
    """把引擎 --gpu-info 原始输出压缩为不含任何型号/显存隐私的状态标记。"""
    if lines and any('adapter' in str(x).lower() for x in lines):
        return ['gpu_ok']
    return ['gpu_none']


def _gpu_display_lines(self):
    cache = getattr(self, '_gpu_cache', None)
    if cache is None:
        return [tr('ab_gpu_checking')]
    if cache and cache[0] == 'gpu_ok':
        return [tr('ab_gpu_ok')]
    return [tr('ab_gpu_none')]


def _cv_event_xy(self, event):
    """统一换算为画布坐标；有屏幕坐标时优先用屏幕坐标，消除子控件/边框偏移误差。"""
    ex, ey = getattr(event, 'x', 0), getattr(event, 'y', 0)
    xr, yr = getattr(event, 'x_root', None), getattr(event, 'y_root', None)
    if xr is not None and yr is not None:
        try:
            cx, cy = xr - self.cv.winfo_rootx(), yr - self.cv.winfo_rooty()
            if abs(cx - ex) <= 24 and abs(cy - ey) <= 24:
                return cx, cy
        except Exception:
            pass
    return ex, ey


class App:
    def __init__(self, root):
        self.root = root
        self.settings = load_settings()
        set_language(self.settings.get('language', 'zh'))
        self.core = find_exe(CORE_NAME)
        self.pack = find_exe(PACK_NAME)
        self.backend = self.settings.get('backend', 'gpu')
        if sys.platform != 'win32' and self.backend == 'gpu':
            self.backend = 'cpu'
        self.engine = self.settings.get('engine', 'core')
        if self.engine not in ('core', 'pack'):
            self.engine = 'core'
        self.fmt = self.settings.get('fmt', 'zpg')
        if self.fmt not in ('zpg', 'zp', 'pak', 'zip', '7z'):
            self.fmt = 'zpg'
        if self.fmt == 'pak':
            self.engine = 'pack'
        else:
            self.engine = 'core'
            if self.fmt == 'zp':
                self.backend = 'legacy'
            elif self.backend == 'legacy':
                self.backend = 'gpu'
        lvl = str(self.settings.get('level', '5'))
        self.level = lvl if lvl in ('1', '2', '3', '4', '5') else '5'
        self.password = ''
        self.ex_password = ''
        self.theme_pref = self.settings.get('theme', 'light')
        self.theme_name = self._resolve_theme()
        self.T = THEMES[self.theme_name]
        self.gfx = Gfx()

        self.items = []
        self.src = ''
        self.is_archive = False
        self.archive_kind = None
        self.archive = None
        self.sel = set()
        self.page = 'compress'
        self.sub = 'general'
        self.tasks = []
        self.task = None
        self.history = load_history()
        self.h_filter = 'all'
        self.h_query = ''
        self.h_page = 1
        self.popup = None
        self.toast = None
        self.busy = False
        self.cancelled = False
        self.paused = False
        self.proc = None
        self.t0 = None
        self._uiq = queue.Queue()
        self._scan_gen = 0
        self._task_token = None
        self._scan_pending = False
        self._progress = None
        self._indet_phase = 0
        self._result_text = ''
        self._result_color = '#8b9099'
        self._open_dir = ''
        self._rects = {}
        self._chk_t = {}
        self._font_cache = {}
        self._dyn = []
        self._page_dy = 0.0
        self._measure_cache = {}
        self._hover = None
        self._press = None
        self._drag = None
        self._anims = {}
        self._anim_cur = {}
        self._dirty = True
        self._scroll = {'compress': 0, 'extract': 0}
        self._pw_visible = False
        self._pw_focus = False
        self._search_focus = False
        self._entries = {}
        self._ent_geom = {}
        self._ent_gen = 0
        self._popup_t = 0.0
        self._est = None
        self._est_key = None
        self._est_busy = False
        self._page_t = 0.0
        self._cy = 0.0
        self._maximized = False
        self._geom = None
        self._mini = None
        self._rate = 0.0
        self._eta = None
        # 心跳进度：引擎某些阶段（GPU 压缩集中写出、解压前置读取、扫描阶段）长时间不发 PROG，
        # 界面用缓慢爬行的估算进度保持“活着”的反馈，真实 PROG 到来后立即以真实值为准
        self._hb_val = 0.0
        self._hb_last = 0.0
        self._done_bytes = 0
        self._total_bytes = 0
        self._last_prog_t = 0.0
        self._last_prog_d = 0
        self.set_window = None
        self._icon_img = None
        self._apply_window_icon(root)
        self._build()
        self._drop_ready = self._enable_drag_drop()
        root.protocol('WM_DELETE_WINDOW', self._close_app)
        root.bind_all('<Control-v>', self._paste_maybe)
        root.bind_all('<Escape>', lambda e: self._on_escape())
        root.bind_all('<Control-a>', lambda e: self._on_ctrl_a())
        self._refresh_texts()
        w, h = self._default_size()
        self._center(w, h)
        self._page_t = time.time()
        self.root.after(16, self._tick)

    # -------------------------------------------------------------- 主题
    def _system_dark(self):
        if sys.platform != 'win32':
            return False
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize') as k:
                v, _ = winreg.QueryValueEx(k, 'AppsUseLightTheme')
            return not bool(v)
        except Exception:
            return False

    def _resolve_theme(self):
        if self.theme_pref == 'dark':
            return 'dark'
        if self.theme_pref == 'system':
            return 'dark' if self._system_dark() else 'light'
        return 'light'

    def _apply_theme(self):
        self.theme_name = self._resolve_theme()
        self.T = THEMES[self.theme_name]
        try:
            self.root.configure(bg=self.T['bg'])
            self.cv.configure(bg=self.T['bg'])
        except Exception:
            pass
        self.gfx.photo.clear()
        self.gfx.pil.clear()
        self._dirty = True

    # -------------------------------------------------------------- 窗口外壳
    def _apply_window_icon(self, win):
        try:
            ico = asset_path(os.path.join('lp', 'logo.ico'))
            if ico and sys.platform == 'win32':
                win.iconbitmap(ico)
            png = asset_path(os.path.join('lp', 'logo-64.png'))
            if png:
                self._icon_img = tk.PhotoImage(file=png)
                win.iconphoto(True, self._icon_img)
        except Exception:
            pass

    def _default_size(self):
        sw = max(800, self.root.winfo_screenwidth())
        sh = max(600, self.root.winfo_screenheight())
        s = min(sw * 0.90 / DU_W, sh * 0.86 / DU_H)
        s = max(0.60, min(1.25, s))
        return int(DU_W * s), int(DU_H * s)

    def _center(self, w, h):
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 3)
        self.root.geometry('%dx%d+%d+%d' % (w, h, x, y))
        self.root.minsize(int(MIN_W), int(MIN_W / ASPECT))

    def _build(self):
        r = self.root
        r.configure(bg=self.T['bg'])
        try:
            r.overrideredirect(sys.platform == 'win32')
        except Exception:
            pass
        self.cv = tk.Canvas(r, bg=self.T['bg'], highlightthickness=0, bd=0)
        self.cv.pack(fill='both', expand=True)
        self.cv.bind('<Configure>', lambda e: self._on_configure())
        self.cv.bind('<Motion>', self._on_motion)
        self.cv.bind('<Leave>', lambda e: self._set_hover(None))
        self.cv.bind('<Button-1>', self._on_click)
        self.cv.bind('<ButtonRelease-1>', self._on_release)
        self.cv.bind('<B1-Motion>', self._on_drag)
        self.cv.bind('<MouseWheel>', self._on_wheel)
        self.cv.bind('<Double-Button-1>', self._on_double)
        self._rects = {}
        self._hover = None
        self._photo = None
        self._round_corners()

    def _round_corners(self):
        if sys.platform != 'win32':
            return
        try:
            import ctypes
            user = ctypes.windll.user32
            hwnd = user.GetAncestor(self.root.winfo_id(), 2)
            if not hwnd:
                return
            pref = ctypes.c_int(2)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), 4)
        except Exception:
            pass

    def _hwnd(self):
        try:
            import ctypes
            user = ctypes.windll.user32
            user.GetAncestor.argtypes = (ctypes.c_void_p, ctypes.c_uint)
            user.GetAncestor.restype = ctypes.c_void_p
            return user.GetAncestor(self.root.winfo_id(), 2)
        except Exception:
            return None

    def _on_configure(self):
        w = self.cv.winfo_width()
        h = self.cv.winfo_height()
        if (w, h) != getattr(self, '_size', None):
            self._size = (w, h)
            self._resize_t = time.time()
            self._prewarm_done = False
            self._pages_prewarmed = False
        self._dirty = True

    # -------------------------------------------------------------- 预热图片缓存
    def _start_prewarm(self, w, h):
        """尺寸变化后在后台线程按新尺寸预先生成大图（PIL 层）。

        主线程渲染时直接命中缓存，不再为生成图片而卡住；算法与输出完全不变。
        """
        self._prewarm_gen = getattr(self, '_prewarm_gen', 0) + 1
        gen = self._prewarm_gen
        recipes = [(list(getattr(self, '_rec_cards', ())),
                    list(getattr(self, '_rec_texts', ())))]
        for pg, rc in getattr(self, '_rec_by_page', {}).items():
            if pg != self.page and rc not in recipes:
                recipes.append(rc)
        if not any(r[0] or r[1] for r in recipes):
            return
        try:
            threading.Thread(target=self._prewarm, args=(w, h, gen, recipes),
                             daemon=True).start()
        except Exception:
            pass

    # -------------------------------------------------------------- 预热其它页面
    def _prewarm_pages(self, sync=False):
        """把其它页面的图片也算好（只算 PIL，不创建 Tk 对象），
        这样第一次切到某页也不会卡。算法与输出完全不变。

        sync=True 时在主线程同步执行（启动时用，避免与渲染抢状态）。
        """
        self._pages_gen = getattr(self, '_pages_gen', 0) + 1
        gen = self._pages_gen
        try:
            w = self.cv.winfo_width()
            h = self.cv.winfo_height()
        except Exception:
            return
        if sync:
            self._prewarm_pages_worker(gen, w, h)
        else:
            try:
                threading.Thread(target=self._prewarm_pages_worker, args=(gen, w, h),
                                 daemon=True).start()
            except Exception:
                pass

    def _prewarm_pages_worker(self, gen, w, h):
        try:
            # 先等当前页的预热跑完，避免两边抢 CPU
            t0 = time.time()
            while getattr(self, '_prewarm_running', False) and time.time() - t0 < 3.0:
                time.sleep(0.05)
            for pg in ('compress', 'extract', 'progress', 'history', 'settings'):
                if gen != getattr(self, '_pages_gen', gen):
                    return
                if pg == self.page:
                    continue
                self._dry_render(pg, w, h)
        except Exception:
            pass

    def _dry_render(self, pg, w, h):
        """干跑某页绘制：假画布吞掉绘制调用，Gfx 只算 PIL 图进缓存。

        线程里不能碰 Tk，尺寸由主线程传入，文字截断与字体测量在干跑时跳过。
        """
        saved = None
        try:
            if w <= 1 or h <= 1:
                return
            s = min(w / DU_W, h / DU_H)
            saved = (self.cv, self.page, self._rects, self._dyn, self._static_cache,
                     self._static_used, self._static_new, self._rec_cards,
                     self._rec_texts, self.s, self.ox, self.oy, self._cy, self._hover)
            self._dry = True
            self.gfx.dry = True
            self.cv = _NullCanvas(w, h)
            self.page = pg
            self.s = s
            self.ox = (w - DU_W * s) / 2.0
            self.oy = (h - DU_H * s) / 2.0
            self._cy = 0.0
            self._rects = {}
            self._dyn = []
            self._static_cache = {}
            self._static_used = set()
            self._static_new = set()
            self._rec_cards = []
            self._rec_texts = []
            self._hover = None
            if pg == 'compress':
                self._draw_compress()
            elif pg == 'extract':
                self._draw_extract()
            elif pg == 'progress':
                self._draw_progress()
            elif pg == 'history':
                self._draw_history()
            elif pg == 'settings':
                self._draw_settings()
        except Exception:
            pass
        finally:
            self.gfx.dry = False
            self._dry = False
            try:
                if saved is not None:
                    self._rec_by_page[pg] = (list(self._rec_cards), list(self._rec_texts))
            except Exception:
                pass
            if saved is not None:
                (self.cv, self.page, self._rects, self._dyn, self._static_cache,
                 self._static_used, self._static_new, self._rec_cards, self._rec_texts,
                 self.s, self.ox, self.oy, self._cy, self._hover) = saved

    def _prewarm(self, w, h, gen, recipes):
        self._prewarm_running = True
        self._prewarm_t0 = time.time()
        try:
            from concurrent.futures import ThreadPoolExecutor
            s = min(w / DU_W, h / DU_H)
            g = self.gfx
            T = self.T
            dark = (self.theme_name == 'dark')
            ty = (h - DU_H * s) / 2.0 + TITLE_H * s
            jobs = [lambda: g.background_pil(w, h, dark),
                    lambda: g.rr_pil(w, max(2.0, ty), 0, fill=T['titlebar'])]
            for cards, texts in recipes:
                for (cw, ch, r, shadow) in cards:
                    jobs.append(lambda cw=cw, ch=ch, r=r, shadow=shadow: g.rr_pil(
                        cw * s, ch * s, r * s, fill=T['card'], line=T['card_line'],
                        line_w=max(1.0, s), shadow=T['card_shadow'] if shadow else None,
                        shadow_blur=16, shadow_dy=8, shadow_pad=28))
                for (txt, du, bold, color) in texts:
                    jobs.append(lambda t=txt, d=du, b=bold, c=color: g.text_pil(t, d * s, b, c))
            ex = ThreadPoolExecutor(max_workers=4)
            try:
                futs = []
                for j in jobs:
                    if gen != getattr(self, '_prewarm_gen', gen):
                        break
                    futs.append(ex.submit(j))
                for fu in futs:
                    try:
                        fu.result()
                    except Exception:
                        pass
            finally:
                ex.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
        finally:
            self._prewarm_running = False
            if gen == getattr(self, '_prewarm_gen', gen):
                self._prewarm_done = True

    # -------------------------------------------------------------- 缩放与坐标
    def X(self, du):
        return self.ox + du * self.s

    def Y(self, du):
        return self.oy + (du + self._cy) * self.s

    def L(self, du):
        return du * self.s

    def font(self, du, bold=False):
        px = max(9, int(round(du * self.s)))
        key = (px, bool(bold))
        f = self._font_cache.get(key)
        if f is None:
            import tkinter.font as tkfont
            f = tkfont.Font(family=FONT_FAMILY, size=-px,
                            weight='bold' if bold else 'normal')
            self._font_cache[key] = f
        return f

    def _measure(self, s, du, bold=False):
        key = (s, max(9, int(round(du * self.s))), bool(bold))
        v = self._measure_cache.get(key)
        if v is None:
            try:
                v = self.font(du, bold).measure(s)
            except Exception:
                v = len(s) * du * self.s
            if len(self._measure_cache) > 4000:
                self._measure_cache.clear()
            self._measure_cache[key] = v
        return v

    def _fit(self, s, du, bold, max_du):
        if not s:
            return s
        limit = max_du * self.s
        if self._measure(s, du, bold) <= limit:
            return s
        for i in range(len(s) - 1, 0, -1):
            t = s[:i] + '…'
            if self._measure(t, du, bold) <= limit:
                return t
        return '…'

    # -------------------------------------------------------------- 绘制基元
    def blit(self, photo, x, y, pad=0):
        if photo is None:
            return None
        return self.cv.create_image(round(self.X(x) - pad), round(self.Y(y) - pad),
                                    anchor='nw', image=photo)

    def text(self, x, y, s, du, color, anchor='w', bold=False, max_du=None):
        if not s:
            return
        if getattr(self, '_dry', False):
            # 干跑：只把文字图算进缓存，不做截断（要碰 Tk 测量）也不绘制
            self._rec_texts.append((s, du, bold, color))
            self.gfx.text_image(s, du * self.s, bold, color)
            return
        if max_du is not None:
            s = self._fit(s, du, bold, max_du)
        self._rec_texts.append((s, du, bold, color))
        img = self.gfx.text_image(s, du * self.s, bold, color)
        if img is None:
            self.cv.create_text(self.X(x), self.Y(y), text=s, fill=color,
                                font=self.font(du, bold), anchor=anchor)
            return
        ph, w, h = img
        ax = self.X(x) - (0 if anchor == 'w' else w if anchor == 'e' else w / 2.0)
        self.cv.create_image(round(ax), round(self.Y(y) - h / 2.0), anchor='nw', image=ph)

    def dot(self, cx, cy, r, color):
        d = self.L(r * 2)
        self.cv.create_image(round(self.X(cx) - d / 2), round(self.Y(cy) - d / 2),
                             anchor='nw', image=self.gfx.circle(d, d, color))

    def hit(self, name, x, y, w, h):
        self._rects.pop(name, None)  # 保证后绘制的控件在命中顺序最上层
        self._rects[name] = (self.X(x), self.Y(y), self.X(x + w), self.Y(y + h))

    # -------------------------------------------------------------- 静态图层缓存
    def _static_begin(self):
        if not hasattr(self, '_static_cache'):
            self._static_cache = {}
        self._static_used = set()
        self._static_new = set()

    def _static(self, key, draw):
        """背景/标题栏底/卡片这类不随状态变化的图层常驻画布，不再每帧重建。

        画面与逐帧重画完全一致，只是省掉重复的大图重建与贴图。
        """
        cache = self._static_cache
        items = cache.get(key)
        if items:
            alive = True
            for i in items:
                try:
                    self.cv.type(i)
                except Exception:
                    alive = False
                    break
            if alive:
                self._static_used.add(key)
                return items
        before = set(self.cv.find_all())
        draw()
        new = [i for i in self.cv.find_all() if i not in before]
        for i in new:
            self.cv.addtag_withtag('static', i)
        cache[key] = new
        self._static_new.update(new)
        self._static_used.add(key)
        return new

    def _static_end(self):
        cache = self._static_cache
        for k in list(cache.keys()):
            if k not in self._static_used:
                for i in cache[k]:
                    try:
                        self.cv.delete(i)
                    except Exception:
                        pass
                del cache[k]

    def card(self, x, y, w, h, r=20.0, shadow=True):
        self._rec_cards.append((w, h, r, shadow))

        def _draw():
            ph, pad = self.gfx.rr(self.L(w), self.L(h), self.L(r), fill=self.T['card'],
                                  line=self.T['card_line'], line_w=max(1.0, self.L(1.0)),
                                  shadow=self.T['card_shadow'] if shadow else None,
                                  shadow_blur=16, shadow_dy=8, shadow_pad=28)
            self.blit(ph, x, y, pad)

        if abs(self._cy) > 0.01:
            _draw()  # 页面过渡动画期间不缓存，避免图层错位
            return
        self._static(('card', int(round(self.X(x))), int(round(self.Y(y))),
                      int(round(self.L(w))), int(round(self.L(h))),
                      int(round(self.L(r))), bool(shadow), self.theme_name), _draw)

    def line_h(self, x, y, w, color=None, thick=1.0):
        self.cv.create_line(self.X(x), self.Y(y), self.X(x + w), self.Y(y),
                            fill=color or self.T['line'], width=max(1.0, self.L(thick)))

    def icon(self, name, x, y, size, tint=None):
        ph = self.gfx.tint(name, self.L(size), tint) if tint else self.gfx.icon(name, self.L(size))
        if ph is not None:
            self.blit(ph, x, y)

    # -------------------------------------------------------------- 动画
    def _anim_to(self, key, target, dur=0.26, ease='spring'):
        cur = self._anim_cur.get(key, target)
        if abs(cur - target) < 1e-6:
            return
        # 若正朝同一目标做同一时长/缓动的动画，保留原有起点与起始时间，
        # 绝不每帧重置 t0（否则 _draw_progress 里紧接的 _anim_get 只会拿到 1 微秒间隔，
        # 导致进度环与百分比永远卡在 0%）
        a = self._anims.get(key)
        if a and len(a) >= 5 and abs(a[1] - target) < 1e-6 and a[3] == dur and a[4] == ease:
            return
        self._anims[key] = (cur, target, time.time(), dur, ease)

    def _anim_get(self, key, target):
        a = self._anims.get(key)
        if not a:
            self._anim_cur[key] = target
            return target
        v0, v1, t0, dur = a[0], a[1], a[2], a[3]
        ease = a[4] if len(a) > 4 else 'spring'
        t = (time.time() - t0) / max(0.001, dur)
        if t >= 1.0:
            self._anim_cur[key] = v1
            del self._anims[key]
            return v1
        if ease == 'spring':
            # 轻微回弹的 easeOutBack：滑块到位时有一点弹性，不过冲
            c = 1.15
            u = t - 1.0
            k = 1.0 + (c + 1.0) * u ** 3 + c * u ** 2
        else:
            k = 1.0 - (1.0 - t) ** 5
        v = v0 + (v1 - v0) * k
        self._anim_cur[key] = v
        return v

    def _anim_active(self):
        return bool(self._anims)

    def _page_offset(self):
        t = (time.time() - self._page_t) / 0.30
        if t >= 1.0:
            return 0.0
        return (1.0 - t) ** 3 * 14.0

    def _stagger(self, k):
        """列表行依次进入：每行延迟 35ms 的上浮偏移，静止时为 0。"""
        t = (time.time() - self._page_t - k * 0.035) / 0.30
        if t >= 1.0:
            return 0.0
        if t <= 0.0:
            return 10.0
        return (1.0 - t) ** 3 * 10.0

    # -------------------------------------------------------------- 命中与事件
    def _hit(self, x, y):
        for name, r in reversed(list(self._rects.items())):
            if r[0] <= x <= r[2] and r[1] <= y <= r[3]:
                return name
        return None

    def _edge_at(self, x, y):
        w = self.cv.winfo_width()
        h = self.cv.winfo_height()
        m = 12
        mc = 20
        # 四角 20x20 热区优先，四边 12px 热区其次：避免上边框稍偏一点就落入标题栏移动
        if y <= mc and x <= mc:
            return 'nw'
        if y <= mc and x >= w - mc:
            return 'ne'
        if y >= h - mc and x <= mc:
            return 'sw'
        if y >= h - mc and x >= w - mc:
            return 'se'
        e = ''
        if y <= m:
            e += 'n'
        elif y >= h - m:
            e += 's'
        if x <= m:
            e += 'w'
        elif x >= w - m:
            e += 'e'
        return e

    # 只有这些控件带悬停样式；导航/分段器/开关/链接等变化时不必整页重绘
    _HOVER_VISUAL = ('item:', 'rm:', 'ent:', 'hrow:', 'close', 'min', 'max',
                     'start', 'ex_start', 'pause', 'cancel', 'background',
                     'pop:', 'set_save', 'set_reset', 'ex_choose',
                     'pick_archive', 'set:defdir', 'gh_star')

    def _hover_visual(self, name):
        return bool(name) and name.startswith(self._HOVER_VISUAL)

    def _set_hover(self, target):
        if target == self._hover:
            return
        old = self._hover
        self._hover = target
        try:
            self.cv.configure(cursor='hand2' if target else '')
        except Exception:
            pass
        if not (self._hover_visual(old) or self._hover_visual(target)):
            return  # 两侧都没有悬停样式：只换光标，不重绘
        now = time.time()
        if now - getattr(self, '_hover_t', 0.0) < 0.07:
            self._hover_pending = True  # 节流：70ms 内只允许一次悬停重绘
            return
        self._dirty = True

    def _on_motion(self, event):
        if self._drag:
            return
        ex, ey = _cv_event_xy(self, event)
        if self.popup:
            self._set_hover(self._hit(ex, ey))
            return
        edge = self._edge_at(ex, ey)
        if edge:
            cur = {'n': 'sb_v_double_arrow', 's': 'sb_v_double_arrow',
                   'e': 'sb_h_double_arrow', 'w': 'sb_h_double_arrow',
                   'ne': 'size_ne_sw', 'sw': 'size_ne_sw',
                   'nw': 'size_nw_se', 'se': 'size_nw_se'}.get(edge, '')
            try:
                self.cv.configure(cursor=cur)
            except Exception:
                pass
            return
        self._set_hover(self._hit(ex, ey))

    def _on_click(self, event):
        x, y = _cv_event_xy(self, event)
        if self.popup:
            self._popup_click(x, y)
            return
        if sys.platform == 'win32':
            edge = self._edge_at(x, y)
            if edge and not self._maximized:
                self._drag = ('resize', edge, event.x_root, event.y_root,
                              self.root.winfo_width(), self.root.winfo_height(),
                              self.root.winfo_x(), self.root.winfo_y())
                return
        name = self._hit(x, y)
        if name is None:
            if sys.platform == 'win32' and y < self.oy + TITLE_H * self.s and not self._maximized:
                self._drag = ('move', event.x_root - self.root.winfo_x(),
                              event.y_root - self.root.winfo_y())
            return
        self._press = name
        self._dirty = True
        self._activate(name, event)

    def _on_release(self, _event=None):
        self._drag = None
        if self._press is not None:
            self._press = None
            self._dirty = True

    def _on_drag(self, event):
        d = self._drag
        if not d:
            return
        if d[0] == 'move':
            self.root.geometry('+%d+%d' % (event.x_root - d[1], event.y_root - d[2]))
            return
        _, edge, x0, y0, w0, h0, wx, wy = d
        dx, dy = event.x_root - x0, event.y_root - y0
        nw, nh = float(w0), float(h0)
        if 'e' in edge:
            nw = w0 + dx
        if 'w' in edge:
            nw = w0 - dx
        if 's' in edge:
            nh = h0 + dy
        if 'n' in edge:
            nh = h0 - dy
        if 'e' in edge or 'w' in edge:
            nh = nw / ASPECT
        else:
            nw = nh * ASPECT
        nw = max(MIN_W, min(MAX_W, nw))
        nh = nw / ASPECT
        nx = wx + (w0 - nw) if 'w' in edge else wx
        ny = wy + (h0 - nh) if 'n' in edge else wy
        # 纯上下边缘拖动：固定底边/顶边，宽度以窗口中心对称扩展，避免单边外扩像窗口在移动
        if edge in ('n', 's'):
            nx = wx + (w0 - nw) / 2.0
        elif edge in ('w', 'e'):
            ny = wy + (h0 - nh) / 2.0
        self.root.geometry('%dx%d+%d+%d' % (int(nw), int(nh), int(nx), int(ny)))

    def _on_double(self, event):
        if sys.platform == 'win32' and event.y < self.oy + TITLE_H * self.s and self._hit(event.x, event.y) is None:
            self._toggle_max()

    def _on_wheel(self, event):
        delta = -1 if event.delta > 0 else 1
        if self.popup:
            return
        if self.page == 'compress':
            self._scroll_by('compress', delta, len(self.items), 4)
        elif self.page == 'extract' and self.archive:
            self._scroll_by('extract', delta, len(self.archive['entries']), 5)
        elif self.page == 'history':
            self.h_page = max(1, min(self._h_pages(), self.h_page + delta))
            self._dirty = True

    def _scroll_by(self, key, delta, total, visible):
        cur = self._scroll.get(key, 0)
        cur = max(0, min(max(0, total - visible), cur + delta))
        if cur != self._scroll.get(key, 0):
            self._scroll[key] = cur
            self._dirty = True

    def _on_escape(self):
        if self.popup:
            cb = self.popup.get('on_cancel')
            self._close_popup()
            if cb:
                cb()
        elif self.busy:
            self.do_cancel()

    def _on_ctrl_a(self):
        if self.page == 'extract' and self.archive and not self.busy:
            if len(self.sel) == len(self.archive['entries']):
                self.sel.clear()
            else:
                self.sel = set(range(len(self.archive['entries'])))
            self._dirty = True

    # -------------------------------------------------------------- 窗口控制
    def _toggle_max(self):
        if self._maximized:
            self._maximized = False
            if self._geom:
                self.root.geometry(self._geom)
            return
        self._geom = self.root.geometry()
        self._maximized = True
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        self.root.geometry('%dx%d+0+0' % (sw, sh))

    def _minimize(self):
        if sys.platform == 'win32':
            try:
                import ctypes
                hwnd = self._hwnd()
                if hwnd:
                    ctypes.windll.user32.ShowWindow(hwnd, 6)
                    return
            except Exception:
                pass
        try:
            self.root.iconify()
        except Exception:
            pass

    def _close_app(self):
        if self.busy:
            def _really_close():
                self.do_cancel()
                try:
                    self.root.destroy()
                except Exception:
                    pass
            self._confirm(tr('ask_cancel'), on_ok=_really_close)
            return
        try:
            self.root.destroy()
        except Exception:
            pass

    # -------------------------------------------------------------- 拖放
    def _enable_drag_drop(self):
        """Native C drop hook + timer polling (no Python callback inside Tcl native mainloop).

        A Python ctypes SetWindowSubclass callback runs inside Tcl's GIL-released native
        message loop and aborts on Python 3.14 with PyEval_RestoreThread GIL mismatch.
        lp_drop_hook.dll handles WM_DROPFILES purely in C; we poll its queue here.
        """
        if sys.platform != 'win32':
            return False
        try:
            import ctypes as ct
            from ctypes import wintypes as wt
            cands = []
            if getattr(sys, 'frozen', False):
                mp = getattr(sys, '_MEIPASS', None)
                if mp:
                    cands.append(os.path.join(mp, 'lp_drop_hook.dll'))
                exe_d = os.path.dirname(os.path.abspath(sys.executable))
                cands.append(os.path.join(exe_d, '_internal', 'lp_drop_hook.dll'))
            cands.append(os.path.join(HERE, 'lp_drop_hook.dll'))
            repo_root = os.path.dirname(HERE)
            cands.append(os.path.join(repo_root, 'build', 'lp_drop_hook.dll'))
            cands.append(os.path.join(repo_root, 'shell_ext', 'build', 'lp_drop_hook.dll'))
            dll_path = next((c for c in cands if os.path.isfile(c)), None)
            if not dll_path:
                return False

            self.root.update_idletasks()
            user = ct.WinDLL('user32', use_last_error=True)
            user.GetAncestor.argtypes = (wt.HWND, wt.UINT)
            user.GetAncestor.restype = wt.HWND
            hwnd = user.GetAncestor(self.root.winfo_id(), 2)
            if not hwnd:
                return False

            dll = ct.CDLL(dll_path)
            dll.lp_drop_install.argtypes = [ct.c_void_p]
            dll.lp_drop_install.restype = ct.c_int
            dll.lp_drop_poll.argtypes = [wt.LPWSTR, ct.c_int]
            dll.lp_drop_poll.restype = ct.c_int
            dll.lp_drop_uninstall.argtypes = []
            dll.lp_drop_uninstall.restype = None
            if not dll.lp_drop_install(hwnd):
                return False
            self._drop_dll = dll  # keep loaded for process lifetime

            def poll_drop():
                try:
                    if not self.root.winfo_exists():
                        return
                except Exception:
                    try:
                        dll.lp_drop_uninstall()
                    except Exception:
                        pass
                    return
                if getattr(self, '_closing', False):
                    try:
                        dll.lp_drop_uninstall()
                    except Exception:
                        pass
                    return
                try:
                    buf = ct.create_unicode_buffer(65536)
                    for _ in range(8):
                        n = dll.lp_drop_poll(buf, 65536)
                        if n <= 0:
                            break
                        raw = ct.wstring_at(buf, n)
                        paths = [s for s in raw.split('\x00') if s]
                        if paths:
                            try:
                                self._on_drop(paths)
                            except Exception:
                                pass
                except Exception:
                    pass
                try:
                    if self.root.winfo_exists():
                        self._drop_poll_id = self.root.after(50, poll_drop)
                except Exception:
                    pass

            self._drop_poll_id = self.root.after(50, poll_drop)
            return True
        except Exception:
            return False

    def _on_drop(self, files):
        paths = []
        for f in files or []:
            try:
                paths.append(f.decode('utf-8', 'replace') if isinstance(f, bytes) else str(f))
            except Exception:
                pass
        paths = [p for p in paths if p and os.path.exists(p)]
        if not paths:
            return
        if self.busy:
            self._toast_show(tr('drop_busy'))
            return
        if self.popup:
            return
        archives = [p for p in paths if os.path.isfile(p) and archive_kind(p)]
        if self.page == 'extract' or (archives and len(paths) == 1 and self.page != 'compress'):
            self.open_archive(archives[0] if archives else paths[0])
            return
        if archives and len(paths) == 1:
            self.open_archive(archives[0])
            return
        for p in paths:
            if os.path.isfile(p) and archive_kind(p):
                self.open_archive(p)
                return
        self.add_items(paths)

    def _paste_maybe(self, event):
        if isinstance(event.widget, (tk.Entry, tk.Text)) or self.busy or self.popup:
            return
        try:
            text = self.root.clipboard_get()
        except Exception:
            return
        for ln in text.splitlines():
            p = ln.strip().strip('"')
            if p and os.path.exists(p):
                if os.path.isfile(p) and archive_kind(p):
                    self.open_archive(p)
                else:
                    self.add_items([p])
                return

    # --------------------------------------------------------------------------- 估算
EST_SAMPLE = 4 << 20


def _sample_file(paths, limit):
    """把若干文件按比例抽样拼成一个临时文件，返回 (临时路径, 字节数)。"""
    files = []
    for p in paths:
        if os.path.isdir(p):
            for r, _, fs in os.walk(p):
                for f in fs:
                    fp = os.path.join(r, f)
                    try:
                        files.append((fp, os.path.getsize(fp)))
                    except OSError:
                        pass
        else:
            try:
                files.append((p, os.path.getsize(p)))
            except OSError:
                pass
    files = [f for f in files if f[1] > 0]
    if not files:
        return None, 0
    total = sum(s for _, s in files)
    fd, tmp = tempfile.mkstemp(prefix='lp-est-', suffix='.bin')
    written = 0
    try:
        with os.fdopen(fd, 'wb') as out:
            for fp, sz in files:
                if written >= limit:
                    break
                take = max(4096, int(limit * sz / total)) if total > limit else sz
                take = min(take, sz, limit - written)
                if take <= 0:
                    continue
                try:
                    with open(fp, 'rb') as f:
                        out.write(f.read(take))
                    written += take
                except OSError:
                    pass
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return None, 0
    if written <= 0:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return None, 0
    return tmp, written


def _zpg_flags(backend, level, v16):
    if backend == 'legacy':
        return []
    flags = ['--gpu' if backend == 'gpu' else '--cpu-pipeline']
    if v16 and str(level) in ('4', '5'):
        flags.append('--v16')
    return flags


def estimate_size(paths, level, backend, fmt, total, v16=False):
    """抽样压缩后按比例外推整体大小；失败返回 None。"""
    if total <= 0:
        return 0
    if fmt == 'pak':
        return total
    core = find_exe(CORE_NAME)
    if not core:
        return None
    src, sample = _sample_file(paths, EST_SAMPLE)
    if not src or sample <= 0:
        return None
    out = src + '.est'
    try:
        flags = _zpg_flags(backend, level, v16)
        cmd = build_cmd('core', 'c', core, src, out, 2, level, flags)
        p = subprocess.run(cmd, capture_output=True, timeout=180, creationflags=CW,
                           env=child_env(''))
        if p.returncode != 0 or not os.path.exists(out):
            return None
        ratio = os.path.getsize(out) / float(sample)
        ratio = max(0.0005, min(1.2, ratio))
        return int(total * ratio)
    except Exception:
        return None
    finally:
        for f in (src, out):
            try:
                os.remove(f)
            except OSError:
                pass


# --------------------------------------------------------------------------- App：状态
def _app_state_methods(cls):
    return cls


class _StateMixin:
    # -------------------------------------------------------------- 文件列表
    def add_items(self, paths):
        if self.busy or self.popup:
            return
        added = 0
        for p in paths:
            try:
                p = os.path.abspath(p)
            except Exception:
                continue
            if not os.path.exists(p):
                continue
            if any(it['path'] == p for it in self.items):
                continue
            icon, tkey = file_kind(p)
            self.items.append({'path': p, 'name': os.path.basename(p.rstrip('\\/')) or p,
                               'size': 0, 'files': 0, 'icon': icon, 'tkey': tkey,
                               'ext': os.path.splitext(p)[1].lower().lstrip('.'),
                               'scanning': True})
            added += 1
        if not added:
            return
        self.src = self.items[0]['path']
        self.is_archive = False
        self.archive_kind = None
        self._scan_all()
        self._est = None
        self._est_key = None
        self._dirty = True

    def _scan_all(self):
        self._scan_gen += 1
        gen = self._scan_gen
        snap = [(i, it['path']) for i, it in enumerate(self.items) if it.get('scanning')]
        if not snap:
            return
        threading.Thread(target=self._scan_worker, args=(gen, snap), daemon=True).start()

    def _scan_worker(self, gen, snap):
        for idx, p in snap:
            n, t = 0, 0
            try:
                if os.path.isdir(p):
                    for r, _, fs in os.walk(p):
                        for f in fs:
                            try:
                                t += os.path.getsize(os.path.join(r, f))
                                n += 1
                            except OSError:
                                pass
                else:
                    t = os.path.getsize(p)
                    n = 1
            except OSError:
                pass
            self._uiq.put(('scan', gen, idx, n, t))

    def remove_item(self, idx):
        if self.busy:
            return
        if 0 <= idx < len(self.items):
            self._scan_gen += 1  # 旧扫描结果作废，防止下标错位回填
            self.items.pop(idx)
            self.src = self.items[0]['path'] if self.items else ''
            self._scroll['compress'] = max(0, min(self._scroll.get('compress', 0),
                                                   max(0, len(self.items) - 4)))
            self._est = None
            self._est_key = None
            self._dirty = True
            self._scan_all()

    def clear_items(self):
        if self.busy:
            return
        self._scan_gen += 1
        self.items = []
        self.src = ''
        self._scroll['compress'] = 0
        self._est = None
        self._est_key = None
        self._dirty = True

    def total_size(self):
        return sum(it['size'] for it in self.items)

    # -------------------------------------------------------------- 参数
    def _ext(self):
        if self.fmt == 'zip':
            return '.zip'
        if self.fmt == '7z':
            return '.7z'
        if self.fmt == 'pak' or self.engine == 'pack':
            return '.pak'
        if self.fmt == 'zp' or self.backend == 'legacy':
            return '.zp'
        return '.zpg'

    def _output_path(self, src=None):
        src = self.src if src is None else src
        base = src.rstrip('\\/')
        name = os.path.basename(base) or 'archive'
        outdir = self.settings.get('out_dir') or os.path.dirname(base)
        return os.path.join(outdir, name + self._ext())

    def _level_code(self):
        return self.level

    def _threads(self):
        t = int(self.settings.get('threads', 0) or 0)
        if t <= 0:
            t = min(os.cpu_count() or 8, 24)
        return max(1, min(24, t))

    def set_level(self, code):
        if self.busy or code not in ('1', '2', '3', '4', '5'):
            return
        self.level = code
        self._anim_to('seg_level', int(code) - 1)
        self._est = None
        self._est_key = None
        self._dirty = True

    def set_backend(self, mode):
        if self.busy or mode not in ('gpu', 'cpu', 'legacy'):
            return
        if sys.platform != 'win32' and mode == 'gpu':
            mode = 'cpu'
            try:
                self._toast_show('GPU DirectCompute 仅支持 Windows，已自动使用 CPU 增强模式' if getattr(self, '_lang', 'zh') != 'en' else 'GPU DirectCompute is Windows-only; using CPU enhanced mode')
            except Exception:
                pass
        self.backend = mode
        if mode == 'legacy':
            self.fmt = 'zp'
            self.engine = 'core'
        else:
            if self.fmt in ('zp', 'pak'):
                self.fmt = 'zpg'
            self.engine = 'core'
        self._anim_to('seg_mode', {'gpu': 0, 'cpu': 1, 'legacy': 2}[mode])
        self._anim_to('seg_fmt', {'zpg': 0, 'zp': 1, 'pak': 2, 'zip': 3, '7z': 4}.get(self.fmt, 0))
        self._est = None
        self._est_key = None
        self._dirty = True

    def set_fmt(self, fmt):
        if self.busy or fmt not in ('zpg', 'zp', 'pak', 'zip', '7z'):
            return
        self.fmt = fmt
        if fmt == 'pak':
            self.engine = 'pack'
        elif fmt == 'zp':
            self.engine = 'core'
            self.backend = 'legacy'
        elif fmt in ('zip', '7z'):
            self.engine = 'core'
            if self.backend == 'legacy':
                self.backend = 'gpu'
        else:
            self.engine = 'core'
            if self.backend == 'legacy':
                self.backend = 'gpu'
        self._anim_to('seg_fmt', {'zpg': 0, 'zp': 1, 'pak': 2, 'zip': 3, '7z': 4}[fmt])
        self._anim_to('seg_mode', {'gpu': 0, 'cpu': 1, 'legacy': 2}[self.backend])
        self._est = None
        self._est_key = None
        self._dirty = True

    # -------------------------------------------------------------- 归档
    def open_archive(self, path):
        if self.busy:
            return
        try:
            path = os.path.abspath(path)
        except Exception:
            return
        kind = archive_kind(path)
        if not kind:
            self._toast_show(tr('ex_not_archive'))
            return
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
        self.ex_password = ''
        self.archive = {'path': path, 'name': os.path.basename(path), 'kind': kind,
                        'size': size, 'entries': None, 'encrypted': is_encrypted(path),
                        'loading': True}
        self.is_archive = True
        self.archive_kind = kind
        self.src = path
        self.sel = set()
        self._scroll['extract'] = 0
        self.set_page('extract')
        self._ent_gen += 1
        gen = self._ent_gen
        threading.Thread(target=self._entries_worker, args=(path, gen), daemon=True).start()

    def _entries_worker(self, path, gen):
        ent = list_archive(path, self.ex_password)
        self._uiq.put(('entries', gen, ent))

    def _sel_stats(self):
        if not self.archive or not self.archive.get('entries'):
            return 0, 0
        n, sz = 0, 0
        for i, e in enumerate(self.archive['entries']):
            if i in self.sel:
                n += 1
                sz += e['size']
        return n, sz

    # -------------------------------------------------------------- 估算
    def _est_key_now(self):
        return (tuple((it['path'], it['size']) for it in self.items),
                self.level, self.backend, self.fmt, self.settings.get("zpg_v16", False))

    def _maybe_estimate(self):
        if self.page != 'compress' or self.busy or not self.items:
            return
        if any(it.get('scanning') for it in self.items):
            return
        key = self._est_key_now()
        if key == self._est_key or self._est_busy:
            return
        # 防抖：参数连续变动时等稳定 0.35s 再抽样，避免后台压缩抢 CPU 拖慢界面
        now = time.time()
        if key != getattr(self, '_est_pend_key', None):
            self._est_pend_key = key
            self._est_pend_t = now
            return
        if now - getattr(self, '_est_pend_t', 0.0) < 0.35:
            return
        self._est_pend_key = None
        self._est_key = key
        self._est_busy = True
        paths = [it['path'] for it in self.items]
        total = self.total_size()
        threading.Thread(target=self._est_worker,
                         args=(key, paths, self.level, self.backend, self.fmt, total),
                         daemon=True).start()

    def _est_worker(self, key, paths, level, backend, fmt, total):
        val = estimate_size(paths, level, backend, fmt, total, v16=key[-1])
        self._uiq.put(('est', key, val))

    # -------------------------------------------------------------- 设置
    def _persist(self):
        st = dict(self.settings)
        st.update({'language': _current_lang, 'level': self.level, 'backend': self.backend,
                   'engine': self.engine, 'fmt': self.fmt, 'theme': self.theme_pref})
        self.settings = st
        return save_settings(st)

    def _toast_show(self, msg, dur=2.2):
        self.toast = (msg, time.time() + dur, time.time())
        self._dirty = True

    def set_page(self, p):
        if p == self.page:
            return
        self.page = p
        self._page_t = time.time()
        order = ['compress', 'extract', 'history', 'settings']
        self._anim_to('nav', order.index(p if p in order else 'compress'))
        self._dirty = True

    def _refresh_texts(self):
        try:
            self.root.title('%s %s' % (tr('app_name'), tr('app_sub')))
        except Exception:
            pass
        self._dirty = True

    # -------------------------------------------------------------- 选择器
    def _pick_files(self):
        if self.busy:
            return
        ps = filedialog.askopenfilenames()
        if ps:
            self.add_items(list(ps))

    def _pick_folder(self):
        if self.busy:
            return
        p = filedialog.askdirectory()
        if p:
            self.add_items([p])

    def _pick_archive(self):
        if self.busy:
            return
        p = filedialog.askopenfilename(
            filetypes=[('归档', '*.zpg *.zp *.pak *.zip *.7z'), ('All files', '*.*')])
        if p:
            self.open_archive(p)

    def _drop_menu(self, event):
        if self.busy:
            return
        m = tk.Menu(self.root, tearoff=0, bg='#ffffff', fg='#1c1e1f',
                    activebackground='#e6efff', activeforeground='#1c1e1f',
                    font=self.font(17), bd=0, relief='flat')
        m.add_command(label=tr('add_file'), command=self._pick_files)
        m.add_command(label=tr('add_folder'), command=self._pick_folder)
        try:
            m.tk_popup(event.x_root, event.y_root)
        except Exception:
            pass
        finally:
            try:
                m.grab_release()
            except Exception:
                pass


# --------------------------------------------------------------------------- App：绘制
class _UiMixin:
    # -------------------------------------------------------------- 背景与标题栏
    def _draw_bg(self, w, h):
        ph = self.gfx.background(w, h, dark=(self.theme_name == 'dark'))
        if ph is None:
            return
        self._static(('bg', int(w), int(h), self.theme_name),
                     lambda: self.cv.create_image(0, 0, anchor='nw', image=ph))

    def _draw_titlebar(self):
        T = self.T
        self._cy = 0.0
        w = self.cv.winfo_width()
        ty = self.oy + TITLE_H * self.s

        def _strip():
            ph, pad = self.gfx.rr(w, max(2.0, ty), 0, fill=T['titlebar'])
            self.cv.create_image(0, 0, anchor='nw', image=ph)
            self.cv.create_line(0, ty, w, ty, fill=_tk(T['titlebar_line']), width=1)

        self._static(('tb', int(w), int(round(ty)), self.theme_name), _strip)

        if sys.platform == 'win32':
            for cx, key, col in ((39.0, 'close', T['traffic'][0]),
                                 (72.0, 'min', T['traffic'][1]),
                                 (105.0, 'max', T['traffic'][2])):
                r = 9.5
                self.dot(cx, 39.5, r, col)
                self.hit(key, cx - 13, 26, 26, 27)
                # 关闭/最小化/最大化符号常驻显示（×、-、+），不再仅悬停出现
                lw = max(1.2, self.L(1.6))
                if key == 'close':
                    self.cv.create_line(self.X(cx - 4), self.Y(35.5), self.X(cx + 4), self.Y(43.5),
                                        fill='#7a1f1f', width=lw)
                    self.cv.create_line(self.X(cx + 4), self.Y(35.5), self.X(cx - 4), self.Y(43.5),
                                        fill='#7a1f1f', width=lw)
                elif key == 'min':
                    self.cv.create_line(self.X(cx - 4.5), self.Y(39.5), self.X(cx + 4.5), self.Y(39.5),
                                        fill='#7a5a12', width=lw)
                else:
                    self.cv.create_line(self.X(cx - 4.5), self.Y(39.5), self.X(cx + 4.5), self.Y(39.5),
                                        fill='#2c6b1b', width=lw)
                    self.cv.create_line(self.X(cx), self.Y(35), self.X(cx), self.Y(44),
                                        fill='#2c6b1b', width=lw)

        if sys.platform != 'win32':
            # Leave room for native macOS/Linux title bar buttons on the left; hide extra custom min2 line on right.
            pass

        ph, pad = self.gfx.rr(self.L(52), self.L(52), self.L(14), fill=T['card'],
                              line=T['card_line'], shadow=T['card_shadow'],
                              shadow_blur=8, shadow_dy=3, shadow_pad=12)
        self.blit(ph, 142, 13, pad)
        self.icon('logo', 148, 19, 40)
        self.text(216, 30, tr('app_name'), 23, T['ink'], 'w', bold=True)
        self.text(216, 53, tr('app_sub'), 14, T['muted'], 'w')

        self._draw_nav()

        self.icon('search', 1675, 27, 24, tint=T['muted'])
        self.hit('search', 1668, 22, 38, 36)
        if sys.platform == 'win32':
            self.cv.create_line(self.X(1735), self.Y(39.5), self.X(1753), self.Y(39.5),
                                fill=T['muted'], width=max(1.5, self.L(2.0)))
            self.hit('min2', 1728, 22, 32, 36)

    def _draw_nav(self):
        T = self.T
        x, y, w, h = 630.0, 16.0, 524.0, 48.0
        ph, pad = self.gfx.rr(self.L(w), self.L(h), self.L(h / 2), fill=T['seg_track'])
        self.blit(ph, x, y, pad)
        tabs = [('compress', 'nav_compress'), ('extract', 'nav_extract'),
                ('history', 'nav_history'), ('settings', 'nav_settings')]
        cur = self.page if self.page in ('compress', 'extract', 'history', 'settings') else 'compress'
        idx = [t[0] for t in tabs].index(cur)
        pos = self._anim_get('nav', float(idx))
        sw = w / 4.0
        pill, pad2 = self.gfx.rr(self.L(sw - 8), self.L(h - 8), self.L((h - 8) / 2),
                                 fill=T['seg_pill'], shadow=T['seg_pill_shadow'],
                                 shadow_blur=6, shadow_dy=2, shadow_pad=12)
        _it = self.blit(pill, x + pos * sw + 4, y + 4, pad2)
        self._dyn.append(('pill', 'nav', _it, x, y, sw, 4.0, pad2))
        for i, (key, tkey) in enumerate(tabs):
            cx = x + (i + 0.5) * sw
            sel = (i == idx)
            self.text(cx, y + h / 2, tr(tkey), 17, T['seg_ink'] if sel else T['seg_muted'],
                      'center', bold=sel)
            self.hit('nav:' + key, x + i * sw, y, sw, h)

    # -------------------------------------------------------------- 通用控件
    def _seg(self, key, x, y, w, h, items, cur, anim=None, du=17):
        T = self.T
        ph, pad = self.gfx.rr(self.L(w), self.L(h), self.L(h / 2), fill=T['seg_track'])
        self.blit(ph, x, y, pad)
        n = len(items)
        sw = w / float(n)
        vals = [v for v, _ in items]
        idx = vals.index(cur) if cur in vals else 0
        pos = self._anim_get(anim, float(idx)) if anim else float(idx)
        inset = 3.0
        pill, pad2 = self.gfx.rr(self.L(sw - 2 * inset), self.L(h - 2 * inset),
                                 self.L((h - 2 * inset) / 2), fill=T['seg_pill'],
                                 shadow=T['seg_pill_shadow'], shadow_blur=6, shadow_dy=2,
                                 shadow_pad=12)
        _it = self.blit(pill, x + pos * sw + inset, y + inset, pad2)
        if anim:
            self._dyn.append(('pill', anim, _it, x, y, sw, inset, pad2))
        for i, (val, label) in enumerate(items):
            cx = x + (i + 0.5) * sw
            sel = (i == idx)
            self.text(cx, y + h / 2, label, du, T['seg_ink'] if sel else T['seg_muted'],
                      'center', bold=sel)
            self.hit('%s:%s' % (key, val), x + i * sw, y, sw, h)

    def _toggle(self, name, x, y, on, anim=None):
        T = self.T
        w, h = 48.0, 28.0
        v = self._anim_get(anim, 1.0 if on else 0.0) if anim else (1.0 if on else 0.0)
        track = _mix(T['seg_track'], T['accent'], v)
        ph, pad = self.gfx.rr(self.L(w), self.L(h), self.L(h / 2), fill=track)
        _track_it = self.blit(ph, x, y, pad)
        kr = 11.0
        kx = x + 14.0 + v * (w - 28.0)
        # 滑动途中旋钮横向拉伸一点，静止时恢复正圆
        stretch = 1.0 + 0.28 * math.sin(math.pi * max(0.0, min(1.0, v))) \
            if anim and anim in self._anims else 1.0
        kw, kh = self.L(kr * 2 * stretch), self.L(kr * 2)
        _knob_it = self.cv.create_image(round(self.X(kx) - kw / 2),
                                        round(self.Y(y + h / 2) - kh / 2),
                                        anchor='nw', image=self.gfx.circle(kw, kh, '#ffffff'))
        if anim:
            self._dyn.append(('toggle', anim, _track_it, _knob_it, x, y))
        self.hit(name, x - 4, y - 4, w + 8, h + 8)

    def _button(self, name, x, y, w, h, label, kind='dark', icon_name=None, enabled=True, du=19):
        T = self.T
        hov = (self._hover == name)
        if self._press == name and enabled:
            # 按压反馈：整体内缩约 1.5%，松手恢复，外观不变
            x, y, w, h = x + w * 0.008, y + h * 0.03, w * 0.984, h * 0.94
        if kind == 'dark':
            if not enabled:
                top, bot, fg = T['line'], T['line'], T['faint']
            else:
                top, bot = ((T['btn_top_hover'], T['btn_bot_hover']) if hov
                            else (T['btn_top'], T['btn_bot']))
                fg = '#ffffff'
            ph, pad = self.gfx.rr(self.L(w), self.L(h), self.L(14), grad=(top, bot),
                                  shadow=(20, 30, 50, 46) if enabled else None,
                                  shadow_blur=10, shadow_dy=4, shadow_pad=16)
            self.blit(ph, x, y, pad)
        else:
            fg = T['ink'] if enabled else T['faint']
            ph, pad = self.gfx.rr(self.L(w), self.L(h), self.L(14),
                                  fill=T['btn_ghost_hover'] if hov else T['btn_ghost'],
                                  line=T['btn_ghost_line'], line_w=max(1.0, self.L(1.0)),
                                  shadow=T['card_shadow'], shadow_blur=8, shadow_dy=3,
                                  shadow_pad=14)
            self.blit(ph, x, y, pad)
        cx = x + w / 2.0
        if icon_name:
            iw = 22.0
            tw = self._measure(label, du, True) / max(0.01, self.s)
            total = iw + 8 + tw
            ix = cx - total / 2.0
            self.icon(icon_name, ix, y + h / 2 - iw / 2, iw, tint=fg)
            self.text(ix + iw + 8, y + h / 2, label, du, fg, 'w', bold=True)
        else:
            self.text(cx, y + h / 2, label, du, fg, 'center', bold=True)
        if enabled:
            self.hit(name, x, y, w, h)

    def _field(self, x, y, w, h, focus=False):
        T = self.T
        ph, pad = self.gfx.rr(self.L(w), self.L(h), self.L(12), fill=T['field'],
                              line=T['field_focus'] if focus else T['field_line'],
                              line_w=max(1.0, self.L(1.6 if focus else 1.0)))
        self.blit(ph, x, y, pad)

    def _sync_entry(self, which, x, y, w, h, show=True):
        if getattr(self, '_dry', False):
            return None
        ent = self._entries.get(which)
        if ent is None:
            ent = tk.Entry(self.cv, bd=0, highlightthickness=0, relief='flat')
            ent.bind('<KeyRelease>', lambda ev, k=which: self._on_entry_key(k))
            ent.bind('<FocusIn>', lambda ev, k=which: self._on_entry_focus(k, True))
            ent.bind('<FocusOut>', lambda ev, k=which: self._on_entry_focus(k, False))
            if which == 'pwpop':
                ent.bind('<Return>', lambda ev: self._popup_click(-1, -1, force='pop:ok'))
            self._entries[which] = ent
        if not show:
            if self._ent_geom.get(which) is not None:
                ent.place_forget()
                self._ent_geom[which] = None
            return ent
        want = self.password if which == 'pw' else (self.h_query if which == 'search' else None)
        if want is not None and ent.get() != want and self.root.focus_get() is not ent:
            ent.delete(0, 'end')
            if want:
                ent.insert(0, want)
        geom = (int(self.X(x)), int(self.Y(y)), max(10, int(self.L(w))), max(10, int(self.L(h))))
        if self._ent_geom.get(which) != geom:
            ent.place(x=geom[0], y=geom[1], width=geom[2], height=geom[3])
            self._ent_geom[which] = geom
        try:
            ent.configure(font=self.font(17), bg=self.T['field'], fg=self.T['ink'],
                          insertbackground=self.T['ink'],
                          show='' if (which not in ('pw', 'pwpop') or self._pw_visible) else '●')
        except Exception:
            pass
        return ent

    def _on_entry_key(self, which):
        ent = self._entries.get(which)
        if ent is None:
            return
        val = ent.get()
        if which == 'pw':
            self.password = val
            self._dirty = True
        elif which == 'search':
            self.h_query = val
            self.h_page = 1
            self._dirty = True

    def _on_entry_focus(self, which, on):
        if which == 'pw':
            self._pw_focus = on
        else:
            self._search_focus = on
        self._dirty = True

    def _focus_entry(self, which):
        ent = self._entries.get(which)
        if ent is not None:
            try:
                ent.focus_set()
            except Exception:
                pass

    def _spinner(self, x, y, color):
        t = time.time() * 6.0
        for i in range(3):
            a = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(t - i * 0.9))
            col = _mix(color, self.T['bg'], 1.0 - a)
            self.dot(x + i * 9 + 3, y, 3, _tk(col))

    # -------------------------------------------------------------- 压缩页
    def _draw_compress(self):
        T = self.T
        self._cy = self._page_offset()
        dx, dy, dw, dh = 121.0, 110.0, 1541.0, 288.0
        hov = (self._hover == 'drop')
        phase = (round((time.time() * 40.0 % 27.0) / 27.0 * 12) % 12) * 27.0 / 12 if hov else 0.0
        ph = self.gfx.dashed(self.L(dw), self.L(dh), self.L(24),
                             T['accent'] if hov else '#aeb8c6',
                             width=max(1.5, self.L(2.2)), dash=16, gap=11, phase=phase,
                             fill=T['accent_soft'] if hov else None)
        _dash_it = self.blit(ph, dx, dy)
        self.hit('drop', dx, dy, dw, dh)
        cx = dx + dw / 2.0
        cy = dy + 105.0
        pulse = 3.0 * (0.5 + 0.5 * math.sin(time.time() * 4.2)) if hov else 0.0
        _d = self.L(104 + pulse * 2)
        _circ_it = self.cv.create_image(round(self.X(cx) - _d / 2), round(self.Y(cy) - _d / 2),
                                        anchor='nw', image=self.gfx.circle(_d, _d, T['accent_soft']))
        bob = 3.0 * math.sin(time.time() * 4.2) if hov else 0.0
        _icon_it = self.blit(self.gfx.drop_icon(self.L(46), T['accent']), cx - 23, cy - 23 + bob)
        self._dyn.append(('drop', _dash_it, _circ_it, _icon_it, dx, dy, dw, dh, cx, cy))
        self.text(cx, dy + 194, tr('drop_title'), 28, T['ink'], 'center', bold=True)
        a, b, c = tr('drop_sub_a'), tr('drop_sub_link'), tr('drop_sub_b')
        sc = max(0.01, self.s)
        wa, wb, wc = self._measure(a, 18) / sc, self._measure(b, 18) / sc, self._measure(c, 18) / sc
        x0 = cx - (wa + wb + wc) / 2.0
        yy = dy + 236.0
        self.text(x0, yy, a, 18, T['muted'], 'w')
        self.text(x0 + wa, yy, b, 18, T['accent'], 'w')
        self.hit('drop_link', x0 + wa, yy - 15, wb, 30)
        self.text(x0 + wa + wb, yy, c, 18, T['muted'], 'w')

        # ---------------- 文件列表卡片
        fx, fy, fw, fh = 119.0, 432.0, 936.0, 576.0
        self.card(fx, fy, fw, fh, 20)
        self.text(fx + 25, fy + 29, tr('file_list'), 20, T['ink'], 'w', bold=True)
        tw = self._measure(tr('file_list'), 20, True) / sc
        badge = tr('items_badge', n=len(self.items))
        bw = self._measure(badge, 14) / sc + 24
        ph, pad = self.gfx.rr(self.L(bw), self.L(26), self.L(13), fill=T['seg_track'])
        self.blit(ph, fx + 25 + tw + 12, fy + 16, pad)
        self.text(fx + 25 + tw + 12 + bw / 2, fy + 29, badge, 14, T['ink2'], 'center')

        clr = tr('clear')
        cw = self._measure(clr, 17) / sc
        cxr = fx + fw - 45
        self.text(cxr, fy + 29, clr, 17, T['muted'] if self.items else T['faint'], 'e')
        if self.items:
            self.hit('clear', cxr - cw - 6, fy + 14, cw + 12, 30)
        divx = cxr - cw - 16
        self.cv.create_line(self.X(divx), self.Y(fy + 18), self.X(divx), self.Y(fy + 40),
                            fill=T['line'], width=max(1.0, self.L(1.0)))
        add = tr('add_file')
        aw = self._measure(add, 17) / sc
        ax = divx - 16 - aw
        self.icon('add', ax - 26, fy + 18, 22)
        self.text(ax, fy + 29, add, 17, T['accent'], 'w')
        self.hit('add_file', ax - 30, fy + 14, aw + 36, 30)

        self.line_h(fx, fy + 58, fw)
        self.text(fx + 25, fy + 79, tr('col_name'), 15, T['muted'], 'w')
        self.text(fx + fw - 104, fy + 79, tr('col_size'), 15, T['muted'], 'e')

        ry0 = fy + 101.0
        first = self._scroll.get('compress', 0)
        if not self.items:
            self.text(fx + fw / 2, ry0 + 150, tr('empty_list'), 19, T['muted'], 'center')
            self.text(fx + fw / 2, ry0 + 182, tr('empty_list_sub'), 15, T['faint'], 'center')
        for k in range(4):
            idx = first + k
            if idx >= len(self.items):
                break
            it = self.items[idx]
            ry = ry0 + k * ROW_H + self._stagger(k)
            if self._hover == 'rm:%d' % idx or self._hover == 'item:%d' % idx:
                ph, pad = self.gfx.rr(self.L(fw - 16), self.L(ROW_H - 10), self.L(12),
                                      fill=T['row_hover'])
                self.blit(ph, fx + 8, ry + 5, pad)
            self.hit('item:%d' % idx, fx + 8, ry + 4, fw - 16, ROW_H - 8)
            if it['icon'] == 'archive':
                self.blit(self.gfx.archive_icon(it['ext'] or 'zip', self.L(48)), fx + 24, ry + 17)
            else:
                self.icon(it['icon'], fx + 24, ry + 17, 48)
            self.text(fx + 89, ry + 34, it['name'], 18, T['ink'], 'w', bold=True,
                      max_du=fw - 89 - 240)
            self.text(fx + 89, ry + 57, self._type_text(it), 14, T['muted'], 'w',
                      max_du=fw - 89 - 240)
            size = tr('scanning') if it.get('scanning') else human(it['size'])
            self.text(fx + fw - 104, ry + ROW_H / 2, size, 17, T['ink2'], 'e')
            rcx, rcy = fx + fw - 36, ry + ROW_H / 2
            if self._hover == 'rm:%d' % idx:
                self.dot(rcx, rcy, 12, T['red_soft'])
            self.text(rcx, rcy, '×', 18, T['red'] if self._hover == 'rm:%d' % idx else T['faint'],
                      'center', bold=True)
            self.hit('rm:%d' % idx, rcx - 14, rcy - 14, 28, 28)
            if k < 3 or idx < len(self.items) - 1:
                self.line_h(fx + 24, ry + ROW_H, fw - 48, T['row_line'])

        if len(self.items) > 4:
            self._scrollbar(fx + fw - 10, ry0, 4 * ROW_H, len(self.items), 4, first)

        self.line_h(fx, fy + 519, fw)
        self.text(fx + 21, fy + 549, tr('footer_items', n=len(self.items),
                                        size=human(self.total_size())), 15, T['muted'], 'w')
        self.text(fx + fw - 21, fy + 549, tr('footer_more'), 15, T['faint'], 'e')

        # ---------------- 设置卡片
        sx, sy, sw, sh = 1091.0, 432.0, 574.0, 576.0
        self.card(sx, sy, sw, sh, 20)
        self.text(sx + 25, sy + 29, tr('set_title'), 20, T['ink'], 'w', bold=True)
        self.line_h(sx, sy + 58, sw)
        lx = sx + 25.0
        tx = sx + 22.0
        tw2 = sw - 44.0

        self.text(lx, sy + 76, tr('fmt_label'), 17, T['ink2'], 'w')
        self._seg('fmt', tx, sy + 92, tw2, 34,
                  [('zpg', tr('fmt_zpg')), ('zp', tr('fmt_zp')), ('pak', tr('fmt_pak')),
                   ('zip', tr('fmt_zip')), ('7z', tr('fmt_7z'))],
                  self.fmt, 'seg_fmt')
        self.text(lx, sy + 146, tr('backend_label'), 17, T['ink2'], 'w')
        self._seg('mode', tx, sy + 162, tw2, 34,
                  [('gpu', tr('be_gpu')), ('cpu', tr('be_cpu')), ('legacy', tr('be_legacy'))],
                  self.backend, 'seg_mode')
        self.text(lx, sy + 216, tr('level_label'), 17, T['ink2'], 'w')
        self._seg('level', tx, sy + 232, tw2, 34,
                  [(str(i), tr('lv%d' % i)) for i in range(1, 6)], self.level, 'seg_level')

        self.text(lx, sy + 298, tr('pw_label'), 17, T['ink2'], 'w')
        self._toggle('pw_toggle', sx + sw - 22 - 48, sy + 284, bool(self.password), 'pw')
        fy2 = sy + 320.0
        self._field(tx, fy2, tw2, 34, focus=self._pw_focus)
        self.icon('eye', tx + tw2 - 34, fy2 + 5, 24, tint=T['muted'])
        self.hit('pw_eye', tx + tw2 - 38, fy2 + 3, 32, 28)
        show_pw = (self.page == 'compress' and not self.popup and
                   (self._pw_focus or bool(self.password)))
        self._sync_entry('pw', tx + 12, fy2 + 5, tw2 - 60, 24, show=show_pw)
        if not show_pw:
            self.text(tx + 14, fy2 + 17, tr('pw_ph'), 17, T['faint'], 'w')
            self.hit('pw_field', tx, fy2, tw2 - 44, 34)

        # 输出位置（压缩到哪里）：默认与源文件相同，可点击“修改…”选择目标文件夹
        self.line_h(sx, sy + 376, sw)
        self.text(lx, sy + 396, tr('co_out_label'), 17, T['ink2'], 'w')
        _oval = self.settings.get('out_dir') or ''
        _obx = tx + tw2
        if _oval:
            _rst = tr('co_out_reset')
            _rw = self._measure(_rst, 15) / sc
            self.text(_obx, sy + 420, _rst, 15, T['faint'], 'e')
            self.hit('co_out_reset', _obx - _rw - 8, sy + 405, _rw + 16, 30)
            _obx -= _rw + 30
        _brw = tr('co_out_browse')
        _bw = self._measure(_brw, 15) / sc
        self.text(_obx, sy + 420, _brw, 15, T['accent'], 'e')
        self.hit('co_out_browse', _obx - _bw - 8, sy + 405, _bw + 16, 30)
        if _oval:
            # 可用宽度 = 文字起点到「修改…」按钮左边缘的距离，留 12 DU 间距，避免与按钮文字重叠
            _btn_left = _obx - _bw
            _avail = _btn_left - (tx + 2) - 12
            self.text(tx + 2, sy + 420, self._short(_oval, 4000), 15,
                      T['ink'], 'w', max_du=max(60.0, _avail))
        else:
            self.text(tx + 2, sy + 420, tr('co_out_default'), 15, T['muted'], 'w')

        self.line_h(sx, sy + 450, sw)
        self.text(lx, sy + 472, tr('est_label'), 17, T['ink2'], 'w')
        if self._est_busy:
            self._spinner(tx + tw2 - 120, sy + 472, T['accent'])
            self.text(tx + tw2, sy + 472, tr('est_calc'), 17, T['muted'], 'e')
        elif self._est is None:
            self.text(tx + tw2, sy + 472, tr('est_none'), 26, T['ink'], 'e', bold=True)
        else:
            self.text(tx + tw2, sy + 472, tr('est_value', size=human(self._est)), 26,
                      T['ink'], 'e', bold=True)
        note = tr('est_note_fmt', level=tr('lv%s' % self.level),
                  fmt=tr('fmt_%s_d' % self.fmt))
        if self.fmt == 'zpg' and self.level in ('4', '5'):
            note = tr('zpg_compatible' if self.settings.get('zpg_v16') else 'zpg_current')
        self.text(tx + tw2, sy + 497, note, 14, T['muted'], 'e', max_du=tw2)

        self._button('start', tx, sy + 510, tw2, 50, tr('btn_compress'), 'dark', 'compress',
                     enabled=bool(self.items) and not self.busy)

    def _type_text(self, it):
        key = it.get('tkey', 't_file')
        ext = (it.get('ext') or '').upper()
        if key in ('t_image', 't_video', 't_audio') and ext:
            return tr(key, ext=ext)
        return tr(key)

    def _scrollbar(self, x, y, h, total, visible, first):
        if total <= visible:
            return
        T = self.T
        track_h = h
        bar_h = max(24.0, track_h * visible / float(total))
        pos = (track_h - bar_h) * first / float(max(1, total - visible))
        ph, pad = self.gfx.rr(self.L(5), self.L(bar_h), self.L(2.5), fill=T['line'])
        self.blit(ph, x, y + pos, pad)

    # -------------------------------------------------------------- 解压页
    def _draw_extract(self):
        T = self.T
        self._cy = self._page_offset()
        sc = max(0.01, self.s)
        hx, hy, hw, hh = 121.0, 109.0, 1541.0, 252.0
        self.card(hx, hy, hw, hh, 20)
        arc = self.archive
        if not arc:
            self.dot(hx + 108, hy + 106, 60, T['accent_soft'])
            self.icon('zip', hx + 76, hy + 74, 64)
            self.text(hx + 203, hy + 71, tr('ex_none'), 26, T['ink'], 'w', bold=True)
            self.text(hx + 203, hy + 116, tr('ex_none_sub'), 16, T['muted'], 'w')
            self._button('pick_archive', hx + hw - 220, hy + 81, 200, 50, tr('ex_change'),
                         'ghost', 'openfolder', enabled=not self.busy)
        else:
            self.dot(hx + 108, hy + 106, 60, T['accent_soft'])
            ext = os.path.splitext(arc['name'])[1].lower().lstrip('.') or 'zip'
            self.blit(self.gfx.archive_icon(ext, self.L(64)), hx + 76, hy + 74)
            self.text(hx + 203, hy + 71, arc['name'], 26, T['ink'], 'w', bold=True,
                      max_du=560)
            nw = self._measure(arc['name'], 26, True) / sc
            nw = min(nw, 560)
            bx = hx + 203 + nw + 12
            bw = self._measure(ext.upper(), 14, True) / sc + 20
            ph, pad = self.gfx.rr(self.L(bw), self.L(24), self.L(8), fill=T['accent_soft'])
            self.blit(ph, bx, hy + 59, pad)
            self.text(bx + bw / 2, hy + 71, ext.upper(), 14, T['accent'], 'center', bold=True)
            ent = arc.get('entries') or []
            nfiles = sum(1 for e in ent if not e['dir'])
            meta = tr('ex_meta', size=human(arc['size']), n=nfiles) if ent else human(arc['size'])
            self.text(hx + 203, hy + 116, meta, 16, T['muted'], 'w')
            if arc.get('loading'):
                self._spinner(hx + 203, hy + 158, T['accent'])
                self.text(hx + 235, hy + 158, tr('ex_loading'), 16, T['muted'], 'w')
            else:
                self.dot(hx + 207, hy + 157, 4, T['green'])
                self.text(hx + 221, hy + 158, tr('ex_open'), 16, T['ink2'], 'w')
            self._button('pick_archive', hx + hw - 451, hy + 81, 200, 50, tr('ex_change'),
                         'ghost', 'openfolder', enabled=not self.busy)
            self.cv.create_line(self.X(hx + hw - 221), self.Y(hy + 78), self.X(hx + hw - 221),
                                self.Y(hy + 152), fill=T['line'], width=max(1.0, self.L(1.0)))
            self.text(hx + hw - 40, hy + 96, tr('ex_size'), 14, T['muted'], 'e')
            self.text(hx + hw - 40, hy + 128, human(arc['size']), 24, T['ink'], 'e', bold=True)

        # ---------------- 内容卡片
        lx0, ly0, lw, lh = 118.0, 397.0, 938.0, 610.0
        self.card(lx0, ly0, lw, lh, 20)
        self.text(lx0 + 25, ly0 + 31, tr('ex_content'), 20, T['ink'], 'w', bold=True)
        tw = self._measure(tr('ex_content'), 20, True) / sc
        ent = (arc.get('entries') if arc else None) or []
        badge = tr('ex_files_badge', n=sum(1 for e in ent if not e['dir']))
        bw = self._measure(badge, 14) / sc + 24
        ph, pad = self.gfx.rr(self.L(bw), self.L(26), self.L(13), fill=T['seg_track'])
        self.blit(ph, lx0 + 25 + tw + 12, ly0 + 18, pad)
        self.text(lx0 + 25 + tw + 12 + bw / 2, ly0 + 31, badge, 14, T['ink2'], 'center')
        allsel = bool(ent) and len(self.sel) == len(ent)
        dsel = tr('ex_deselect_all') if allsel else tr('ex_select_all')
        dw2 = self._measure(dsel, 17) / sc
        self.text(lx0 + lw - 45, ly0 + 31, dsel, 17, T['accent'] if ent else T['faint'], 'e')
        if ent:
            self.hit('sel_all', lx0 + lw - 45 - dw2 - 6, ly0 + 16, dw2 + 12, 30)
        self.line_h(lx0, ly0 + 62, lw)
        self._checkbox(lx0 + 25, ly0 + 93, allsel, 'sel_all_box')
        self.text(lx0 + 57, ly0 + 94, tr('col_name'), 15, T['muted'], 'w')
        self.text(lx0 + lw - 104, ly0 + 94, tr('col_size'), 15, T['muted'], 'e')

        ry0 = ly0 + 106.0
        rh = 86.0
        first = self._scroll.get('extract', 0)
        if not ent:
            msg = tr('ex_loading') if (arc and arc.get('loading')) else tr('ex_none')
            self.text(lx0 + lw / 2, ry0 + 190, msg, 19, T['muted'], 'center')
        for k in range(5):
            idx = first + k
            if idx >= len(ent):
                break
            e = ent[idx]
            ry = ry0 + k * rh + self._stagger(k)
            if self._hover == 'ent:%d' % idx:
                ph, pad = self.gfx.rr(self.L(lw - 16), self.L(rh - 10), self.L(12),
                                      fill=T['row_hover'])
                self.blit(ph, lx0 + 8, ry + 5, pad)
            self.hit('ent:%d' % idx, lx0 + 8, ry + 4, lw - 16, rh - 8)
            self._checkbox(lx0 + 25, ry + rh / 2 - 11.5, idx in self.sel, 'chk:%d' % idx)
            icon, tkey = file_kind(e['name'] + ('/' if e['dir'] else ''))
            if e['dir']:
                icon, tkey = 'folder', 't_folder'
            elif icon == 'archive':
                icon = None
            if icon is None:
                self.blit(self.gfx.archive_icon(os.path.splitext(e['name'])[1].lstrip('.') or 'zip',
                                                self.L(48)), lx0 + 57, ry + rh / 2 - 24)
            else:
                self.icon(icon, lx0 + 57, ry + rh / 2 - 24, 48)
            self.text(lx0 + 122, ry + rh / 2 - 11, os.path.basename(e['name'].replace('\\', '/')),
                      18, T['ink'], 'w', bold=True, max_du=lw - 122 - 190)
            self.text(lx0 + 122, ry + rh / 2 + 12, self._entry_sub(e, tkey), 14, T['muted'], 'w',
                      max_du=lw - 122 - 190)
            self.text(lx0 + lw - 104, ry + rh / 2, '—' if e['dir'] else human(e['size']),
                      17, T['ink2'], 'e')
            if k < 4:
                self.line_h(lx0 + 24, ry + rh, lw - 48, T['row_line'])
        if len(ent) > 5:
            self._scrollbar(lx0 + lw - 10, ry0, 5 * rh, len(ent), 5, first)

        nsel, selsz = self._sel_stats()
        self.line_h(lx0, ly0 + 553, lw)
        self.text(lx0 + 21, ly0 + 583, tr('ex_footer_sel', n=nsel, size=human(selsz)),
                  15, T['muted'], 'w')
        self.text(lx0 + lw - 21, ly0 + 583, tr('ex_footer_unsel'), 15, T['faint'], 'e')

        # ---------------- 解压设置卡片
        sx, sy, sw, sh = 1091.0, 397.0, 574.0, 610.0
        self.card(sx, sy, sw, sh, 20)
        self.text(sx + 25, sy + 31, tr('ex_title'), 20, T['ink'], 'w', bold=True)
        self.line_h(sx, sy + 62, sw)
        lx = sx + 25.0
        tx = sx + 22.0
        tw2 = sw - 44.0
        self.text(lx, sy + 108, tr('ex_to'), 17, T['ink2'], 'w')
        fw2 = tw2 - 100
        self._field(tx, sy + 128, fw2, 39)
        dest = self.settings.get('extract_dir') or (
            os.path.dirname(arc['path']) if arc else '')
        if not dest:
            dest = os.path.join(os.path.expanduser('~'), 'Downloads')
        self.icon('openfolder', tx + 14, sy + 136, 22, tint=T['accent'])
        self.text(tx + 44, sy + 147, self._short(dest, fw2 - 80), 16, T['ink'], 'w')
        self._button('ex_choose', tx + fw2 + 12, sy + 128, 88, 39, tr('ex_choose'), 'ghost',
                     enabled=not self.busy, du=16)
        self._toggle('ex_open_after', sx + sw - 22 - 48, sy + 201,
                     bool(self.settings.get('open_after_extract', True)), 't_open')
        self.text(lx, sy + 215, tr('ex_open_after'), 17, T['ink'], 'w')
        self._toggle('ex_keep', sx + sw - 22 - 48, sy + 259,
                     bool(self.settings.get('keep_structure', True)), 't_keep')
        self.text(lx, sy + 273, tr('ex_keep'), 17, T['ink'], 'w')
        self.text(lx, sy + 338, tr('ex_conflict'), 17, T['ink2'], 'w')
        self._seg('conflict', tx, sy + 356, tw2, 34,
                  [('overwrite', tr('ex_overwrite')), ('skip', tr('ex_skip')),
                   ('rename', tr('ex_rename'))], self.settings.get('conflict', 'overwrite'),
                  'seg_conflict')
        self.line_h(sx, sy + 420, sw)
        self.text(lx, sy + 456, tr('ex_est'), 17, T['ink2'], 'w')
        self.text(tx + tw2, sy + 456, tr('est_value', size=human(selsz)), 26, T['ink'], 'e',
                  bold=True)
        self.text(tx + tw2, sy + 484, tr('ex_est_note', n=nsel), 14, T['muted'], 'e')
        self._button('ex_start', tx, sy + 528, tw2, 52, tr('ex_btn'), 'dark', 'extract',
                     enabled=bool(arc and ent and nsel and not self.busy))

    def _short(self, s, max_du):
        if not s:
            return ''
        return self._fit(_mask_personal_path(s, '~'), 16, False, max_du)

    def _entry_sub(self, e, tkey):
        if e['dir']:
            return tr('t_folder')
        parent = os.path.dirname(e['name'].replace('\\', '/'))
        ext = os.path.splitext(e['name'])[1].lower().lstrip('.').upper()
        label = tr(tkey, ext=ext) if tkey in ('t_image', 't_video', 't_audio') else tr(tkey)
        return ('%s · %s' % (parent, label)) if parent else label

    def _checkbox(self, x, y, on, name):
        T = self.T
        s = 23.0
        if on:
            ph, pad = self.gfx.rr(self.L(s), self.L(s), self.L(6), fill=T['accent'])
            self.blit(ph, x, y, pad)
            lw = max(1.6, self.L(2.2))
            # 对勾描边动画：先画短边再画长边，180ms 完成
            t0 = self._chk_t.get(name, 0)
            prog = min(1.0, (time.time() - t0) / 0.18) if t0 else 1.0
            if prog < 1.0:
                self._dirty = True
            p1 = min(1.0, prog / 0.4)
            self.cv.create_line(self.X(x + 6), self.Y(y + 12),
                                self.X(x + 6 + 4 * p1), self.Y(y + 12 + 4 * p1),
                                fill='#ffffff', width=lw)
            if prog > 0.4:
                p2 = (prog - 0.4) / 0.6
                self.cv.create_line(self.X(x + 10), self.Y(y + 16),
                                    self.X(x + 10 + 7 * p2), self.Y(y + 16 - 8 * p2),
                                    fill='#ffffff', width=lw)
        else:
            ph, pad = self.gfx.rr(self.L(s), self.L(s), self.L(6), fill=T['card'],
                                  line=T['btn_ghost_line'], line_w=max(1.0, self.L(1.4)))
            self.blit(ph, x, y, pad)
        self.hit(name, x - 4, y - 4, s + 8, s + 8)


def _attach(cls, mixin):
    for _n, _f in list(mixin.__dict__.items()):
        if not _n.startswith('__') and callable(_f):
            setattr(cls, _n, _f)


_attach(App, _StateMixin)
_attach(App, _UiMixin)

# --------------------------------------------------------------------------- App：调度与事件
class _CoreMixin:
    def _render(self):
        w = self.cv.winfo_width()
        h = self.cv.winfo_height()
        if w <= 1 or h <= 1:
            return
        s = min(w / DU_W, h / DU_H)
        self.s = s
        self.ox = (w - DU_W * s) / 2.0
        self.oy = (h - DU_H * s) / 2.0
        self._rects = {}
        self._dyn = []
        self._rec_cards = []
        self._rec_texts = []
        if not hasattr(self, '_rec_by_page'):
            self._rec_by_page = {}
        cv = self.cv
        self._static_begin()
        cv.delete('dyn')
        _pre = set(cv.find_all())
        self._draw_bg(w, h)
        self._draw_titlebar()
        _pre_page = set(cv.find_all())
        try:
            if self.page == 'compress':
                self._draw_compress()
            elif self.page == 'extract':
                self._draw_extract()
            elif self.page == 'progress':
                self._draw_progress()
            elif self.page == 'history':
                self._draw_history()
            elif self.page == 'settings':
                self._draw_settings()
        except Exception:
            # 绘制异常不能吞掉变成整页空白：留痕并在界面上提示
            import traceback
            traceback.print_exc()
            try:
                cv.create_text(w / 2, h / 2, text='界面绘制出错，请重启轻压',
                               fill=self.T['red'], font=self.font(20, True), anchor='center')
            except Exception:
                pass
        for _i in cv.find_all():
            if _i not in _pre_page:
                cv.addtag_withtag('page', _i)
        self._rec_by_page[self.page] = (list(self._rec_cards), list(self._rec_texts))
        self._page_dy = self._page_offset() * self.s
        try:
            self._draw_popup()
            self._draw_toast()
        finally:
            for _i in cv.find_all():
                if _i not in _pre and _i not in self._static_new:
                    cv.addtag_withtag('dyn', _i)
            self._static_end()
        self._hide_entries()

    def _hide_entries(self):
        want = {
            'pw': self.page == 'compress' and not self.popup and
                  (self._pw_focus or bool(self.password)),
            'search': self.page == 'history' and not self.popup,
        }
        for which in ('pw', 'search'):
            if not want.get(which) and self._ent_geom.get(which) is not None:
                ent = self._entries.get(which)
                if ent is not None:
                    try:
                        ent.place_forget()
                    except Exception:
                        pass
                self._ent_geom[which] = None

    # -------------------------------------------------------------- 主循环
    def _tick(self):
        for _ in range(300):
            try:
                ev = self._uiq.get_nowait()
            except queue.Empty:
                break
            try:
                self._handle_event(ev)
            except Exception:
                pass
        if self.busy:
            self._update_rate()
        elif self.page == 'compress':
            self._maybe_estimate()
        # 清理过期动画，避免切页后孤儿动画让界面 30fps 空转重绘
        _now = time.time()
        for _k in [k for k, a in self._anims.items() if _now - a[2] >= a[3]]:
            self._anim_cur[_k] = self._anims[_k][1]
            del self._anims[_k]
            self._dirty = True  # 动画结束补一帧终态，滑块精确到位
        _animating = bool(self._anims) or self._hover == 'drop' or \
            time.time() - self._page_t < 0.32
        if self._est_busy or (self.popup and time.time() - self._popup_t < 0.6):
            self._dirty = True
        if self.toast and time.time() >= self.toast[1]:
            self.toast = None
            self._dirty = True
        elif self.toast and time.time() < self.toast[1]:
            self._dirty = True
        if getattr(self, '_hover_pending', False) and \
                time.time() - getattr(self, '_hover_t', 0.0) >= 0.07:
            self._hover_pending = False
            self._dirty = True
        _now2 = time.time()
        _stable = _now2 - getattr(self, '_resize_t', 0.0) >= 0.10
        if _stable and not getattr(self, '_prewarm_done', True) and \
                not getattr(self, '_prewarm_running', False):
            self._start_prewarm(self.cv.winfo_width(), self.cv.winfo_height())
        _warming = getattr(self, '_prewarm_running', False) and \
            _now2 - getattr(self, '_prewarm_t0', _now2) < 2.0
        _resizing = _now2 - getattr(self, '_resize_t', 0.0) < 0.12
        if _resizing or _warming:
            # 拖拽缩放中：新尺寸下整页重绘要 1 秒以上，先让系统拉伸旧画面，
            # 等尺寸稳定再一次性重绘，避免界面卡死发虚
            self._resize_pending = True
        elif self._dirty or getattr(self, '_resize_pending', False):
            self._dirty = False
            self._resize_pending = False
            self._hover_t = time.time()
            try:
                self._render()
            except Exception:
                pass
            pass
        elif _animating:
            # 动画帧只移动滑块/旋钮/页面层，不整页重绘（整页重绘是卡顿主因）
            try:
                self._dyn_update()
            except Exception:
                pass
            if not self._anims and time.time() - self._page_t >= 0.32 \
                    and self._hover != 'drop':
                self._dirty = True  # 动画结束补一帧，文字颜色/终态对齐
        try:
            self.root.after(33, self._tick)
        except Exception:
            pass

    def _dyn_update(self):
        T = self.T
        # 页面层整体上浮
        target_dy = self._page_offset() * self.s
        if abs(target_dy - self._page_dy) > 0.01:
            self.cv.move('page', 0, target_dy - self._page_dy)
            self._page_dy = target_dy
        for item in self._dyn:
            kind = item[0]
            if kind == 'pill':
                _, anim, it, x, y, sw, inset, pad = item
                if it is None or anim not in self._anims:
                    continue
                pos = self._anim_get(anim, self._anim_cur.get(anim, 0.0))
                self.cv.coords(it, round(self.X(x + pos * sw + inset) - pad),
                               round(self.Y(y + inset) - pad))
            elif kind == 'toggle':
                _, anim, track_it, knob_it, x, y = item
                if anim not in self._anims:
                    continue
                v = self._anim_get(anim, self._anim_cur.get(anim, 0.0))
                w, h, kr = 48.0, 28.0, 11.0
                track = _mix(T['seg_track'], T['accent'], max(0.0, min(1.0, v)))
                ph, _pad = self.gfx.rr(self.L(w), self.L(h), self.L(h / 2), fill=track)
                if track_it is not None:
                    self.cv.itemconfigure(track_it, image=ph)
                stretch = 1.0 + 0.28 * math.sin(math.pi * max(0.0, min(1.0, v)))
                kw, kh = self.L(kr * 2 * stretch), self.L(kr * 2)
                kx = x + 14.0 + v * (w - 28.0)
                if knob_it is not None:
                    self.cv.itemconfigure(knob_it, image=self.gfx.circle(kw, kh, '#ffffff'))
                    self.cv.coords(knob_it, round(self.X(kx) - kw / 2),
                                   round(self.Y(y + h / 2) - kh / 2))
            elif kind == 'drop' and self._hover == 'drop':
                _, dash_it, circ_it, icon_it, dx, dy, dw, dh, cx, cy = item
                phase = (round((time.time() * 40.0 % 27.0) / 27.0 * 12) % 12) * 27.0 / 12
                ph = self.gfx.dashed(self.L(dw), self.L(dh), self.L(24), T['accent'],
                                     width=max(1.5, self.L(2.2)), dash=16, gap=11,
                                     phase=phase, fill=T['accent_soft'])
                if dash_it is not None:
                    self.cv.itemconfigure(dash_it, image=ph)
                pulse = 3.0 * (0.5 + 0.5 * math.sin(time.time() * 4.2))
                _d = self.L(104 + pulse * 2)
                if circ_it is not None:
                    self.cv.itemconfigure(circ_it, image=self.gfx.circle(_d, _d, T['accent_soft']))
                    self.cv.coords(circ_it, round(self.X(cx) - _d / 2),
                                   round(self.Y(cy) - _d / 2))
                bob = 3.0 * math.sin(time.time() * 4.2)
                if icon_it is not None:
                    self.cv.coords(icon_it, round(self.X(cx - 23)),
                                   round(self.Y(cy - 23 + bob)))

    def _handle_event(self, ev):
        kind = ev[0]
        if kind == 'scan':
            _, gen, idx, n, t = ev
            if gen == self._scan_gen and 0 <= idx < len(self.items):
                it = self.items[idx]
                it['size'] = t
                it['files'] = n
                it['scanning'] = False
                self._dirty = True
        elif kind == 'entries':
            _, gen, ent = ev
            if gen == self._ent_gen and self.archive:
                self.archive['loading'] = False
                if ent is None:
                    if self.archive.get('encrypted'):
                        self._ask_password(lambda pw: self._reload_entries(pw))
                    else:
                        self._toast_show(tr('ex_not_archive'))
                        self.archive = None
                        self.is_archive = False
                        self.archive_kind = None
                else:
                    self.archive['entries'] = ent
                    self.sel = set(range(len(ent)))
                self._dirty = True
        elif kind == 'est':
            _, key, val = ev
            if key == self._est_key_now():
                self._est = val
                if val is None:
                    self._est_key = None  # 估算失败允许下次重试
            self._est_busy = False
            self._dirty = True
        elif kind == 'prog':
            _, d, t = ev
            if self.busy and self.task and t > 0:
                self.task['done'] = d
                self.task['total'] = t
                self.task['pct'] = max(0.0, min(100.0, d * 100.0 / t))
                self._progress = self.task['pct']
                self._hb_last = time.time()
                self._hb_val = self.task['pct']
                self._dirty = True
        elif kind == 'task':
            _, token, task, status = ev
            if token is self._task_token:
                self.task = task
                task['status'] = status
                self._last_prog_t = 0.0
                self._last_prog_d = 0
                self._rate = 0.0
                self._eta = None
                self._hb_val = 0.0
                self._hb_last = time.time()
                self._dirty = True
        elif kind == 'done':
            self._apply_done(ev[1])
        elif kind == 'queue_done':
            if ev[1] is self._task_token:
                self._finish_run()

    def _update_rate(self):
        now = time.time()
        if self._last_prog_t and now - self._last_prog_t < 0.35:
            return
        t = self.task
        if not t:
            return
        d = t.get('done', 0)
        total = t.get('total', 0)
        if self._last_prog_t:
            dt = now - self._last_prog_t
            dd = d - self._last_prog_d
            if dt > 0 and dd >= 0:
                inst = dd / dt
                self._rate = inst if self._rate <= 0 else (self._rate * 0.6 + inst * 0.4)
        self._last_prog_t = now
        self._last_prog_d = d
        if self._rate > 0 and total > d:
            self._eta = (total - d) / self._rate
        else:
            self._eta = None

    # -------------------------------------------------------------- 点击分发
    def _activate(self, name, event):
        if name == 'close':
            self._close_app()
        elif name in ('min', 'min2'):
            self._minimize()
        elif name == 'max':
            self._toggle_max()
        elif name in ('search', 'search_field'):
            self.set_page('history')
            self._search_focus = True
            self._dirty = True
            self.root.after_idle(lambda: self._focus_entry('search'))
        elif name.startswith('nav:'):
            self.set_page(name[4:])
        elif name.startswith('level:'):
            self.set_level(name[6:])
        elif name.startswith('mode:'):
            self.set_backend(name[5:])
        elif name.startswith('fmt:'):
            self.set_fmt(name[4:])
        elif name.startswith('rm:'):
            self.remove_item(int(name[3:]))
        elif name == 'add_file':
            self._pick_files()
        elif name == 'clear':
            self.clear_items()
        elif name in ('drop', 'drop_link'):
            self._drop_menu(event)
        elif name == 'start':
            self.do_compress()
        elif name == 'co_out_browse':
            p = filedialog.askdirectory(parent=self.root,
                                        initialdir=self.settings.get('out_dir') or '')
            if p:
                self.settings['out_dir'] = p
                self._persist()
                self._dirty = True
        elif name == 'co_out_reset':
            self.settings['out_dir'] = ''
            self._persist()
            self._dirty = True
        elif name == 'pw_toggle':
            self._toggle_pw()
        elif name == 'pw_eye':
            self._pw_visible = not self._pw_visible
        elif name == 'pw_field':
            self._pw_focus = True
            self._focus_entry('pw')
        elif name == 'pick_archive':
            self._pick_archive()
        elif name == 'ex_choose':
            self._choose_extract_dir()
        elif name == 'ex_open_after':
            self.settings['open_after_extract'] = not self.settings.get('open_after_extract', True)
            self._anim_to('t_open', 1.0 if self.settings['open_after_extract'] else 0.0)
            self._persist()
        elif name == 'ex_keep':
            self.settings['keep_structure'] = not self.settings.get('keep_structure', True)
            self._anim_to('t_keep', 1.0 if self.settings['keep_structure'] else 0.0)
            self._persist()
        elif name.startswith('conflict:'):
            self.settings['conflict'] = name[9:]
            self._anim_to('seg_conflict', {'overwrite': 0, 'skip': 1, 'rename': 2}[name[9:]])
            self._persist()
        elif name == 'ex_start':
            self.do_extract()
        elif name in ('sel_all', 'sel_all_box'):
            if self.archive and self.archive.get('entries'):
                ent = self.archive['entries']
                if len(self.sel) == len(ent):
                    self.sel.clear()
                else:
                    self.sel = set(range(len(ent)))
        elif name.startswith('chk:') or name.startswith('ent:'):
            i = int(name.split(':')[1])
            if i in self.sel:
                self.sel.discard(i)
            else:
                self.sel.add(i)
                self._chk_t['chk:%d' % i] = time.time()
        elif name == 'pause':
            self.toggle_pause()
        elif name == 'cancel':
            self.do_cancel()
        elif name == 'background':
            self._go_background()
        elif name == 'back':
            self.set_page('compress')
        elif name.startswith('hfilter:'):
            self.h_filter = name[8:]
            self.h_page = 1
        elif name == 'h_clear':
            self._confirm(tr('ask_clear_history'), on_ok=self._clear_history)
        elif name.startswith('hpage:'):
            self.h_page = max(1, min(self._h_pages(), int(name[6:])))
        elif name.startswith('hopen:'):
            self._open_dir_of(int(name[6:]))
        elif name == 'gh_star':
            self._open_github_repo()
        elif name.startswith('sub:'):
            self.sub = name[4:]
        elif name.startswith('set:'):
            self._settings_action(name[4:])
        elif name == 'set_save':
            self._persist()
            self._toast_show(tr('toast_saved'))
        elif name == 'set_reset':
            self._reset_settings()
        self._dirty = True

    # -------------------------------------------------------------- 进度页
    def _draw_progress(self):
        T = self.T
        self._cy = self._page_offset()
        sc = max(0.01, self.s)
        t = self.task or (self.tasks[-1] if self.tasks else None)
        kind = (t or {}).get('kind', 'compress')
        is_c = (kind == 'compress')

        ox, oy, ow, oh = 120.0, 109.0, 1544.0, 424.0
        self.card(ox, oy, ow, oh, 22)
        ph, pad = self.gfx.rr(self.L(ow - 32), self.L(oh - 32), self.L(18), fill=T['card'],
                              line=T['card_line'], line_w=max(1.0, self.L(1.0)))
        self.blit(ph, ox + 16, oy + 16, pad)

        pct = 0.0
        if t:
            pct = float(t.get('pct', 0.0))
        if self.busy:
            # 心跳爬行值与真实进度取最大，保证 GPU 压缩集中写出/解压前置读取等引擎静默阶段进度也在动
            pct = max(pct, getattr(self, '_hb_val', 0.0))
        # 进度条属于目标值连续变化的实时数据：直接显示当前值，不走 _anim_to 补间
        # （补间在每帧目标变化时重置起始时间，会导致进度环与百分比永远卡在 0%）
        self._anim_cur['pct'] = pct
        self._anims.pop('pct', None)
        if self.paused:
            status = tr('pg_status_pause')
        elif t and t.get('status') == 'done':
            status = tr('pg_status_done')
        elif self.cancelled:
            status = tr('pg_status_cancel')
        else:
            status = tr('pg_status_c') if is_c else tr('pg_status_d')
        cx, cy, R = 398.0, 330.0, 126.0
        ring = self.gfx.ring(self.L(R * 2), pct, T['ring_track'], T['progress_fill'], self.L(15))
        self.blit(ring, cx - R, cy - R)
        self.text(cx, cy - 12, '%.0f%%' % pct, 40, T['ink'], 'center', bold=True)
        self.text(cx, cy + 34, status, 16, T['muted'], 'center')

        bx = 580.0
        if t:
            icon = t.get('icon')
            ext = t.get('ext') or 'zip'
            if icon == 'archive' or not icon:
                self.blit(self.gfx.archive_icon(ext, self.L(48)), bx, 168)
            else:
                self.icon(icon, bx, 168, 48)
            self.text(bx + 65, 190, t.get('name', ''), 26, T['ink'], 'w', bold=True, max_du=900)
            dest = os.path.dirname(t.get('dst', '')) or t.get('dst', '')
            self.text(bx + 65, 228, tr('pg_to' if is_c else 'pg_to_d', dir=self._short(dest, 700)),
                      16, T['muted'], 'w')
        cols = [(bx, tr('pg_speed'), self._speed_text()),
                (bx + 210, tr('pg_eta'), self._eta_text()),
                (bx + 420, tr('pg_done'), self._done_text())]
        for i, (x, label, val) in enumerate(cols):
            self.text(x, 300, label, 15, T['muted'], 'w')
            self.text(x, 338, val, 26, T['ink'], 'w', bold=True)
            if i < 2:
                self.cv.create_line(self.X(x + 190), self.Y(288), self.X(x + 190), self.Y(352),
                                    fill=T['line'], width=max(1.0, self.L(1.0)))
        bar = self.gfx.bar(self.L(980), self.L(10), pct, T['progress_track'], T['progress_fill'])
        self.blit(bar, bx, 385)
        n_items = len(self.tasks)
        total = sum(x.get('orig', 0) for x in self.tasks)
        self.text(bx, 425, tr('pg_footer_items', n=n_items, size=human(total)), 15, T['muted'], 'w')
        mode = '%s %s · %s %s' % (tr('lv%s' % self.level), tr('level_label').lower(),
                                  tr('fmt_%s' % self.fmt), tr('fmt_label').lower())
        self.text(bx + 980, 425, mode, 15, T['muted'], 'e')

        # ---------------- 任务队列
        qx, qy, qw, qh = 118.0, 550.0, 1546.0, 356.0
        self.card(qx, qy, qw, qh, 20)
        self.text(qx + 25, qy + 30, tr('pg_queue'), 20, T['ink'], 'w', bold=True)
        badge = tr('pg_tasks', n=len(self.tasks))
        bw = self._measure(badge, 14) / sc + 24
        ph, pad = self.gfx.rr(self.L(bw), self.L(26), self.L(13), fill=T['seg_track'])
        self.blit(ph, qx + qw - 25 - bw, qy + 17, pad)
        self.text(qx + qw - 25 - bw / 2, qy + 30, badge, 14, T['ink2'], 'center')
        self.line_h(qx, qy + 62, qw)
        ry0 = qy + 70.0
        rh = 87.0
        for i, task in enumerate(self.tasks[:3]):
            ry = ry0 + i * rh
            running = (task is self.task)
            if running:
                ph, pad = self.gfx.rr(self.L(qw - 24), self.L(rh - 8), self.L(14),
                                      fill=T['row_hover'])
                self.blit(ph, qx + 12, ry + 4, pad)
            icon = task.get('icon')
            ext = task.get('ext') or 'zip'
            if icon == 'archive' or not icon:
                self.blit(self.gfx.archive_icon(ext, self.L(40)), qx + 25, ry + 24)
            else:
                self.icon(icon, qx + 25, ry + 24, 40)
            self.text(qx + 82, ry + 32, task.get('name', ''), 18, T['ink'], 'w', bold=True,
                      max_du=420)
            sub = self._task_sub(task)
            self.text(qx + 82, ry + 58, sub, 14, T['muted'], 'w', max_du=420)
            st = task.get('status', 'waiting')
            if st == 'done':
                self.text(qx + 780, ry + rh / 2, tr('q_done'), 16, T['green'], 'w')
                bar2 = self.gfx.bar(self.L(430), self.L(8), 100, T['progress_track'], T['green'])
                self.blit(bar2, qx + 880, ry + rh / 2 - 4)
                self.text(qx + 1330, ry + rh / 2, '100%', 15, T['muted'], 'w')
            elif st == 'running':
                self.text(qx + 780, ry + rh / 2, '%.0f%%' % task.get('pct', 0), 16, T['accent'],
                          'w', bold=True)
                bar2 = self.gfx.bar(self.L(430), self.L(8), task.get('pct', 0),
                                    T['progress_track'], T['progress_fill'])
                self.blit(bar2, qx + 880, ry + rh / 2 - 4)
                self._pill(qx + qw - 25 - 118, ry + rh / 2 - 17, 118, 34, tr('q_running'),
                           T['accent_soft'], T['accent'], dot=True)
            else:
                bar2 = self.gfx.bar(self.L(430), self.L(8), 0, T['progress_track'],
                                    T['progress_fill'])
                self.blit(bar2, qx + 880, ry + rh / 2 - 4)
                label = tr('q_waiting')
                col, bg = T['muted'], T['seg_track']
                if st == 'failed':
                    label, col, bg = tr('q_failed'), T['red'], T['red_soft']
                elif st == 'cancelled':
                    label, col, bg = tr('q_cancelled'), T['muted'], T['seg_track']
                self._pill(qx + qw - 25 - 118, ry + rh / 2 - 17, 118, 34, label, bg, col)
            if i < min(2, len(self.tasks) - 1):
                self.line_h(qx + 24, ry + rh, qw - 48, T['row_line'])

        # ---------------- 底部按钮
        by = 919.0
        self._button('pause', 536, by, 216, 49,
                     tr('btn_resume') if self.paused else tr('btn_pause'), 'dark',
                     'video' if self.paused else 'pause', enabled=self.busy)
        self._button('cancel', 797, by, 187, 49, tr('btn_cancel'), 'ghost', enabled=self.busy)
        self._button('background', 1027, by, 223, 49, tr('btn_background'), 'ghost',
                     'openfolder', enabled=self.busy)

    def _pill(self, x, y, w, h, label, bg, fg, dot=False):
        T = self.T
        ph, pad = self.gfx.rr(self.L(w), self.L(h), self.L(h / 2), fill=bg)
        self.blit(ph, x, y, pad)
        if dot:
            self.dot(x + w - 20, y + h / 2, 4, fg)
            self.text(x + 16, y + h / 2, label, 15, fg, 'w', bold=True)
        else:
            self.text(x + w / 2, y + h / 2, label, 15, fg, 'center', bold=True)

    def _speed_text(self):
        if self._rate > 0:
            return human(self._rate) + '/s'
        return '—'

    def _eta_text(self):
        if self._eta is None or self._eta <= 0:
            return tr('pg_eta_none')
        sec = int(self._eta)
        if sec < 60:
            t = '%d 秒' % sec if _current_lang == 'zh' else '%ds' % sec
        else:
            t = '%d:%02d' % (sec // 60, sec % 60)
        return tr('pg_eta_about', t=t)

    def _done_text(self):
        t = self.task
        if not t:
            return '—'
        d = t.get('done', 0)
        total = t.get('total', 0)
        if total <= 0:
            return human(d)
        return '%s / %s' % (human(d), human(total))

    def _task_sub(self, task):
        parts = []
        if task.get('kind') == 'compress':
            parts.append(tr('t_folder') if task.get('icon') == 'folder' else tr('t_file'))
        else:
            parts.append(tr('t_archive'))
        if task.get('orig'):
            parts.append(human(task['orig']))
        return ' · '.join(parts)


_attach(App, _CoreMixin)

I18N['fallback'] = {'zh': 'CPU 回退', 'en': 'CPU fallback'}
I18N['partial_gpu'] = {'zh': 'GPU + CPU 回退', 'en': 'GPU + CPU fallback'}


# --------------------------------------------------------------------------- App：引擎与队列
class _EngineMixin:
    # -------------------------------------------------------------- 低层进程
    def _run(self, cmd, env=None):
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     text=True, encoding='utf-8', errors='replace',
                                     creationflags=CW, bufsize=1, env=env)
        keep = []
        try:
            for raw in self.proc.stdout:
                line = raw.rstrip('\r\n')
                if line.startswith('PROG '):
                    f = line.split()
                    if len(f) >= 3:
                        try:
                            d, t = int(f[1]), int(f[2])
                            if t > 0:
                                self._uiq.put(('prog', d, t))
                        except ValueError:
                            pass
                    continue
                if line.strip():
                    keep.append(line)
        except Exception:
            pass
        rc = self.proc.wait()
        self.proc = None
        return rc, '\n'.join(keep)

    def _cw(self, prog, exe, src, dst, pw, force, thr, lvl, backend, token, v16=False):
        res = {'kind': 'compress', 'token': token, 'ok': False, 'dst': dst, 'rc': -1}
        try:
            flags = ['-y'] if force else []
            if prog == 'core' and backend != 'legacy':
                flags.extend(_zpg_flags(backend, lvl, v16))
            cmd = build_cmd(prog, 'c', exe, src, dst, thr, lvl, flags)
            begin = time.perf_counter()
            rc, _log = self._run(cmd, env=child_env(pw))
            res['elapsed'] = time.perf_counter() - begin
            res['rc'] = rc
            if prog == 'core' and backend != 'legacy':
                mode = 'CPU'
                if backend == 'gpu':
                    mode = 'GPU'
                    if 'ACCEL device=CPU ' in _log:
                        mode = tr('fallback')
                    elif ' fallback=0 ' not in _log:
                        mode = tr('partial_gpu')
                res['backend'] = mode
            cleanup_tmp(dst)
            if self.cancelled:
                res['cancelled'] = True
            elif rc == 0 and os.path.exists(dst) and os.path.getsize(dst) > 0:
                res['ok'] = True
                res['orig'] = path_size(src)
                res['out'] = os.path.getsize(dst)
        except Exception:
            pass
        self._uiq.put(('done', res))
        return res

    def _dw(self, exe, src, out, pw, force, token):
        res = {'kind': 'extract', 'token': token, 'ok': False, 'dst': out, 'rc': -1}
        try:
            cmd = [exe, 'd', src, out] + (['-y'] if force else [])
            rc, _log = self._run(cmd, env=child_env(pw))
            cleanup_tmp(out)
            res['rc'] = rc
            if self.cancelled:
                res['cancelled'] = True
            elif rc == 0:
                res['ok'] = True
        except Exception:
            pass
        self._uiq.put(('done', res))
        return res

    def do_cancel(self):
        if not self.busy:
            return
        self.cancelled = True
        self.paused = False
        proc = self.proc
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
            if sys.platform == 'win32':
                try:
                    subprocess.call(['taskkill', '/F', '/T', '/PID', str(proc.pid)],
                                    creationflags=CW, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
                except Exception:
                    pass
        self._dirty = True

    def _suspend(self, on):
        if sys.platform != 'win32' or not self.proc:
            return False
        try:
            import ctypes
            k = ctypes.windll.kernel32
            h = k.OpenProcess(0x1F0FFF, False, int(self.proc.pid))
            if not h:
                return False
            if on:
                st = ctypes.windll.ntdll.NtSuspendProcess(h)
            else:
                st = ctypes.windll.ntdll.NtResumeProcess(h)
            k.CloseHandle(h)
            return st == 0
        except Exception:
            return False

    def toggle_pause(self):
        if not self.busy:
            return
        if self.paused:
            # 没有子进程时（复制阶段/任务间隙）直接恢复标志即可
            if not self.proc or self._suspend(False):
                self.paused = False
        else:
            if not self.proc or self._suspend(True):
                self.paused = True
        self._dirty = True

    # -------------------------------------------------------------- 队列
    def start_queue(self, tasks):
        if self.busy or not tasks:
            return
        self.tasks = tasks
        for t in self.tasks:
            t.setdefault('status', 'waiting')
            t.setdefault('pct', 0.0)
            t.setdefault('done', 0)
            t.setdefault('total', 0)
            t.setdefault('out', 0)
        self.busy = True
        self.cancelled = False
        self.paused = False
        self.t0 = time.perf_counter()
        self._task_token = object()
        self._progress = 0
        self._hb_val = 0.0
        self._hb_last = time.time()
        self.task = None
        self._rate = 0.0
        self._eta = None
        self.set_page('progress')
        threading.Thread(target=self._queue_worker, args=(self._task_token,), daemon=True).start()

    def _queue_worker(self, token):
        try:
            self._queue_run(token)
        except Exception:
            import traceback
            traceback.print_exc()
            for t in self.tasks:
                if t.get('status') in ('running', 'waiting'):
                    t['status'] = 'failed'
            self._uiq.put(('queue_done', token))

    def _queue_run(self, token):
        for t in self.tasks:
            if self.cancelled or token is not self._task_token:
                break
            self._uiq.put(('task', token, t, 'running'))
            while self.paused and not self.cancelled:
                time.sleep(0.1)
            if self.cancelled:
                break
            self._run_task(t, token)
        for t in self.tasks:
            if t.get('status') == 'running':
                t['status'] = 'cancelled' if self.cancelled else 'failed'
        self._uiq.put(('queue_done', token))

    def _run_task(self, t, token):
        if t.get('kind') == 'compress':
            exe = self.core if t.get('engine') == 'core' else self.pack
            if not exe:
                res = {'kind': 'compress', 'token': token, 'ok': False, 'dst': t['dst'], 'rc': -1}
                self._uiq.put(('done', res))
                return res
            return self._cw(t.get('engine', 'core'), exe, t['src'], t['dst'], t.get('pw', ''),
                            t.get('force', False), t.get('threads', self._threads()),
                            t.get('level', self.level), t.get('backend', self.backend), token,
                            v16=t.get('zpg_v16', False))
        return self._extract_task(t, token)

    def _extract_task(self, t, token):
        exe = self.core if t.get('archive_kind') == 'core' else self.pack
        if not exe:
            res = {'kind': 'extract', 'token': token, 'ok': False, 'dst': t['dst'], 'rc': -1}
            self._uiq.put(('done', res))
            return res
        src, out = t['src'], t['dst']
        sel = t.get('selection')
        policy = t.get('conflict', 'overwrite')
        keep = t.get('keep_structure', True)
        pw = t.get('pw', '')
        if sel is None and policy == 'overwrite' and keep:
            res = self._dw(exe, src, out, pw, t.get('force', False), token)
            if res.get('ok'):
                res['out'] = t.get('sel_size', 0)
            return res
        tmp = tempfile.mkdtemp(prefix='lp-ext-')
        try:
            res = self._dw(exe, src, tmp, pw, True, token)
            if not res.get('ok'):
                res['dst'] = out
                return res
            entries = t.get('entries') or []
            if sel is None:
                tops = [e['name'].replace('\\', '/') for e in entries
                        if '/' not in e['name'] and '\\' not in e['name']]
            else:
                # 统一分隔符，并剔除已被已选父目录覆盖的子条目，避免递归展开重复复制产生重命名副本
                sel_set = {str(s).replace('\\', '/') for s in sel}
                tops = []
                for s in sorted(sel_set):
                    if any(s.startswith(p + '/') for p in sel_set if p != s):
                        continue
                    tops.append(s)
            try:
                os.makedirs(out, exist_ok=True)
            except OSError:
                res['ok'] = False
                res['dst'] = out
                return res
            if not tops:
                tops = [e['name'].replace('\\', '/') for e in entries if not e.get('dir')]
            copied = 0
            failed = 0
            for rel in tops:
                if self.cancelled:
                    res['ok'] = False
                    res['cancelled'] = True
                    break
                n, bad = self._copy_entry(tmp, out, rel, policy, keep)
                copied += n
                failed += bad
            if failed:
                res['ok'] = False
            res['out'] = copied
            res['dst'] = out
            return res
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _copy_entry(self, src_root, dst_root, rel, policy, keep):
        """返回 (已复制字节数, 失败文件数)。拒绝 ../ 与绝对路径条目。"""
        try:
            parts = _safe_entry_parts(rel)
        except ValueError:
            return 0, 1
        if not parts:
            return 0, 0
        rel_n = '/'.join(parts)
        srcp = os.path.join(src_root, *parts)
        if not os.path.exists(srcp):
            return 0, 1
        if os.path.isdir(srcp):
            n, bad = 0, 0
            try:
                names = sorted(os.listdir(srcp))
            except OSError:
                return 0, 1
            for name in names:
                if self.cancelled:
                    return n, bad + 1
                a, b = self._copy_entry(src_root, dst_root, rel_n + '/' + name, policy, keep)
                n += a
                bad += b
            return n, bad
        target = parts if keep else parts[-1:]
        dstp = os.path.join(dst_root, *target)
        # 双保险：目标必须落在输出目录内
        if os.path.commonpath([os.path.abspath(dstp), os.path.abspath(dst_root)]) != \
                os.path.abspath(dst_root):
            return 0, 1
        try:
            os.makedirs(os.path.dirname(dstp), exist_ok=True)
        except OSError:
            return 0, 1
        if os.path.exists(dstp):
            if policy == 'skip':
                return 0, 0
            if policy == 'rename':
                dstp = self._unique_path(dstp)
        try:
            shutil.copy2(srcp, dstp)
            return os.path.getsize(dstp), 0
        except OSError:
            return 0, 1

    def _unique_path(self, p):
        base, ext = os.path.splitext(p)
        i = 1
        while True:
            cand = '%s (%d)%s' % (base, i, ext)
            if not os.path.exists(cand):
                return cand
            i += 1

    def _apply_done(self, res):
        if res.get('token') is not self._task_token:
            return
        t = self.task
        if t is not None:
            if res.get('cancelled'):
                t['status'] = 'cancelled'
            elif res.get('ok'):
                t['status'] = 'done'
                t['pct'] = 100.0
                t['out'] = res.get('out', 0)
                t['elapsed'] = res.get('elapsed', 0)
                t['backend'] = res.get('backend', '')
            else:
                t['status'] = 'failed'
                t['rc'] = res.get('rc', 0)
            if (t.get('kind') == 'extract' and not res.get('ok') and not res.get('cancelled')
                    and t.get('pw')):
                # 密码错误等解压失败：清空已保存密码，下次点击解压重新弹出密码框
                self.ex_password = ''
            self._record_history(t, res)
            self._progress = t.get('pct', 0)
        self._dirty = True

    def _finish_run(self):
        self.busy = False
        self.paused = False
        self._hb_val = 0.0
        done = [t for t in self.tasks if t.get('status') == 'done']
        self.task = None
        self._task_token = None
        self._progress = None
        self._rate = 0.0
        self._eta = None
        self._close_mini(restore=True)
        if done and not self.cancelled:
            _last = done[-1]
            _want_open = (self.settings.get('open_after_extract', True)
                          if _last.get('kind') == 'extract'
                          else self.settings.get('open_after', True))
            if _want_open:
                _d = _last.get('dst', '')
                _d = _d if _last.get('kind') == 'extract' else os.path.dirname(_d)
                if _d and os.path.isdir(_d):
                    try:
                        if sys.platform == 'win32':
                            os.startfile(_d)
                        elif sys.platform == 'darwin':
                            subprocess.Popen(['open', _d])
                        else:
                            subprocess.Popen(['xdg-open', _d])
                    except Exception:
                        pass
            self._show_done_popup(done[-1])
        elif self.cancelled:
            self._toast_show(tr('err_cancelled'))
        else:
            self._toast_show(tr('err_failed', rc=(self.tasks[0].get('rc', 0) if self.tasks else 0)))
        self._dirty = True

    def _record_history(self, t, res):
        entry = {
            'name': os.path.basename(t.get('dst', '')) or t.get('name', ''),
            'path': t.get('dst', ''),
            'kind': t.get('kind', 'compress'),
            'orig': int(t.get('orig', 0) or 0),
            'out': int(res.get('out', 0) or 0),
            'ts': time.time(),
            'status': 'done' if res.get('ok') else ('cancelled' if res.get('cancelled') else 'failed'),
        }
        self.history.insert(0, entry)
        if len(self.history) > 2000:
            del self.history[2000:]
        if not save_history(self.history):
            # 极少数情况下目标被占用（如另一实例正在读）导致写入失败，延迟重试一次，避免历史记录丢失
            try:
                import threading as _th
                _th.Timer(0.3, lambda: save_history(self.history)).start()
            except Exception:
                pass

    # -------------------------------------------------------------- 入口：压缩
    def do_compress(self):
        if self.busy:
            return
        if not self.items:
            self._toast_show(tr('err_need_items'))
            return
        if any(it.get('scanning') for it in self.items):
            self._toast_show(tr('scanning'))
            return
        tasks = []
        for it in self.items:
            dst = self._output_path(it['path'])
            tasks.append({'kind': 'compress', 'name': os.path.basename(dst), 'src': it['path'],
                          'dst': dst, 'engine': 'pack' if self.fmt == 'pak' else 'core',
                          'level': self.level, 'backend': self.backend, 'force': False,
                          'zpg_v16': self.fmt == 'zpg' and self.settings.get('zpg_v16', False),
                          'pw': self.password, 'orig': it['size'], 'files': it['files'],
                          'icon': it['icon'], 'ext': it['ext'] or self._ext().lstrip('.')})
        _seen = set()
        for t in tasks:
            if t['dst'].lower() in _seen:
                t['dst'] = self._unique_path(t['dst'])
                t['name'] = os.path.basename(t['dst'])
            _seen.add(t['dst'].lower())
        conflicts = [t['dst'] for t in tasks if os.path.exists(t['dst'])]
        if conflicts and self.settings.get('confirm_overwrite', True):
            if len(conflicts) == 1:
                msg = tr('ask_overwrite', dst=conflicts[0])
            else:
                msg = tr('ask_overwrite', dst='%s 等 %d 个文件' % (os.path.basename(conflicts[0]),
                                                                  len(conflicts)))
            self._confirm(msg, on_ok=lambda: self._start_compress(tasks, True))
            return
        # 关闭“覆盖前先确认”时，已存在的目标直接覆盖（force=True），而不是无 -y 导致引擎拒绝覆盖
        self._start_compress(tasks, bool(conflicts and not self.settings.get('confirm_overwrite', True)))

    def _start_compress(self, tasks, force):
        if force:
            for t in tasks:
                t['force'] = True
        self.start_queue(tasks)

    # -------------------------------------------------------------- 入口：解压
    def do_extract(self):
        if self.busy:
            return
        arc = self.archive
        if not arc or not arc.get('entries'):
            self._toast_show(tr('err_need_archive'))
            return
        nsel, selsz = self._sel_stats()
        if not nsel:
            self._toast_show(tr('err_need_selection'))
            return
        ent = arc['entries']
        allsel = (len(self.sel) == len(ent))
        selection = None if allsel else {ent[i]['name'] for i in self.sel}
        base = os.path.splitext(arc['path'])[0]
        # 归档内若存在多个顶层条目（压缩单个文件夹时引擎不写入顶层文件夹名），
        # 统一在解压根目录内再套一层以包名命名的文件夹，保证“压缩一个文件夹 →
        # 解压得到同样的文件夹”，内容不会散落到目标目录里（与 7-Zip/资源管理器行为一致）
        _tops = set()
        for _e in ent:
            _nm = str(_e.get('name', '')).replace('\\', '/')
            _top = _nm.split('/')[0] if _nm else ''
            if _top:
                _tops.add(_top)
        _out_root = self.settings.get('extract_dir') or os.path.dirname(base)
        if len(_tops) > 1:
            out = os.path.join(_out_root, os.path.basename(base))
        else:
            out = self.settings.get('extract_dir') or base
        if os.path.isdir(out) and any(os.scandir(out)):
            first = ent[min(self.sel)]['name'] if self.sel else ''
            clash = os.path.join(out, *first.replace('\\', '/').split('/')) if first else ''
            if clash and os.path.exists(clash):
                self._show_exists_popup(arc, clash, out,
                                        lambda policy: self._start_extract(arc, out, selection,
                                                                           nsel, selsz, policy))
                return
            if self.settings.get('confirm_merge', True):
                self._confirm(tr('ask_merge', dir=out),
                              on_ok=lambda: self._start_extract(arc, out, selection, nsel, selsz,
                                                                self.settings.get('conflict',
                                                                                  'overwrite')))
                return
        self._start_extract(arc, out, selection, nsel, selsz,
                            self.settings.get('conflict', 'overwrite'))

    def _start_extract(self, arc, out, selection, nsel, selsz, policy):
        pw = self.ex_password
        if arc.get('encrypted') and not pw:
            def _with_pw(p):
                self.ex_password = p or ''
                self._start_extract(arc, out, selection, nsel, selsz, policy)
            self._ask_password(_with_pw)
            return
        ext = os.path.splitext(arc['name'])[1].lower().lstrip('.') or 'zip'
        task = {'kind': 'extract', 'name': arc['name'], 'src': arc['path'], 'dst': out,
                'archive_kind': arc['kind'], 'pw': pw, 'force': True, 'selection': selection,
                'entries': arc['entries'], 'sel_size': selsz,
                'conflict': policy,
                'keep_structure': bool(self.settings.get('keep_structure', True)),
                'orig': arc['size'], 'files': nsel, 'icon': 'archive', 'ext': ext}
        self.start_queue([task])

    def _choose_extract_dir(self):
        p = filedialog.askdirectory()
        if p:
            self.settings['extract_dir'] = p
            self._persist()
            self._dirty = True

    def _toggle_pw(self):
        ent = self._entries.get('pw')
        if self.password:
            self.password = ''
            if ent is not None:
                try:
                    ent.delete(0, 'end')
                except Exception:
                    pass
            self._anim_to('pw', 0.0)
        else:
            self._pw_focus = True
            self._anim_to('pw', 1.0)
            self._focus_entry('pw')
        self._dirty = True

    def _ask_password(self, cb):
        ent = self._entries.get('pwpop')
        if ent is not None:
            try:
                ent.delete(0, 'end')
            except Exception:
                pass
        self.popup = {'type': 'pw', 'w': 470.0, 'h': 430.0, 'on_ok': cb}
        self._popup_t = time.time()
        self._dirty = True

    def _reload_entries(self, pw):
        # 解压密码单独保存，不能污染压缩页的加密密码
        self.ex_password = pw or ''
        if self.archive:
            self.archive['loading'] = True
            self._ent_gen += 1
            gen = self._ent_gen
            threading.Thread(target=self._entries_worker, args=(self.archive['path'], gen),
                             daemon=True).start()

    # -------------------------------------------------------------- 后台迷你窗
    def _open_mini(self):
        if self._mini is not None:
            return
        try:
            win = tk.Toplevel(self.root)
            win.overrideredirect(True)
            win.attributes('-topmost', True)
            w, h = 360, 96
            sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
            win.geometry('%dx%d+%d+%d' % (w, h, sw - w - 24, sh - h - 64))
            cv = tk.Canvas(win, width=w, height=h, highlightthickness=0, bd=0,
                           bg=self.T['bg'])
            cv.pack()
            self._mini = (win, cv, w, h)
            self._mini_tick()
        except Exception:
            self._mini = None

    def _mini_tick(self):
        if not self._mini:
            return
        win, cv, w, h = self._mini
        try:
            cv.delete('all')
            T = self.T
            ph, pad = self.gfx.rr(w, h, 18, fill=T['card'], line=T['card_line'],
                                  shadow=T['card_shadow'], shadow_blur=12, shadow_dy=4,
                                  shadow_pad=18)
            cv.create_image(-pad, -pad, anchor='nw', image=ph)
            t = self.task
            name = (t or {}).get('name', tr('app_name'))
            cv.create_text(22, 28, text=name, anchor='w', fill=T['ink'],
                           font=(FONT_FAMILY, -15, 'bold'))
            pct = (t or {}).get('pct', 0.0) if t else 0.0
            if self.busy:
                pct = max(pct, getattr(self, '_hb_val', 0.0))
            bar = self.gfx.bar(w - 44, 8, pct, T['progress_track'], T['progress_fill'])
            cv.create_image(22, 48, anchor='nw', image=bar)
            cv.create_text(22, 72, text='%.0f%%' % pct, anchor='w', fill=T['muted'],
                           font=(FONT_FAMILY, -13))
            cv.create_text(w - 22, 72, text=tr('btn_restore'), anchor='e', fill=T['accent'],
                           font=(FONT_FAMILY, -13, 'bold'))
            cv.bind('<Button-1>', lambda e: self._close_mini(True))
        except Exception:
            pass
        try:
            win.after(200, self._mini_tick)
        except Exception:
            pass

    def _close_mini(self, restore=False):
        if self._mini:
            win = self._mini[0]
            try:
                win.destroy()
            except Exception:
                pass
            self._mini = None
        if restore:
            try:
                self.root.deiconify()
                self.root.lift()
            except Exception:
                pass

    def _go_background(self):
        if not self.busy:
            return
        try:
            self.root.withdraw()
        except Exception:
            pass
        self._open_mini()

    # -------------------------------------------------------------- 历史记录
    def _h_rows(self):
        q = (self.h_query or '').strip().lower()
        rows = []
        for e in self.history:
            if self.h_filter == 'compress' and e.get('kind') != 'compress':
                continue
            if self.h_filter == 'extract' and e.get('kind') != 'extract':
                continue
            if q and q not in str(e.get('name', '')).lower():
                continue
            rows.append(e)
        return rows

    def _h_pages(self):
        return max(1, int(math.ceil(len(self._h_rows()) / 6.0)))

    def _clear_history(self):
        self.history = []
        save_history([])
        self.h_page = 1
        self._dirty = True

    def _open_dir_of(self, idx):
        rows = self._h_rows()
        if not (0 <= idx < len(rows)):
            return
        d = os.path.dirname(rows[idx].get('path', ''))
        if not d or not os.path.isdir(d):
            # 目录已不存在时给出明确提示，不再静默无反应
            self._toast_show(tr('h_dir_missing'))
            self._dirty = True
            return
        try:
            if sys.platform == 'win32':
                os.startfile(d)
            elif sys.platform == 'darwin':
                subprocess.Popen(['open', d])
            else:
                subprocess.Popen(['xdg-open', d])
        except Exception:
            self._toast_show(tr('h_dir_missing'))
            self._dirty = True

    # -------------------------------------------------------------- 设置动作
    def _settings_action(self, key):
        _toggle_keys = {'zpg_v16': 'zpg_v16', 'autostart': 'autostart', 'ctx': 'context_menu',
                        'open_after': 'open_after', 'confirm_overwrite': 'confirm_overwrite',
                        'confirm_merge': 'confirm_merge',
                        'ex_open_after': 'open_after_extract', 'ex_keep': 'keep_structure'}
        if key == 'autostart':
            on = not self.settings.get('autostart', False)
            self.settings['autostart'] = on
            if not self._set_autostart(on):
                self.settings['autostart'] = False
                self._toast_show(tr('err_failed', rc=1))
        elif key == 'ctx':
            on = not self.settings.get('context_menu', False)
            self.settings['context_menu'] = on
            if not self._set_context_menu(on):
                self.settings['context_menu'] = False
                self._toast_show(tr('err_failed', rc=1))
        elif key == 'ex_open_after':
            self.settings['open_after_extract'] = not self.settings.get('open_after_extract', True)
        elif key == 'ex_keep':
            self.settings['keep_structure'] = not self.settings.get('keep_structure', True)
        elif key.startswith('conflict:'):
            self.settings['conflict'] = key[9:]
            self._anim_to('seg_conflict', {'overwrite': 0, 'skip': 1, 'rename': 2}.get(key[9:], 0))
        elif key == 'open_after':
            self.settings['open_after'] = not self.settings.get('open_after', True)
        elif key == 'zpg_v16':
            self.settings['zpg_v16'] = not self.settings.get('zpg_v16', False)
            self._est = self._est_key = None
        elif key == 'confirm_overwrite':
            self.settings['confirm_overwrite'] = not self.settings.get('confirm_overwrite', True)
        elif key == 'confirm_merge':
            self.settings['confirm_merge'] = not self.settings.get('confirm_merge', True)
        elif key.startswith('deflevel:'):
            self.set_level(key[9:])
        elif key.startswith('deffmt:'):
            self.set_fmt(key[7:])
        elif key == 'defdir':
            p = filedialog.askdirectory()
            if p:
                self.settings['out_dir'] = p
        elif key.startswith('theme:'):
            self.theme_pref = key[6:]
            self._apply_theme()
        elif key.startswith('lang:'):
            self._anim_to('seg_lang', 0 if key[5:] == 'zh' else 1)
            set_language(key[5:])
            self.settings['language'] = key[5:]
            self._refresh_texts()
        elif key.startswith('threads:'):
            try:
                self.settings['threads'] = max(0, min(24, int(key[8:])))
                self._anim_to('seg_threads',
                              {'0': 0, '4': 1, '8': 2, '16': 3}.get(key[8:], 0))
            except ValueError:
                pass
        elif key.startswith('engine:'):
            eng = key[7:]
            if eng == 'pack':
                self.set_fmt('pak')
            elif eng == 'core':
                if self.fmt == 'pak':
                    self.set_fmt('zpg')
                else:
                    self.engine = 'core'
            else:
                self.engine = 'core'
            self.settings['engine'] = self.engine
            self._anim_to('seg_engine', 0 if self.engine == 'core' else 1)
        elif key.startswith('backend:'):
            self.set_backend(key[8:])
        if key in _toggle_keys:
            self._anim_to('anim_set:' + key,
                          1.0 if self.settings.get(_toggle_keys[key]) else 0.0, dur=0.22)
        self._persist()

    def _reset_settings(self):
        lang = _current_lang
        # 若应用内设置认为系统自启/右键菜单已开启，恢复默认时同步关闭对应系统项，避免状态脱节
        try:
            if self.settings.get('autostart'):
                self._set_autostart(False)
            if self.settings.get('context_menu'):
                self._set_context_menu(False)
        except Exception:
            pass
        self.settings = dict(DEFAULT_SETTINGS)
        self.settings['language'] = lang
        self.level = '5'
        self.backend = 'gpu'
        self.fmt = 'zpg'
        self.engine = 'core'
        self.theme_pref = 'light'
        self._apply_theme()
        self._persist()
        self._toast_show(tr('toast_saved'))

    def _set_autostart(self, on):
        if sys.platform != 'win32':
            return False
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                 r'Software\Microsoft\Windows\CurrentVersion\Run', 0,
                                 winreg.KEY_SET_VALUE)
            if on:
                if getattr(sys, 'frozen', False):
                    val = '"%s"' % sys.executable
                else:
                    val = '"%s" "%s"' % (sys.executable, os.path.join(HERE, 'lightpress_gui.py'))
                winreg.SetValueEx(key, 'LightPress', 0, winreg.REG_SZ, val)
            else:
                try:
                    winreg.DeleteValue(key, 'LightPress')
                except FileNotFoundError:
                    pass
            winreg.CloseKey(key)
            return True
        except Exception:
            return False

    def _set_context_menu(self, on):
        if sys.platform != 'win32':
            return False
        try:
            import shell_integration
            ok, mode, _detail = shell_integration.set_context_menu_enabled(bool(on))
            if on and ok:
                if mode == 'classic':
                    self._toast_show('已启用经典右键菜单（显示更多选项 / 经典菜单中）')
                else:
                    self._toast_show('右键菜单已开启：右键压缩包即可解压到此处 / 智能解压')
            return bool(ok)
        except Exception:
            return False


_attach(App, _EngineMixin)

# --------------------------------------------------------------------------- 过程化小图标
def _gfx_glyph(self, name, px, color):
    if self.dry:
        return None
    px = max(8, int(round(px)))
    key = ('glyph', name, px, color)
    if key in self.photo:
        return self.photo[key]
    S = px * 4
    im = Image.new('RGBA', (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    lw = max(2, int(S * 0.08))
    c = _rgba(color)
    cx = cy = S / 2.0
    if name == 'sun':
        r = S * 0.20
        d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=c, width=lw)
        for i in range(8):
            a = math.radians(i * 45)
            d.line([(cx + math.cos(a) * S * 0.30, cy + math.sin(a) * S * 0.30),
                    (cx + math.cos(a) * S * 0.42, cy + math.sin(a) * S * 0.42)],
                   fill=c, width=lw)
    elif name == 'info':
        r = S * 0.36
        d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=c, width=lw)
        d.line([(cx, cy - S * 0.06), (cx, cy + S * 0.18)], fill=c, width=lw)
        d.ellipse([cx - lw * 0.6, cy - S * 0.20, cx + lw * 0.6, cy - S * 0.20 + lw * 1.2], fill=c)
    elif name in ('chev_right', 'chev_left'):
        s = 1 if name == 'chev_right' else -1
        d.line([(cx - s * S * 0.10, cy - S * 0.20), (cx + s * S * 0.12, cy)], fill=c, width=lw)
        d.line([(cx + s * S * 0.12, cy), (cx - s * S * 0.10, cy + S * 0.20)], fill=c, width=lw)
    elif name == 'check':
        d.line([(cx - S * 0.22, cy + S * 0.02), (cx - S * 0.05, cy + S * 0.18),
                (cx + S * 0.24, cy - S * 0.16)], fill=c, width=lw, joint='curve')
    elif name == 'dot':
        r = S * 0.16
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=c)
    out = im.resize((px, px), Image.LANCZOS)
    ph = ImageTk.PhotoImage(out)
    self.photo[key] = ph
    return ph


Gfx.glyph = _gfx_glyph


# --------------------------------------------------------------------------- App：历史/设置/弹窗
class _PagesMixin:
    def _glyph(self, name, x, y, size, color):
        ph = self.gfx.glyph(name, self.L(size), color)
        if ph is not None:
            self.blit(ph, x, y)

    def _hide_entries(self):
        want = {
            'pw': self.page == 'compress' and not self.popup and
                  (self._pw_focus or bool(self.password)),
            'search': self.page == 'history' and not self.popup,
            'pwpop': bool(self.popup and self.popup.get('type') == 'pw'),
        }
        for which in ('pw', 'search', 'pwpop'):
            if not want.get(which) and self._ent_geom.get(which) is not None:
                ent = self._entries.get(which)
                if ent is not None:
                    try:
                        ent.place_forget()
                    except Exception:
                        pass
                self._ent_geom[which] = None

    # -------------------------------------------------------------- 历史记录页
    def _delta(self, cur, prev):
        if not prev:
            return '+100%' if cur else '0%'
        p = (cur - prev) * 100.0 / prev
        return ('%+.0f%%' % p)

    def _big(self, x, y, value, unit, size=32):
        T = self.T
        self.text(x, y, value, size, T['ink'], 'w', bold=True)
        if unit:
            w = self._measure(value, size, True) / max(0.01, self.s)
            self.text(x + w + 6, y + 4, unit, 18, T['ink2'], 'w')

    def _time_text(self, ts):
        try:
            t = time.localtime(ts)
            now = time.localtime()
        except Exception:
            return ''
        d = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))
        today = time.mktime((now.tm_year, now.tm_mon, now.tm_mday, 0, 0, 0, 0, 0, -1))
        hm = '%02d:%02d' % (t.tm_hour, t.tm_min)
        if d == today:
            return '%s %s' % (tr('h_today'), hm)
        if d == today - 86400:
            return '%s %s' % (tr('h_yesterday'), hm)
        if _current_lang == 'zh':
            return '%d月%d日 %s' % (t.tm_mon, t.tm_mday, hm)
        return '%02d-%02d %s' % (t.tm_mon, t.tm_mday, hm)

    def _page_numbers(self, cur, total):
        if total <= 5:
            return list(range(1, total + 1))
        if cur <= 3:
            return [1, 2, 3, '...', total]
        if cur >= total - 2:
            return [1, '...', total - 2, total - 1, total]
        return [1, '...', cur, '...', total]

    def _draw_history(self):
        T = self.T
        self._cy = self._page_offset()
        sc = max(0.01, self.s)
        now = time.localtime()
        month_start = time.mktime((now.tm_year, now.tm_mon, 1, 0, 0, 0, 0, 0, -1))
        if now.tm_mon == 1:
            prev_start = time.mktime((now.tm_year - 1, 12, 1, 0, 0, 0, 0, 0, -1))
        else:
            prev_start = time.mktime((now.tm_year, now.tm_mon - 1, 1, 0, 0, 0, 0, 0, -1))

        def count(kind, lo, hi):
            return sum(1 for e in self.history if e.get('kind') == kind and
                       e.get('status') == 'done' and lo <= e.get('ts', 0) < hi)

        c_now = count('compress', month_start, float('inf'))
        c_prev = count('compress', prev_start, month_start)
        d_now = count('extract', month_start, float('inf'))
        d_prev = count('extract', prev_start, month_start)
        saved = sum(max(0, e.get('orig', 0) - e.get('out', 0)) for e in self.history
                    if e.get('kind') == 'compress' and e.get('status') == 'done')
        sv = human(saved)
        sv_num, sv_unit = (sv.rsplit(' ', 1) + [''])[:2] if ' ' in sv else (sv, '')
        unit_times = tr('h_times') if 'h_times' in I18N else ('次' if _current_lang == 'zh' else '')
        cards = [
            ('compress', tr('h_month_c'), str(c_now), unit_times,
             tr('h_vs', p=self._delta(c_now, c_prev)), T['accent'], T['accent_soft']),
            ('extract', tr('h_month_d'), str(d_now), unit_times,
             tr('h_vs', p=self._delta(d_now, d_prev)), T['green'], T['green_soft']),
            ('saved', tr('h_saved'), sv_num, sv_unit, tr('h_saved_note'),
             T['accent'], T['accent_soft']),
        ]
        for i, (kind, label, val, unit, note, col, bg) in enumerate(cards):
            x = 119.0 + i * 523.0
            y, w, h = 111.0, 493.0, 175.0
            self.card(x, y, w, h, 20)
            self.dot(x + 56, y + 58, 28, bg)
            icon = {'compress': 'compress', 'extract': 'extract', 'saved': 'diamond'}[kind]
            self.icon(icon, x + 38, y + 40, 36, tint=col)
            self.text(x + 108, y + 44, label, 15, T['muted'], 'w')
            self._big(x + 108, y + 86, val, unit)
            self.text(x + 108, y + 128, note, 14, T['muted'], 'w')

        sy = 329.0
        self._field(121, sy, 410, 49, focus=self._search_focus)
        self.icon('search', 137, sy + 13, 24, tint=T['muted'])
        show = (self.page == 'history' and not self.popup and
                (self._search_focus or bool(self.h_query)))
        self._sync_entry('search', 172, sy + 12, 340, 26, show=show)
        if not show:
            self.text(172, sy + 24, tr('h_search'), 16, T['faint'], 'w')
        self.hit('search_field', 121, sy, 410, 49)
        self._seg('hfilter', 560, sy + 2, 300, 45,
                  [('all', tr('h_all')), ('compress', tr('h_compress')),
                   ('extract', tr('h_extract'))], self.h_filter, 'seg_hfilter', du=16)
        self.text(1660, sy + 24, tr('h_records', n=len(self._h_rows())), 16, T['muted'], 'e')

        tx, ty, tw, th = 118.0, 402.0, 1546.0, 605.0
        self.card(tx, ty, tw, th, 20)
        self.text(tx + 25, ty + 26, tr('th_name'), 15, T['muted'], 'w')
        for cx, label in ((634, tr('th_type')), (808, tr('th_orig')), (985, tr('th_result')),
                          (1170, tr('th_time')), (1319, tr('th_status')), (1550, tr('th_action'))):
            self.text(cx, ty + 26, label, 15, T['muted'], 'w')
        self.line_h(tx, ty + 52, tw)
        rows = self._h_rows()
        self.h_page = max(1, min(self._h_pages(), self.h_page))
        per = 6
        start = (self.h_page - 1) * per
        if not rows:
            self.text(tx + tw / 2, ty + 300, tr('h_empty'), 19, T['muted'], 'center')
        for k in range(per):
            idx = start + k
            if idx >= len(rows):
                break
            e = rows[idx]
            ry = ty + 52 + k * 82.0 + self._stagger(k)
            if self._hover == 'hrow:%d' % idx:
                ph, pad = self.gfx.rr(self.L(tw - 16), self.L(74), self.L(12), fill=T['row_hover'])
                self.blit(ph, tx + 8, ry + 4, pad)
            self.hit('hrow:%d' % idx, tx + 8, ry + 4, tw - 16, 74)
            icon, _tk = file_kind(e.get('name', ''))
            if icon == 'archive':
                ext = os.path.splitext(e.get('name', ''))[1].lower().lstrip('.') or 'zip'
                self.blit(self.gfx.archive_icon(ext, self.L(40)), tx + 30, ry + 21)
            else:
                self.icon(icon, tx + 30, ry + 21, 40)
            self.text(tx + 82, ry + 28, e.get('name', ''), 18, T['ink'], 'w', bold=True,
                      max_du=408)
            d = os.path.dirname(e.get('path', ''))
            self.text(tx + 82, ry + 52, tr('h_saved_to', dir=self._short(d, 360)), 14, T['muted'],
                      'w', max_du=408)
            is_c = (e.get('kind') == 'compress')
            self._pill(634, ry + 26, 72, 30, tr('h_compress') if is_c else tr('h_extract'),
                       T['accent_soft'] if is_c else T['green_soft'],
                       T['accent'] if is_c else T['green'])
            self.text(808, ry + 41, human(e.get('orig', 0)), 17, T['ink2'], 'w')
            self.text(985, ry + 41, human(e.get('out', 0)), 17, T['ink2'], 'w')
            self.text(1170, ry + 41, self._time_text(e.get('ts', 0)), 16, T['muted'], 'w')
            ok = (e.get('status') == 'done')
            self._pill(1319, ry + 26, 96, 30, tr('h_status_done') if ok else tr('h_status_failed'),
                       T['green_soft'] if ok else T['red_soft'], T['green'] if ok else T['red'])
            ph, pad = self.gfx.rr(self.L(36), self.L(36), self.L(10), fill=T['btn_ghost'],
                                  line=T['btn_ghost_line'], line_w=max(1.0, self.L(1.0)))
            self.blit(ph, 1550, ry + 23, pad)
            self.icon('openfolder', 1558, ry + 31, 20, tint=T['accent'])
            self.hit('hopen:%d' % idx, 1550, ry + 23, 36, 36)
            if k < per - 1 and idx < len(rows) - 1:
                self.line_h(tx + 24, ry + 82, tw - 48, T['row_line'])

        self.line_h(tx, ty + 548, tw)
        self.icon('trash', tx + 22, ty + 563, 22, tint=T['muted'])
        self.text(tx + 52, ty + 577, tr('h_clear'), 16, T['muted'], 'w')
        self.hit('h_clear', tx + 18, ty + 560, 130, 34)
        pages = self._h_pages()
        px = tx + tw - 25.0
        self._pager_btn(px - 36, ty + 561, 'chev_right',
                        'hpage:%d' % min(pages, self.h_page + 1), self.h_page < pages)
        px -= 44
        for n in reversed(self._page_numbers(self.h_page, pages)):
            if n == '...':
                self.text(px - 18, ty + 577, '…', 16, T['muted'], 'center')
                px -= 34
            else:
                sel = (n == self.h_page)
                if sel:
                    ph, pad = self.gfx.rr(self.L(36), self.L(32), self.L(9), fill=T['ink'])
                    self.blit(ph, px - 36, ty + 561, pad)
                self.text(px - 18, ty + 577, str(n), 15, '#ffffff' if sel else T['ink2'],
                          'center', bold=sel)
                self.hit('hpage:%d' % n, px - 36, ty + 561, 36, 32)
                px -= 42
        self._pager_btn(px - 36, ty + 561, 'chev_left',
                        'hpage:%d' % max(1, self.h_page - 1), self.h_page > 1)
        a = start + 1
        b = min(len(rows), start + per)
        if rows:
            self.text(px - 60, ty + 577, tr('h_page', a=a, b=b, n=len(rows)), 15, T['muted'], 'e')
        else:
            self.text(px - 60, ty + 577, tr('h_records', n=0), 15, T['muted'], 'e')

    def _pager_btn(self, x, y, glyph, name, enabled):
        T = self.T
        ph, pad = self.gfx.rr(self.L(36), self.L(32), self.L(9), fill=T['btn_ghost'],
                              line=T['btn_ghost_line'], line_w=max(1.0, self.L(1.0)))
        self.blit(ph, x, y, pad)
        self._glyph(glyph, x + 8, y + 6, 20, T['ink2'] if enabled else T['faint'])
        if enabled:
            self.hit(name, x, y, 36, 32)

    # -------------------------------------------------------------- 设置页
    def _draw_settings(self):
        T = self.T
        self._cy = self._page_offset()
        sc = max(0.01, self.s)
        lx, ly, lw, lh = 118.0, 110.0, 313.0, 897.0
        self.card(lx, ly, lw, lh, 20)
        items = [('general', 's_general', 'gear'), ('compress', 's_compress', 'compress'),
                 ('extract', 's_extract', 'extract'), ('appearance', 's_appearance', 'sun'),
                 ('about', 's_about', 'info')]
        for i, (key, tkey, icon) in enumerate(items):
            iy = ly + 18 + i * 51.0
            sel = (self.sub == key)
            if sel:
                ph, pad = self.gfx.rr(self.L(lw - 24), self.L(47), self.L(13), fill=T['accent_soft'])
                self.blit(ph, lx + 12, iy, pad)
            col = T['accent'] if sel else T['ink2']
            if icon in ('sun', 'info'):
                self._glyph(icon, lx + 30, iy + 11, 24, col)
            else:
                self.icon(icon, lx + 30, iy + 11, 24, tint=col)
            self.text(lx + 66, iy + 23, tr(tkey), 18, T['ink'] if sel else T['ink2'], 'w',
                      bold=sel)
            self._glyph('chev_right', lx + lw - 46, iy + 12, 22, T['faint'])
            self.hit('sub:' + key, lx + 12, iy, lw - 24, 47)
        self.text(lx + lw / 2, ly + lh - 62, '%s %s' % (tr('app_name'), tr('app_sub')), 15,
                  T['faint'], 'center')
        self.text(lx + lw / 2, ly + lh - 38, 'v%s' % APP_VERSION, 14, T['faint'], 'center')

        rx, ry, rw, rh = 467.0, 110.0, 1198.0, 897.0
        self.card(rx, ry, rw, rh, 20)
        titles = {'general': ('g_title', 'g_sub'), 'compress': ('c_title', 'c_sub'),
                  'extract': ('e_title', 'e_sub'), 'appearance': ('a_title', 'a_sub'),
                  'about': ('ab_title', 'ab_sub')}
        t1, t2 = titles.get(self.sub, ('g_title', 'g_sub'))
        self.text(rx + 25, ry + 38, tr(t1), 24, T['ink'], 'w', bold=True)
        self.text(rx + 25, ry + 72, tr(t2), 15, T['muted'], 'w')
        self.line_h(rx, ry + 96, rw)
        rows_y = [ry + 96 + i * 85.0 for i in range(3)]
        seg_x, seg_w = rx + rw - 25 - 360, 360.0

        def toggle_row(y, title, sub, name, on):
            self.text(rx + 25, y + 34, title, 18, T['ink'], 'w')
            self.text(rx + 25, y + 60, sub, 14, T['muted'], 'w')
            self._toggle(name, rx + rw - 25 - 48, y + 28, on, 'anim_' + name)
            self.line_h(rx + 25, y + 85, rw - 50, T['line_soft'])

        def seg_row(y, h, title, name, opts, cur, anim):
            cy = y + h / 2.0
            self.text(rx + 25, cy, title, 18, T['ink'], 'w')
            self._seg(name, seg_x, cy - 20, seg_w, 40, opts, cur, anim)
            self.line_h(rx + 25, y + h, rw - 50, T['line_soft'])

        if self.sub == 'general':
            toggle_row(rows_y[0], tr('g_autostart'), tr('g_autostart_sub'), 'set:autostart',
                       bool(self.settings.get('autostart', False)))
            toggle_row(rows_y[1], tr('g_ctx'), tr('g_ctx_sub'), 'set:ctx',
                       bool(self.settings.get('context_menu', False)))
            toggle_row(rows_y[2], tr('g_open_after'), tr('g_open_after_sub'), 'set:open_after',
                       bool(self.settings.get('open_after', True)))
            y = ry + 351.0
            seg_row(y, 72, tr('g_def_fmt'), 'set:deffmt',
                    [('zpg', tr('fmt_zpg')), ('zp', tr('fmt_zp')), ('pak', tr('fmt_pak')),
                     ('zip', tr('fmt_zip')), ('7z', tr('fmt_7z'))],
                    self.fmt, 'seg_fmt')
            y += 72
            seg_row(y, 73, tr('g_def_level'), 'set:deflevel',
                    [(str(i), tr('lv%d' % i)) for i in range(1, 6)], self.level, 'seg_level')
            y += 73
            cy = y + 37.5
            self.text(rx + 25, cy, tr('g_def_dir'), 18, T['ink'], 'w')
            fw = seg_w + 110 + 14
            self._field(rx + rw - 25 - fw, cy - 22, fw - 124, 44)
            od = self.settings.get('out_dir') or os.path.join(os.path.expanduser('~'), 'Downloads')
            self.icon('openfolder', rx + rw - 25 - fw + 14, cy - 11, 22, tint=T['accent'])
            self.text(rx + rw - 25 - fw + 44, cy, self._short(od, fw - 190), 16, T['ink'], 'w')
            self._button('set:defdir', rx + rw - 25 - 110, cy - 22, 110, 44, tr('g_change'),
                         'ghost', du=16)
            self.line_h(rx + 25, y + 75, rw - 50, T['line_soft'])
            self._theme_block(rx, ry + 571.0, rw)
        elif self.sub == 'compress':
            seg_row(rows_y[0], 85, tr('c_backend'), 'set:backend',
                    [('gpu', tr('be_gpu')), ('cpu', tr('be_cpu')), ('legacy', tr('be_legacy'))],
                    self.backend, 'seg_mode')
            seg_row(rows_y[1], 85, tr('c_threads'), 'set:threads',
                    [('0', tr('c_threads_auto')), ('4', '4'), ('8', '8'), ('16', '16')],
                    str(self.settings.get('threads', 0)), 'seg_threads')
            seg_row(rows_y[2], 85, tr('c_engine'), 'set:engine',
                    [('core', tr('c_engine_core')), ('pack', tr('c_engine_pack'))],
                    self.engine, 'seg_engine')
            toggle_row(ry + 351.0, tr('c_confirm_overwrite'), '', 'set:confirm_overwrite',
                       bool(self.settings.get('confirm_overwrite', True)))
            toggle_row(ry + 436.0, tr('c_zpg_v16'), tr('c_zpg_v16_sub'), 'set:zpg_v16',
                       bool(self.settings.get('zpg_v16', False)))
        elif self.sub == 'extract':
            toggle_row(rows_y[0], tr('ex_open_after'), '', 'set:ex_open_after',
                       bool(self.settings.get('open_after_extract', True)))
            toggle_row(rows_y[1], tr('ex_keep'), '', 'set:ex_keep',
                       bool(self.settings.get('keep_structure', True)))
            seg_row(rows_y[2], 85, tr('ex_conflict'), 'set:conflict',
                    [('overwrite', tr('ex_overwrite')), ('skip', tr('ex_skip')),
                     ('rename', tr('ex_rename'))], self.settings.get('conflict', 'overwrite'),
                    'seg_conflict')
            toggle_row(ry + 351.0, tr('e_confirm_merge'), '', 'set:confirm_merge',
                       bool(self.settings.get('confirm_merge', True)))
        elif self.sub == 'appearance':
            self._theme_block(rx, ry + 96.0, rw)
            y = ry + 400.0
            self.text(rx + 25, y + 30, tr('a_language'), 18, T['ink'], 'w')
            self._seg('set:lang', seg_x, y + 10, seg_w, 40,
                      [('zh', '简体中文'), ('en', 'English')], _current_lang, 'seg_lang')
        else:
            self._about_block(rx, ry + 96.0, rw)

        by = ry + 820.0
        self._button('set_reset', rx + rw - 25 - 214 - 24 - 214, by, 214, 52,
                     tr('btn_restore_defaults'), 'ghost', du=17)
        self._button('set_save', rx + rw - 25 - 214, by, 214, 52, tr('btn_save'), 'dark', du=17)

    def _theme_block(self, rx, y, rw):
        T = self.T
        self.text(rx + 25, y + 50, tr('g_theme'), 18, T['ink'], 'w')
        themes = [('light', tr('theme_light')), ('dark', tr('theme_dark')),
                  ('system', tr('theme_system'))]
        for i, (key, label) in enumerate(themes):
            x = rx + 315.0 + i * 290.0
            ty = y + 30.0
            sel = (self.theme_pref == key)
            ph, pad = self.gfx.rr(self.L(270), self.L(150), self.L(14), fill=T['card'],
                                  line=T['accent'] if sel else T['line'],
                                  line_w=max(1.5, self.L(2.5 if sel else 1.0)),
                                  shadow=T['card_shadow'], shadow_blur=8, shadow_dy=3,
                                  shadow_pad=14)
            self.blit(ph, x, ty, pad)
            base = THEMES['dark'] if key == 'dark' else THEMES['light']
            if key == 'system':
                self.cv.create_rectangle(self.X(x + 8), self.Y(ty + 8), self.X(x + 135),
                                         self.Y(ty + 142), fill=THEMES['light']['bg'], outline='')
                self.cv.create_rectangle(self.X(x + 135), self.Y(ty + 8), self.X(x + 262),
                                         self.Y(ty + 142), fill=THEMES['dark']['bg'], outline='')
            else:
                self.cv.create_rectangle(self.X(x + 8), self.Y(ty + 8), self.X(x + 262),
                                         self.Y(ty + 142), fill=base['bg'], outline='')
                self.cv.create_rectangle(self.X(x + 8), self.Y(ty + 8), self.X(x + 262),
                                         self.Y(ty + 32), fill=_tk(base['card_line']), outline='')
                for j in range(3):
                    self.cv.create_rectangle(self.X(x + 20), self.Y(ty + 48 + j * 30),
                                             self.X(x + 120), self.Y(ty + 68 + j * 30),
                                             fill=_tk(base['card']), outline='')
                self.cv.create_rectangle(self.X(x + 140), self.Y(ty + 48), self.X(x + 248),
                                         self.Y(ty + 132), fill=_tk(base['card']), outline='')
            self._glyph('sun' if key == 'light' else ('dot' if key == 'dark' else 'info'),
                        x + 100, ty + 166, 20, T['ink2'] if not sel else T['accent'])
            self.text(x + 126, ty + 176, label, 16, T['ink'] if sel else T['ink2'], 'w',
                      bold=sel)
            if sel:
                self.dot(x + 249, ty + 21, 13, T['accent'])
                self._glyph('check', x + 241, ty + 13, 16, '#ffffff')
            self.hit('set:theme:' + key, x, ty, 270, 190)

    def _about_block(self, rx, y, rw):
        T = self.T
        self.text(rx + 25, y + 40, tr('ab_version'), 18, T['ink'], 'w')
        self.text(rx + 240, y + 40, '%s %s  v%s' % (tr('app_name'), tr('app_sub'), APP_VERSION),
                  18, T['ink2'], 'w')
        self.line_h(rx + 25, y + 85, rw - 50, T['line_soft'])
        self.text(rx + 25, y + 125, tr('ab_engine'), 18, T['ink'], 'w')
        # 只显示引擎文件名，不暴露本机用户名目录与 Temp\_MEI 临时解压路径
        self.text(rx + 240, y + 125, 'LightPress Core' if self.core else tr('ab_missing'),
                  15, T['ink2'], 'w', max_du=rw - 290)
        self.text(rx + 240, y + 155, 'LightPress Pack' if self.pack else tr('ab_missing'),
                  15, T['ink2'], 'w', max_du=rw - 290)
        self.line_h(rx + 25, y + 190, rw - 50, T['line_soft'])
        self.text(rx + 25, y + 230, tr('ab_gpu'), 18, T['ink'], 'w')
        self._gpu_info()
        # 隐私保护：只展示 GPU 加速是否可用的概括状态，绝不外显显卡型号、显存容量或适配器列表
        self.text(rx + 240, y + 230, _gpu_display_lines(self)[0], 16, T['ink2'], 'w',
                  max_du=rw - 290)
        self.line_h(rx + 25, y + 350, rw - 50, T['line_soft'])
        # GitHub Star 引导卡片：空心五角星 + 仓库名，点击整行跳转仓库主页
        bx, by, bw, bh = rx + 25.0, y + 374.0, rw - 50.0, 108.0
        hov = (self._hover == 'gh_star')
        ph, pad = self.gfx.rr(self.L(bw), self.L(bh), self.L(16),
                              fill=T['accent_soft'] if hov else T['seg_track'],
                              line=T['accent'] if hov else T['card_line'],
                              line_w=max(1.0, self.L(1.0)), shadow=None)
        self.blit(ph, bx, by, pad)
        # 空心五角星（内部透明 fill=''，仅描边）
        scx, scy, sr = bx + 50.0, by + bh / 2.0, 24.0
        pts = []
        for k in range(10):
            ang = -math.pi / 2.0 + k * math.pi / 5.0
            rad = sr if k % 2 == 0 else sr * 0.42
            pts.extend((self.X(scx + rad * math.cos(ang)),
                        self.Y(scy + rad * math.sin(ang))))
        self.cv.create_polygon(*pts, fill='', outline=T['accent'],
                               width=max(1.6, self.L(2.2)), joinstyle='round')
        pw_w, pw_h = 196.0, 52.0
        pw_x = bx + bw - 24.0 - pw_w
        text_max = max(120.0, pw_x - (bx + 96.0) - 24.0)
        self.text(bx + 96.0, by + 37.0, tr('ab_star_t'), 19, T['ink'], 'w', bold=True,
                  max_du=text_max)
        self.text(bx + 96.0, by + 73.0, 'github.com/nikTOvios/LightPress', 15, T['muted'], 'w',
                  max_du=text_max)
        self._button('gh_star', pw_x, by + (bh - pw_h) / 2.0, pw_w, pw_h,
                     tr('ab_star_go'), 'dark', du=16)
        self.hit('gh_star', bx, by, bw, bh)

    def _gpu_info(self):
        if getattr(self, '_gpu_cache', None) is None:
            lines = []
            core = self.core
            if core:
                try:
                    p = subprocess.run([core, '--gpu-info'], capture_output=True, text=True,
                                       encoding='utf-8', errors='replace', timeout=20,
                                       creationflags=CW)
                    lines = [x.strip() for x in (p.stdout or '').splitlines() if x.strip()]
                except Exception:
                    lines = []
            self._gpu_cache = _gpu_state_token(lines)
        return self._gpu_cache

    # -------------------------------------------------------------- 弹窗
    def _confirm(self, msg, on_ok=None, on_cancel=None):
        self.popup = {'type': 'confirm', 'msg': msg, 'w': 470.0, 'h': 300.0,
                      'on_ok': on_ok, 'on_cancel': on_cancel}
        self._popup_t = time.time()
        self._dirty = True

    def _show_done_popup(self, t):
        self.popup = {'type': 'done', 'kind': t.get('kind', 'compress'),
                      'name': os.path.basename(t.get('dst', '')) or t.get('name', ''),
                      'dir': os.path.dirname(t.get('dst', '')),
                      'orig': t.get('orig', 0), 'out': t.get('out', 0),
                      'w': 470.0, 'h': 620.0}
        self._popup_t = time.time()
        self._dirty = True

    def _show_exists_popup(self, arc, clash, out, cb):
        self.popup = {'type': 'exists', 'name': os.path.basename(clash), 'path': clash,
                      'dir': out, 'policy': self.settings.get('conflict', 'overwrite'),
                      'w': 470.0, 'h': 660.0, 'on_ok': cb}
        self._popup_t = time.time()
        self._dirty = True

    def _close_popup(self):
        self.popup = None
        self._dirty = True

    def _popup_click(self, x, y, force=None):
        p = self.popup
        if not p:
            return
        name = force or self._hit(x, y)
        if not name:
            return
        if name == 'pop:cancel':
            cb = p.get('on_cancel')
            self.popup = None
            self._dirty = True
            if cb:
                cb()
        elif name == 'pop:ok':
            cb = p.get('on_ok')
            kind_p = p.get('type')
            val = None
            if kind_p == 'pw':
                ent = self._entries.get('pwpop')
                val = ent.get() if ent is not None else ''
            elif kind_p == 'exists':
                val = p.get('policy', 'overwrite')
            self.popup = None
            self._dirty = True
            if cb:
                # confirm/done/error 回调均为无参函数；只有密码与冲突策略弹窗回传参数
                if kind_p in ('pw', 'exists'):
                    cb(val)
                else:
                    cb()
        elif name == 'pop:open':
            d = p.get('dir')
            self.popup = None
            self._dirty = True
            if d and os.path.isdir(d):
                try:
                    if sys.platform == 'win32':
                        os.startfile(d)
                    elif sys.platform == 'darwin':
                        subprocess.Popen(['open', d])
                    else:
                        subprocess.Popen(['xdg-open', d])
                except Exception:
                    pass
        elif name.startswith('pop:opt:'):
            p['policy'] = name[8:]
            self._dirty = True
        elif name == 'pop:field':
            self._focus_entry('pwpop')
        elif name == 'pop:eye':
            self._pw_visible = not self._pw_visible
            self._dirty = True

    def _wrap(self, text, du, max_du):
        """按显式换行先分段，再逐段按词/字宽折行；空行保留为空串占位。
        关键：绝不把带 \\n 的字符串整段交给 Canvas text 渲染，否则会和下一行叠印成乱码。"""
        if not getattr(self, 's', 0):
            self.s = float(self.cv.winfo_width() or DU_W) / max(1.0, DU_W)
        sc = max(0.01, self.s)
        out = []
        for para in str(text or '').split('\n'):
            if not para.strip():
                out.append('')
                continue
            words = para.split(' ')
            if len(words) <= 1:
                line = ''
                for ch in para:
                    if self._measure(line + ch, du) / sc > max_du and line:
                        out.append(line)
                        line = ch
                    else:
                        line += ch
                if line:
                    out.append(line)
                continue
            line = ''
            for w in words:
                t = (line + ' ' + w).strip()
                if self._measure(t, du) / sc > max_du and line:
                    out.append(line)
                    line = w
                else:
                    line = t
                # 单个超长词（如长路径片段）单独再按字符折行，保证任何情况下不超宽
                if self._measure(line, du) / sc > max_du:
                    chunk = ''
                    for ch in line:
                        if self._measure(chunk + ch, du) / sc > max_du and chunk:
                            out.append(chunk)
                            chunk = ch
                        else:
                            chunk += ch
                    line = chunk
            if line:
                out.append(line)
        return out or ['']

    def _draw_popup(self):
        p = self.popup
        if not p:
            return
        T = self.T
        self._cy = 0.0
        w = self.cv.winfo_width()
        h = self.cv.winfo_height()
        _pt = min(1.0, (time.time() - self._popup_t) / 0.22)
        _dim = T['dim']
        if isinstance(_dim, tuple) and len(_dim) == 4:
            _dim = (_dim[0], _dim[1], _dim[2], int(_dim[3] * _pt))
        ph, pad = self.gfx.rr(w, h, 0, fill=_dim)
        self.cv.create_image(0, 0, anchor='nw', image=ph)
        pw, phh = p['w'], p['h']
        if p.get('type') not in ('done', 'pw', 'exists'):
            # 确认/错误弹窗：按折行后的行数动态加高，避免多行正文挤到按钮上
            _plines = self._wrap(p.get('msg', ''), 16, pw - 60)[:8]
            phh = max(phh, 196 + len(_plines) * 26)
        t = min(1.0, (time.time() - self._popup_t) / 0.22)
        off = (1.0 - t) ** 3 * 24.0
        x = (DU_W - pw) / 2.0
        y = (DU_H - phh) / 2.0 + off
        ph2, pad2 = self.gfx.rr(self.L(pw), self.L(phh), self.L(24), fill=T['popup'],
                                line=T['popup_line'], line_w=max(1.0, self.L(1.0)),
                                shadow=T['shadow'], shadow_blur=24, shadow_dy=12, shadow_pad=40)
        self.blit(ph2, x, y, pad2)
        cx = x + pw / 2.0
        kind = p.get('type')

        if kind in ('done', 'pw', 'exists'):
            col = {'done': T['green'], 'pw': T['accent'], 'exists': T['amber']}[kind]
            bg = {'done': T['green_soft'], 'pw': T['accent_soft'], 'exists': T['amber_soft']}[kind]
            _d = self.L(88)
            self.cv.create_image(round(self.X(cx) - _d / 2), round(self.Y(y + 90) - _d / 2),
                                 anchor='nw', image=self.gfx.circle(_d, _d, bg))
            if kind == 'done':
                # 成功对勾描绘动画，完成后与原对勾一致
                _cp = min(1.0, max(0.0, (time.time() - self._popup_t - 0.12) / 0.42))
                if _cp < 1.0:
                    self._dirty = True
                    _lw = max(2.0, self.L(5))
                    _p1 = min(1.0, _cp / 0.4)
                    self.cv.create_line(self.X(cx - 18), self.Y(y + 92),
                                        self.X(cx - 18 + 13 * _p1), self.Y(y + 92 + 13 * _p1),
                                        fill=_tk(col), width=_lw, capstyle='round')
                    if _cp > 0.4:
                        _p2 = (_cp - 0.4) / 0.6
                        self.cv.create_line(self.X(cx - 5), self.Y(y + 105),
                                            self.X(cx - 5 + 25 * _p2), self.Y(y + 105 - 27 * _p2),
                                            fill=_tk(col), width=_lw, capstyle='round')
                else:
                    self._glyph('check', cx - 22, y + 68, 44, col)
            elif kind == 'pw':
                self.icon('lock', cx - 22, y + 68, 44, tint=col)
            else:
                self.text(cx, y + 90, '!', 40, col, 'center', bold=True)

        if kind == 'done':
            is_c = (p.get('kind') == 'compress')
            self.text(cx, y + 175, tr('pop_done_title' if is_c else 'pop_done_title_d'), 26,
                      T['ink'], 'center', bold=True)
            self.text(cx, y + 213, tr('pop_done_sub' if is_c else 'pop_done_sub_d'), 16,
                      T['muted'], 'center')
            ph3, pad3 = self.gfx.rr(self.L(pw - 60), self.L(76), self.L(14), fill=T['field'],
                                    line=T['field_line'], line_w=max(1.0, self.L(1.0)))
            self.blit(ph3, x + 30, y + 250, pad3)
            ext = os.path.splitext(p.get('name', ''))[1].lower().lstrip('.') or 'zip'
            self.blit(self.gfx.archive_icon(ext, self.L(44)), x + 44, y + 266)
            self.text(x + 100, y + 276, p.get('name', ''), 18, T['ink'], 'w', bold=True,
                      max_du=pw - 140)
            self.text(x + 100, y + 304, tr('pop_saved', dir=self._short(p.get('dir', ''), pw - 150)),
                      14, T['muted'], 'w', max_du=pw - 140)
            ph4, pad4 = self.gfx.rr(self.L(pw - 60), self.L(104), self.L(14), fill=T['field'],
                                    line=T['field_line'], line_w=max(1.0, self.L(1.0)))
            self.blit(ph4, x + 30, y + 342, pad4)
            self.text(x + 52, y + 370, tr('pop_orig'), 13, T['muted'], 'w')
            self.text(x + pw - 52, y + 370, tr('pop_out' if is_c else 'pop_out_d'), 13, T['muted'],
                      'e')
            self.text(x + 52, y + 408, human(p.get('orig', 0)), 22, T['ink2'], 'w', bold=True)
            _nk = min(1.0, max(0.0, (time.time() - self._popup_t - 0.1) / 0.5))
            if _nk < 1.0:
                self._dirty = True
            _ease = 1.0 - (1.0 - _nk) ** 3
            self.text(x + pw - 52, y + 408, human(int(p.get('out', 0) * _ease)), 22,
                      T['ink'], 'e', bold=True)
            self._glyph('chev_right', cx - 12, y + 396, 24, T['faint'])
            orig, out = p.get('orig', 0), p.get('out', 0)
            if is_c and orig > 0 and out <= orig:
                pct = (orig - out) * 100.0 / orig
                self._pill(x + pw - 52 - 96, y + 420, 96, 24, tr('pop_saved_pct', p='%.0f' % (pct * _ease)),
                           T['green_soft'], T['green'])
            self._button('pop:open', x + 30, y + phh - 84, (pw - 72) / 2, 50, tr('pop_open_folder'),
                         'ghost', 'openfolder', du=17)
            self._button('pop:ok', x + 42 + (pw - 72) / 2, y + phh - 84, (pw - 72) / 2, 50,
                         tr('pop_finish'), 'dark', du=17)

        elif kind == 'pw':
            self.text(cx, y + 175, tr('pop_pw_title'), 26, T['ink'], 'center', bold=True)
            self.text(cx, y + 213, tr('pop_pw_sub'), 15, T['muted'], 'center')
            fy = y + 250
            self._field(x + 30, fy, pw - 60, 48, focus=True)
            self.icon('lock', x + 44, fy + 12, 24, tint=T['faint'])
            self.icon('eye', x + pw - 62, fy + 12, 24, tint=T['muted'])
            self.hit('pop:field', x + 30, fy, pw - 100, 48)
            self.hit('pop:eye', x + pw - 68, fy + 6, 34, 36)
            ent = self._sync_entry('pwpop', x + 78, fy + 12, pw - 150, 26, show=True)
            if not ent.get():
                self.text(x + 78, fy + 24, tr('pop_pw_ph'), 16, T['faint'], 'w')
            self.text(x + 30, fy + 74, tr('pop_pw_hint'), 13, T['muted'], 'w')
            self._button('pop:cancel', x + 30, y + phh - 84, (pw - 72) / 2, 50, tr('pop_cancel'),
                         'ghost', du=17)
            self._button('pop:ok', x + 42 + (pw - 72) / 2, y + phh - 84, (pw - 72) / 2, 50,
                         tr('pop_extract'), 'dark', du=17)

        elif kind == 'exists':
            self.text(cx, y + 175, tr('pop_exists_title'), 26, T['ink'], 'center', bold=True)
            self.text(cx, y + 213, tr('pop_exists_sub'), 15, T['muted'], 'center')
            ph3, pad3 = self.gfx.rr(self.L(pw - 60), self.L(76), self.L(14), fill=T['field'],
                                    line=T['field_line'], line_w=max(1.0, self.L(1.0)))
            self.blit(ph3, x + 30, y + 250, pad3)
            icon, tkey = file_kind(p.get('path', ''))
            if icon == 'archive':
                self.blit(self.gfx.archive_icon(
                    os.path.splitext(p.get('name', ''))[1].lower().lstrip('.') or 'zip',
                    self.L(44)), x + 44, y + 266)
            else:
                self.icon(icon, x + 44, y + 266, 44)
            self.text(x + 100, y + 276, p.get('name', ''), 18, T['ink'], 'w', bold=True,
                      max_du=pw - 150)
            self.text(x + 100, y + 304, tr('pop_exists_dest', dir=self._short(p.get('dir', ''),
                      pw - 200)), 14, T['muted'], 'w', max_du=pw - 150)
            opts = [('overwrite', tr('opt_overwrite'), tr('opt_overwrite_sub'), T['red']),
                    ('skip', tr('opt_skip'), tr('opt_skip_sub'), T['accent']),
                    ('rename', tr('opt_rename'), tr('opt_rename_sub'), T['muted'])]
            for i, (key, title, sub, col) in enumerate(opts):
                oy = y + 345 + i * 80
                sel = (p.get('policy') == key)
                ph4, pad4 = self.gfx.rr(self.L(pw - 60), self.L(68), self.L(14),
                                        fill=T['accent_soft'] if sel else T['card'],
                                        line=T['accent'] if sel else T['line'],
                                        line_w=max(1.0, self.L(1.6 if sel else 1.0)))
                self.blit(ph4, x + 30, oy, pad4)
                self.dot(x + 64, oy + 34, 18, col if sel else T['field'])
                self.text(x + 96, oy + 24, title, 18, T['ink'], 'w', bold=True)
                self.text(x + 96, oy + 48, sub, 14, T['muted'], 'w', max_du=pw - 180)
                self.cv.create_oval(self.X(x + pw - 76), self.Y(oy + 24), self.X(x + pw - 56),
                                    self.Y(oy + 44), fill=_tk(T['card']), outline=T['line'], width=1)
                if sel:
                    self.dot(x + pw - 66, oy + 34, 6, T['accent'])
                self.hit('pop:opt:' + key, x + 30, oy, pw - 60, 68)
            self._button('pop:cancel', x + 30, y + phh - 84, (pw - 72) / 2, 50, tr('pop_cancel'),
                         'ghost', du=17)
            self._button('pop:ok', x + 42 + (pw - 72) / 2, y + phh - 84, (pw - 72) / 2, 50,
                         tr('pop_ok'), 'dark', du=17)

        else:
            title = tr('pop_err_title') if kind == 'error' else tr('pop_confirm_title')
            self.text(x + 30, y + 48, title, 22, T['ink'], 'w', bold=True)
            for i, ln in enumerate(_plines):
                if ln:
                    self.text(x + 30, y + 96 + i * 26, ln, 16, T['ink2'], 'w')
            self._button('pop:cancel', x + 30, y + phh - 84, (pw - 72) / 2, 50, tr('pop_cancel'),
                         'ghost', du=17)
            self._button('pop:ok', x + 42 + (pw - 72) / 2, y + phh - 84, (pw - 72) / 2, 50,
                         tr('pop_ok'), 'dark', du=17)

    def _draw_toast(self):
        if not self.toast:
            return
        msg, until = self.toast[0], self.toast[1]
        t0 = self.toast[2] if len(self.toast) > 2 else until - 2.2
        if time.time() > until:
            self.toast = None
            return
        T = self.T
        self._cy = 0.0
        w = self._measure(msg, 16) / max(0.01, self.s) + 48
        x = (DU_W - w) / 2.0
        _in = min(1.0, (time.time() - t0) / 0.22)
        _out = min(1.0, max(0.0, (until - time.time()) / 0.25))
        _k = min(_in, _out)
        y = DU_H - 76.0 + (1.0 - _k) ** 2 * 26.0
        if _k < 1.0:
            self._dirty = True
        ph, pad = self.gfx.rr(self.L(w), self.L(42), self.L(21), fill=T['ink'],
                              shadow=T['shadow'], shadow_blur=10, shadow_dy=4, shadow_pad=14)
        self.blit(ph, x, y, pad)
        self.text(x + w / 2, y + 21, msg, 16, T['bg'], 'center')


_attach(App, _PagesMixin)


# ---------------------------------------------------------------------------
# 响应速度优化层（不改动任何布局坐标、颜色、字体、文案与绘制算法）
#
# 原则：
# 1. 所有 _draw_* 函数原样执行，坐标与像素由原有代码计算；
# 2. 画布改为“图元列表 + 原地差分”更新：不变的图元不删不建，只改变化的 coords / 属性；
# 3. PIL 图片缓存与 PhotoImage 缓存分离并加锁，预热只处理纯 PIL 任务，不碰任何 Tk 对象或 App 状态；
# 4. 子进程探测、归档列表/类型识别、磁盘写入放到后台守护线程，主线程即时响应鼠标与键盘。

class _SelSet(set):
    """带版本号的集合：选择项变化时让 _sel_stats 缓存精确失效（O(1) 查询替代全表扫描）。"""

    def __init__(self, it=()):
        super().__init__(it)
        self.ver = 0

    def add(self, x):
        super().add(x)
        self.ver += 1

    def discard(self, x):
        super().discard(x)
        self.ver += 1

    def remove(self, x):
        super().remove(x)
        self.ver += 1

    def clear(self):
        super().clear()
        self.ver += 1

    def pop(self):
        v = super().pop()
        self.ver += 1
        return v

    def update(self, *a):
        super().update(*a)
        self.ver += 1

    def difference_update(self, *a):
        super().difference_update(*a)
        self.ver += 1

    def intersection_update(self, *a):
        super().intersection_update(*a)
        self.ver += 1

    def symmetric_difference_update(self, a):
        super().symmetric_difference_update(a)
        self.ver += 1

    def __ior__(self, other):
        super().__ior__(other)
        self.ver += 1
        return self


class _SerialDaemonWorker:
    """单线程 FIFO 守护任务队列：顺序与同步调用一致，关闭窗口时绝不阻塞进程退出。"""

    def __init__(self, name='lightpress-bg'):
        self.q = queue.Queue()
        self._stop = False
        self._t = threading.Thread(target=self._run, daemon=True, name=name)
        self._t.start()

    def _run(self):
        while not self._stop:
            fn = self.q.get()
            if fn is None or self._stop:
                break
            try:
                fn()
            except Exception:
                pass

    def submit(self, fn):
        if not self._stop:
            self.q.put(fn)

    def stop(self):
        self._stop = True
        self.q.put(None)


def _gfx_lock(g):
    lk = getattr(g, '_lock', None)
    if lk is None:
        lk = threading.RLock()
        g._lock = lk
    return lk


def _pil_cached(g, store_name, key, maker, limit):
    store = getattr(g, store_name, None)
    if store is None:
        store = {}
        setattr(g, store_name, store)
    lk = _gfx_lock(g)
    with lk:
        hit = store.get(key)
        if hit is not None:
            return hit
    val = maker()
    with lk:
        cur = store.get(key)
        if cur is not None:
            return cur
        if len(store) >= limit:
            old = list(store.keys())[:max(1, limit // 8)]
            for k in old:
                store.pop(k, None)
        store[key] = val
        return val


def _pil_font(g, fp, size):
    """按线程缓存 FreeType 字体，避免跨线程共享 FreeType face，也避免每次重新解析字体文件。"""
    tls = getattr(g, '_tls', None)
    if tls is None:
        tls = g._tls = threading.local()
    d = getattr(tls, 'fonts', None)
    if d is None:
        d = tls.fonts = {}
    key = (fp, int(size))
    f = d.get(key)
    if f is None:
        from PIL import ImageFont
        f = ImageFont.truetype(fp, int(size))
        if len(d) > 64:
            d.clear()
        d[key] = f
    return f


def _pil_probe_draw(g):
    tls = getattr(g, '_tls', None)
    if tls is None:
        tls = g._tls = threading.local()
    d = getattr(tls, 'probe_draw', None)
    if d is None:
        d = tls.probe_draw = ImageDraw.Draw(Image.new('RGBA', (8, 8)))
    return d


def _gfx_init_perf(self):
    self.pil = {}
    self.photo = {}
    self._icons = {}
    self._bg_src = None
    self._lock = threading.RLock()
    self._text_pil = {}
    self._bg_pil = {}
    self._shadows = {}
    self._tls = threading.local()
    self.dry = False


def _gfx_rr_pil(self, w, h, r, fill=None, line=None, line_w=1.0, grad=None, shadow=None,
               shadow_blur=14, shadow_dy=6, shadow_pad=26, alpha=None):
    w = max(1.0, float(w))
    h = max(1.0, float(h))
    r = max(0.0, min(float(r), w / 2, h / 2))
    pad = int(round(shadow_pad)) if shadow else 0
    key = ('rr', w, h, r, fill, line, round(line_w, 2), grad, shadow,
           shadow_blur, shadow_dy, pad, alpha)

    def make():
        W, H = int(round((w + 2 * pad) * SS)), int(round((h + 2 * pad) * SS))
        if shadow:
            shkey = ('sh', W, H, r, pad, shadow_dy, shadow, shadow_blur)
            # 阴影与填充/渐变/边框解耦：按钮换色或悬停时无需重算高斯模糊
            if W * H <= 700000:
                def makesh():
                    sh = Image.new('RGBA', (W, H), (0, 0, 0, 0))
                    ImageDraw.Draw(sh).rounded_rectangle(
                        [pad * SS, (pad + shadow_dy) * SS, (pad + w - 1) * SS, (pad + h - 1 + shadow_dy) * SS],
                        r * SS, fill=_rgba(shadow))
                    return sh.filter(ImageFilter.GaussianBlur(shadow_blur * SS / 2.0))
                sh = _pil_cached(self, '_shadows', shkey, makesh, 128)
                im = sh.copy()
            else:
                sh = Image.new('RGBA', (W, H), (0, 0, 0, 0))
                d = ImageDraw.Draw(sh)
                box = [pad * SS, (pad + shadow_dy) * SS, (pad + w - 1) * SS, (pad + h - 1 + shadow_dy) * SS]
                d.rounded_rectangle(box, r * SS, fill=_rgba(shadow))
                sh = sh.filter(ImageFilter.GaussianBlur(shadow_blur * SS / 2.0))
                im = sh
        else:
            im = Image.new('RGBA', (W, H), (0, 0, 0, 0))
        body = Image.new('RGBA', (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(body)
        box = [pad * SS, pad * SS, (pad + w - 1) * SS, (pad + h - 1) * SS]
        if grad:
            gw, gh = int(round(w * SS)), int(round(h * SS))
            gim = Image.new('RGBA', (gw, gh))
            gd = ImageDraw.Draw(gim)
            top, bot = _hex(grad[0]), _hex(grad[1])
            for y in range(gh):
                t = y / max(1, gh - 1)
                gd.line([(0, y), (gw, y)],
                        fill=(int(top[0] + (bot[0] - top[0]) * t),
                              int(top[1] + (bot[1] - top[1]) * t),
                              int(top[2] + (bot[2] - top[2]) * t), 255))
            mask = Image.new('L', (gw, gh), 0)
            ImageDraw.Draw(mask).rounded_rectangle([0, 0, gw - 1, gh - 1], r * SS, fill=255)
            gim.putalpha(mask)
            body.alpha_composite(gim, (pad * SS, pad * SS))
        elif fill is not None:
            d.rounded_rectangle(box, r * SS, fill=_rgba(fill))
        if line:
            d.rounded_rectangle(box, r * SS, outline=_rgba(line),
                                width=int(max(1, round(line_w * SS))))
        im.alpha_composite(body)
        return _ss(im, w + 2 * pad, h + 2 * pad)

    return _pil_cached(self, 'pil', key, make, 3000)


def _gfx_rr(self, w, h, r, fill=None, line=None, line_w=1.0, grad=None, shadow=None,
            shadow_blur=14, shadow_dy=6, shadow_pad=26, alpha=None):
    w = max(1.0, float(w))
    h = max(1.0, float(h))
    r = max(0.0, min(float(r), w / 2, h / 2))
    pad = int(round(shadow_pad)) if shadow else 0
    key = ('rr', w, h, r, fill, line, round(line_w, 2), grad, shadow,
           shadow_blur, shadow_dy, pad, alpha)
    ph = self.photo.get(key)
    if ph is not None:
        return ph, pad
    out = self.rr_pil(w, h, r, fill, line, line_w, grad, shadow,
                      shadow_blur, shadow_dy, shadow_pad, alpha)
    ph = ImageTk.PhotoImage(out)
    self.photo[key] = ph
    return ph, pad


def _gfx_dashed_pil(self, w, h, r, color, width=2.0, dash=14.0, gap=10.0, phase=0.0, fill=None):
    w = max(2.0, float(w))
    h = max(2.0, float(h))
    r = max(0.0, min(float(r), w / 2, h / 2))
    key = ('dash', w, h, r, color, float(width), float(dash), float(gap), float(phase), fill)

    def make():
        W, H = int(round(w * SS)), int(round(h * SS))
        im = Image.new('RGBA', (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        if fill is not None:
            d.rounded_rectangle([0, 0, W - 1, H - 1], r * SS, fill=_rgba(fill))
        pts = _rrect_path(W, H, r * SS)
        if pts:
            period = (dash + gap) * SS
            dash_len = dash * SS
            offset = (phase * SS) % period
            lw = int(max(1, round(width * SS)))
            col = _rgba(color)
            acc = 0.0
            for i in range(1, len(pts)):
                a, b = pts[i - 1], pts[i]
                seglen = math.hypot(b[0] - a[0], b[1] - a[1])
                if seglen <= 0:
                    continue
                steps = max(1, int(seglen / max(2.0, SS * 2.0)))
                for k in range(steps):
                    t0, t1 = k / steps, (k + 1) / steps
                    pos = (acc + seglen * t0 - offset) % period
                    if pos < dash_len:
                        d.line([(a[0] + (b[0] - a[0]) * t0, a[1] + (b[1] - a[1]) * t0),
                                (a[0] + (b[0] - a[0]) * t1, a[1] + (b[1] - a[1]) * t1)],
                               fill=col, width=lw)
                acc += seglen
        return _ss(im, w, h)

    return _pil_cached(self, 'pil', key, make, 3000)


def _gfx_dashed(self, w, h, r, color, width=2.0, dash=14.0, gap=10.0, phase=0.0, fill=None):
    w = max(2.0, float(w))
    h = max(2.0, float(h))
    r = max(0.0, min(float(r), w / 2, h / 2))
    key = ('dash', int(w), int(h), int(r), color, round(width, 1), round(dash, 1),
           round(gap, 1), round(phase, 1), fill)
    ph = self.photo.get(key)
    if ph is not None:
        return ph
    out = self.dashed_pil(w, h, r, color, width, dash, gap, phase, fill)
    ph = ImageTk.PhotoImage(out)
    self.photo[key] = ph
    return ph


def _gfx_ring_pil(self, size, pct, track, fill, width):
    size = max(8.0, float(size))
    pct = float(pct)
    key = ('ring', size, pct, track, fill, float(width))

    def make():
        S = int(round(size * SS))
        im = Image.new('RGBA', (S, S), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        lw = int(max(2, round(width * SS)))
        box = [lw / 2.0, lw / 2.0, S - lw / 2.0 - 1, S - lw / 2.0 - 1]
        d.arc(box, 0, 360, fill=_rgba(track), width=lw)
        if pct > 0.05:
            d.arc(box, -90, -90 + 360.0 * min(100.0, pct) / 100.0, fill=_rgba(fill), width=lw)
        return _ss(im, size, size)

    return _pil_cached(self, 'pil', key, make, 3000)


def _gfx_ring(self, size, pct, track, fill, width):
    size = max(8.0, float(size))
    key = ('ring', int(size), int(round(pct)), track, fill, round(width, 1))
    if key in self.photo:
        return self.photo[key]
    out = self.ring_pil(size, pct, track, fill, width)
    ph = ImageTk.PhotoImage(out)
    self.photo[key] = ph
    return ph


def _gfx_bar_pil(self, w, h, pct, track, fill):
    w = max(4.0, float(w))
    h = max(2.0, float(h))
    pct = float(pct)
    key = ('bar', w, h, pct, track, fill)

    def make():
        W, H = int(round(w * SS)), int(round(h * SS))
        im = Image.new('RGBA', (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        rr = H / 2.0
        d.rounded_rectangle([0, 0, W - 1, H - 1], rr, fill=_rgba(track))
        fw = W * max(0.0, min(100.0, pct)) / 100.0
        if fw > 1:
            d.rounded_rectangle([0, 0, max(2, int(fw)), H - 1], rr, fill=_rgba(fill))
        return _ss(im, w, h)

    return _pil_cached(self, 'pil', key, make, 3000)


def _gfx_bar(self, w, h, pct, track, fill):
    w = max(4.0, float(w))
    h = max(2.0, float(h))
    key = ('bar', int(w), int(h), int(round(pct)), track, fill)
    if key in self.photo:
        return self.photo[key]
    out = self.bar_pil(w, h, pct, track, fill)
    ph = ImageTk.PhotoImage(out)
    self.photo[key] = ph
    return ph


def _gfx_icon_pil(self, name, px):
    px = max(6, int(round(px)))
    key = ('icon', name, px)

    def make():
        src = self._icon_src(name)
        return self._fit_icon(src, px) if src is not None else None

    return _pil_cached(self, 'pil', key, make, 3000) if _icon_available(self, name) else None


def _icon_available(self, name):
    if self._icon_src(name) is None:
        return False
    return True


def _gfx_icon(self, name, px):
    px = max(6, int(round(px)))
    key = ('icon', name, px)
    ph = self.photo.get(key)
    if ph is not None:
        return ph
    out = self.icon_pil(name, px)
    if out is None:
        return None
    ph = ImageTk.PhotoImage(out)
    self.photo[key] = ph
    return ph


def _gfx_tint_pil(self, name, px, color):
    px = max(6, int(round(px)))
    key = ('tint', name, px, color)

    def make():
        src = self._icon_src(name)
        if src is None:
            return None
        im = self._fit_icon(src, px)
        gray = im.convert('L')
        alpha = im.split()[3]
        a = Image.eval(gray, lambda v: 255 - v)
        a = Image.composite(a, Image.new('L', im.size, 0), alpha)
        solid = Image.new('RGBA', im.size, _rgba(color))
        solid.putalpha(a)
        return solid

    if self._icon_src(name) is None:
        return None
    return _pil_cached(self, 'pil', key, make, 3000)


def _gfx_tint(self, name, px, color):
    px = max(6, int(round(px)))
    key = ('tint', name, px, color)
    ph = self.photo.get(key)
    if ph is not None:
        return ph
    out = self.tint_pil(name, px, color)
    if out is None:
        return None
    ph = ImageTk.PhotoImage(out)
    self.photo[key] = ph
    return ph


def _archive_font(self, fsize):
    tls = getattr(self, '_tls', None)
    if tls is None:
        tls = self._tls = threading.local()
    fp = getattr(tls, 'arch_font_fp', None)
    if fp is None:
        fp = ''
        for cand in ('arialbd.ttf', 'segoeuib.ttf', 'arial.ttf',
                     '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'):
            try:
                f = _pil_font(self, cand, fsize)
                fp = f.path if hasattr(f, 'path') else cand
                break
            except Exception:
                continue
        if not fp:
            fp = 'default'
        tls.arch_font_fp = fp
    if fp == 'default':
        from PIL import ImageFont
        return ImageFont.load_default()
    return _pil_font(self, fp, fsize)


def _gfx_archive_icon_pil(self, ext, px):
    px = max(10, int(round(px)))
    ext = (ext or 'zip').lower()
    key = ('arch', ext, px)

    def make():
        S = px * 4
        im = Image.new('RGBA', (S, S), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        stroke = (43, 52, 64, 255)
        lw = max(2, int(S * 0.045))
        x0, y0, x1, y1 = int(S * 0.16), int(S * 0.08), int(S * 0.84), int(S * 0.92)
        fold = int(S * 0.22)
        body = [(x0, y0), (x1 - fold, y0), (x1, y0 + fold), (x1, y1), (x0, y1)]
        d.polygon(body, fill=(255, 255, 255, 255))
        d.line(body + [body[0]], fill=stroke, width=lw, joint='curve')
        d.line([(x1 - fold, y0), (x1 - fold, y0 + fold), (x1, y0 + fold)], fill=stroke, width=lw)
        badge = _rgba(BADGE_COLORS.get(ext, (47, 123, 246)))
        bx0, by0 = int(S * 0.02), int(S * 0.40)
        bx1, by1 = int(S * 0.72), int(S * 0.68)
        d.rounded_rectangle([bx0, by0, bx1, by1], int(S * 0.05), fill=badge)
        try:
            fsize = int((by1 - by0) * 0.66)
            font = _archive_font(self, fsize)
            label = ext.upper()[:4]
            tw = d.textlength(label, font=font)
            d.text(((bx0 + bx1) / 2 - tw / 2, (by0 + by1) / 2), label, font=font,
                   fill=(255, 255, 255, 255), anchor='lm')
        except Exception:
            pass
        return im.resize((px, px), Image.LANCZOS)

    return _pil_cached(self, 'pil', key, make, 3000)


def _gfx_archive_icon(self, ext, px):
    px = max(10, int(round(px)))
    ext = (ext or 'zip').lower()
    key = ('arch', ext, px)
    ph = self.photo.get(key)
    if ph is None:
        ph = ImageTk.PhotoImage(self.archive_icon_pil(ext, px))
        self.photo[key] = ph
    return ph


def _gfx_drop_icon_pil(self, px, color):
    px = max(10, int(round(px)))
    key = ('drop', px, color)

    def make():
        S = px * 4
        im = Image.new('RGBA', (S, S), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        lw = max(2, int(S * 0.07))
        c = _rgba(color)
        cx = S / 2.0
        d.line([(cx, S * 0.20), (cx, S * 0.60)], fill=c, width=lw, joint='curve')
        d.line([(S * 0.35, S * 0.46), (cx, S * 0.62)], fill=c, width=lw, joint='curve')
        d.line([(S * 0.65, S * 0.46), (cx, S * 0.62)], fill=c, width=lw, joint='curve')
        x1, x2 = S * 0.25, S * 0.75
        y1, y2 = S * 0.56, S * 0.82
        r = S * 0.10
        d.line([(x1, y1), (x1, y2 - r)], fill=c, width=lw)
        d.line([(x2, y1), (x2, y2 - r)], fill=c, width=lw)
        d.arc([x1, y2 - 2 * r, x1 + 2 * r, y2], 90, 180, fill=c, width=lw)
        d.arc([x2 - 2 * r, y2 - 2 * r, x2, y2], 0, 90, fill=c, width=lw)
        d.line([(x1 + r, y2), (x2 - r, y2)], fill=c, width=lw)
        for ex, ey in [(cx, S * 0.20), (S * 0.35, S * 0.46), (S * 0.65, S * 0.46),
                       (x1, y1), (x2, y1)]:
            d.ellipse([ex - lw / 2, ey - lw / 2, ex + lw / 2, ey + lw / 2], fill=c)
        return im.resize((px, px), Image.LANCZOS)

    return _pil_cached(self, 'pil', key, make, 3000)


def _gfx_drop_icon(self, px, color):
    px = max(10, int(round(px)))
    key = ('drop', px, color)
    ph = self.photo.get(key)
    if ph is None:
        ph = ImageTk.PhotoImage(self.drop_icon_pil(px, color))
        self.photo[key] = ph
    return ph


def _gfx_text_pil(self, s, px, bold, color):
    px = max(9, int(round(px)))
    key = ('txt', s, px, bool(bold), color)
    store = self._text_pil
    lk = _gfx_lock(self)
    with lk:
        hit = store.get(key)
        if hit is not None:
            return hit
    fp = self._font_file(bold)
    if not fp:
        return None
    try:
        S = 2
        font = _pil_font(self, fp, px * S)
        d = _pil_probe_draw(self)
        bbox = d.textbbox((0, 0), s, font=font)
        w = max(1, bbox[2] - bbox[0])
        h = max(1, bbox[3] - bbox[1])
        im = Image.new('RGBA', (w + 2 * S, h + 2 * S), (0, 0, 0, 0))
        ImageDraw.Draw(im).text((S - bbox[0], S - bbox[1]), s, font=font,
                                fill=_rgba(color))
        out = im.resize((max(1, round((w + 2 * S) / S)),
                         max(1, round((h + 2 * S) / S))), Image.LANCZOS)
        res = (out, out.width, out.height)
    except Exception:
        return None
    with lk:
        cur = store.get(key)
        if cur is not None:
            return cur
        if len(store) >= 6000:
            for k in list(store.keys())[:750]:
                store.pop(k, None)
        store[key] = res
    return res


def _gfx_text_image(self, s, px, bold, color):
    px = max(9, int(round(px)))
    key = ('txt', s, px, bool(bold), color)
    hit = self.photo.get(key)
    if hit is not None:
        return hit
    res = self.text_pil(s, px, bold, color)
    if res is None:
        return None
    pil, tw, th = res
    out = (ImageTk.PhotoImage(pil), tw, th)
    self.photo[key] = out
    return out


def _gfx_circle_pil(self, w, h, color):
    w = max(2, int(round(w)))
    h = max(2, int(round(h)))
    key = ('circle', w, h, color)

    def make():
        S = 4
        im = Image.new('RGBA', (w * S, h * S), (0, 0, 0, 0))
        ImageDraw.Draw(im).ellipse([0, 0, w * S - 1, h * S - 1], fill=_rgba(color))
        return im.resize((w, h), Image.LANCZOS)

    return _pil_cached(self, 'pil', key, make, 3000)


def _gfx_circle(self, w, h, color):
    w = max(2, int(round(w)))
    h = max(2, int(round(h)))
    key = ('circle', w, h, color)
    ph = self.photo.get(key)
    if ph is None:
        ph = ImageTk.PhotoImage(self.circle_pil(w, h, color))
        self.photo[key] = ph
    return ph


def _gfx_background_pil(self, w, h, dark=False):
    w = max(2, int(round(w)))
    h = max(2, int(round(h)))
    key = ('bg', w, h, bool(dark))
    lk = _gfx_lock(self)
    with lk:
        hit = self._bg_pil.get(key)
        if hit is not None:
            return hit
        if self._bg_src is None:
            p = asset_path(os.path.join('lp', 'bg.png'))
            if p:
                try:
                    self._bg_src = Image.open(p).convert('RGB')
                except Exception:
                    self._bg_src = False
            else:
                self._bg_src = False
        src = self._bg_src
    # LANCZOS 缩放较耗时，放到锁外执行，避免阻塞其他预热线程
    if src:
        scale = max(w / src.width, h / src.height)
        nw, nh = int(math.ceil(src.width * scale)), int(math.ceil(src.height * scale))
        im = src.resize((nw, nh), Image.LANCZOS)
        left = (nw - w) // 2
        top = (nh - h) // 2
        im = im.crop((left, top, left + w, top + h))
        if dark:
            im = Image.blend(im, Image.new('RGB', im.size, (16, 18, 24)), 0.94)
    else:
        im = Image.new('RGB', (w, h), (22, 24, 29) if dark else (232, 236, 242))
    with lk:
        cur = self._bg_pil.get(key)
        if cur is not None:
            return cur
        if len(self._bg_pil) >= 12:
            for k in list(self._bg_pil.keys())[:2]:
                self._bg_pil.pop(k, None)
        self._bg_pil[key] = im
    return im


def _gfx_background(self, w, h, dark=False):
    w = max(2, int(round(w)))
    h = max(2, int(round(h)))
    key = ('bg', w, h, bool(dark))
    ph = self.photo.get(key)
    if ph is None:
        ph = ImageTk.PhotoImage(self.background_pil(w, h, dark))
        self.photo[key] = ph
    return ph


def _gfx_glyph_pil(self, name, px, color):
    px = max(8, int(round(px)))
    key = ('glyph', name, px, color)

    def make():
        S = px * 4
        im = Image.new('RGBA', (S, S), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        lw = max(2, int(S * 0.08))
        c = _rgba(color)
        cx = cy = S / 2.0
        if name == 'sun':
            r = S * 0.20
            d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=c, width=lw)
            for i in range(8):
                a = math.radians(i * 45)
                d.line([(cx + math.cos(a) * S * 0.30, cy + math.sin(a) * S * 0.30),
                        (cx + math.cos(a) * S * 0.42, cy + math.sin(a) * S * 0.42)],
                       fill=c, width=lw)
        elif name == 'info':
            r = S * 0.36
            d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=c, width=lw)
            d.line([(cx, cy - S * 0.06), (cx, cy + S * 0.18)], fill=c, width=lw)
            d.ellipse([cx - lw * 0.6, cy - S * 0.20, cx + lw * 0.6, cy - S * 0.20 + lw * 1.2], fill=c)
        elif name in ('chev_right', 'chev_left'):
            sgn = 1 if name == 'chev_right' else -1
            d.line([(cx - sgn * S * 0.10, cy - S * 0.20), (cx + sgn * S * 0.12, cy)], fill=c, width=lw)
            d.line([(cx + sgn * S * 0.12, cy), (cx - sgn * S * 0.10, cy + S * 0.20)], fill=c, width=lw)
        elif name == 'check':
            d.line([(cx - S * 0.22, cy + S * 0.02), (cx - S * 0.05, cy + S * 0.18),
                    (cx + S * 0.24, cy - S * 0.16)], fill=c, width=lw, joint='curve')
        elif name == 'dot':
            r = S * 0.16
            d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=c)
        return im.resize((px, px), Image.LANCZOS)

    return _pil_cached(self, 'pil', key, make, 3000)


def _gfx_glyph_perf(self, name, px, color):
    px = max(8, int(round(px)))
    key = ('glyph', name, px, color)
    ph = self.photo.get(key)
    if ph is None:
        out = self.glyph_pil(name, px, color)
        if out is None:
            return None
        ph = ImageTk.PhotoImage(out)
        self.photo[key] = ph
    return ph


_orig_icon_src = Gfx._icon_src


def _icon_src_locked(self, name):
    with _gfx_lock(self):
        return _orig_icon_src(self, name)


Gfx._icon_src = _icon_src_locked
Gfx.__init__ = _gfx_init_perf
Gfx.rr_pil = _gfx_rr_pil
Gfx.rr = _gfx_rr
Gfx.dashed_pil = _gfx_dashed_pil
Gfx.dashed = _gfx_dashed
Gfx.ring_pil = _gfx_ring_pil
Gfx.ring = _gfx_ring
Gfx.bar_pil = _gfx_bar_pil
Gfx.bar = _gfx_bar
Gfx.icon_pil = _gfx_icon_pil
Gfx.icon = _gfx_icon
Gfx.tint_pil = _gfx_tint_pil
Gfx.tint = _gfx_tint
Gfx.archive_icon_pil = _gfx_archive_icon_pil
Gfx.archive_icon = _gfx_archive_icon
Gfx.drop_icon_pil = _gfx_drop_icon_pil
Gfx.drop_icon = _gfx_drop_icon
Gfx.text_pil = _gfx_text_pil
Gfx.text_image = _gfx_text_image
Gfx.circle_pil = _gfx_circle_pil
Gfx.circle = _gfx_circle
Gfx.background_pil = _gfx_background_pil
Gfx.background = _gfx_background
Gfx.glyph_pil = _gfx_glyph_pil
Gfx.glyph = _gfx_glyph_perf


# --------------------------------------------------------------- 画布录制与原地差分
class _SceneRecorder:
    """录制一次 _render 产生的画布图元序列，不直接触碰真实 Canvas。"""

    def __init__(self, real_cv):
        self._cv = real_cv
        self.ops = []

    def _add(self, kind, args, kw):
        self.ops.append((kind, tuple(args), dict(kw)))
        return len(self.ops)

    def create_image(self, *args, **kw):
        return self._add('image', args, kw)

    def create_line(self, *args, **kw):
        return self._add('line', args, kw)

    def create_rectangle(self, *args, **kw):
        return self._add('rectangle', args, kw)

    def create_oval(self, *args, **kw):
        return self._add('oval', args, kw)

    def create_text(self, *args, **kw):
        return self._add('text', args, kw)

    def create_polygon(self, *args, **kw):
        return self._add('polygon', args, kw)

    def winfo_width(self):
        return self._cv.winfo_width()

    def winfo_height(self):
        return self._cv.winfo_height()

    def __getattr__(self, name):
        return getattr(self._cv, name)


def _create_canvas_op(cv, op):
    kind, args, kw = op
    return getattr(cv, 'create_' + kind)(*args, **kw)


def _apply_scene(self, ops):
    """把录制到的图元序列与画布现状做差分；保持 z 顺序严格等于绘制顺序。"""
    cv = self._canvas_real if self._canvas_real is not None else self.cv
    old_items = self._scene_items
    old_ops = self._scene_ops
    if old_ops == ops and len(old_items) == len(ops):
        keep_ids = self._scene_keep_ids
        self.gfx._protected_ids = keep_ids
        self._trim_photo_cache()
        return

    n_old = len(old_items)
    n_new = len(ops)
    common = min(n_old, n_new)
    rebuild = False
    for i in range(common):
        o, n = old_ops[i], ops[i]
        if o[0] != n[0] or set(o[2].keys()) != set(n[2].keys()):
            rebuild = True
            break

    if rebuild:
        if old_items:
            cv.delete(*old_items)
        new_items = [_create_canvas_op(cv, op) for op in ops]
    else:
        new_items = list(old_items[:common])
        for i in range(common):
            o, n = old_ops[i], ops[i]
            if o == n:
                continue
            it = old_items[i]
            if o[1] != n[1]:
                cv.coords(it, *n[1])
            okw = o[2]
            nkw = n[2]
            diff = {k: v for k, v in nkw.items() if k not in okw or okw[k] != v}
            if diff:
                cv.itemconfigure(it, **diff)
        if n_old > common:
            cv.delete(*old_items[common:])
        for i in range(common, n_new):
            new_items.append(_create_canvas_op(cv, ops[i]))

    keep = set()
    for op in ops:
        ph = op[2].get('image')
        if ph is not None:
            keep.add(ph)
    self._scene_items = new_items
    self._scene_ops = ops
    self._scene_keep = keep
    self._scene_keep_ids = {id(p) for p in keep}
    self.gfx._protected_ids = self._scene_keep_ids
    self._trim_photo_cache()


def _trim_photo_cache(self):
    """只淘汰当前画布未引用的旧 PhotoImage，杜绝画布因 PhotoImage 被 GC 而空白。"""
    photo = self.gfx.photo
    if len(photo) <= 4500:
        return
    prot = getattr(self, '_scene_keep_ids', None) or set()
    excess = len(photo) - 3000
    for k in list(photo.keys()):
        if excess <= 0:
            break
        ph = photo[k]
        target = ph[0] if isinstance(ph, tuple) else ph
        if id(target) in prot:
            continue
        del photo[k]
        excess -= 1


def _render_perf(self):
    w = self.cv.winfo_width()
    h = self.cv.winfo_height()
    if w <= 1 or h <= 1:
        return
    s = min(w / DU_W, h / DU_H)
    self.s = s
    self.ox = (w - DU_W * s) / 2.0
    self.oy = (h - DU_H * s) / 2.0
    self._rects = {}
    self._dyn = []
    self._rec_cards = []
    self._rec_texts = []
    if not hasattr(self, '_rec_by_page'):
        self._rec_by_page = {}

    real_cv = self._canvas_real if self._canvas_real is not None else self.cv
    rec = _SceneRecorder(real_cv)
    prev_in_render = getattr(self, '_in_render', False)
    self._in_render = True
    self.cv = rec
    try:
        self._draw_bg(w, h)
        self._draw_titlebar()
        try:
            if self.page == 'compress':
                self._draw_compress()
            elif self.page == 'extract':
                self._draw_extract()
            elif self.page == 'progress':
                self._draw_progress()
            elif self.page == 'history':
                self._draw_history()
            elif self.page == 'settings':
                self._draw_settings()
        except Exception:
            try:
                import traceback
                traceback.print_exc()
            except Exception:
                pass
            try:
                rec.create_text(w / 2, h / 2, text='界面绘制出错，请重启轻压',
                                fill=self.T['red'], font=self.font(20, True), anchor='center')
            except Exception:
                pass
        self._rec_by_page[self.page] = (list(self._rec_cards), list(self._rec_texts))
        self._page_dy = self._page_offset() * self.s
        self._draw_popup()
        self._draw_toast()
    finally:
        self.cv = real_cv
        self._in_render = prev_in_render
    _apply_scene(self, rec.ops)
    self._hide_entries()


def _static_passthrough(self, key, draw):
    draw()
    return ()


App._render = _render_perf
App._static = _static_passthrough
App._static_begin = lambda self: None
App._static_end = lambda self: None
App._apply_scene = _apply_scene
App._trim_photo_cache = _trim_photo_cache
App._create_canvas_op = staticmethod(_create_canvas_op)


def _fit_perf(self, s, du, bold, max_du):
    if not s:
        return s
    px = max(9, int(round(du * self.s)))
    key = (s, px, bool(bold), max_du, self.s)
    fc = getattr(self, '_fit_cache', None)
    if fc is None:
        fc = self._fit_cache = {}
    if key in fc:
        return fc[key]
    limit = max_du * self.s
    if self._measure(s, du, bold) <= limit:
        out = s
    else:
        out = '\u2026'
        for i in range(len(s) - 1, 0, -1):
            t = s[:i] + '\u2026'
            if self._measure(t, du, bold) <= limit:
                out = t
                break
    if len(fc) > 8000:
        fc.clear()
    fc[key] = out
    return out


App._fit = _fit_perf


# --------------------------------------------------------------- 主题与输入状态
def _apply_theme_perf(self):
    self.theme_name = self._resolve_theme()
    self.T = THEMES[self.theme_name]
    try:
        self.root.configure(bg=self.T['bg'])
        self.cv.configure(bg=self.T['bg'])
    except Exception:
        pass
    # 缓存键已包含全部颜色与 dark 标志，跨主题缓存可安全复用；不清理 PhotoImage 以避免闪屏
    self._pw_theme_gen = getattr(self, '_pw_theme_gen', 0) + 1
    self._size = None
    self._ent_style_cache = {}
    self._dirty = True


App._apply_theme = _apply_theme_perf


def _get_sel(self):
    return getattr(self, '_sel', set())


def _set_sel(self, val):
    self._sel = val if isinstance(val, _SelSet) else _SelSet(val)
    self._sel_stats_cache = None


App.sel = property(_get_sel, _set_sel)


def _sel_stats_perf(self):
    if not self.archive or not self.archive.get('entries'):
        return 0, 0
    ent = self.archive['entries']
    s = self.sel
    ck = (id(ent), len(ent), s.ver, len(s))
    cache = getattr(self, '_sel_stats_cache', None)
    if cache is not None and cache[0] == ck:
        return cache[1]
    n = 0
    sz = 0
    if len(s) * 2 < len(ent):
        # 选中项稀疏时直接遍历选中索引（仍是精确集合交集）
        for i in s:
            if 0 <= i < len(ent):
                n += 1
                sz += ent[i]['size']
    else:
        for i, e in enumerate(ent):
            if i in s:
                n += 1
                sz += e['size']
    self._sel_stats_cache = (ck, (n, sz))
    return n, sz


App._sel_stats = _sel_stats_perf


def _get_dirty(self):
    return getattr(self, '_dirty_flag', True)


def _set_dirty(self, val):
    self._dirty_flag = bool(val)
    if val and not getattr(self, '_in_render', False) and not getattr(self, '_in_tick', False) \
            and not getattr(self, '_closing', False):
        self._schedule_idle_redraw()


App._dirty = property(_get_dirty, _set_dirty)


def _schedule_idle_redraw(self):
    if getattr(self, '_in_init', False) or getattr(self, '_hold_initial_paint', False):
        return
    if getattr(self, '_idle_redraw_id', None) is not None:
        return
    try:
        self._idle_redraw_id = self.root.after_idle(self._flush_redraw)
    except Exception:
        self._idle_redraw_id = None


def _render_safe(self):
    try:
        self._render()
    except Exception:
        pass


def _flush_redraw(self):
    self._idle_redraw_id = None
    if getattr(self, '_closing', False) or getattr(self, '_in_render', False):
        return
    if getattr(self, '_hold_initial_paint', False):
        return
    if getattr(self, '_dirty_flag', False):
        if self._resize_frame_pending():
            self._dirty_flag = False
            self._resize_wait_redraw = True
            return
        self._resize_wait_redraw = False
        self._dirty_flag = False
        self._render_safe()


App._schedule_idle_redraw = _schedule_idle_redraw
App._flush_redraw = _flush_redraw
App._render_safe = _render_safe


def _on_motion_perf(self, event):
    if self._drag:
        return
    ex, ey = _cv_event_xy(self, event)
    if self.popup:
        self._set_hover(self._hit(ex, ey))
        return
    edge = self._edge_at(ex, ey)
    if edge:
        cur = {'n': 'sb_v_double_arrow', 's': 'sb_v_double_arrow',
               'e': 'sb_h_double_arrow', 'w': 'sb_h_double_arrow',
               'ne': 'size_ne_sw', 'sw': 'size_ne_sw',
               'nw': 'size_nw_se', 'se': 'size_nw_se'}.get(edge, '')
        self._set_canvas_cursor(cur)
        return
    self._set_hover(self._hit(ex, ey))


def _set_canvas_cursor(self, cur):
    if getattr(self, '_cur_cursor', None) == cur:
        return
    self._cur_cursor = cur
    try:
        self.cv.configure(cursor=cur)
    except Exception:
        pass


# _set_hover 内联光标配置也走缓存，避免重复 Tcl configure


def _set_hover_full(self, target):
    if target == self._hover:
        return
    self._hover = target
    self._set_canvas_cursor('hand2' if target else '')
    self._dirty = True


def _mark_input(self):
    self._last_input_t = time.time()


App._set_hover = _set_hover_full
App._set_canvas_cursor = _set_canvas_cursor


def _on_motion_input(self, event):
    self._last_input_t = time.time()
    _on_motion_perf(self, event)


App._on_motion = _on_motion_input


def _on_configure_perf(self):
    w = self.cv.winfo_width()
    h = self.cv.winfo_height()
    if (w, h) != getattr(self, '_size', None):
        self._size = (w, h)
        self._resize_t = time.time()
        # 非阻塞并行准备新尺寸素材；渲染永不因后台预热而等待或重复计算模糊图
        if not getattr(self, '_hold_initial_paint', False) and not getattr(self, '_in_init', False):
            self._schedule_resize_assets(w, h)
    self._dirty = True


App._on_configure = _on_configure_perf


def _sync_entry_perf(self, which, x, y, w, h, show=True):
    real_cv = self._canvas_real if self._canvas_real is not None else self.cv
    ent = self._entries.get(which)
    if ent is None:
        ent = tk.Entry(real_cv, bd=0, highlightthickness=0, relief='flat')
        ent.bind('<KeyRelease>', lambda ev, k=which: self._on_entry_key(k))
        ent.bind('<FocusIn>', lambda ev, k=which: self._on_entry_focus(k, True))
        ent.bind('<FocusOut>', lambda ev, k=which: self._on_entry_focus(k, False))
        if which == 'pwpop':
            ent.bind('<Return>', lambda ev: self._popup_click(-1, -1, force='pop:ok'))
        self._entries[which] = ent
        self._ent_style_cache = getattr(self, '_ent_style_cache', {})
        self._ent_style_cache.pop(which, None)
    if not show:
        if self._ent_geom.get(which) is not None:
            ent.place_forget()
            self._ent_geom[which] = None
        return ent
    want = self.password if which == 'pw' else (self.h_query if which == 'search' else None)
    if want is not None and ent.get() != want and self.root.focus_get() is not ent:
        ent.delete(0, 'end')
        if want:
            ent.insert(0, want)
    geom = (int(self.X(x)), int(self.Y(y)), max(10, int(self.L(w))), max(10, int(self.L(h))))
    if self._ent_geom.get(which) != geom:
        ent.place(x=geom[0], y=geom[1], width=geom[2], height=geom[3])
        self._ent_geom[which] = geom
    style = (round(17 * self.s), self.T['field'], self.T['ink'],
             '' if (which not in ('pw', 'pwpop') or self._pw_visible) else '●')
    cache = getattr(self, '_ent_style_cache', None)
    if cache is None:
        cache = self._ent_style_cache = {}
    if cache.get(which) != style:
        try:
            ent.configure(font=self.font(17), bg=self.T['field'], fg=self.T['ink'],
                          insertbackground=self.T['ink'], show=style[3])
            cache[which] = style
        except Exception:
            pass
    return ent


App._sync_entry = _sync_entry_perf


# --------------------------------------------------------------- 历史与列表缓存
def _h_rows_perf(self):
    q = (self.h_query or '').strip().lower()
    key = (id(self.history), len(self.history), getattr(self, '_hist_ver', 0), self.h_filter, q)
    cache = getattr(self, '_h_rows_cache', None)
    if cache is not None and cache[0] == key:
        return cache[1]
    hf = self.h_filter
    rows = []
    for e in self.history:
        if hf == 'compress' and e.get('kind') != 'compress':
            continue
        if hf == 'extract' and e.get('kind') != 'extract':
            continue
        if q and q not in str(e.get('name', '')).lower():
            continue
        rows.append(e)
    self._h_rows_cache = (key, rows)
    return rows


App._h_rows = _h_rows_perf


def _time_text_perf(self, ts):
    try:
        t = time.localtime(ts)
    except Exception:
        return ''
    day_key = time.strftime('%Y-%m-%d', time.localtime())
    bounds = getattr(self, '_day_bounds', None)
    if bounds is None or bounds[0] != day_key:
        lt = time.localtime()
        d = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
        bounds = (day_key, d, d - 86400)
        self._day_bounds = bounds
    today, yesterday = bounds[1], bounds[2]
    hm = '%02d:%02d' % (t.tm_hour, t.tm_min)
    dt = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))
    if dt == today:
        return '%s %s' % (tr('h_today'), hm)
    if dt == yesterday:
        return '%s %s' % (tr('h_yesterday'), hm)
    if _current_lang == 'zh':
        return '%d月%d日 %s' % (t.tm_mon, t.tm_mday, hm)
    return '%02d-%02d %s' % (t.tm_mon, t.tm_mday, hm)


App._time_text = _time_text_perf


# --------------------------------------------------------------- 非阻塞文件/归档/设置 I/O
def _peek_archive_kind(path):
    try:
        st = os.stat(path)
        key = (os.path.abspath(path), st.st_size, st.st_mtime_ns)
    except OSError:
        return None, False
    if key in _kind_cache:
        return _kind_cache[key], True
    return None, False


def add_items_perf(self, paths):
    if self.busy or self.popup:
        return
    existing = {it['path'] for it in self.items}
    added = 0
    for p in paths:
        try:
            p = os.path.abspath(p)
        except Exception:
            continue
        if not os.path.exists(p) or p in existing:
            continue
        icon, tkey = file_kind(p)
        self.items.append({'path': p, 'name': os.path.basename(p.rstrip('\\/')) or p,
                           'size': 0, 'files': 0, 'icon': icon, 'tkey': tkey,
                           'ext': os.path.splitext(p)[1].lower().lstrip('.'),
                           'scanning': True})
        existing.add(p)
        added += 1
    if not added:
        return
    self.src = self.items[0]['path']
    self.is_archive = False
    self.archive_kind = None
    self._scan_all()
    self._est = None
    self._est_key = None
    self._dirty = True


App.add_items = add_items_perf


def _on_drop_perf(self, files):
    paths = []
    for f in files or []:
        try:
            paths.append(f.decode('utf-8', 'replace') if isinstance(f, bytes) else str(f))
        except Exception:
            pass
    paths = [p for p in paths if p]
    if not paths:
        return
    if self.busy:
        self._toast_show(tr('drop_busy'))
        return
    if self.popup:
        return
    page_at_drop = self.page
    worker = self._drop_jobs

    def job():
        pre = [None] * len(paths)
        q_idx = queue.Queue()
        for i, p in enumerate(paths):
            q_idx.put(i)

        def _slot():
            while True:
                try:
                    i = q_idx.get_nowait()
                except queue.Empty:
                    return
                p = paths[i]
                try:
                    ex = os.path.exists(p)
                except OSError:
                    ex = False
                isf = os.path.isfile(p) if ex else False
                # 纯扩展名直接命中的非归档优先快速判断，probe 仅对候选文件执行
                k = archive_kind(p) if isf else None
                pre[i] = (p, ex, isf, k)

        ths = [threading.Thread(target=_slot, daemon=True) for _ in range(min(4, max(1, len(paths))))]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
        info = [row for row in pre if row is not None and row[1]]
        self._uiq.put(('drop_resolved', page_at_drop, info))

    worker.submit(job)


App._on_drop = _on_drop_perf


def _apply_drop_resolved(self, page_at_drop, info):
    paths = [row[0] for row in info]
    if not paths:
        return
    if self.busy:
        self._toast_show(tr('drop_busy'))
        return
    if self.popup:
        return
    archives = [p for (p, ex, isf, k) in info if isf and k]
    if page_at_drop == 'extract' or (archives and len(paths) == 1 and page_at_drop != 'compress'):
        self.open_archive(archives[0] if archives else paths[0])
        return
    if archives and len(paths) == 1:
        self.open_archive(archives[0])
        return
    for p in paths:
        row = next(r for r in info if r[0] == p)
        if row[2] and row[3]:
            self.open_archive(p)
            return
    self.add_items(paths)


def open_archive_perf(self, path):
    if self.busy:
        return
    try:
        path = os.path.abspath(path)
    except Exception:
        return
    kind, hit = _peek_archive_kind(path)
    if hit:
        if not kind:
            self._toast_show(tr('ex_not_archive'))
            return
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
        self._open_archive_known(path, kind, size, is_encrypted(path))
        return
    self._open_req = getattr(self, '_open_req', 0) + 1
    req = self._open_req

    def job():
        k = archive_kind(path)
        try:
            sz = os.path.getsize(path) if k else 0
        except OSError:
            sz = 0
        enc = is_encrypted(path) if k else False
        self._uiq.put(('open_archive_res', req, path, k, sz, enc))

    self._drop_jobs.submit(job)


def _open_archive_known(self, path, kind, size, encrypted):
    self.ex_password = ''
    self.archive = {'path': path, 'name': os.path.basename(path), 'kind': kind,
                    'size': size, 'entries': None, 'encrypted': encrypted,
                    'loading': True}
    self.is_archive = True
    self.archive_kind = kind
    self.src = path
    self.sel = set()
    self._scroll['extract'] = 0
    self.set_page('extract')
    self._ent_gen += 1
    gen = self._ent_gen
    threading.Thread(target=self._entries_worker, args=(path, gen), daemon=True).start()


App.open_archive = open_archive_perf
App._open_archive_known = _open_archive_known
App._apply_drop_resolved = _apply_drop_resolved


def _gpu_info_perf(self):
    if getattr(self, '_gpu_cache', None) is not None:
        return self._gpu_cache
    if not getattr(self, '_gpu_loading', False):
        self._gpu_loading = True
        core = self.core

        def job():
            lines = []
            if core:
                try:
                    p = subprocess.run([core, '--gpu-info'], capture_output=True, text=True,
                                       encoding='utf-8', errors='replace', timeout=20,
                                       creationflags=CW)
                    lines = [x.strip() for x in (p.stdout or '').splitlines() if x.strip()]
                except Exception:
                    lines = []
            self._uiq.put(('gpu_info', lines))

        threading.Thread(target=job, daemon=True).start()
    return []


App._gpu_info = _gpu_info_perf


def _persist_perf(self):
    st = dict(self.settings)
    st.update({'language': _current_lang, 'level': self.level, 'backend': self.backend,
               'engine': self.engine, 'fmt': self.fmt, 'theme': self.theme_pref})
    self.settings = st
    self._pending_settings = dict(st)
    snap = dict(st)
    self._save_jobs.submit(lambda s=snap: save_settings(s))
    return True


App._persist = _persist_perf


def _record_history_perf(self, t, res):
    entry = {
        'name': os.path.basename(t.get('dst', '')) or t.get('name', ''),
        'path': t.get('dst', ''),
        'kind': t.get('kind', 'compress'),
        'orig': int(t.get('orig', 0) or 0),
        'out': int(res.get('out', 0) or 0),
        'ts': time.time(),
        'status': 'done' if res.get('ok') else ('cancelled' if res.get('cancelled') else 'failed'),
    }
    self.history.insert(0, entry)
    if len(self.history) > 2000:
        del self.history[2000:]
    self._hist_ver = getattr(self, '_hist_ver', 0) + 1
    snap = list(self.history[:2000])
    self._pending_history = snap
    self._save_jobs.submit(lambda s=snap: save_history(s))


def _clear_history_perf(self):
    self.history = []
    self._hist_ver = getattr(self, '_hist_ver', 0) + 1
    self._pending_history = []
    self._save_jobs.submit(lambda: save_history([]))
    self.h_page = 1
    self._dirty = True


App._record_history = _record_history_perf
App._clear_history = _clear_history_perf


def _do_cancel_perf(self):
    if not self.busy:
        return
    self.cancelled = True
    self.paused = False
    proc = self.proc
    if proc and proc.poll() is None:
        try:
            proc.terminate()
        except Exception:
            pass
        if sys.platform == 'win32':
            pid = proc.pid

            def _kill_tree():
                try:
                    subprocess.call(['taskkill', '/F', '/T', '/PID', str(pid)],
                                    creationflags=CW, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
                except Exception:
                    pass

            threading.Thread(target=_kill_tree, daemon=True).start()
    self._dirty = True


App.do_cancel = _do_cancel_perf


def _run_perf(self, cmd, env=None):
    self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True, encoding='utf-8', errors='replace',
                                 creationflags=CW, bufsize=1, env=env)
    keep = []
    last_sent = 0.0
    last_data = None
    last_emit = None
    try:
        for raw in self.proc.stdout:
            line = raw.rstrip('\r\n')
            if line.startswith('PROG '):
                f = line.split()
                if len(f) >= 3:
                    try:
                        d, t = int(f[1]), int(f[2])
                        if t > 0:
                            now = time.perf_counter()
                            last_data = (d, t)
                            if now - last_sent >= 0.04:
                                self._uiq.put(('prog', d, t))
                                last_sent = now
                                last_emit = last_data
                    except ValueError:
                        pass
                continue
            if line.strip():
                keep.append(line)
    except Exception:
        pass
    if last_data is not None and last_data != last_emit:
        self._uiq.put(('prog', last_data[0], last_data[1]))
    rc = self.proc.wait()
    self.proc = None
    return rc, '\n'.join(keep)


App._run = _run_perf


# --------------------------------------------------------------- 主事件循环
def _handle_event_perf(self, ev):
    kind = ev[0]
    if kind == 'gpu_info':
        self._gpu_cache = _gpu_state_token(ev[1])
        self._gpu_loading = False
        if self.page == 'settings' and self.sub == 'about':
            self._dirty = True
    elif kind == 'drop_resolved':
        self._apply_drop_resolved(ev[1], ev[2])
    elif kind == 'open_archive_res':
        if ev[1] == getattr(self, '_open_req', 0) and not self.busy:
            if not ev[3]:
                self._toast_show(tr('ex_not_archive'))
            else:
                self._open_archive_known(ev[2], ev[3], ev[4], ev[5])
    elif kind == 'resize_batch_done':
        ready = getattr(self, '_rs_ready', None)
        if ready is None:
            ready = self._rs_ready = []
        key = ev[1]
        complete = ev[2] if len(ev) > 2 else True
        if complete and key not in ready:
            ready.append(key)
            del ready[:-16]
        self._dirty = True
    else:
        # 原有事件处理逻辑原样调用
        _orig_handle_event(self, ev)


_orig_handle_event = App._handle_event
App._handle_event = _handle_event_perf


def _update_rate_perf(self):
    now = time.time()
    if self._last_prog_t and now - self._last_prog_t < 0.35:
        return
    t = self.task
    if not t:
        return
    d = t.get('done', 0)
    total = t.get('total', 0)
    old_rate, old_eta = self._rate, self._eta
    if self._last_prog_t:
        dt = now - self._last_prog_t
        dd = d - self._last_prog_d
        if dt > 0 and dd >= 0:
            inst = dd / dt
            self._rate = inst if self._rate <= 0 else (self._rate * 0.6 + inst * 0.4)
    self._last_prog_t = now
    self._last_prog_d = d
    if self._rate > 0 and total > d:
        self._eta = (total - d) / self._rate
    else:
        self._eta = None
    if (self._rate, self._eta) != (old_rate, old_eta) and self.page == 'progress':
        self._dirty = True


App._update_rate = _update_rate_perf


def _tick_perf(self):
    if getattr(self, '_closing', False):
        return
    self._in_tick = True
    try:
        batch = []
        for _ in range(400):
            try:
                batch.append(self._uiq.get_nowait())
            except queue.Empty:
                break
        last_prog_idx = -1
        for i, ev in enumerate(batch):
            if ev and ev[0] == 'prog':
                last_prog_idx = i
        for i, ev in enumerate(batch):
            if ev and ev[0] == 'prog' and i != last_prog_idx:
                continue  # 同一帧内合并多条进度，只应用最新进度
            try:
                self._handle_event(ev)
            except Exception:
                pass
        if self.busy:
            self._update_rate()
            _hb_t = self.task
            if _hb_t and not self.paused:
                _hb_real = float(_hb_t.get('pct', 0.0) or 0.0)
                _hb_now = time.time()
                if _hb_now - self._hb_last > 1.0:
                    # 超过 1 秒没有真实 PROG 事件：缓慢爬行（压缩上限 92%，解压上限 70%），
                    # 保证 GPU 压缩集中写出、解压前置读取、扫描等引擎静默阶段界面进度也在动
                    _hb_cap = 92.0 if _hb_t.get('kind') == 'compress' else 70.0
                    if self._hb_val < _hb_cap:
                        self._hb_val += (_hb_cap - self._hb_val) * 0.0022
                        if self._hb_val < _hb_real:
                            self._hb_val = _hb_real
                        self._dirty = True
                else:
                    self._hb_val = _hb_real
        elif self.page == 'compress':
            self._maybe_estimate()
        now = time.time()
        for k in [k for k, a in list(self._anims.items()) if now - a[2] >= a[3]]:
            self._anim_cur[k] = self._anims[k][1]
            self._anims.pop(k, None)
            self._dirty = True
        animating = bool(self._anims) or self._hover == 'drop' or (now - self._page_t < 0.32)
        if self._est_busy or (self.popup and now - self._popup_t < 0.62):
            self._dirty = True
        if self.toast:
            if now >= self.toast[1]:
                self.toast = None
                self._dirty = True
            else:
                t0 = self.toast[2] if len(self.toast) > 2 else self.toast[1] - 2.2
                if now - t0 < 0.23 or self.toast[1] - now < 0.26:
                    self._dirty = True
        want_frame = self._dirty_flag or getattr(self, '_resize_wait_redraw', False) or animating
        if not getattr(self, '_hold_initial_paint', False) and want_frame:
            if self._dirty_flag or getattr(self, '_resize_wait_redraw', False):
                if self._resize_frame_pending():
                    self._dirty_flag = False
                    self._resize_wait_redraw = True
                else:
                    self._resize_wait_redraw = False
                    self._dirty_flag = False
                    self._render_safe()
            else:
                self._render_safe()
    finally:
        self._in_tick = False
        if not getattr(self, '_closing', False):
            try:
                interval = 16
                if self.busy and self.page == 'progress' and not self.popup \
                        and time.time() - getattr(self, '_last_input_t', 0.0) > 0.2:
                    interval = 33
                self._tick_id = self.root.after(interval, self._tick)
            except Exception:
                self._tick_id = None


def _dyn_update_perf(self):
    self._render()


App._tick = _tick_perf
App._dyn_update = _dyn_update_perf


# --------------------------------------------------------------- 纯 PIL 预热（零 Tk 接触、零 App 竞态）
class _DummyEntry:
    def get(self):
        return ''


class _RecipeGfx:
    """只收集 *_pil 配方，不做任何图像计算；所有返回值模拟干跑时的 None。"""

    def __init__(self):
        self.calls = []

    def rr(self, w, h, r, **kw):
        self.calls.append(('rr_pil', (w, h, r), kw))
        pad = int(round(kw.get('shadow_pad', 26))) if kw.get('shadow') else 0
        return None, pad

    def dashed(self, w, h, r, color, **kw):
        self.calls.append(('dashed_pil', (w, h, r, color), kw))
        return None

    def ring(self, size, pct, track, fill, width):
        self.calls.append(('ring_pil', (size, pct, track, fill, width), {}))
        return None

    def bar(self, w, h, pct, track, fill):
        self.calls.append(('bar_pil', (w, h, pct, track, fill), {}))
        return None

    def icon(self, name, px):
        self.calls.append(('icon_pil', (name, px), {}))
        return None

    def tint(self, name, px, color):
        self.calls.append(('tint_pil', (name, px, color), {}))
        return None

    def archive_icon(self, ext, px):
        self.calls.append(('archive_icon_pil', (ext, px), {}))
        return None

    def drop_icon(self, px, color):
        self.calls.append(('drop_icon_pil', (px, color), {}))
        return None

    def circle(self, w, h, color):
        self.calls.append(('circle_pil', (w, h, color), {}))
        return None

    def glyph(self, name, px, color):
        self.calls.append(('glyph_pil', (name, px, color), {}))
        return None

    def text_pil(self, s, px, bold, color):
        self.calls.append(('text_pil', (s, px, bold, color), {}))
        return None


def _collect_page_recipes(app, pg, sub, w, h, measure_snap):
    p = App.__new__(App)
    p._closing = True
    p._in_render = True
    p._in_tick = True
    p._dirty_flag = False
    for k in ('T', 'theme_name', 'theme_pref', 'level', 'backend', 'engine', 'fmt', 'password',
              'ex_password', '_pw_visible', '_pw_focus', '_search_focus', 'src', 'is_archive',
              'archive_kind', 'h_filter', 'h_query', 'h_page', 'busy', 'paused', 'cancelled',
              '_est', '_est_busy', '_rate', '_eta', 'core', 'pack', '_progress'):
        setattr(p, k, getattr(app, k, None))
    p.items = [dict(it) for it in app.items[:40]]
    arc = app.archive
    p.archive = dict(arc) if isinstance(arc, dict) else None
    p._sel = _SelSet(app.sel)
    p.settings = dict(app.settings)
    p.history = list(app.history[:200])
    p.tasks = [dict(t) for t in app.tasks[:10]]
    p.task = dict(app.task) if isinstance(app.task, dict) else None
    p._scroll = dict(app._scroll)
    p._anims = {}
    p._anim_cur = {}
    p._chk_t = {}
    p._ent_geom = {}
    p._entries = {}
    p._rects = {}
    p._dyn = []
    p._rec_cards = []
    p._rec_texts = []
    p._static_cache = {}
    p._static_used = set()
    p._static_new = set()
    p._hover = None
    p._press = None
    p.popup = None
    p.toast = None
    p.page = pg
    p.sub = sub
    p._dry = True
    p._ent_style_cache = {}
    s = min(w / DU_W, h / DU_H)
    p.s = s
    p.ox = (w - DU_W * s) / 2.0
    p.oy = (h - DU_H * s) / 2.0
    p._cy = 0.0
    p._page_t = time.time() - 100.0
    rg = _RecipeGfx()
    p.gfx = rg
    p.cv = _NullCanvas(w, h)
    p._sync_entry = lambda *a, **k: _DummyEntry()
    p._gpu_cache = getattr(app, '_gpu_cache', None)
    p._gpu_info = lambda: _gpu_display_lines(p)
    p._anim_to = lambda *a, **k: None
    p._anim_get = lambda key, target: target

    def _pm(s, du, bold=False):
        kk = (s, max(9, int(round(du * p.s))), bool(bold))
        if kk in measure_snap:
            return measure_snap[kk]
        fp = app.gfx._font_file(bold)
        if fp:
            try:
                return _pil_font(app.gfx, fp, max(9, int(round(du * p.s))) * 2).getlength(s) / 2.0
            except Exception:
                pass
        return len(s) * du * p.s

    def _ptext(x, y, s, du, color, anchor='w', bold=False, max_du=None):
        if not s:
            return
        if max_du is not None:
            s = p._fit(s, du, bold, max_du)
        p._rec_texts.append((s, du, bold, color))
        rg.text_pil(s, du * p.s, bold, color)

    p._measure = _pm
    p.text = _ptext
    try:
        # 背景与标题栏底条（各页共有的大图）
        p._cy = 0.0
        p._draw_titlebar()
        if pg == 'compress':
            p._draw_compress()
        elif pg == 'extract':
            p._draw_extract()
        elif pg == 'progress':
            p._draw_progress()
        elif pg == 'history':
            p._draw_history()
        elif pg == 'settings':
            p._draw_settings()
    except Exception:
        pass
    out = []
    seen = set()
    for fn_name, args, kw in rg.calls:
        try:
            sk = (fn_name, args, tuple(sorted(kw.items())))
            hash(sk)
        except Exception:
            sk = repr((fn_name, args, sorted(kw.items())))
        if sk in seen:
            continue
        seen.add(sk)
        out.append((fn_name, args, kw))
    return out


App._collect_page_recipes = _collect_page_recipes


def _page_targets(self):
    pg = self.page if self.page in ('compress', 'extract', 'progress', 'history', 'settings') else 'compress'
    return [(pg, self.sub)]


def _collect_all_recipes(self, w, h, current_first=True):
    measure_snap = dict(getattr(self, '_measure_cache', {}))
    pages = []
    cur = self.page
    if cur in ('compress', 'extract', 'progress', 'history', 'settings'):
        if cur == 'settings':
            pages.append(('settings', self.sub))
            for sub in ('general', 'compress', 'extract', 'appearance', 'about'):
                if sub != self.sub:
                    pages.append(('settings', sub))
        else:
            pages.append((cur, self.sub))
    for pg in ('compress', 'extract', 'progress', 'history', 'settings'):
        if not any(p[0] == pg for p in pages):
            pages.append((pg, 'general' if pg == 'settings' else self.sub))
    if not current_first:
        pass
    all_calls = []
    seen = set()
    dark = (self.theme_name == 'dark')
    base = [('background_pil', (w, h, dark), {})]
    for fn_name, args, kw in base:
        all_calls.append((fn_name, args, kw))
        seen.add((fn_name, repr(args), repr(sorted(kw.items()))))
    for pg, sub in pages:
        for fn_name, args, kw in _collect_page_recipes(self, pg, sub, w, h, measure_snap):
            try:
                sk = (fn_name, args, tuple(sorted(kw.items())))
                hash(sk)
            except Exception:
                sk = (fn_name, repr(args), repr(sorted(kw.items())))
            if sk in seen:
                continue
            seen.add(sk)
            all_calls.append((fn_name, args, kw))
    return all_calls


def _exec_recipe(self, task):
    fn_name, args, kw = task
    try:
        getattr(self.gfx, fn_name)(*args, **kw)
    except Exception:
        pass


def _run_prewarm_group(self, tasks, workers=3, help_inline=False, gen=None):
    if not tasks or getattr(self, '_closing', False):
        return
    q = queue.Queue()
    for t in tasks:
        q.put(t)
    stop_flag = threading.Event()
    app_ref = self

    def worker():
        n = 0
        while not stop_flag.is_set() and not getattr(app_ref, '_closing', False):
            try:
                task = q.get_nowait()
            except queue.Empty:
                break
            try:
                if gen is None or gen == getattr(app_ref, '_pw_gen', gen):
                    if not help_inline:
                        # 用户正在操作时后台预热主动让出 CPU/GIL，避免鼠标/点击卡顿
                        t_wait = 0.0
                        while (time.time() - getattr(app_ref, '_last_input_t', 0.0) < 0.12
                               and not getattr(app_ref, '_closing', False)
                               and t_wait < 3.0):
                            time.sleep(0.04)
                            t_wait += 0.04
                    app_ref._exec_recipe(task)
                    n += 1
                    if not help_inline and n % 6 == 0:
                        time.sleep(0.002)
            finally:
                q.task_done()

    ths = []
    for _ in range(max(0, workers)):
        t = threading.Thread(target=worker, daemon=True, name='lightpress-prewarm')
        t.start()
        ths.append(t)
    if help_inline:
        worker()  # 主线程帮忙一起算
        q.join()  # 等所有已被工作线程取走的任务真正执行完，杜绝主线程重复算大图


App._exec_recipe = _exec_recipe
App._run_prewarm_group = _run_prewarm_group
App._collect_all_recipes = _collect_all_recipes


def _kick_prewarm(self, w, h, sync_current=False):
    if w <= 1 or h <= 1 or getattr(self, '_closing', False):
        return
    self._pw_gen = getattr(self, '_pw_gen', 0) + 1
    gen = self._pw_gen
    # 先放当前页的卡片/按钮/文字，再放其余页面
    measure_snap = dict(getattr(self, '_measure_cache', {}))
    cur_tasks = []
    try:
        cur_sub = self.sub
        cur_list = [(self.page, cur_sub)]
        for fn_name, args, kw in _collect_page_recipes(self, self.page, cur_sub, w, h, measure_snap):
            cur_tasks.append((fn_name, args, kw))
        dark = (self.theme_name == 'dark')
        ty = (h - DU_H * min(w / DU_W, h / DU_H)) / 2.0 + TITLE_H * min(w / DU_W, h / DU_H)
        cur_tasks.insert(0, ('rr_pil', (w, max(2.0, ty), 0), {'fill': self.T['titlebar']}))
        cur_tasks.insert(0, ('background_pil', (w, h, dark), {}))
    except Exception:
        cur_tasks = [('background_pil', (w, h, self.theme_name == 'dark'), {})]
    self._run_prewarm_group(cur_tasks, workers=min(7, max(3, (os.cpu_count() or 8) // 3)),
                            help_inline=sync_current, gen=gen)

    def bg_job():
        # 等当前页核心素材算完后再收集其余页面，避免争抢 CPU
        t0 = time.time()
        while getattr(self, '_cur_pw_busy', False) and time.time() - t0 < 2.0:
            time.sleep(0.05)
        try:
            tasks = self._collect_all_recipes(w, h)
        except Exception:
            return
        self._run_prewarm_group(tasks, workers=2, help_inline=False, gen=gen)

    if sync_current:
        # 窗口已经首绘完成，其余页面放到主循环启动后异步预热
        self._post_bg_prewarm = bg_job
    else:
        threading.Thread(target=bg_job, daemon=True, name='lightpress-pw-bg').start()


def _kick_resize_prewarm(self, w, h):
    # 缩放过程连续触发 Configure，只在尺寸变化且距上次预热启动超过 60ms 时启动，避免线程泛滥
    now = time.time()
    if now - getattr(self, '_last_pw_kick', 0.0) < 0.06:
        return
    self._last_pw_kick = now
    self._kick_prewarm(w, h, sync_current=False)


App._kick_resize_prewarm = _kick_resize_prewarm
App._kick_prewarm = _kick_prewarm


def _prewarm_pages_compat(self, sync=False):
    """兼容旧调用：预热只算纯 PIL 缓存，绝不在主线程同步干跑所有页面。"""
    w = self.cv.winfo_width()
    h = self.cv.winfo_height()
    self._kick_prewarm(w, h, sync_current=bool(sync))


App._prewarm_pages = _prewarm_pages_compat
App._start_prewarm = lambda self, w, h: self._kick_prewarm(w, h, sync_current=False)


# --------------------------------------------------------------- 初始化与关闭清理
_orig_app_init = App.__init__


def _app_init_perf(self, root):
    self._closing = False
    self._in_render = False
    self._in_tick = False
    self._dirty_flag = True
    self._idle_redraw_id = None
    self._tick_id = None
    self._canvas_real = None
    self._scene_items = []
    self._scene_ops = []
    self._scene_keep = set()
    self._scene_keep_ids = set()
    self._sel_stats_cache = None
    self._fit_cache = {}
    self._h_rows_cache = None
    self._hist_ver = 0
    self._ent_style_cache = {}
    self._cur_cursor = ''
    self._pw_gen = 0
    self._last_pw_kick = 0.0
    self._open_req = 0
    self._hold_initial_paint = False
    self._resize_wait_redraw = False
    self._rs_ready = []
    self._rs_worker_running = False
    self._last_input_t = 0.0
    self._in_init = True
    _orig_app_init(self, root)
    self._in_init = False
    self._canvas_real = self.cv
    self._drop_jobs = _SerialDaemonWorker('lightpress-drop-io')
    self._save_jobs = _SerialDaemonWorker('lightpress-save-io')


def _shutdown_perf(self):
    if getattr(self, '_closing', False):
        return
    self._closing = True
    self._pw_gen = getattr(self, '_pw_gen', 0) + 1
    try:
        if getattr(self, '_idle_redraw_id', None) is not None:
            self.root.after_cancel(self._idle_redraw_id)
        if getattr(self, '_tick_id', None) is not None:
            self.root.after_cancel(self._tick_id)
    except Exception:
        pass
    # 退出前把尚未落盘的最新设置/历史一次性同步写好（本地小文件，毫秒级）
    try:
        if getattr(self, '_pending_settings', None) is not None:
            save_settings(self._pending_settings)
            self._pending_settings = None
        if getattr(self, '_pending_history', None) is not None:
            save_history(self._pending_history)
            self._pending_history = None
    except Exception:
        pass
    for w in (getattr(self, '_drop_jobs', None), getattr(self, '_save_jobs', None)):
        if w is not None:
            try:
                w.stop()
            except Exception:
                pass


def _close_app_perf(self):
    if self.busy:
        def _really_close():
            self.do_cancel()
            self._shutdown_perf()
            try:
                self.root.destroy()
            except Exception:
                pass
        self._confirm(tr('ask_cancel'), on_ok=_really_close)
        return
    self._shutdown_perf()
    try:
        self.root.destroy()
    except Exception:
        pass


def _schedule_resize_assets(self, w, h):
    self._resize_t = time.time()
    w, h = int(w), int(h)
    self._rs_target = (w, h, self.theme_name)
    try:
        s = min(w / DU_W, h / DU_H)
        dark = (self.theme_name == 'dark')
        tasks = [('background_pil', (w, h, dark), {})]
        seen = {('bg', w, h, dark)}
        ty = (h - DU_H * s) / 2.0 + TITLE_H * s
        # 通过一次纯配方收集拿到当前页全部 rr（卡片/按钮/输入框/分段器/标题栏/导航）几何
        measure_snap = dict(getattr(self, '_measure_cache', {}))
        recs = _collect_page_recipes(self, self.page, self.sub, w, h, measure_snap)
        for fn_name, args, kw in recs:
            if fn_name != 'rr_pil':
                continue
            ww, hh, rr = args
            pad = int(round(kw.get('shadow_pad', 26))) if kw.get('shadow') else 0
            kk = ('rr', max(1.0, float(ww)), max(1.0, float(hh)),
                  max(0.0, min(float(rr), max(1.0, float(ww)) / 2, max(1.0, float(hh)) / 2)),
                  kw.get('fill'), kw.get('line'), round(kw.get('line_w', 1.0), 2), kw.get('grad'),
                  kw.get('shadow'), kw.get('shadow_blur', 14), kw.get('shadow_dy', 6), pad,
                  kw.get('alpha'))
            if kk in seen:
                continue
            seen.add(kk)
            tasks.append((fn_name, args, kw))
        # 其余 PIL 资产（图标/染色图标/归档图标/圆形底/小图标/文字）全部后台并行预热；
        # 图标源图 512x512，LANCZOS 缩放若留在主线程每次新尺寸要耗约 100ms
        for wanted in ('icon_pil', 'tint_pil', 'archive_icon_pil', 'drop_icon_pil',
                       'glyph_pil', 'circle_pil', 'text_pil'):
            for fn_name, args, kw in recs:
                if fn_name == wanted:
                    tasks.append((fn_name, args, kw))
        # 背景图放到第二项让线程立刻领取并行计算，rr 阴影排在其后并发跑
        if len(tasks) > 1:
            bg_t = tasks[0]
            tasks = tasks[1:]
            # 背景插入到前部（后台任务队列按 FIFO 领取）
            tasks.insert(0, bg_t)
        self._rs_job_key = self._rs_target
        self._rs_job_tasks = tasks
    except Exception:
        self._rs_job_tasks = []
    if not hasattr(self, '_rs_event'):
        self._rs_event = threading.Event()
    self._rs_event.set()
    if not getattr(self, '_rs_worker_running', False) and not getattr(self, '_closing', False):
        self._rs_worker_running = True
        threading.Thread(target=self._resize_assets_loop, daemon=True, name='lightpress-resize-pw').start()


def _resize_frame_pending(self):
    """拖拽缩放期间若最新尺寸素材尚未就绪，不阻塞主线程算大图；素材就绪或缩放停止后立即精确绘制。"""
    if getattr(self, '_closing', False):
        return False
    try:
        w, h = self.cv.winfo_width(), self.cv.winfo_height()
    except Exception:
        return False
    key = (int(w), int(h), self.theme_name)
    if key in (getattr(self, '_rs_ready', None) or ()):
        return False
    if getattr(self, '_drag', None):
        # 拖拽期间若协调器已有该尺寸批次或正在跑，主线程不抢算大图
        return True
    return (time.time() - getattr(self, '_resize_t', 0.0)) < 0.6


def _resize_assets_loop(self):
    last_started = None
    try:
        while not getattr(self, '_closing', False):
            target = getattr(self, '_rs_target', None)
            if target is None or target == last_started \
                    or target in (getattr(self, '_rs_ready', None) or ()):
                self._rs_event.wait(timeout=0.2)
                self._rs_event.clear()
                continue
            last_started = target
            key = target
            if getattr(self, '_rs_job_key', None) != target or not getattr(self, '_rs_job_tasks', None):
                continue
            tasks = self._rs_job_tasks
            q = queue.Queue()
            for t in tasks:
                q.put(t)
            g = self.gfx

            def _run_batch():
                while not getattr(self, '_closing', False):
                    # 目标尺寸一旦变化，立即停止领取旧批次的剩余任务（已在算的单张图自然跑完）
                    if getattr(self, '_rs_target', target) != target:
                        return
                    try:
                        fn_name, args, kw = q.get_nowait()
                    except queue.Empty:
                        return
                    try:
                        getattr(g, fn_name)(*args, **kw)
                    except Exception:
                        pass

            ths = [threading.Thread(target=_run_batch, daemon=True) for _ in range(8)]
            for t in ths:
                t.start()
            for t in ths:
                t.join()
            if not getattr(self, '_closing', False):
                # 即使批次中途被更新尺寸抢占，已完成的部分也可在下次命中；完整批次单独标记 ready
                done_complete = (getattr(self, '_rs_target', target) == target)
                self._uiq.put(('resize_batch_done', key, done_complete))
    except Exception:
        pass
    finally:
        self._rs_worker_running = False


App._schedule_resize_assets = _schedule_resize_assets
App._resize_frame_pending = _resize_frame_pending
App._resize_assets_loop = _resize_assets_loop


App.__init__ = _app_init_perf
App._shutdown_perf = _shutdown_perf
App._close_app = _close_app_perf


_orig_click_for_input = App._on_click
_orig_wheel_for_input = App._on_wheel


def _on_click_input(self, event):
    self._last_input_t = time.time()
    return _orig_click_for_input(self, event)


def _on_wheel_input(self, event):
    self._last_input_t = time.time()
    return _orig_wheel_for_input(self, event)


App._on_click = _on_click_input
App._on_wheel = _on_wheel_input


# ---------------------------------------------------------------------------
# 通用 ZIP / 7z 格式扩展 v2（独立 worker 子进程 + archiveint.dll C API）
# 安全与数据流设计：
#  - 原生 ZPG / ZP / PAK 压缩与引擎调用 100% 走原函数，压缩比、速度与报告不变。
#  - 口令仅通过子进程 stdin 二进制帧传递，绝不进入命令行参数或环境变量。
#  - 使用 Windows 自带 C:\Windows\System32\archiveint.dll (libarchive C API) 读写标准格式，
#    ZIP 中文名强制 hdrcharset=UTF-8，密码用 ZipCrypto (兼容 Windows 资源管理器/7-Zip)。
#  - worker 在独立子进程运行：即使遇到畸形包触发 C 库崩溃/异常退出，GUI 主进程不受影响。
#  - 解压按需流式直写目标目录（不再全量解压到 %TEMP% 二次拷贝，不暴露未选中的机密文件）；
#    每个文件先写目标目录内独立 .lightpress-part 临时文件，CRC/字节全部校验通过后原子替换，
#    失败/取消/硬杀由父子进程双兜底删除临时文件，绝不半截覆盖已有文件、绝不残留明文。
#  - 路径清洗与原生引擎 u8rel_ok 对齐：拒绝绝对路径、'..'、冒号/ADS、Windows 保留字符、
#    控制字符、非法 Unicode 代理项、尾随点/空格、保留设备名，逐级拦截目录 junction/symlink
#    重定向（reparse point），并限制非普通文件（符号链接/硬链接/设备）落盘。
#  - worker 检查磁盘剩余空间（低于 200MB 自动中止），防止压缩炸弹撑爆磁盘。

I18N['fmt_zip'] = {'zh': 'ZIP', 'en': 'ZIP'}
I18N['fmt_7z'] = {'zh': '7Z', 'en': '7Z'}
I18N['fmt_zip_d'] = {'zh': 'ZIP 通用格式', 'en': 'Standard ZIP format'}
I18N['fmt_7z_d'] = {'zh': '7Z 通用格式', 'en': 'Standard 7z format'}
I18N['z7_pw_not_support'] = {
    'zh': '7Z 格式不支持设置密码，请清空密码或改用 ZIP / ZPG',
    'en': '7z format does not support passwords; clear password or use ZIP / ZPG',
}
I18N['unsafe_archive_paths'] = {
    'zh': '已阻止解压：压缩包包含不安全或非法的文件路径',
    'en': 'Extraction blocked: archive contains unsafe file paths',
}

# ----------------------------- worker 子进程（仅在 --sysarchive-worker 模式运行） -----------------------------



# ----------------------------- 父进程侧调用封装 -----------------------------

def _sysarchive_cmd():
    if getattr(sys, 'frozen', False):
        return [sys.executable, '--sysarchive-worker']
    return [sys.executable, os.path.abspath(__file__), '--sysarchive-worker']


def _recv_frame(stream):
    hdr = bytearray()
    while len(hdr) < 4:
        b = stream.read(4 - len(hdr))
        if not b:
            return None
        hdr.extend(b)
    n = struct.unpack('>I', bytes(hdr))[0]
    if n > 128 * 1024 * 1024:
        raise ValueError('frame too large')
    body = bytearray()
    while len(body) < n:
        b = stream.read(min(1024 * 1024, n - len(body)))
        if not b:
            return None
        body.extend(b)
    import json
    return json.loads(bytes(body).decode('ascii'))


_SA_POOL_LOCK = threading.Lock()
_SA_POOL = []          # idle healthy worker Popen objects (max 2 kept idle)
_SA_POOL_CAP = 2


def _sa_new_worker():
    proc = subprocess.Popen(_sysarchive_cmd(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, creationflags=CW)
    return proc


def _sa_pool_acquire():
    with _SA_POOL_LOCK:
        while _SA_POOL:
            proc = _SA_POOL.pop()
            if proc.poll() is None and proc.stdin and not proc.stdin.closed:
                return proc
            _sa_kill_quiet(proc)
    return _sa_new_worker()


def _sa_kill_quiet(proc):
    try:
        if proc and proc.poll() is None:
            proc.kill()
            try:
                proc.wait(timeout=3)
            except Exception:
                pass
    except Exception:
        pass


def _sa_pool_release(proc, healthy):
    keep = False
    if healthy and proc is not None and proc.poll() is None and proc.stdin and not proc.stdin.closed:
        with _SA_POOL_LOCK:
            if len(_SA_POOL) < _SA_POOL_CAP and not any(p is proc for p in _SA_POOL):
                _SA_POOL.append(proc)
                keep = True
    if not keep and proc is not None:
        _sa_kill_quiet(proc)


def _sa_pool_close_all():
    with _SA_POOL_LOCK:
        procs = list(_SA_POOL)
        _SA_POOL.clear()
    for proc in procs:
        try:
            if proc.poll() is None:
                msg = json.dumps({'op': 'shutdown'}).encode('ascii')
                try:
                    proc.stdin.write(struct.pack('>I', len(msg)) + msg)
                    proc.stdin.close()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=0.8)
                except Exception:
                    pass
        except Exception:
            pass
        _sa_kill_quiet(proc)


def _sa_run_frame(proc, payload, on_prog=None, is_cancelled=None, timeout=180.0):
    """Send one framed request to an exclusive worker and read until its done frame.
    Returns (done_frame_or_None, healthy_bool, cancelled_bool).
    Never closes stdin on success so the worker can be reused.
    """
    msg = json.dumps(payload, ensure_ascii=True).encode('ascii')
    frame = struct.pack('>I', len(msg)) + msg
    last_t = [time.time()]
    stopped = [False]

    def watchdog():
        while not stopped[0]:
            time.sleep(0.2)
            if stopped[0]:
                return
            if is_cancelled is not None and is_cancelled():
                _sa_kill_quiet(proc)
                return
            if time.time() - last_t[0] > timeout:
                _sa_kill_quiet(proc)
                return

    th = threading.Thread(target=watchdog, daemon=True, name='lightpress-pool-wd')
    th.start()
    try:
        try:
            proc.stdin.write(frame)
            proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError):
            stopped[0] = True
            return None, False, False
        while True:
            m = _recv_frame(proc.stdout)
            last_t[0] = time.time()
            if m is None:
                stopped[0] = True
                cancelled = bool(is_cancelled and is_cancelled())
                return None, False, cancelled
            t = m.get('t')
            if t == 'prog':
                if on_prog is not None:
                    try:
                        on_prog(int(m.get('done', 0)), max(1, int(m.get('total', 1))))
                    except Exception:
                        pass
            elif t == 'done':
                stopped[0] = True
                return m, True, False
            elif t in ('list_chunk', 'list_done'):
                # handled by list wrapper via custom loop below (not via this generic helper)
                pass
    finally:
        stopped[0] = True


def _sa_exec_list(payload, timeout=60.0):
    """List entries using a pooled worker; returns (entries_or_None, encrypted_bool)."""
    proc = _sa_pool_acquire()
    msg = json.dumps(payload, ensure_ascii=True).encode('ascii')
    last_t = [time.time()]
    stopped = [False]
    entries = []
    encrypted = False
    got_done = None

    def watchdog():
        while not stopped[0]:
            time.sleep(0.2)
            if stopped[0]:
                return
            if time.time() - last_t[0] > timeout:
                _sa_kill_quiet(proc)
                return

    th = threading.Thread(target=watchdog, daemon=True, name='lightpress-list-wd')
    th.start()
    try:
        proc.stdin.write(struct.pack('>I', len(msg)) + msg)
        proc.stdin.flush()
        while True:
            m = _recv_frame(proc.stdout)
            last_t[0] = time.time()
            if m is None:
                break
            t = m.get('t')
            if t == 'list_chunk':
                for e in m.get('chunk', ()):
                    entries.append({'dir': bool(e.get('dir')), 'size': int(e.get('size', 0) or 0),
                                    'name': e.get('name', '')})
            elif t == 'list_done':
                got_done = m
                break
            elif t == 'done':
                # error frame from generic exception
                got_done = {'ok': False, 'need_pw': False, 'err': m.get('error', '')}
                break
    except (BrokenPipeError, OSError, ValueError):
        pass
    finally:
        stopped[0] = True
    healthy = got_done is not None and proc.poll() is None
    _sa_pool_release(proc, healthy)
    if got_done is None:
        return None, False
    encrypted = bool(got_done.get('encrypted')) or bool(payload.get('pw'))
    if not got_done.get('ok'):
        return None, True
    return entries, encrypted


def _sysarchive_list_detail(path, kind, pw='', timeout=60):
    payload = {'op': 'list', 'kind': kind, 'src': path, 'pw': pw or ''}
    return _sa_exec_list(payload, timeout=timeout)


def _sysarchive_list_sync(path, kind, pw=''):
    entries, _enc = _sysarchive_list_detail(path, kind, pw)
    return entries


def _maybe_estimate_zips(self):
    if self.fmt in ('zip', '7z'):
        self._est = None
        self._est_busy = False
        self._est_key = self._est_key_now()
        return
    return _orig_maybe_estimate_zip(self)


def do_compress_zips(self):
    if self.fmt not in ('zip', '7z'):
        # 原生格式原封不动调用原函数，压缩参数、压缩比与速度完全不变
        return _orig_do_compress_zip(self)
    if self.busy:
        return
    if not self.items:
        self._toast_show(tr('err_need_items'))
        return
    if any(it.get('scanning') for it in self.items):
        self._toast_show(tr('scanning'))
        return
    if self.fmt == '7z' and self.password:
        self._toast_show(tr('z7_pw_not_support'))
        return
    tasks = []
    for it in self.items:
        dst = self._output_path(it['path'])
        tasks.append({'kind': 'compress', 'name': os.path.basename(dst), 'src': it['path'],
                      'dst': dst, 'engine': 'sysarchive', 'target_fmt': self.fmt,
                      'level': self.level, 'backend': 'cpu', 'force': False,
                      'pw': self.password if self.fmt == 'zip' else '',
                      'orig': it['size'], 'files': it['files'],
                      'icon': it['icon'], 'ext': self.fmt})
    seen = set()
    for t in tasks:
        if t['dst'].lower() in seen:
            t['dst'] = self._unique_path(t['dst'])
            t['name'] = os.path.basename(t['dst'])
        seen.add(t['dst'].lower())
    conflicts = [t['dst'] for t in tasks if os.path.exists(t['dst'])]
    if conflicts and self.settings.get('confirm_overwrite', True):
        if len(conflicts) == 1:
            msg = tr('ask_overwrite', dst=conflicts[0])
        else:
            msg = tr('ask_overwrite', dst='%s 等 %d 个文件' % (os.path.basename(conflicts[0]),
                                                              len(conflicts)))
        self._confirm(msg, on_ok=lambda: self._start_compress(tasks, True))
        return
    self._start_compress(tasks, bool(conflicts and not self.settings.get('confirm_overwrite', True)))


def _run_task_zips_guarded(self, t, token):
    """Only intercept ZIP/7z tasks. Native ZPG/ZP/PAK tasks go straight to original _run_task.
    Guarantee exactly one ('done', res) event and never raise into _queue_run for sysarchive tasks."""
    is_sa_comp = (t.get('kind') == 'compress' and t.get('engine') == 'sysarchive')
    is_sa_extr = (t.get('kind') == 'extract' and t.get('archive_kind') in ('zip', '7z'))
    if not (is_sa_comp or is_sa_extr):
        return _orig_run_task_zip(self, t, token)

    kind_s = 'compress' if is_sa_comp else 'extract'
    res = {'kind': kind_s, 'token': token, 'ok': False, 'dst': t.get('dst', ''), 'rc': -1}
    try:
        if is_sa_comp:
            r = self._sysarchive_compress(t, token, _emit=False)
        else:
            r = self._sysarchive_extract(t, token, _emit=False)
        if isinstance(r, dict):
            res = r
    except BaseException as ex:
        res['ok'] = False
        res['error'] = str(ex)[:200]
    finally:
        if self.proc is not None and self.proc.poll() is not None:
            self.proc = None
    res['token'] = token
    res['kind'] = kind_s
    res.setdefault('dst', t.get('dst', ''))
    self._uiq.put(('done', res))
    return res


def _extract_task_zips_keep(self, t, token):
    # External direct callers of App._extract_task get one 'done' event (same contract as original).
    # GUI queue calls _sysarchive_extract with _emit=False via _run_task_zips_guarded.
    if t.get('archive_kind') not in ('zip', '7z'):
        return _orig_extract_task_zip(self, t, token)
    res = self._sysarchive_extract(t, token, _emit=False)
    res['token'] = token
    self._uiq.put(('done', res))
    return res


class _InactivityWatchdog:
    """Kill worker process if it produces no output frames for limit seconds (deadlock guard)."""
    def __init__(self, get_proc, limit=120.0):
        self.limit = limit
        self.last = time.time()
        self.stopped = False
        self.get_proc = get_proc
        self._stop_ev = threading.Event()
        self.th = threading.Thread(target=self._loop, daemon=True, name='lightpress-wd')
        self.th.start()

    def touch(self):
        self.last = time.time()

    def _loop(self):
        while not self._stop_ev.wait(1.0):
            if self.stopped:
                return
            if time.time() - self.last > self.limit:
                pr = self.get_proc()
                try:
                    if pr is not None and pr.poll() is None:
                        pr.kill()
                except Exception:
                    pass
                return

    def close(self):
        self.stopped = True
        self._stop_ev.set()


def _sysarchive_compress(self, t, token, _emit=True):
    dst = t['dst']
    base_no_ext, ext = os.path.splitext(dst)
    tmp_dst = '%s.lightpress-tmp-%d-%d%s' % (base_no_ext, os.getpid(), int(time.time() * 1000) % 1000000, ext)
    res = {'kind': 'compress', 'token': token, 'ok': False, 'dst': dst, 'rc': -1}
    try:
        import glob as _glob
        stale = sorted(_glob.glob(_glob.escape(base_no_ext) + '.lightpress-tmp-*' + ext)
                       + _glob.glob(_glob.escape(base_no_ext) + '.zfuse-tmp-*' + ext))[:4]
        for sp in stale:
            try:
                if (time.time() - os.path.getmtime(_win_lp(sp))) > 5.0:
                    os.unlink(_win_lp(sp))
            except OSError:
                pass
    except Exception:
        pass

    payload = {'op': 'compress', 'target_fmt': t.get('target_fmt', 'zip'),
               'src': t['src'], 'dst': dst, 'pw': t.get('pw', '') or '',
               'level': str(t.get('level', '5')), 'orig': int(t.get('orig', 0) or 0),
               'tmp_out': tmp_dst}
    proc = None
    healthy = False
    t0 = time.perf_counter()
    try:
        proc = _sa_pool_acquire()
        self.proc = proc
        done_frame, healthy, cancelled = _sa_run_frame(
            proc, payload,
            on_prog=lambda d, tot: self._uiq.put(('prog', d, tot)),
            is_cancelled=lambda: self.cancelled, timeout=getattr(self, '_sa_task_timeout', 180.0))
        res['elapsed'] = time.perf_counter() - t0
        rc = proc.poll()
        if self.cancelled or cancelled:
            res['cancelled'] = True
            res['rc'] = rc if (rc is not None and rc != 0) else -1
        elif done_frame is not None and done_frame.get('ok'):
            res['ok'] = True
            res['rc'] = 0
            res['orig'] = int(done_frame.get('orig', 0) or 0)
            res['out'] = int(done_frame.get('out', 0) or 0)
        else:
            drc = int(done_frame.get('rc', 0) or 0) if done_frame else 0
            res['rc'] = drc if drc != 0 else (rc if rc else -1)
            if done_frame and done_frame.get('error'):
                res['error'] = done_frame['error']
            if done_frame is None and rc is not None and rc != 0:
                res['rc'] = rc
    except Exception as ex:
        healthy = False
        res['error'] = str(ex)[:200]
    finally:
        if self.proc is proc:
            self.proc = None
        _sa_pool_release(proc, healthy and proc.poll() is None)
        try:
            if os.path.exists(_win_lp(tmp_dst)):
                os.unlink(_win_lp(tmp_dst))
        except OSError:
            pass
    if _emit:
        self._uiq.put(('done', res))
    return res


def _sysarchive_extract(self, t, token, _emit=True):
    src, out = t['src'], t['dst']
    res = {'kind': 'extract', 'token': token, 'ok': False, 'dst': out, 'rc': -1}
    payload = {'op': 'extract', 'kind': t.get('archive_kind', 'zip'), 'src': src, 'dst': out,
               'pw': t.get('pw', '') or '',
               'selection': (sorted(t['selection']) if t.get('selection') is not None else None),
               'conflict': t.get('conflict', 'overwrite'),
               'keep_structure': t.get('keep_structure', True),
               'entries': [{'name': e.get('name', ''), 'dir': bool(e.get('dir')),
                            'size': int(e.get('size', 0) or 0)}
                           for e in (t.get('entries') or [])],
               'sel_size': int(t.get('sel_size', 0) or 0)}
    proc = None
    healthy = False
    t0 = time.perf_counter()
    try:
        proc = _sa_pool_acquire()
        self.proc = proc
        done_frame, healthy, cancelled = _sa_run_frame(
            proc, payload,
            on_prog=lambda d, tot: self._uiq.put(('prog', d, tot)),
            is_cancelled=lambda: self.cancelled, timeout=getattr(self, '_sa_task_timeout', 180.0))
        res['elapsed'] = time.perf_counter() - t0
        rc = proc.poll()
        if self.cancelled or cancelled:
            res['cancelled'] = True
            res['rc'] = rc if (rc is not None and rc != 0) else -1
        elif done_frame is not None and done_frame.get('ok'):
            res['ok'] = True
            res['rc'] = 0
            res['out'] = int(t.get('sel_size', 0) or done_frame.get('out', 0) or 0)
        else:
            drc = int(done_frame.get('rc', 0) or 0) if done_frame else 0
            res['rc'] = drc if drc != 0 else (rc if rc else -1)
            if done_frame and done_frame.get('error'):
                res['error'] = done_frame['error']
    except Exception as ex:
        healthy = False
        res['error'] = str(ex)[:200]
    finally:
        if self.proc is proc:
            self.proc = None
        if not res.get('ok') and not res.get('cancelled') and payload.get('pw'):
            self.ex_password = ''
        _sa_pool_release(proc, healthy and proc.poll() is None)
        # Clean leftover short temp files of a dead/killed worker (only when task failed/cancelled)
        if not res.get('ok'):
            try:
                tag = '.lightpress-p-%d-' % (proc.pid if proc is not None else -1)
                removed = 0
                for r_dir, _, fs in os.walk(_win_lp(out)):
                    for fn in fs:
                        if fn.startswith('.lightpress-p-') and fn.endswith('.tmp') and tag in fn:
                            try:
                                os.unlink(os.path.join(r_dir, fn))
                                removed += 1
                            except OSError:
                                pass
                            if removed >= 8:
                                break
                    if removed >= 8:
                        break
            except Exception:
                pass
            # Also remove incomplete newly-written direct target files touched by this task
            try:
                for e in (t.get('entries') or ()):
                    if e.get('dir'):
                        continue
                    try:
                        eparts = _safe_entry_parts(e.get('name', ''))
                    except ValueError:
                        continue
                    if not eparts:
                        continue
                    if t.get('selection') is not None:
                        sname = e.get('name', '')
                        sel_set = set(t.get('selection') or ())
                        if sname not in sel_set and not any(sname.startswith(s + '/') for s in sel_set):
                            continue
                    tparts = eparts if t.get('keep_structure', True) else eparts[-1:]
                    cand = os.path.abspath(os.path.join(out, *tparts))
                    try:
                        if os.path.commonpath([cand, os.path.abspath(out)]) != os.path.abspath(out):
                            continue
                        stc = os.stat(_win_lp(cand))
                        if stc.st_mtime >= t0 - 1.0 and stc.st_size != int(e.get('size', 0) or 0):
                            os.unlink(_win_lp(cand))
                    except OSError:
                        pass
            except Exception:
                pass
    if _emit:
        self._uiq.put(('done', res))
    return res


def _entries_worker_zips(self, path, gen):
    kind = archive_kind(path)
    if kind in ('zip', '7z'):
        ent, enc = _sysarchive_list_detail(path, kind, self.ex_password)
        if self.archive and gen == self._ent_gen:
            if enc:
                self.archive['encrypted'] = True
            self._uiq.put(('entries', gen, ent))
        return
    ent = list_archive(path, self.ex_password)
    self._uiq.put(('entries', gen, ent))


_orig_maybe_estimate_zip = App._maybe_estimate
_orig_do_compress_zip = App.do_compress
_orig_run_task_zip = App._run_task
_orig_extract_task_zip = App._extract_task

App._maybe_estimate = _maybe_estimate_zips
App.do_compress = do_compress_zips
App._run_task = _run_task_zips_guarded
App._extract_task = _extract_task_zips_keep
App._sysarchive_compress = _sysarchive_compress
App._sysarchive_extract = _sysarchive_extract
App._entries_worker = _entries_worker_zips



_orig_close_app_sa_pool = App._close_app
def _close_app_pool_safe(self):
    try:
        _sa_pool_close_all()
    except Exception:
        pass
    return _orig_close_app_sa_pool(self)
App._close_app = _close_app_pool_safe

# --------------------------------------------------------------------------- GitHub Star 跳转与窗口缩放流畅化
# 窗口缩放/最大化卡顿根因（旧实现）：
#  1) 新像素尺寸下背景 LANCZOS、大卡片高斯模糊阴影、文字超采样全部缓存未命中，单次冷渲染约 200~300ms；
#  2) 旧 _resize_frame_pending 在拖动期间及最后一次 Configure 后最长 0.6s 内拒绝重绘，而后台每批 8 线程
#     在尺寸稍变即中途作废，导致松手/最大化后先长时间显示旧拉伸画面、再主线程卡顿数百毫秒；
#  3) 每个原始 <B1-Motion> 事件都同步调用 root.geometry，高回报率鼠标下事件积压。
# 新方案：
#  - 拖动期间只把一张抓好的原始帧按最新尺寸 BILINEAR 拉伸呈现（单图元走 _apply_scene，约 5~10ms/帧），
#    同时合并 <B1-Motion> 的几何更新（每 8ms 最多一次 SetWindowPos），彻底消除几何与重绘风暴；
#  - 鼠标停顿 140ms / 松开 16ms / 最大化还原 35ms 后，交给常驻 4 线程池并行预热当前精确尺寸的纯 PIL 素材
#    （LANCZOS 与 GaussianBlur 在 C 层释放 GIL，可真正并行，且 FreeType 字体按线程缓存常驻）；
#  - 预热完成后回到主线程一次性绘制精确帧并切出预览态，全程主线程不阻塞、无黑白边、无闪烁，静止后像素与原生完全一致。
GITHUB_REPO_URL = 'https://github.com/nikTOvios/LightPress'
_RS_POOL_SIZE = 4


def _open_external_url(url):
    if sys.platform == 'win32':
        try:
            os.startfile(url)
            return True
        except Exception:
            pass
    try:
        import webbrowser
        return bool(webbrowser.open(url, new=2))
    except Exception:
        return False


def _open_github_repo(self):
    threading.Thread(target=_open_external_url, args=(GITHUB_REPO_URL,),
                     daemon=True, name='lightpress-open-repo').start()


App._open_github_repo = _open_github_repo


def _rs_real_cv(self):
    return self._canvas_real if self._canvas_real is not None else self.cv


def _rs_after_cancel(self, attr):
    aid = getattr(self, attr, None)
    if aid is not None:
        setattr(self, attr, None)
        try:
            self.root.after_cancel(aid)
        except Exception:
            pass


def _rs_after(self, attr, ms, fn):
    _rs_after_cancel(self, attr)
    try:
        setattr(self, attr, self.root.after(ms, fn))
    except Exception:
        setattr(self, attr, None)


def _rs_capture_canvas(self):
    real_cv = _rs_real_cv(self)
    w = max(2, real_cv.winfo_width())
    h = max(2, real_cv.winfo_height())
    if sys.platform == 'win32':
        u = g = None
        hdc_s = hdc_m = hbm = old = None
        try:
            u = ctypes.windll.user32
            g = ctypes.windll.gdi32
            u.GetDC.argtypes = [ctypes.c_void_p]
            u.GetDC.restype = ctypes.c_void_p
            u.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            g.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
            g.CreateCompatibleDC.restype = ctypes.c_void_p
            g.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
            g.CreateCompatibleBitmap.restype = ctypes.c_void_p
            g.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            g.SelectObject.restype = ctypes.c_void_p
            g.DeleteObject.argtypes = [ctypes.c_void_p]
            g.DeleteDC.argtypes = [ctypes.c_void_p]
            u.PrintWindow.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]
            u.PrintWindow.restype = ctypes.c_int
            g.GetDIBits.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint,
                                   ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p,
                                   ctypes.c_uint]
            g.GetDIBits.restype = ctypes.c_int

            class _RSBIH(ctypes.Structure):
                _fields_ = [('biSize', ctypes.c_uint32), ('biWidth', ctypes.c_int32),
                            ('biHeight', ctypes.c_int32), ('biPlanes', ctypes.c_uint16),
                            ('biBitCount', ctypes.c_uint16), ('biCompression', ctypes.c_uint32),
                            ('biSizeImage', ctypes.c_uint32), ('biXPelsPerMeter', ctypes.c_int32),
                            ('biYPelsPerMeter', ctypes.c_int32), ('biClrUsed', ctypes.c_uint32),
                            ('biClrImportant', ctypes.c_uint32)]

            hwnd = real_cv.winfo_id()
            hdc_s = u.GetDC(None)
            hdc_m = g.CreateCompatibleDC(hdc_s)
            hbm = g.CreateCompatibleBitmap(hdc_s, w, h)
            if hdc_s and hdc_m and hbm:
                old = g.SelectObject(hdc_m, hbm)
                ok = u.PrintWindow(hwnd, hdc_m, 2)
                if not ok:
                    u.PrintWindow(hwnd, hdc_m, 0)
                bi = _RSBIH()
                bi.biSize = ctypes.sizeof(_RSBIH)
                bi.biWidth = w
                bi.biHeight = -h
                bi.biPlanes = 1
                bi.biBitCount = 32
                buf = ctypes.create_string_buffer(w * h * 4)
                got = g.GetDIBits(hdc_m, hbm, 0, h, buf, ctypes.byref(bi), 0)
                if got:
                    return Image.frombuffer('RGB', (w, h), buf, 'raw', 'BGRX', 0, 1).copy()
        except Exception:
            pass
        finally:
            try:
                if g is not None:
                    if old and hdc_m:
                        g.SelectObject(hdc_m, old)
                    if hbm:
                        g.DeleteObject(hbm)
                    if hdc_m:
                        g.DeleteDC(hdc_m)
                if u is not None and hdc_s:
                    u.ReleaseDC(None, hdc_s)
            except Exception:
                pass
    return Image.new('RGB', (w, h), self.T['bg'])


def _rs_invalidate_prewarm(self):
    self._rs_gen = getattr(self, '_rs_gen', 0) + 1
    job = getattr(self, '_rs_job', None)
    if job is not None:
        job['cancelled'] = True
    _rs_after_cancel(self, '_rs_watch_id')


def _rs_stretch_loop(self):
    ev = self._rs_st_ev
    while not getattr(self, '_rs_st_stop', False) and not getattr(self, '_closing', False):
        ev.wait(timeout=0.1)
        ev.clear()
        while True:
            with self._rs_st_lock:
                req = getattr(self, '_rs_st_req', None)
                self._rs_st_req = None
            if req is None or getattr(self, '_rs_st_stop', False) \
                    or not getattr(self, '_rs_preview_active', False):
                break
            src = getattr(self, '_rs_src_pil', None)
            if src is None:
                break
            w, h = req
            try:
                im = src if src.size == (w, h) else src.resize((w, h), Image.BILINEAR)
            except Exception:
                break
            with self._rs_st_lock:
                # 总是发布最新完成的一帧（宁可比当前鼠标位置落后半步，也不能连续丢帧导致画面不动）
                if getattr(self, '_rs_preview_active', False) \
                        and not getattr(self, '_rs_st_stop', False):
                    self._rs_st_res = (w, h, im)
            with self._rs_st_lock:
                if getattr(self, '_rs_st_req', None) is None:
                    break


def _rs_ensure_stretcher(self):
    if getattr(self, '_rs_st_started', False):
        return
    self._rs_st_lock = threading.Lock()
    self._rs_st_ev = threading.Event()
    self._rs_st_req = None
    self._rs_st_res = None
    self._rs_st_stop = False
    self._rs_st_started = True
    threading.Thread(target=_rs_stretch_loop, args=(self,),
                     daemon=True, name='lightpress-rs-stretch').start()


def _rs_stop_stretcher(self):
    self._rs_st_stop = True
    if getattr(self, '_rs_st_ev', None) is not None:
        self._rs_st_ev.set()


def _rs_request_stretch(self, w, h):
    if not getattr(self, '_rs_preview_active', False):
        return
    w, h = max(2, int(w)), max(2, int(h))
    _rs_ensure_stretcher(self)
    last_req = getattr(self, '_rs_last_req_size', None)
    if last_req == (w, h) and getattr(self, '_rs_last_done_size', None) == (w, h):
        return
    self._rs_last_req_size = (w, h)
    with self._rs_st_lock:
        self._rs_st_req = (w, h)
        self._rs_st_res = None
    self._rs_st_ev.set()
    if getattr(self, '_rs_st_poll_id', None) is None:
        _rs_after(self, '_rs_st_poll_id', 10, lambda: _rs_st_poll(self))


def _rs_st_poll(self):
    self._rs_st_poll_id = None
    if getattr(self, '_closing', False) or not getattr(self, '_rs_preview_active', False):
        return
    # 若画布尺寸又变了但尚未发请求，先补发最新尺寸
    real_cv = _rs_real_cv(self)
    try:
        cw, ch = real_cv.winfo_width(), real_cv.winfo_height()
    except Exception:
        return
    tw, th = getattr(self, '_rs_target_size', None) or (cw, ch)
    if getattr(self, '_rs_last_req_size', None) != (tw, th):
        _rs_request_stretch(self, tw, th)
    res = None
    with self._rs_st_lock:
        if self._rs_st_res is not None:
            res = self._rs_st_res
            self._rs_st_res = None
    if res is not None:
        rw, rh, im = res
        self._rs_last_done_size = (rw, rh)
        _rs_present_img(self, im)
    if getattr(self, '_rs_preview_active', False):
        _rs_after(self, '_rs_st_poll_id', 10, lambda: _rs_st_poll(self))


def _rs_begin_preview(self):
    if getattr(self, '_closing', False):
        return False
    if not getattr(self, '_rs_preview_active', False) or getattr(self, '_rs_src_pil', None) is None:
        # 从干净精确画面进入过渡态时抓一次原图；过渡中连续拖动复用同一张底图，避免多次拉伸模糊
        self._rs_src_pil = _rs_capture_canvas(self)
        self._rs_last_req_size = None
        self._rs_last_done_size = None
        for k in list(getattr(self, '_entries', {}).keys()):
            ent = self._entries.get(k)
            try:
                if ent is not None:
                    ent.place_forget()
            except Exception:
                pass
            self._ent_geom[k] = None
    self._rs_preview_active = True
    return True


def _rs_present_img(self, im):
    if im is None or getattr(self, '_closing', False):
        return
    old_ph = getattr(self, '_rs_preview_ph', None)
    self._rs_preview_ph = ImageTk.PhotoImage(im)
    self._rs_draw_preview_now = True
    try:
        self._render()
    finally:
        self._rs_draw_preview_now = False
    self._dirty_flag = False
    self._resize_wait_redraw = False
    # 旧 PhotoImage 在画布引用切换到新图之后再释放，避免闪空
    del old_ph


def _rs_present_size(self, w, h):
    # 仅投递后台拉伸请求，不在主线程做 BILINEAR，Configure 立即返回
    _rs_request_stretch(self, w, h)


def _rs_present_from_canvas(self):
    if not getattr(self, '_rs_preview_active', False):
        return
    real_cv = _rs_real_cv(self)
    _rs_request_stretch(self, real_cv.winfo_width(), real_cv.winfo_height())


def _rs_exact_key(self, w, h):
    return (int(w), int(h), self.theme_name, self.page, self.sub)


def _rs_remember_exact(self):
    try:
        real_cv = _rs_real_cv(self)
        k = _rs_exact_key(self, real_cv.winfo_width(), real_cv.winfo_height())
        lst = getattr(self, '_exact_sizes_done', None)
        if lst is None:
            lst = self._exact_sizes_done = []
        if k in lst:
            lst.remove(k)
        lst.append(k)
        del lst[:-24]
    except Exception:
        pass


def _rs_is_warm_size(self, w, h):
    """该尺寸最近已精确绘制过且背景 PIL 仍在缓存：可直接主线程热缓存渲染，无需过渡预览。"""
    if (int(w), int(h), self.theme_name, self.page, self.sub) \
            not in (getattr(self, '_exact_sizes_done', None) or ()):
        return False
    try:
        return ('bg', int(round(w)), int(round(h)), self.theme_name == 'dark') \
            in self.gfx._bg_pil
    except Exception:
        return False


def _rs_pool_worker(self, q):
    gfx = self.gfx
    while True:
        try:
            item = q.get()
        except Exception:
            return
        if item is None:
            return
        job, fn_name, args, kw = item
        try:
            if (not job['cancelled'] and not getattr(self, '_closing', False)
                    and job['gen'] == getattr(self, '_rs_gen', -1)):
                getattr(gfx, fn_name)(*args, **kw)
        except Exception:
            pass
        notify = False
        with job['lock']:
            job['left'] -= 1
            if job['left'] <= 0 and not job['notified']:
                job['notified'] = True
                notify = True
        if notify and not job['cancelled'] and not getattr(self, '_closing', False) \
                and job['gen'] == getattr(self, '_rs_gen', -1):
            try:
                self._uiq.put(('rs_prewarm_done', job['gen'], job['w'], job['h']))
            except Exception:
                pass


def _rs_ensure_pool(self):
    q = getattr(self, '_rs_pw_q', None)
    if q is not None:
        return q
    q = queue.Queue()
    self._rs_pw_q = q
    for i in range(_RS_POOL_SIZE):
        t = threading.Thread(target=_rs_pool_worker, args=(self, q),
                             daemon=True, name='lightpress-rs-pw-%d' % i)
        t.start()
    return q


def _rs_start_prewarm(self, w, h):
    if getattr(self, '_closing', False):
        return
    w, h = int(w), int(h)
    if w < 2 or h < 2:
        return
    prev = getattr(self, '_rs_job', None)
    if prev is not None and prev['w'] == w and prev['h'] == h \
            and not prev['cancelled'] and not prev['notified'] \
            and prev['gen'] == getattr(self, '_rs_gen', -1):
        # 该精确尺寸已在预热中：直接复用，切勿取消重来（否则白等一轮高斯模糊）
        return
    _rs_invalidate_prewarm(self)
    gen = self._rs_gen
    dark = (self.theme_name == 'dark')
    try:
        measure_snap = dict(getattr(self, '_measure_cache', {}) or {})
    except Exception:
        measure_snap = {}
    try:
        recs = _collect_page_recipes(self, self.page, self.sub, w, h, measure_snap)
    except Exception:
        recs = []
    tasks = [('background_pil', (w, h, dark), {})]
    seen = set()
    for fn_name, args, kw in recs:
        if fn_name == 'background_pil' or not fn_name.endswith('_pil') \
                or not hasattr(self.gfx, fn_name):
            continue
        try:
            sk = (fn_name, args, tuple(sorted(kw.items())))
            hash(sk)
        except Exception:
            sk = repr((fn_name, args, kw))
        if sk in seen:
            continue
        seen.add(sk)
        tasks.append((fn_name, args, kw))
    # 大背景第 0 个，其次按面积从大到小放大卡片阴影/大圆角矩形，让重计算一开始就在 4 线程并行
    head = tasks[:1]
    tail = tasks[1:]

    def _area_key(t):
        if t[0] == 'rr_pil':
            return -float(t[1][0]) * float(t[1][1])
        return 0.0

    tail.sort(key=_area_key)
    tasks = head + tail
    job = {'gen': gen, 'w': w, 'h': h, 'left': len(tasks), 'notified': False,
           'cancelled': False, 'lock': threading.Lock()}
    self._rs_job = job
    try:
        q = _rs_ensure_pool(self)
        for t in tasks:
            q.put((job, t[0], t[1], t[2]))
    except Exception:
        _rs_after(self, '_rs_watch_id', 20, lambda g=gen: _rs_finish_exact_now(self, g))
        return
    _rs_after(self, '_rs_watch_id', 1500, lambda g=gen: _rs_watchdog(self, g))


def _rs_watchdog(self, gen):
    self._rs_watch_id = None
    if getattr(self, '_closing', False) or gen != getattr(self, '_rs_gen', 0):
        return
    if getattr(self, '_rs_preview_active', False):
        _rs_finish_exact_now(self, gen)


def _rs_finish_exact_now(self, gen=None):
    if getattr(self, '_closing', False):
        return
    if gen is not None and gen != getattr(self, '_rs_gen', 0):
        return
    real_cv = _rs_real_cv(self)
    try:
        w, h = real_cv.winfo_width(), real_cv.winfo_height()
    except Exception:
        return
    job = getattr(self, '_rs_job', None)
    _rs_after_cancel(self, '_rs_settle_id')
    _rs_after_cancel(self, '_rs_watch_id')
    _rs_after_cancel(self, '_rs_st_poll_id')
    if job is not None:
        job['cancelled'] = True
    self._dirty_flag = False
    self._resize_wait_redraw = False
    self._rs_preview_active = False
    self._rs_force_render = True
    try:
        self._render()
    except Exception:
        pass
    finally:
        self._rs_force_render = False
        self._rs_preview_active = False
        self._rs_preview_ph = None
        self._rs_src_pil = None
        self._dirty_flag = False
        self._resize_wait_redraw = False
        _rs_remember_exact(self)


def _rs_settle_fire(self):
    self._rs_settle_id = None
    if getattr(self, '_closing', False) or not getattr(self, '_rs_preview_active', False):
        return
    real_cv = _rs_real_cv(self)
    cw, ch = real_cv.winfo_width(), real_cv.winfo_height()
    tw, th = getattr(self, '_rs_target_size', None) or (cw, ch)
    tries = getattr(self, '_rs_settle_tries', 0) + 1
    self._rs_settle_tries = tries
    if (tw, th) != (cw, ch):
        # Windows <Configure> 有延迟（或窗口顶到屏幕工作区边缘被系统夹住）：
        # 有限次数内等待目标尺寸追上，超时则以当前真实画布尺寸收尾，绝不无限循环卡预览
        if tries <= 30 and not getattr(self, '_drag', None):
            _rs_request_stretch(self, tw, th)
            _rs_after(self, '_rs_settle_id', 20, lambda: _rs_settle_fire(self))
            return
        self._rs_target_size = (cw, ch)
        tw, th = cw, ch
    if getattr(self, '_rs_prewarm_done_size', None) == (cw, ch):
        _rs_finish_exact_now(self, getattr(self, '_rs_gen', 0))
        return
    _rs_start_prewarm(self, cw, ch)


_prev_handle_event_rs = App._handle_event


def _handle_event_rs(self, ev):
    if ev and ev[0] == 'rs_prewarm_done':
        if getattr(self, '_closing', False):
            return
        gen, w, h = ev[1], ev[2], ev[3]
        if gen != getattr(self, '_rs_gen', 0) or not getattr(self, '_rs_preview_active', False):
            return
        self._rs_prewarm_done_size = (w, h)
        real_cv = _rs_real_cv(self)
        try:
            cw, ch = real_cv.winfo_width(), real_cv.winfo_height()
        except Exception:
            return
        if (cw, ch) != (w, h):
            # 预热期间尺寸又变了（或 Configure 尚未追上目标尺寸）：交给 settle 按目标尺寸重新调度
            if (cw, ch) == getattr(self, '_rs_target_size', None):
                _rs_start_prewarm(self, cw, ch)
            else:
                _rs_after(self, '_rs_settle_id', 20, lambda: _rs_settle_fire(self))
            return
        _rs_finish_exact_now(self, gen)
        return
    _prev_handle_event_rs(self, ev)


App._handle_event = _handle_event_rs

_prev_render_rs = App._render


def _render_rs(self):
    if getattr(self, '_rs_draw_preview_now', False) \
            and getattr(self, '_rs_preview_ph', None) is not None:
        real_cv = _rs_real_cv(self)
        rec = _SceneRecorder(real_cv)
        rec.create_image(0, 0, anchor='nw', image=self._rs_preview_ph)
        _apply_scene(self, rec.ops)
        self._hide_entries()
        return
    # 外部显式调用 _render() 时立即结束过渡态并画精确画面，保证测试与即时重绘确定性
    had_preview = bool(getattr(self, '_rs_preview_active', False))
    if had_preview:
        self._rs_preview_active = False
        _rs_invalidate_prewarm(self)
        _rs_after_cancel(self, '_rs_settle_id')
        _rs_after_cancel(self, '_rs_st_poll_id')
    _prev_render_rs(self)
    if had_preview:
        self._rs_preview_ph = None
        self._rs_src_pil = None
    _rs_remember_exact(self)


App._render = _render_rs

_prev_render_safe_rs = App._render_safe


def _render_safe_rs(self):
    if getattr(self, '_rs_preview_active', False) and not getattr(self, '_rs_force_render', False):
        # 过渡态期间主循环不重画旧缓存尺寸的整页场景，预览由 _rs_present_* 主动精确推送
        self._dirty_flag = False
        self._resize_wait_redraw = False
        return
    _prev_render_safe_rs(self)


App._render_safe = _render_safe_rs


def _on_configure_rs(self):
    if sys.platform != 'win32':
        # Native window manager handles resize on macOS/Linux; differential redraw is sub-millisecond.
        self._dirty = True
        return
    real_cv = _rs_real_cv(self)
    w, h = real_cv.winfo_width(), real_cv.winfo_height()
    if (w, h) == getattr(self, '_size', None):
        self._dirty = True
        return
    self._size = (w, h)
    self._resize_t = time.time()
    if getattr(self, '_closing', False) or getattr(self, '_hold_initial_paint', False) \
            or getattr(self, '_in_init', False):
        self._dirty = True
        return
    if w <= 1 or h <= 1:
        self._dirty = True
        return
    if _rs_is_warm_size(self, w, h) and not (self._drag and self._drag[0] == 'resize'):
        # 已经精确渲染过的尺寸（如最大化后还原、重复切换最大化）：直接热缓存出清晰图，无需拉伸过渡
        self._rs_preview_active = False
        _rs_after_cancel(self, '_rs_settle_id')
        _rs_after_cancel(self, '_rs_st_poll_id')
        _rs_invalidate_prewarm(self)
        self._dirty_flag = False
        try:
            self._render()
        except Exception:
            pass
        self._dirty_flag = False
        self._rs_preview_ph = None
        self._rs_src_pil = None
        _rs_remember_exact(self)
        return
    self._rs_target_size = (w, h)
    self._rs_settle_tries = 0
    _rs_begin_preview(self)
    _rs_present_size(self, w, h)
    if self._drag and self._drag[0] == 'resize':
        # 连续拖动边框：保持实时拉伸预览，停顿 120ms 再切精确帧
        _rs_invalidate_prewarm(self)
        _rs_after(self, '_rs_settle_id', 120, lambda: _rs_settle_fire(self))
    else:
        prev = getattr(self, '_rs_job', None)
        if prev is not None and prev['w'] == w and prev['h'] == h \
                and not prev['cancelled'] and not prev['notified']:
            _rs_after_cancel(self, '_rs_settle_id')
        else:
            _rs_after(self, '_rs_settle_id', 15, lambda: _rs_settle_fire(self))


App._on_configure = _on_configure_rs


def _flush_pend_geom(self):
    self._geom_after_id = None
    g = getattr(self, '_pend_geom', None)
    self._pend_geom = None
    if not g or getattr(self, '_closing', False):
        return
    try:
        cur = (self.root.winfo_width(), self.root.winfo_height(),
               self.root.winfo_x(), self.root.winfo_y())
        if g != cur:
            _rs_begin_preview(self)
            self._rs_target_size = (int(g[0]), int(g[1]))
            self.root.geometry('%dx%d+%d+%d' % g)
            _rs_present_size(self, int(g[0]), int(g[1]))
    except Exception:
        pass


_prev_on_drag_rs = App._on_drag


def _on_drag_rs(self, event):
    d = self._drag
    if not d or d[0] != 'resize':
        return _prev_on_drag_rs(self, event)
    _, edge, x0, y0, w0, h0, wx, wy = d
    dx, dy = event.x_root - x0, event.y_root - y0
    nw, nh = float(w0), float(h0)
    if 'e' in edge:
        nw = w0 + dx
    if 'w' in edge:
        nw = w0 - dx
    if 's' in edge:
        nh = h0 + dy
    if 'n' in edge:
        nh = h0 - dy
    if 'e' in edge or 'w' in edge:
        nh = nw / ASPECT
    else:
        nw = nh * ASPECT
    nw = max(MIN_W, min(MAX_W, nw))
    nh = nw / ASPECT
    nx = wx + (w0 - nw) if 'w' in edge else wx
    ny = wy + (h0 - nh) if 'n' in edge else wy
    if edge in ('n', 's'):
        nx = wx + (w0 - nw) / 2.0
    elif edge in ('w', 'e'):
        ny = wy + (h0 - nh) / 2.0
    self._pend_geom = (int(nw), int(nh), int(nx), int(ny))
    self._rs_settle_tries = 0
    _rs_begin_preview(self)
    if getattr(self, '_geom_after_id', None) is None:
        try:
            self._geom_after_id = self.root.after(8, lambda: _flush_pend_geom(self))
        except Exception:
            self._geom_after_id = None
            _flush_pend_geom(self)


App._on_drag = _on_drag_rs

_prev_on_release_rs = App._on_release


def _on_release_rs(self, _event=None):
    d = self._drag
    was_resize = bool(d and d[0] == 'resize')
    _rs_after_cancel(self, '_geom_after_id')
    if getattr(self, '_pend_geom', None) is not None:
        _flush_pend_geom(self)
    _prev_on_release_rs(self, _event)
    if was_resize or getattr(self, '_rs_preview_active', False):
        if getattr(self, '_rs_preview_active', False):
            _rs_after_cancel(self, '_rs_settle_id')
            real_cv = _rs_real_cv(self)
            tw, th = getattr(self, '_rs_target_size', None) or (
                real_cv.winfo_width(), real_cv.winfo_height())
            _rs_start_prewarm(self, tw, th)


App._on_release = _on_release_rs

_prev_toggle_max_rs = App._toggle_max


def _toggle_max_rs(self):
    if getattr(self, '_closing', False):
        return
    tw, th = None, None
    try:
        if self._maximized and self._geom:
            wh = str(self._geom).split('+')[0].split('x')
            tw, th = int(wh[0]), int(wh[1])
        else:
            tw, th = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
    except Exception:
        pass
    warm_target = bool(tw and th and _rs_is_warm_size(self, tw, th))
    if not warm_target:
        _rs_begin_preview(self)
    if tw and th:
        self._rs_target_size = (tw, th)
    _prev_toggle_max_rs(self)
    _rs_invalidate_prewarm(self)
    if warm_target:
        self._rs_preview_active = False
        _rs_after_cancel(self, '_rs_st_poll_id')
        # Configure 到达时会走 _rs_is_warm_size 快速通道立即精确绘制
        return
    if tw and th:
        _rs_request_stretch(self, tw, th)
        # 点击最大化瞬间立即针对目标尺寸启动后台预热，不必等 <Configure> 送达
        _rs_start_prewarm(self, tw, th)
    _rs_after(self, '_rs_settle_id', 25, lambda: _rs_settle_fire(self))


App._toggle_max = _toggle_max_rs


def _resize_frame_pending_rs(self):
    # 不再用时间窗阻塞正常重绘；过渡态由 _render_safe_rs 统一守卫
    return False


App._resize_frame_pending = _resize_frame_pending_rs
# 旧的每次 Configure 派生 8 线程做整屏 LANCZOS/阴影预热的接口停用（避免外部误调用引发 CPU 风暴）
App._schedule_resize_assets = lambda self, w, h: None

_prev_shutdown_rs = App._shutdown_perf


def _shutdown_rs(self):
    for attr in ('_rs_settle_id', '_rs_watch_id', '_geom_after_id', '_rs_stretch_id',
                 '_rs_st_poll_id'):
        _rs_after_cancel(self, attr)
    if getattr(self, '_rs_st_started', False):
        _rs_stop_stretcher(self)
    self._pend_geom = None
    self._rs_preview_active = False
    job = getattr(self, '_rs_job', None)
    if job is not None:
        job['cancelled'] = True
    q = getattr(self, '_rs_pw_q', None)
    if q is not None:
        self._rs_pw_q = None
        for _ in range(_RS_POOL_SIZE):
            try:
                q.put(None)
            except Exception:
                pass
    self._rs_preview_ph = None
    self._rs_src_pil = None
    return _prev_shutdown_rs(self)


App._shutdown_perf = _shutdown_rs


# --------------------------------------------------------------------------- 程序图标与最小化到系统托盘（后台运行）
# 1) 图标：overrideredirect 会重置窗口边框/图标，原实现只在 _build() 之前调用 iconbitmap，容易被覆盖；
#    在 _build() 后再通过 Win32 WM_SETICON 显式设置 ICON_BIG/ICON_SMALL，保证 Alt+Tab/任务管理器/窗口图标一致。
# 2) 最小化：无边框 WS_POPUP 窗口调用 SW_MINIMIZE 会被 Windows 缩成桌面右下角的悬浮标题条。
#    改为隐藏窗口并显示系统托盘图标（纯 Win32 Shell_NotifyIconW + 隐藏消息窗口），左键单击恢复，
#    右键菜单提供「显示窗口 / 退出」，同时拦截 Win+M / Win+D 等原生最小化，桌面不再残留悬浮条。
_TRAY_CB_MSG = 0x8000 + 77
_TRAY_CMD_SHOW = 1001
_TRAY_CMD_QUIT = 1002
_TRAY_CLASS_NAME = 'LightPressTrayMsgWnd'
_TRAY_WNDPROC_KEEP = []
_TRAY_API_CACHE = {}


def _tray_api():
    if sys.platform != 'win32':
        return None
    if _TRAY_API_CACHE:
        return _TRAY_API_CACHE
    from ctypes import wintypes as wt
    u = ctypes.windll.user32
    s = ctypes.windll.shell32
    k = ctypes.windll.kernel32
    vp, csz, cssz = ctypes.c_void_p, ctypes.c_size_t, ctypes.c_ssize_t

    class _Guid(ctypes.Structure):
        _fields_ = [('Data1', wt.DWORD), ('Data2', wt.WORD), ('Data3', wt.WORD), ('Data4', ctypes.c_ubyte * 8)]

    class _Nid(ctypes.Structure):
        _fields_ = [('cbSize', wt.DWORD), ('hWnd', vp), ('uID', wt.UINT),
                    ('uFlags', wt.UINT), ('uCallbackMessage', wt.UINT),
                    ('hIcon', wt.HICON), ('szTip', wt.WCHAR * 128),
                    ('dwState', wt.DWORD), ('dwStateMask', wt.DWORD),
                    ('szInfo', wt.WCHAR * 256), ('uTimeoutOrVersion', wt.UINT),
                    ('szInfoTitle', wt.WCHAR * 64), ('dwInfoFlags', wt.DWORD),
                    ('guidItem', _Guid), ('hBalloonIcon', wt.HICON)]

    class _Pt(ctypes.Structure):
        _fields_ = [('x', wt.LONG), ('y', wt.LONG)]

    class _Rc(ctypes.Structure):
        _fields_ = [('left', wt.LONG), ('top', wt.LONG), ('right', wt.LONG), ('bottom', wt.LONG)]

    class _Wp(ctypes.Structure):
        _fields_ = [('length', wt.DWORD), ('flags', wt.UINT), ('showCmd', wt.UINT),
                    ('ptMinPosition', _Pt), ('ptMaxPosition', _Pt), ('rcNormalPosition', _Rc)]

    class _ClsEx(ctypes.Structure):
        _fields_ = [('cbSize', wt.UINT), ('style', wt.UINT), ('lpfnWndProc', vp),
                    ('cbClsExtra', ctypes.c_int), ('cbWndExtra', ctypes.c_int),
                    ('hInstance', vp), ('hIcon', wt.HICON), ('hCursor', vp),
                    ('hbrBackground', vp), ('lpszMenuName', wt.LPCWSTR),
                    ('lpszClassName', wt.LPCWSTR), ('hIconSm', wt.HICON)]

    class _Msg(ctypes.Structure):
        _fields_ = [('hwnd', vp), ('message', wt.UINT), ('wParam', csz), ('lParam', cssz),
                    ('time', wt.DWORD), ('pt', _Pt), ('lPrivate', wt.DWORD)]

    u.LoadImageW.argtypes = [vp, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT]
    u.LoadImageW.restype = vp
    u.SendMessageW.argtypes = [vp, wt.UINT, csz, cssz]
    u.SendMessageW.restype = cssz
    u.GetAncestor.argtypes = [vp, wt.UINT]
    u.GetAncestor.restype = vp
    u.GetSystemMetrics.argtypes = [ctypes.c_int]
    u.GetSystemMetrics.restype = ctypes.c_int
    u.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
                                 ctypes.c_int, ctypes.c_int, vp, vp, vp, vp]
    u.CreateWindowExW.restype = vp
    u.DefWindowProcW.argtypes = [vp, wt.UINT, csz, cssz]
    u.DefWindowProcW.restype = cssz
    u.DestroyWindow.argtypes = [vp]
    u.DestroyWindow.restype = wt.BOOL
    u.RegisterClassExW.argtypes = [vp]
    u.RegisterClassExW.restype = wt.ATOM
    u.PeekMessageW.argtypes = [vp, vp, wt.UINT, wt.UINT, wt.UINT]
    u.PeekMessageW.restype = wt.BOOL
    u.TranslateMessage.argtypes = [vp]
    u.TranslateMessage.restype = wt.BOOL
    u.DispatchMessageW.argtypes = [vp]
    u.DispatchMessageW.restype = cssz
    u.PostMessageW.argtypes = [vp, wt.UINT, csz, cssz]
    u.PostMessageW.restype = wt.BOOL
    u.GetCursorPos.argtypes = [vp]
    u.GetCursorPos.restype = wt.BOOL
    u.SetForegroundWindow.argtypes = [vp]
    u.SetForegroundWindow.restype = wt.BOOL
    u.ShowWindow.argtypes = [vp, ctypes.c_int]
    u.ShowWindow.restype = wt.BOOL
    u.IsWindowVisible.argtypes = [vp]
    u.IsWindowVisible.restype = wt.BOOL
    u.IsIconic.argtypes = [vp]
    u.IsIconic.restype = wt.BOOL
    u.CreatePopupMenu.argtypes = []
    u.CreatePopupMenu.restype = vp
    u.AppendMenuW.argtypes = [vp, wt.UINT, csz, wt.LPCWSTR]
    u.AppendMenuW.restype = wt.BOOL
    u.TrackPopupMenu.argtypes = [vp, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, vp, vp]
    u.TrackPopupMenu.restype = ctypes.c_int
    u.DestroyMenu.argtypes = [vp]
    u.DestroyMenu.restype = wt.BOOL
    u.GetWindowPlacement.argtypes = [vp, vp]
    u.GetWindowPlacement.restype = wt.BOOL
    u.SetWindowPlacement.argtypes = [vp, vp]
    u.SetWindowPlacement.restype = wt.BOOL
    u.DestroyIcon.argtypes = [vp]
    u.DestroyIcon.restype = wt.BOOL
    s.Shell_NotifyIconW.argtypes = [wt.DWORD, vp]
    s.Shell_NotifyIconW.restype = wt.BOOL
    k.GetModuleHandleW.argtypes = [wt.LPCWSTR]
    k.GetModuleHandleW.restype = vp

    _TRAY_API_CACHE.update(u=u, s=s, k=k, Nid=_Nid, Pt=_Pt, Wp=_Wp, ClsEx=_ClsEx, Msg=_Msg,
                           WndProcType=ctypes.WINFUNCTYPE(cssz, vp, wt.UINT, csz, cssz))
    return _TRAY_API_CACHE


def _set_native_window_icon_win32(self):
    if sys.platform != 'win32':
        return
    api = _tray_api()
    u = api['u']
    ico = asset_path(os.path.join('lp', 'logo.ico'))
    if not ico or not os.path.isfile(ico):
        return
    hwnd = self._hwnd() or self.root.winfo_id()
    if not hwnd:
        return
    cx = u.GetSystemMetrics(11) or 32
    cy = u.GetSystemMetrics(12) or 32
    cx_s = u.GetSystemMetrics(49) or 16
    cy_s = u.GetSystemMetrics(50) or 16
    h_big = u.LoadImageW(None, ico, 1, cx, cy, 0x0010)
    h_small = u.LoadImageW(None, ico, 1, cx_s, cy_s, 0x0010)
    if not h_big and not h_small:
        return
    old_pair = getattr(self, '_win_hicon_cur', None)
    # 先让窗口切换到新句柄，再销毁旧句柄（WM_SETICON 不复制图标资源）
    u.SendMessageW(ctypes.c_void_p(hwnd), 0x0080, 1, h_big or 0)
    u.SendMessageW(ctypes.c_void_p(hwnd), 0x0080, 0, h_small or 0)
    self._win_hicon_cur = (h_big, h_small)
    if old_pair:
        for h in old_pair:
            if h and (h, h) != (h_big, h_small) and h not in (h_big, h_small):
                try:
                    u.DestroyIcon(ctypes.c_void_p(h))
                except Exception:
                    pass


_prev_apply_icon_tray = App._apply_window_icon


def _apply_window_icon_tray(self, win):
    _prev_apply_icon_tray(self, win)
    _set_native_window_icon_win32(self)


App._apply_window_icon = _apply_window_icon_tray

_prev_build_tray = App._build


def _build_tray_icon_guard(self):
    _prev_build_tray(self)
    # overrideredirect 之后再设一次窗口图标，避免被无边框样式重置
    self._apply_window_icon(self.root)
    try:
        self.root.bind('<Map>', lambda e: _tray_on_map(self, e), add='+')
        self.root.bind('<Destroy>', lambda e: _tray_on_root_destroy(self, e), add='+')
    except Exception:
        pass
    _rs_after(self, '_tray_guard_id', 250, lambda: _tray_iconic_guard(self))


App._build = _build_tray_icon_guard


def _tray_load_icon(u, px):
    ico = asset_path(os.path.join('lp', 'logo.ico'))
    if ico and os.path.isfile(ico):
        h = u.LoadImageW(None, ico, 1, px, px, 0x0010)
        if h:
            return h
    # 兜底：从可执行文件提取内嵌图标（onefile 下即程序自身图标）
    try:
        shell32 = ctypes.windll.shell32
        shell32.ExtractIconW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint]
        shell32.ExtractIconW.restype = ctypes.c_void_p
        h = shell32.ExtractIconW(None, os.path.abspath(sys.executable), 0)
        if h and h != 1:
            return h
    except Exception:
        pass
    return None


def _tray_ensure_msg_window(self):
    u = _tray_api()['u']
    hwnd_msg = getattr(self, '_tray_hwnd', None)
    if hwnd_msg:
        return hwnd_msg
    api = _tray_api()
    app_ref = self

    def _wnd_proc(hwnd, msg, wparam, lparam):
        try:
            if msg == _TRAY_CB_MSG:
                evs = getattr(app_ref, '_tray_events', None)
                if evs is not None:
                    evs.append(int(lparam) & 0xFFFF)
                return 0
        except Exception:
            pass
        return u.DefWindowProcW(hwnd, msg, wparam, lparam)

    cb = api['WndProcType'](_wnd_proc)
    _TRAY_WNDPROC_KEEP.append(cb)
    self._tray_cb_ref = cb
    hinst = api['k'].GetModuleHandleW(None)
    # 若类未注册则注册（重复注册返回 0 不影响，随后 CreateWindowExW 会按类名找到已注册类）
    wc = api['ClsEx']()
    wc.cbSize = ctypes.sizeof(api['ClsEx'])
    wc.lpfnWndProc = ctypes.cast(cb, ctypes.c_void_p).value
    wc.hInstance = hinst
    wc.lpszClassName = _TRAY_CLASS_NAME
    u.RegisterClassExW(ctypes.byref(wc))
    # HWND_MESSAGE = -3（消息专用窗口，永不显示、不占桌面也不进任务栏）
    hwnd_msg = u.CreateWindowExW(0, _TRAY_CLASS_NAME, 'LightPressTrayMsg', 0, 0, 0, 0, 0,
                                 ctypes.c_void_p(-3 & 0xFFFFFFFFFFFFFFFF).value,
                                 None, hinst, None)
    if not hwnd_msg:
        # 部分环境下消息专用窗口父句柄受限，退化为普通未显示窗口（不调用 ShowWindow 永不可见）
        hwnd_msg = u.CreateWindowExW(0, _TRAY_CLASS_NAME, 'LightPressTrayMsg', 0, 0, 0, 0, 0,
                                     None, None, hinst, None)
    self._tray_hwnd = hwnd_msg
    self._tray_events = []
    return hwnd_msg


def _tray_add_icon(self):
    api = _tray_api()
    u, s = api['u'], api['s']
    hwnd_msg = _tray_ensure_msg_window(self)
    hwnd_main = self._hwnd() or self.root.winfo_id()
    if not hwnd_msg or not hwnd_main:
        return False
    hicon = _tray_load_icon(u, 32)
    if not hicon:
        return False
    for cb_size in (ctypes.sizeof(api['Nid']), 976, 956, 504):
        nid = api['Nid']()
        nid.cbSize = cb_size
        nid.hWnd = hwnd_msg
        nid.uID = 1
        nid.uFlags = 0x1 | 0x2 | 0x4  # NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = _TRAY_CB_MSG
        nid.hIcon = hicon
        nid.szTip = '轻压 LightPress'
        if s.Shell_NotifyIconW(0, ctypes.byref(nid)):  # NIM_ADD
            self._tray_cb_size = cb_size
            self._tray_hicon = hicon
            self._tray_added = True
            return True
    try:
        u.DestroyIcon(hicon)
    except Exception:
        pass
    return False


def _tray_remove_icon(self):
    api = _tray_api() if sys.platform == 'win32' else None
    if api is not None:
        u, s = api['u'], api['s']
        if getattr(self, '_tray_added', False):
            hwnd_msg = getattr(self, '_tray_hwnd', None)
            for cb_size in (getattr(self, '_tray_cb_size', None), ctypes.sizeof(api['Nid'])):
                if not cb_size:
                    continue
                try:
                    nid = api['Nid']()
                    nid.cbSize = cb_size
                    nid.hWnd = hwnd_msg
                    nid.uID = 1
                    if s.Shell_NotifyIconW(2, ctypes.byref(nid)):  # NIM_DELETE
                        break
                except Exception:
                    pass
        self._tray_added = False
        h = getattr(self, '_tray_hicon', None)
        self._tray_hicon = None
        if h:
            try:
                u.DestroyIcon(h)
            except Exception:
                pass
    self._tray_active = False


def _tray_hide_to_background(self):
    if getattr(self, '_closing', False) or sys.platform != 'win32':
        # 非 Windows 平台回退到常规最小化
        try:
            self.root.iconify()
        except Exception:
            pass
        return
    if getattr(self, '_tray_active', False):
        return
    hwnd = self._hwnd() or self.root.winfo_id()
    if not hwnd:
        return
    u = _tray_api()['u']
    is_vis = bool(u.IsWindowVisible(ctypes.c_void_p(hwnd)))
    is_ic = bool(u.IsIconic(ctypes.c_void_p(hwnd)))
    if not is_vis and not is_ic:
        # 已被业务逻辑主动隐藏（例如进度页“后台”迷你窗），不额外塞托盘图标
        return
    # 先保存窗口恢复所需的尺寸/最大化状态
    self._tray_prev_geom = self.root.geometry()
    self._tray_prev_max = bool(self._maximized)
    # 若原本就是原生最小化状态（Win+M 等触发），从 GetWindowPlacement 的 rcNormalPosition 取正常尺寸
    if is_ic:
        try:
            wpi = _tray_api()['Wp']()
            wpi.length = ctypes.sizeof(wpi)
            if u.GetWindowPlacement(ctypes.c_void_p(hwnd), ctypes.byref(wpi)):
                rc = wpi.rcNormalPosition
                wn, hn = rc.right - rc.left, rc.bottom - rc.top
                if wn >= 400 and hn >= 300:
                    self._tray_prev_geom = '%dx%d+%d+%d' % (wn, hn, rc.left, rc.top)
        except Exception:
            pass
    if not _tray_add_icon(self):
        # 极端情况下托盘图标创建失败：回退普通最小化，保证用户总能找回窗口
        try:
            u.ShowWindow(ctypes.c_void_p(hwnd), 6)
        except Exception:
            pass
        return
    # 使用 Tk 原生 withdraw 进入隐藏（withdrawn）状态：既不进任务栏，也不留桌面右下角悬浮条；
    # 恢复时统一走 root.deiconify() 清回正常状态，避免 Win32 样式位与 Tcl 状态不同步。
    self.root.withdraw()
    self._tray_active = True
    self._dirty_flag = False
    _rs_after(self, '_tray_poll_id', 60, lambda: _tray_poll_loop(self))


def _tray_restore(self):
    if getattr(self, '_closing', False):
        return
    was_tray = bool(getattr(self, '_tray_active', False)) or bool(getattr(self, '_tray_added', False))
    self._tray_remove_icon()
    self._tray_active = False
    _rs_after_cancel(self, '_tray_poll_id')
    if sys.platform == 'win32':
        hwnd = self._hwnd() or self.root.winfo_id()
        u = _tray_api()['u']
        try:
            if hwnd and u.IsIconic(ctypes.c_void_p(hwnd)):
                u.ShowWindow(ctypes.c_void_p(hwnd), 9)
        except Exception:
            pass
    if not was_tray and sys.platform == 'win32':
        try:
            if not _tray_api()['u'].IsIconic(ctypes.c_void_p(hwnd)):
                return
        except Exception:
            pass
    try:
        self._rs_preview_active = False
        self.root.deiconify()
        prev_geom = getattr(self, '_tray_prev_geom', None)
        prev_max = bool(getattr(self, '_tray_prev_max', False))
        if prev_max:
            sw = self.root.winfo_screenwidth()
            sh = self.root.winfo_screenheight()
            self.root.geometry('%dx%d+0+0' % (sw, sh))
            self._maximized = True
        elif prev_geom:
            self.root.geometry(prev_geom)
            self._maximized = False
        self.root.lift()
        self.root.focus_force()
        if sys.platform == 'win32':
            hwnd = self._hwnd() or self.root.winfo_id()
            _tray_api()['u'].SetForegroundWindow(ctypes.c_void_p(hwnd))
        self._dirty_flag = False
        self._render_safe()
    except Exception:
        pass


def _tray_menu(self):
    api = _tray_api()
    u = api['u']
    hwnd_msg = getattr(self, '_tray_hwnd', None) or self._hwnd()
    menu = u.CreatePopupMenu()
    if not menu:
        self._tray_restore()
        return
    try:
        u.AppendMenuW(menu, 0, _TRAY_CMD_SHOW, '显示窗口')
        u.AppendMenuW(menu, 0, _TRAY_CMD_QUIT, '退出')
        pt = api['Pt']()
        u.GetCursorPos(ctypes.byref(pt))
        u.SetForegroundWindow(ctypes.c_void_p(hwnd_msg))
        # TPM_RETURNCMD(0x0100) | TPM_RIGHTBUTTON(0x0002) | TPM_BOTTOMALIGN(0x0020)
        cmd = u.TrackPopupMenu(menu, 0x0100 | 0x0002 | 0x0020, pt.x, pt.y, 0,
                               ctypes.c_void_p(hwnd_msg), None)
        u.PostMessageW(ctypes.c_void_p(hwnd_msg), 0, 0, 0)
    finally:
        u.DestroyMenu(ctypes.c_void_p(menu))
    if cmd == _TRAY_CMD_SHOW:
        self._tray_restore()
    elif cmd == _TRAY_CMD_QUIT:
        self._tray_restore()
        try:
            self._close_app()
        except Exception:
            pass


def _tray_poll_loop(self):
    self._tray_poll_id = None
    if getattr(self, '_closing', False) or not getattr(self, '_tray_active', False):
        return
    hwnd_main = self._hwnd() or self.root.winfo_id()
    u = _tray_api()['u']
    if hwnd_main and u.IsWindowVisible(ctypes.c_void_p(hwnd_main)) and not u.IsIconic(ctypes.c_void_p(hwnd_main)):
        # 外部调用了 deiconify/恢复窗口：自动撤掉托盘图标，保持一致
        _tray_remove_icon(self)
        return
    hwnd_msg = getattr(self, '_tray_hwnd', None)
    if hwnd_msg:
        msg = _tray_api()['Msg']()
        while u.PeekMessageW(ctypes.byref(msg), ctypes.c_void_p(hwnd_msg), 0, 0, 1):
            u.TranslateMessage(ctypes.byref(msg))
            u.DispatchMessageW(ctypes.byref(msg))
    evs = getattr(self, '_tray_events', None) or []
    batch, self._tray_events = evs[:], []
    for code in batch:
        if code in (0x0202, 0x0203):   # WM_LBUTTONUP / WM_LBUTTONDBLCLK
            self._tray_restore()
            return
        elif code in (0x0205, 0x007B):  # WM_RBUTTONUP / WM_CONTEXTMENU
            _tray_menu(self)
            if not getattr(self, '_tray_active', False):
                return
    if getattr(self, '_tray_active', False) and not getattr(self, '_closing', False):
        _rs_after(self, '_tray_poll_id', 60, lambda: _tray_poll_loop(self))


def _tray_on_map(self, ev):
    if getattr(self, '_tray_active', False) and sys.platform == 'win32':
        hwnd = self._hwnd()
        u = _tray_api()['u']
        if hwnd and u.IsWindowVisible(ctypes.c_void_p(hwnd)) and not u.IsIconic(ctypes.c_void_p(hwnd)):
            _tray_remove_icon(self)
            _rs_after_cancel(self, '_tray_poll_id')


def _tray_iconic_guard(self):
    self._tray_guard_id = None
    if getattr(self, '_closing', False):
        return
    if sys.platform == 'win32' and not getattr(self, '_tray_active', False) \
            and not getattr(self, '_hold_initial_paint', False) \
            and not getattr(self, '_in_init', False):
        hwnd = self._hwnd()
        if hwnd and _tray_api()['u'].IsIconic(ctypes.c_void_p(hwnd)):
            # Win+M / Win+D / 显示桌面触发的原生最小化：也转为隐藏到托盘，不在桌面右下角留条
            self._minimize_to_tray()
    _rs_after(self, '_tray_guard_id', 250, lambda: _tray_iconic_guard(self))


def _tray_cleanup_all(self):
    for attr in ('_tray_poll_id', '_tray_guard_id'):
        _rs_after_cancel(self, attr)
    try:
        _tray_remove_icon(self)
    except Exception:
        pass
    if sys.platform == 'win32':
        try:
            hwnd_msg = getattr(self, '_tray_hwnd', None)
            if hwnd_msg:
                _tray_api()['u'].DestroyWindow(ctypes.c_void_p(hwnd_msg))
                self._tray_hwnd = None
        except Exception:
            pass
    cb = getattr(self, '_tray_cb_ref', None)
    if cb is not None and cb in _TRAY_WNDPROC_KEEP:
        try:
            _TRAY_WNDPROC_KEEP.remove(cb)
        except Exception:
            pass
    self._tray_cb_ref = None


def _tray_on_root_destroy(self, ev):
    if ev is not None and getattr(ev, 'widget', None) is not self.root:
        return
    try:
        _tray_cleanup_all(self)
    except Exception:
        pass
    # 窗口销毁后清理窗口图标 HICON（托盘图标已在 _tray_remove_icon 中销毁）
    if sys.platform == 'win32':
        for h in (getattr(self, '_win_hicon_cur', None) or ()):
            if h:
                try:
                    _tray_api()['u'].DestroyIcon(ctypes.c_void_p(h))
                except Exception:
                    pass
        self._win_hicon_cur = None


App._minimize_to_tray = _tray_hide_to_background
App._tray_restore = _tray_restore
App._tray_remove_icon = _tray_remove_icon
App._minimize = _tray_hide_to_background

_prev_shutdown_tray = App._shutdown_perf


def _shutdown_tray(self):
    _tray_cleanup_all(self)
    return _prev_shutdown_tray(self)


App._shutdown_perf = _shutdown_tray


# --------------------------------------------------------------------------- 右下角广告小弹窗
# 规则：
#  1. 启动 3 分钟（180000ms）后在屏幕右下角弹出一次，每次运行最多弹一次；
#  2. 用户点右上角「×」关闭一次后，本次运行不再弹出第二次；点击广告图片或文字跳转链接后同样关闭不再弹；
#  3. 根据国家代码选择素材：CN（中国大陆）用国内广告点，其它国家用国际广告点；
#  4. 素材与链接随程序内置在 assets/ads/ 中（不依赖桌面外部文件夹）；软件退出时定时器与弹窗一并清理。
_AD_DELAY_MS = 180000
_AD_MANIFEST_CACHE = None


def _detect_country_code():
    """检测电脑所处国家（两位 ISO 3166 国家码，如 CN / US / SG），纯本地系统接口，不联网查询。"""
    import ctypes
    from ctypes import wintypes as wt
    override = os.environ.get('LIGHTPRESS_AD_COUNTRY')
    if override and override.strip():
        return override.strip().upper()[:2]
    try:
        k32 = ctypes.windll.kernel32
        # 方式 1：Windows 区域设置的“国家或地区”（GetUserGeoID + GEO_ISO2）
        k32.GetUserGeoID.argtypes = []
        k32.GetUserGeoID.restype = ctypes.c_long
        geoid = k32.GetUserGeoID()
        if geoid is not None and int(geoid) >= 0:
            k32.GetGeoInfoW.argtypes = [ctypes.c_long, wt.DWORD, wt.LPWSTR, ctypes.c_int, wt.WORD, wt.DWORD]
            k32.GetGeoInfoW.restype = ctypes.c_int
            buf = ctypes.create_unicode_buffer(16)
            n = k32.GetGeoInfoW(int(geoid), 0x0004, buf, 16, 0, 0)  # GEO_ISO2 = 0x0004
            if n and buf.value and len(buf.value.strip()) == 2:
                return buf.value.strip().upper()
        # 方式 2：用户默认区域国家 ISO3166 代码（LOCALE_USER_DEFAULT + LOCALE_SISO3166CTRYNAME）
        k32.GetLocaleInfoW.argtypes = [wt.DWORD, wt.DWORD, wt.LPWSTR, ctypes.c_int]
        k32.GetLocaleInfoW.restype = ctypes.c_int
        buf2 = ctypes.create_unicode_buffer(16)
        n2 = k32.GetLocaleInfoW(0x0400, 0x005A, buf2, 16)
        if n2 and buf2.value and len(buf2.value.strip()) == 2:
            return buf2.value.strip().upper()
        # 方式 3：默认 Locale 名称（如 zh-CN / en-US）后缀
        k32.GetUserDefaultLocaleName.argtypes = [wt.LPWSTR, ctypes.c_int]
        k32.GetUserDefaultLocaleName.restype = ctypes.c_int
        buf3 = ctypes.create_unicode_buffer(85)
        if k32.GetUserDefaultLocaleName(buf3, 85):
            loc = buf3.value.strip()
            if '-' in loc:
                tail = loc.rsplit('-', 1)[1]
                if len(tail) == 2 and tail.isalpha():
                    return tail.upper()
    except Exception:
        pass
    return 'CN'


def _ad_load_manifest():
    global _AD_MANIFEST_CACHE
    if _AD_MANIFEST_CACHE is not None:
        return _AD_MANIFEST_CACHE
    mpath = asset_path(os.path.join('ads', 'ads_manifest.json'))
    if not mpath:
        _AD_MANIFEST_CACHE = ({}, None)
        return _AD_MANIFEST_CACHE
    try:
        import json as _json
        with open(mpath, 'r', encoding='utf-8') as f:
            data = _json.load(f)
        ad_dir = os.path.dirname(mpath)
        _AD_MANIFEST_CACHE = (data if isinstance(data, dict) else {}, ad_dir)
    except Exception:
        _AD_MANIFEST_CACHE = ({}, None)
    return _AD_MANIFEST_CACHE


def _ad_cancel_timer(self):
    aid = getattr(self, '_ad_after_id', None)
    if aid is not None:
        try:
            self.root.after_cancel(aid)
        except Exception:
            pass
        self._ad_after_id = None


def _ad_schedule(self, delay_ms=None):
    _ad_cancel_timer(self)
    if getattr(self, '_closing', False) or getattr(self, '_ad_closed', False) \
            or getattr(self, '_ad_shown', False) or self.settings.get('ad_disabled'):
        return
    if delay_ms is None:
        env_ms = os.environ.get('LIGHTPRESS_AD_DELAY_MS')
        try:
            delay_ms = int(env_ms) if env_ms is not None else _AD_DELAY_MS
        except Exception:
            delay_ms = _AD_DELAY_MS
    delay_ms = max(0, int(delay_ms))
    self._ad_delay_ms_used = delay_ms
    self._ad_scheduled_at = time.time()
    try:
        self._ad_after_id = self.root.after(delay_ms, self._ad_timer_fire)
    except Exception:
        self._ad_after_id = None


def _ad_timer_fire(self):
    self._ad_after_id = None
    if getattr(self, '_closing', False) or getattr(self, '_ad_closed', False) \
            or getattr(self, '_ad_shown', False) or self.settings.get('ad_disabled'):
        return
    self._ad_shown = True
    try:
        self._ad_show_popup()
    except Exception:
        # 广告素材缺失或显示异常不影响主程序任何功能
        self._ad_win = None


def _ad_close_popup(self, open_url=None):
    """关闭广告弹窗并永久标记不再弹出（本次运行 + 以后每次打开程序都不再弹）；
    可选在后台线程打开推广链接。"""
    _ad_cancel_timer(self)
    win = getattr(self, '_ad_win', None)
    self._ad_win = None
    if win is not None:
        try:
            win.destroy()
        except Exception:
            pass
    self._ad_photo = None
    self._ad_closed = True
    self.settings['ad_disabled'] = True
    try:
        save_settings(self.settings)
    except Exception:
        pass
    if open_url:
        url = str(open_url)

        def _job(u=url):
            try:
                _open_external_url(u)
            except Exception:
                pass
        threading.Thread(target=_job, daemon=True, name='lightpress-ad-open').start()


def _ad_show_popup(self):
    if getattr(self, '_closing', False) or getattr(self, '_ad_closed', False) or self.settings.get('ad_disabled'):
        return
    if getattr(self, '_ad_win', None) is not None:
        try:
            if self._ad_win.winfo_exists():
                return
        except Exception:
            pass
        self._ad_win = None

    manifest, ad_dir = _ad_load_manifest()
    country = _detect_country_code()
    is_cn = (country == 'CN')
    group_key = 'domestic' if is_cn else 'intl'
    items = manifest.get(group_key) or []
    if not items or not ad_dir:
        return

    import random as _rnd
    # 随机抽取素材，并避开最近展示过的素材（持久化到配置，跨启动也不连续重复）
    _recent = list(self.settings.get('_ad_recent_imgs') or [])
    _pool = [it for it in items if it.get('image') not in _recent] or items
    entry = _rnd.choice(_pool)
    if entry.get('image'):
        self.settings['_ad_recent_imgs'] = (_recent + [entry['image']])[-3:]
        try:
            save_settings(self.settings)
        except Exception:
            pass
    img_rel = entry.get('image')
    url = entry.get('url')
    if not img_rel or not url:
        return
    img_path = os.path.join(ad_dir, img_rel)
    if not os.path.isfile(img_path):
        return

    im = Image.open(img_path).convert('RGB')
    img_w = 440
    img_h = max(1, int(round(im.height * img_w / float(im.width))))
    ph = ImageTk.PhotoImage(im.resize((img_w, img_h), Image.LANCZOS))
    self._ad_photo = ph

    win = tk.Toplevel(self.root)
    win.overrideredirect(True)
    win.configure(bg='#cfd6df')
    try:
        win.attributes('-topmost', True)
    except Exception:
        pass

    body = tk.Frame(win, bg='#ffffff')
    body.pack(fill='both', expand=True, padx=1, pady=1)

    def on_ad_click(_e=None):
        _ad_close_popup(self, open_url=url)

    def on_close_ad(_e=None):
        _ad_close_popup(self, open_url=None)

    # 顶部标题栏（左侧文字也可点击跳转，仅右侧「×」为关闭）
    bar = tk.Frame(body, bg='#f4f6f9', height=32)
    bar.pack(fill='x', side='top')
    bar.pack_propagate(False)

    title_text = entry.get('title') or ('广告 · 精选活动' if is_cn else 'Sponsored · Featured Offers')
    cta_text = entry.get('cta') or ('查看活动详情' if is_cn else 'View offers & details')
    title_lbl = tk.Label(bar, text=title_text,
                         font=(FONT_FAMILY, 9), bg='#f4f6f9', fg='#374151', cursor='hand2')
    title_lbl.pack(side='left', padx=10)
    title_lbl.bind('<Button-1>', on_ad_click)
    title_lbl.bind('<Enter>', lambda e: (title_lbl.configure(fg='#2563eb', bg='#e8eefb'), bar.configure(bg='#e8eefb')))
    title_lbl.bind('<Leave>', lambda e: (title_lbl.configure(fg='#374151', bg='#f4f6f9'), bar.configure(bg='#f4f6f9')))

    close_lbl = tk.Label(bar, text='×', font=('Segoe UI', 14, 'bold'),
                         bg='#f4f6f9', fg='#4b5563', cursor='hand2', width=4)
    close_lbl.pack(side='right', fill='y')
    close_lbl.bind('<Button-1>', on_close_ad)
    close_lbl.bind('<Enter>', lambda e: close_lbl.configure(bg='#fee2e2', fg='#dc2626'))
    close_lbl.bind('<Leave>', lambda e: close_lbl.configure(bg='#f4f6f9', fg='#4b5563'))

    # 图片区（点击跳转）
    img_lbl = tk.Label(body, image=ph, bg='#ffffff', cursor='hand2', bd=0, highlightthickness=0)
    img_lbl.pack(padx=0, pady=0)
    img_lbl.bind('<Button-1>', on_ad_click)

    # 底部文字链接栏（点击跳转）
    foot = tk.Frame(body, bg='#ffffff', height=34)
    foot.pack(fill='x', side='bottom')
    foot.pack_propagate(False)
    foot.bind('<Button-1>', on_ad_click)

    link_lbl = tk.Label(foot,
                        text=(cta_text + ' →'),
                        font=(FONT_FAMILY, 9, 'bold'), bg='#ffffff', fg='#2563eb', cursor='hand2')
    link_lbl.pack(side='left', padx=12)
    link_lbl.bind('<Button-1>', on_ad_click)
    link_lbl.bind('<Enter>', lambda e: (link_lbl.configure(font=(FONT_FAMILY, 9, 'bold underline')),
                                       foot.configure(bg='#f0f6ff'), link_lbl.configure(bg='#f0f6ff')))
    link_lbl.bind('<Leave>', lambda e: (link_lbl.configure(font=(FONT_FAMILY, 9, 'bold')),
                                       foot.configure(bg='#ffffff'), link_lbl.configure(bg='#ffffff')))

    win_w = img_w + 2
    win_h = 32 + img_h + 34 + 2

    # 定位到屏幕工作区右下角（SPI_GETWORKAREA 自动避开左侧或底部任务栏）
    work_l, work_t, work_r, work_b = 0, 0, win.winfo_screenwidth(), win.winfo_screenheight() - 48
    if sys.platform == 'win32':
        try:
            import ctypes
            from ctypes import wintypes as wt
            r = wt.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0):  # SPI_GETWORKAREA
                work_l, work_t, work_r, work_b = r.left, r.top, r.right, r.bottom
        except Exception:
            pass
    pos_x = max(work_l, work_r - win_w - 16)
    pos_y = max(work_t, work_b - win_h - 16)
    win.geometry('%dx%d+%d+%d' % (win_w, win_h, pos_x, pos_y))
    try:
        win.deiconify()
        win.lift()
    except Exception:
        pass
    self._ad_win = win
    self._ad_current = {'country': country, 'group': group_key, 'image': img_rel, 'url': url,
                        'w': win_w, 'h': win_h, 'x': pos_x, 'y': pos_y}


App._ad_schedule = _ad_schedule
App._ad_timer_fire = _ad_timer_fire
App._ad_show_popup = _ad_show_popup
App._ad_close_popup = _ad_close_popup


def _ad_cleanup_on_exit(self):
    _ad_cancel_timer(self)
    win = getattr(self, '_ad_win', None)
    self._ad_win = None
    if win is not None:
        try:
            win.destroy()
        except Exception:
            pass
    self._ad_photo = None


_prev_init_for_ad = App.__init__
_prev_shutdown_for_ad = App._shutdown_perf


def _init_with_ad(self, *a, **kw):
    self._ad_closed = False
    self._ad_shown = False
    self._ad_win = None
    self._ad_photo = None
    self._ad_after_id = None
    _prev_init_for_ad(self, *a, **kw)
    # 若用户历史上已经关过一次广告，跨启动直接不再排定时器
    if self.settings.get('ad_disabled'):
        self._ad_closed = True
    else:
        self._ad_schedule()


def _shutdown_with_ad(self):
    try:
        _ad_cleanup_on_exit(self)
    except Exception:
        pass
    return _prev_shutdown_for_ad(self)


App.__init__ = _init_with_ad
App._shutdown_perf = _shutdown_with_ad


# --------------------------------------------------------------------------- 入口
def main():
    argv = sys.argv[1:]
    if '--sysarchive-worker' in argv:
        return _sysarchive_worker_main()
    if '--selftest' in argv:
        return selftest()
    if '--shell-extract' in argv:
        import shell_integration
        rc = shell_integration.run_shell_extract(globals(), argv)
        try:
            close_pool = globals().get('_sa_pool_close_all')
            if close_pool:
                close_pool()
        except Exception:
            pass
        return rc
    if sys.platform == 'win32':
        # 高分屏按物理像素绘制，避免系统整体放大导致文字发虚
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass
    root = tk.Tk()
    app = App(root)
    # 先把窗口映射到真实几何尺寸（期间不绘制中间尺寸画面），再一次性并行预热当前页素材并首绘
    app._hold_initial_paint = True
    root.update()
    app._hold_initial_paint = False
    w, h = app.cv.winfo_width(), app.cv.winfo_height()
    app._kick_prewarm(w, h, sync_current=True)
    app._dirty_flag = False
    app._render_safe()
    root.update_idletasks()

    def _after_shown():
        if getattr(app, '_closing', False):
            return
        job = getattr(app, '_post_bg_prewarm', None)
        if job is not None:
            app._post_bg_prewarm = None
            job()
        app._gpu_info()  # 后台预取 GPU 信息，进入“关于”页无需现场跑子进程

    root.after(40, _after_shown)
    for i, a in enumerate(argv):
        if a == '--add' and i + 1 < len(argv):
            app.add_items([argv[i + 1]])
        elif a == '--extract' and i + 1 < len(argv):
            app.open_archive(argv[i + 1])
    if sys.platform == 'win32' and app.settings.get('context_menu'):
        def _sync_shell_menu():
            try:
                import shell_integration
                shell_integration.sync_startup(app.settings)
            except Exception:
                pass
        threading.Thread(target=_sync_shell_menu, daemon=True, name='lp-shell-startup-sync').start()
    root.mainloop()
    return 0


if __name__ == '__main__':
    sys.exit(main())
