#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the native Windows Explorer context menu DLL (lp_shell_ext.dll).

Only built on Windows. Uses MinGW g++ (or g++ on PATH) with static libgcc/libstdc++
and stripped symbols so no toolchain/user paths leak into the binary.
"""
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, 'shell_ext', 'lp_shell_ext.cpp')
OUT_DIR = os.path.join(ROOT, 'shell_ext', 'build')
OUT_DLL = os.path.join(OUT_DIR, 'lp_shell_ext.dll')
ICON = os.path.join(ROOT, 'gui', 'assets', 'lp', 'logo.ico')


def _find_tool(name):
    p = shutil.which(name)
    if p:
        return p
    for cand in (os.path.join('C:/mingw64/bin', name), os.path.join('C:/msys64/mingw64/bin', name)):
        if os.path.isfile(cand):
            return cand
    raise SystemExit('Required MinGW tool not found: %s' % name)


def main():
    if sys.platform != 'win32':
        print('shell_ext is Windows-only; skipping.')
        return 0
    os.makedirs(OUT_DIR, exist_ok=True)
    gxx = _find_tool('g++.exe')
    windres = _find_tool('windres.exe')
    objdump = _find_tool('objdump.exe')

    rc_path = os.path.join(OUT_DIR, 'lp_shell_ext.rc')
    icon_esc = ICON.replace('\\', '/')
    rc_text = (
        '1 ICON "%s"\n'
        '1 VERSIONINFO\n'
        'FILEVERSION 1,9,0,0\n'
        'PRODUCTVERSION 1,9,0,0\n'
        'FILEFLAGSMASK 0x3fL\n'
        'FILEFLAGS 0x0L\n'
        'FILEOS 0x40004L\n'
        'FILETYPE 0x2L\n'
        'FILESUBTYPE 0x0L\n'
        'BEGIN\n'
        '  BLOCK "StringFileInfo"\n'
        '  BEGIN\n'
        '    BLOCK "080404b0"\n'
        '    BEGIN\n'
        '      VALUE "CompanyName", "LightPress"\n'
        '      VALUE "FileDescription", "LightPress Explorer Context Menu Extension"\n'
        '      VALUE "FileVersion", "1.9.0"\n'
        '      VALUE "InternalName", "lp_shell_ext.dll"\n'
        '      VALUE "LegalCopyright", "Copyright (C) LightPress"\n'
        '      VALUE "OriginalFilename", "lp_shell_ext.dll"\n'
        '      VALUE "ProductName", "LightPress"\n'
        '      VALUE "ProductVersion", "1.9.0"\n'
        '    END\n'
        '  END\n'
        '  BLOCK "VarFileInfo"\n'
        '  BEGIN\n'
        '    VALUE "Translation", 0x804, 1200\n'
        '  END\n'
        'END\n'
    ) % icon_esc
    with open(rc_path, 'w', encoding='utf-8') as f:
        f.write(rc_text)

    res_o = os.path.join(OUT_DIR, 'lp_shell_ext_res.o')
    subprocess.run([windres, '-O', 'coff', '-c', '65001', rc_path, '-o', res_o], check=True)

    def_path = os.path.join(OUT_DIR, 'lp_shell_ext.def')
    with open(def_path, 'w', encoding='ascii') as f:
        f.write('LIBRARY lp_shell_ext\nEXPORTS\n'
                '    DllGetClassObject\n'
                '    DllCanUnloadNow\n'
                '    DllRegisterServer\n'
                '    DllUnregisterServer\n')

    cmd = [
        gxx, '-std=c++17', '-O2', '-shared',
        '-fno-exceptions', '-fno-rtti', '-nostdlib++',
        '-static-libgcc',
        '-Wl,--subsystem,windows', '-Wl,--build-id=none', '-s',
        SRC, res_o, def_path, '-o', OUT_DLL,
        '-lole32', '-luuid', '-lshell32', '-lshlwapi', '-luser32', '-lgdi32', '-ladvapi32', '-lmsvcrt',
    ]
    subprocess.run(cmd, check=True)

    # Verify exports and DLL imports (must only depend on Windows system DLLs).
    p = subprocess.run([objdump, '-p', OUT_DLL], capture_output=True, text=True, errors='replace', check=True)
    imp_dlls = []
    for line in p.stdout.splitlines():
        s = line.strip()
        if s.startswith('DLL Name:'):
            imp_dlls.append(s.split(':', 1)[1].strip().lower())
    bad = [d for d in imp_dlls if not d.startswith(('kernel32', 'user32', 'gdi32', 'advapi32', 'shell32', 'ole32', 'shlwapi', 'ntdll', 'msvcrt', 'ucrtbase'))]
    assert not bad, 'Unexpected non-system DLL imports: %s' % bad
    raw = open(OUT_DLL, 'rb').read()
    for sym in (b'DllGetClassObject', b'DllCanUnloadNow', b'DllRegisterServer', b'DllUnregisterServer'):
        assert sym in raw, 'Missing export %r' % sym

    print('Built %s (%d bytes)' % (OUT_DLL, os.path.getsize(OUT_DLL)))
    print('Imported DLLs:', sorted(set(imp_dlls)))

    # Also build the native C drag-and-drop hook DLL (into build/ for OneDir packaging).
    gcc = _find_tool('gcc.exe')
    drop_src = os.path.join(ROOT, 'shell_ext', 'lp_drop_hook.c')
    drop_out = os.path.join(ROOT, 'build', 'lp_drop_hook.dll')
    os.makedirs(os.path.dirname(drop_out), exist_ok=True)
    subprocess.run([
        gcc, '-O2', '-shared', '-Wl,--subsystem,windows', '-Wl,--build-id=none', '-s',
        '-o', drop_out, drop_src, '-lshell32', '-luser32', '-lkernel32',
    ], check=True)
    p2 = subprocess.run([objdump, '-p', drop_out], capture_output=True, text=True, errors='replace', check=True)
    drop_imps = [ln.split(':', 1)[1].strip().lower() for ln in p2.stdout.splitlines() if ln.strip().startswith('DLL Name:')]
    allowed_sys = ('kernel32', 'user32', 'gdi32', 'advapi32', 'shell32', 'ole32', 'shlwapi', 'ntdll', 'msvcrt', 'ucrtbase')
    assert all(d.startswith(allowed_sys) for d in drop_imps), 'Drop DLL non-system imports: %s' % drop_imps
    print('Built %s (%d bytes), imports=%s' % (drop_out, os.path.getsize(drop_out), sorted(set(drop_imps))))
    return 0


if __name__ == '__main__':
    sys.exit(main())
