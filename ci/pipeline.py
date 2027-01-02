#!/usr/bin/env python3
"""Cross-platform CI pipeline driver (used by GitHub Actions on Linux, macOS and Windows).

Roles:
  --role build        (on Linux / macOS): build native engine, run regressions, verify Windows-produced
                      archives, package GUI, black-box selftest/ZIP/7z test on packaged GUI, emit artifacts.
  --role verify_win   (on Windows): unpack POSIX-produced interop archives and verify them with the
                      Windows 1.8 reference engine.
"""
import argparse
import glob
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import time
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(ROOT)

REPORT = {}


def step(name, cmd, env=None, timeout=900):
    print(f'\n================ STEP: {name} ================', flush=True)
    print('$', ' '.join(str(c) for c in cmd), flush=True)
    t0 = time.time()
    p = subprocess.run([str(c) for c in cmd], env=env, capture_output=True, text=True,
                       encoding='utf-8', errors='replace', timeout=timeout)
    dt = time.time() - t0
    out = (p.stdout or '') + ('\n--- STDERR ---\n' + p.stderr if p.stderr else '')
    print(out[-8000:], flush=True)
    REPORT[name] = {'rc': p.returncode, 'seconds': round(dt, 2)}
    if p.returncode != 0:
        REPORT['overall'] = 'FAIL'
        save_report()
        raise SystemExit(f'STEP FAILED: {name} (exit {p.returncode})')
    return p.stdout or ''


def save_report(tag='report'):
    out_dir = os.path.join(ROOT, 'ci_out')
    os.makedirs(out_dir, exist_ok=True)
    p = os.path.join(out_dir, f'CI-REPORT-{tag}.json')
    with open(p, 'w', encoding='utf-8') as f:
        json.dump(REPORT, f, ensure_ascii=False, indent=2)


def sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for c in iter(lambda: f.read(1 << 20), b''):
            h.update(c)
    return h.hexdigest()


def role_build():
    if sys.platform == 'win32':
        raise SystemExit('role build is for POSIX hosts')

    is_mac = (sys.platform == 'darwin')
    tag = ('macos-' if is_mac else 'linux-') + ('arm64' if platform.machine().lower() in ('arm64', 'aarch64') else 'x86_64')
    py = sys.executable

    out_dir = os.path.join(ROOT, 'ci_out')
    if os.path.isdir(out_dir):
        shutil.rmtree(out_dir)
    os.makedirs(out_dir, exist_ok=True)

    # 1. Build native engines (includes crypto FIPS selftest)
    step('build_native_engines', [py, 'scripts/build_posix.py'])

    # 2. Run engine/regress test suite
    regress_cmd = [py, '-B', 'tests/regress.py']
    if not is_mac and shutil.which('xvfb-run'):
        regress_cmd = ['xvfb-run', '-a'] + regress_cmd
    out = step('engine_regress_suite', regress_cmd, timeout=1200)
    if '全部 PASS' not in out:
        raise SystemExit('regress.py did not print 全部 PASS')

    # 3. Verify archives produced by Windows engines on this POSIX engine:
    #    a) Windows 1.8 reference archives (downward compatibility)
    #    b) Windows 1.9 reference archives (same-generation default ZBW5/CM interop)
    for label, zname in [('windows_1_8', 'win_ref_interop.zip'), ('windows_1_9', 'win_ref_interop_19.zip')]:
        ref_zip = os.path.join(ROOT, 'test_fixtures', zname)
        ref_dir = os.path.join(ROOT, 'build', 'win_ref_unpack_' + label)
        if os.path.isdir(ref_dir):
            shutil.rmtree(ref_dir)
        os.makedirs(ref_dir, exist_ok=True)
        with zipfile.ZipFile(ref_zip) as zf:
            zf.extractall(ref_dir)
        step('verify_' + label + '_archives_on_posix', [py, '-B', 'tests/make_interop.py', '--verify', ref_dir])

    # 4. Package GUI application
    step('package_gui', [py, 'scripts/package_posix.py'], timeout=600)

    # Locate packaged GUI binary
    if is_mac:
        mach = 'arm64' if tag.endswith('arm64') else 'x86_64'
        app_dir = os.path.join(ROOT, 'dist_posix', 'LightPress.app')
        gui_bin = os.path.join(app_dir, 'Contents', 'MacOS', 'LightPress')
        pkg_glob = os.path.join(ROOT, 'dist_posix', 'LightPress-*-macos-*.app.zip')
    else:
        gui_bin = os.path.join(ROOT, 'dist_posix', 'LightPress', 'LightPress')
        pkg_glob = os.path.join(ROOT, 'dist_posix', 'LightPress-*-linux-*.tar.gz')

    if not os.path.isfile(gui_bin):
        raise SystemExit('Packaged GUI binary missing at: ' + gui_bin)
    if not is_mac:
        os.chmod(gui_bin, 0o755)

    # 5. Packaged GUI black-box selftest
    self_cmd = [gui_bin, '--selftest']
    if not is_mac and shutil.which('xvfb-run'):
        self_cmd = ['xvfb-run', '-a'] + self_cmd
    so = step('packaged_gui_selftest', self_cmd, timeout=300)
    rep = os.path.join(os.path.dirname(gui_bin), 'lightpress-selftest.txt')
    combined = so + (open(rep, encoding='utf-8', errors='replace').read() if os.path.isfile(rep) else '')
    if 'SELFTEST OK' not in combined:
        raise SystemExit('Packaged GUI selftest did not report SELFTEST OK')

    # 6. ZIP/7z black-box test against packaged GUI's worker channel
    zip_cmd = [py, '-B', 'tests/test_zip7z_posix.py', '--gui', gui_bin]
    if not is_mac and shutil.which('xvfb-run'):
        zip_cmd = ['xvfb-run', '-a'] + zip_cmd
    step('packaged_zip_7z_worker_test', zip_cmd, timeout=600)

    # 7. Generate POSIX interop fixtures for Windows verification
    gen_dir = os.path.join(ROOT, 'build', 'interop_posix_out')
    step('generate_posix_interop', [py, '-B', 'tests/make_interop.py', '--gen', gen_dir])

    zout = os.path.join(out_dir, f'interop-{tag}.zip')
    with zipfile.ZipFile(zout, 'w', zipfile.ZIP_DEFLATED) as zf:
        for dp, _, fns in os.walk(gen_dir):
            for f in fns:
                p = os.path.join(dp, f)
                zf.write(p, os.path.relpath(p, gen_dir))
    REPORT['interop_zip_sha256'] = sha(zout)

    # 8. Copy packaged installer into ci_out
    pkgs = glob.glob(pkg_glob)
    if not pkgs:
        raise SystemExit('Packaged archive not found matching ' + pkg_glob)
    for pk in pkgs:
        shutil.copy2(pk, os.path.join(out_dir, os.path.basename(pk)))
        REPORT.setdefault('packages', []).append({'name': os.path.basename(pk), 'size': os.path.getsize(pk), 'sha256': sha(pk)})

    REPORT['overall'] = 'PASS'
    REPORT['platform_tag'] = tag
    save_report(tag)
    print(f'\nALL BUILD & VERIFY STEPS PASSED for {tag}', flush=True)


