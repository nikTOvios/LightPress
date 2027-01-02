#!/usr/bin/env python3
"""Package LightPress GUI + native POSIX engines on Linux and macOS.

Outputs (in dist_posix/):
  - Linux: LightPress-1.8.0-dev-linux-<arch>.tar.gz
  - macOS: LightPress-1.8.0-dev-macos-<arch>.app.zip (ad-hoc codesigned .app via ditto)
"""
import os
import plistlib
import platform
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(cmd, **kw):
    print('[package_posix] $', ' '.join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def ensure_deps():
    missing = []
    for mod in ('PyInstaller', 'PIL'):
        try:
            __import__(mod)
        except ImportError:
            missing.append('pyinstaller' if mod == 'PyInstaller' else 'pillow')
    if missing:
        run([sys.executable, '-m', 'pip', 'install'] + missing)


def main():
    is_mac = (sys.platform == 'darwin')
    machine = platform.machine().lower()
    arch_tag = 'arm64' if machine in ('arm64', 'aarch64') else 'x86_64'
    ver = '1.9.1'
    core = os.path.join(ROOT, 'build', 'zfuse-core')
    pack = os.path.join(ROOT, 'build', 'zfuse-pack')
    if not os.path.isfile(core) or not os.path.isfile(pack):
        raise SystemExit('Native engines missing. Run scripts/build_posix.py first.')

    ensure_deps()
    dist = os.path.join(ROOT, 'dist_posix')
    work = os.path.join(ROOT, 'build', 'pyi-work')
    os.makedirs(dist, exist_ok=True)
    assets = os.path.join(ROOT, 'gui', 'assets')
    sep = os.pathsep
    py = sys.executable

    pyi_base = [
        py, '-m', 'PyInstaller', '--noconfirm', '--clean', '--windowed', '--name', 'LightPress',
        '--add-data', assets + sep + 'assets',
        '--add-binary', core + sep + '.',
        '--add-binary', pack + sep + '.',
        '--distpath', dist,
        '--workpath', work,
        '--specpath', work,
    ]

    if is_mac:
        icns = os.path.join(assets, 'lp', 'logo.icns')
        if os.path.isfile(icns):
            pyi_base += ['--icon', icns]
        pyi_base.append(os.path.join(ROOT, 'gui', 'lightpress_gui.py'))
        run(pyi_base)

        app = os.path.join(dist, 'LightPress.app')
        plist_path = os.path.join(app, 'Contents', 'Info.plist')
        with open(plist_path, 'rb') as f:
            pl = plistlib.load(f)
        pl['CFBundleName'] = 'LightPress'
        pl['CFBundleDisplayName'] = 'LightPress'
        pl['CFBundleIdentifier'] = 'com.niktovios.lightpress'
        pl['CFBundleShortVersionString'] = ver
        pl['CFBundleVersion'] = ver
        pl['NSHighResolutionCapable'] = True
        pl['CFBundleDocumentTypes'] = [{
            'CFBundleTypeName': 'LightPress Archive',
            'CFBundleTypeRole': 'Viewer',
            'LSHandlerRank': 'Owner',
            'CFBundleTypeExtensions': ['zpg', 'zp', 'pak', 'zip', '7z'],
        }]
        with open(plist_path, 'wb') as f:
            plistlib.dump(pl, f)

        run(['codesign', '--force', '--deep', '--sign', '-', app])
        out_zip = os.path.join(dist, 'LightPress-%s-macos-%s.app.zip' % (ver, arch_tag))
        run(['ditto', '-c', '-k', '--keepParent', app, out_zip])
        print('[package_posix] macOS bundle ready:', out_zip)
        return 0

    pyi_base.append(os.path.join(ROOT, 'gui', 'lightpress_gui.py'))
    run(pyi_base)
    app_dir = os.path.join(dist, 'LightPress')
    lic = os.path.join(ROOT, 'LICENSE')
    if os.path.isfile(lic):
        shutil.copy2(lic, os.path.join(app_dir, 'LICENSE'))
    install_sh = os.path.join(ROOT, 'scripts', 'install_linux.sh')
    if os.path.isfile(install_sh):
        shutil.copy2(install_sh, os.path.join(app_dir, 'install.sh'))
        os.chmod(os.path.join(app_dir, 'install.sh'), 0o755)
    readme = os.path.join(ROOT, 'docs', 'README-cross-platform.md')
    if os.path.isfile(readme):
        shutil.copy2(readme, os.path.join(app_dir, 'README-linux.md'))

    out_tar = os.path.join(dist, 'LightPress-%s-linux-%s.tar.gz' % (ver, arch_tag))
    run(['tar', '-czf', out_tar, '-C', dist, 'LightPress'])
    print('[package_posix] Linux package ready:', out_tar)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
