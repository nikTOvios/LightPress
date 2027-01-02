#!/usr/bin/env python3
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(ROOT)


def sh(cmd, timeout=900):
    print('=== $', ' '.join(cmd), flush=True)
    p = subprocess.run(cmd, timeout=timeout)
    print('=== rc =', p.returncode, flush=True)
    return p.returncode


def main():
    py = sys.executable
    if sh([py, 'scripts/build_posix.py']) != 0:
        return 1
    if sh([py, 'scripts/package_posix.py']) != 0:
        return 1
    if sys.platform == 'darwin':
        gui_bin = os.path.join(ROOT, 'dist_posix', 'LightPress.app', 'Contents', 'MacOS', 'LightPress')
        zcmd = [py, '-B', 'tests/test_zip7z_posix.py', '--gui', gui_bin]
    else:
        gui_bin = os.path.join(ROOT, 'dist_posix', 'LightPress', 'LightPress')
        zcmd = ['xvfb-run', '-a', py, '-B', 'tests/test_zip7z_posix.py', '--gui', gui_bin]
    rc = sh(zcmd, timeout=300)
    return rc


if __name__ == '__main__':
    raise SystemExit(main())