def role_verify_win():
    # Windows role: use the reference Windows 1.8 binaries stored in test_fixtures/win_bin
    win_core = os.path.join(ROOT, 'test_fixtures', 'win_bin_19', 'zfuse-core.exe')
    win_pack = os.path.join(ROOT, 'test_fixtures', 'win_bin_19', 'zfuse-pack.exe')
    leg_core = os.path.join(ROOT, 'test_fixtures', 'win_bin', 'zfuse-core.exe')
    leg_pack = os.path.join(ROOT, 'test_fixtures', 'win_bin', 'zfuse-pack.exe')
    if not os.path.isfile(win_core) or not os.path.isfile(win_pack):
        raise SystemExit('Windows reference engines not found in test_fixtures/win_bin')

    dl_root = os.path.join(ROOT, 'ci_downloads')
    candidates = sorted(glob.glob(os.path.join(dl_root, '**', 'interop-*.zip'), recursive=True))
    if not candidates:
        raise SystemExit('No interop-*.zip files found in ci_downloads')
    print('Found interop packages:', candidates, flush=True)

    py = sys.executable
    results = {}
    for zp in candidates:
        name = os.path.splitext(os.path.basename(zp))[0]
        ext_dir = os.path.join(ROOT, 'build', 'interop_verify_' + name)
        if os.path.isdir(ext_dir):
            shutil.rmtree(ext_dir)
        os.makedirs(ext_dir, exist_ok=True)
        with zipfile.ZipFile(zp) as zf:
            zf.extractall(ext_dir)
        print(f'\n=== Verifying {name} with Windows engine ===', flush=True)
        p = subprocess.run([py, '-B', 'tests/make_interop.py', '--verify', ext_dir,
                            '--core', win_core, '--pack', win_pack,
                            '--legacy-core', leg_core, '--legacy-pack', leg_pack],
                           capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=600)
        print(p.stdout, p.stderr, flush=True)
        results[name] = (p.returncode == 0)
        if p.returncode != 0:
            REPORT['overall'] = 'FAIL'
            REPORT['verify_results'] = results
            save_report('windows-cross-verify')
            raise SystemExit(f'Windows engine failed to decode archives produced on {name}')

    REPORT['overall'] = 'PASS'
    REPORT['verify_results'] = results
    save_report('windows-cross-verify')
    print('\nWINDOWS <-> POSIX CROSS VERIFICATION PASSED', flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--role', choices=['build', 'verify_win'], required=True)
    a = ap.parse_args()
    if a.role == 'build':
        role_build()
    else:
        role_verify_win()


if __name__ == '__main__':
    main()
