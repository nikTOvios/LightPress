#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build and sign the LightPress Windows 11 context-menu sparse MSIX package.

The resulting .msix is location-independent: ExternalLocation is supplied when
registering via Add-AppxPackage -ExternalLocation <dir>.
"""
import argparse
import base64
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAYLOAD_NAME = 'shell_ext'
PKG_NAME = 'LightPress.ShellExt'
CLSID_STR = '6A071550-4495-4C51-9D13-EC907A9C3D73'
DEFAULT_PUBLISHER = 'CN=LightPress Code Signing (Self-Signed), O=LightPress, C=CN'

MANIFEST_TMPL = '''<?xml version="1.0" encoding="utf-8"?>
<Package IgnorableNamespaces="uap uap10 desktop4"
  xmlns="http://schemas.microsoft.com/appx/manifest/foundation/windows10"
  xmlns:uap="http://schemas.microsoft.com/appx/manifest/uap/windows10"
  xmlns:uap10="http://schemas.microsoft.com/appx/manifest/uap/windows10/10"
  xmlns:rescap="http://schemas.microsoft.com/appx/manifest/foundation/windows10/restrictedcapabilities"
  xmlns:com="http://schemas.microsoft.com/appx/manifest/com/windows10"
  xmlns:desktop4="http://schemas.microsoft.com/appx/manifest/desktop/windows10/4">
  <Identity Name="{pkg_name}" Publisher="{publisher}" Version="1.9.0.0" ProcessorArchitecture="x64" />
  <Properties>
    <DisplayName>LightPress 右键菜单</DisplayName>
    <PublisherDisplayName>LightPress</PublisherDisplayName>
    <Logo>shell_ext\\Assets\\storelogo.png</Logo>
    <uap10:AllowExternalContent>true</uap10:AllowExternalContent>
  </Properties>
  <Resources>
    <Resource Language="zh-CN" />
  </Resources>
  <Dependencies>
    <TargetDeviceFamily Name="Windows.Desktop" MinVersion="10.0.22000.0" MaxVersionTested="10.0.26300.0" />
  </Dependencies>
  <Capabilities>
    <rescap:Capability Name="runFullTrust" />
    <rescap:Capability Name="unvirtualizedResources" />
  </Capabilities>
  <Applications>
    <Application Id="LightPressShellExt" Executable="LightPress.exe" uap10:TrustLevel="mediumIL" uap10:RuntimeBehavior="win32App">
      <uap:VisualElements AppListEntry="none" DisplayName="LightPress" Description="LightPress 轻压右键菜单" BackgroundColor="transparent" Square150x150Logo="shell_ext\\Assets\\Square150x150Logo.png" Square44x44Logo="shell_ext\\Assets\\Square44x44Logo.png" />
      <Extensions>
        <com:Extension Category="windows.comServer">
          <com:ComServer>
            <com:SurrogateServer DisplayName="LightPressShellExtension">
              <com:Class Id="{clsid}" Path="shell_ext\\lp_shell_ext.dll" ThreadingModel="STA" />
            </com:SurrogateServer>
          </com:ComServer>
        </com:Extension>
        <desktop4:Extension Category="windows.fileExplorerContextMenus">
          <desktop4:FileExplorerContextMenus>
            <desktop4:ItemType Type="*">
              <desktop4:Verb Id="LightPressShellExtension" Clsid="{clsid}" />
            </desktop4:ItemType>
          </desktop4:FileExplorerContextMenus>
        </desktop4:Extension>
      </Extensions>
    </Application>
  </Applications>
</Package>
'''


def make_logos(out_assets_dir):
    from PIL import Image
    os.makedirs(out_assets_dir, exist_ok=True)
    src_png = os.path.join(ROOT, 'gui', 'assets', 'lp', 'logo-rounded.png')
    im = Image.open(src_png).convert('RGBA')
    for name, size in (('storelogo.png', 50), ('Square44x44Logo.png', 44), ('Square150x150Logo.png', 150)):
        r = im.resize((size, size), Image.Resampling.LANCZOS)
        r.save(os.path.join(out_assets_dir, name), 'PNG')


def _run(cmd, timeout=120):
    p = subprocess.run(cmd, capture_output=True, timeout=timeout)
    out = ((p.stdout or b'') + (p.stderr or b'')).decode('utf-8', 'replace')
    if not out.strip():
        out = ((p.stdout or b'') + (p.stderr or b'')).decode('gbk', 'replace')
    if p.returncode != 0:
        raise RuntimeError('Command failed (%d): %s\n%s' % (p.returncode, ' '.join(cmd), out))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dll', default=os.path.join(ROOT, 'shell_ext', 'build', 'lp_shell_ext.dll'))
    ap.add_argument('--sdk-dir', default='')
    ap.add_argument('--out-dir', default=os.path.join(ROOT, 'shell_ext', 'build'))
    ap.add_argument('--thumbprint', default='45918F8F6B21B56F0B7225B757430EA7940B5931')
    ap.add_argument('--pfx', default='')
    ap.add_argument('--pfx-password', default='')
    ap.add_argument('--publisher', default=DEFAULT_PUBLISHER)
    args = ap.parse_args()

    if sys.platform != 'win32':
        print('MSIX build is Windows-only; skipping.')
        return 0

    sdk = args.sdk_dir or shutil.which('makeappx.exe') and os.path.dirname(shutil.which('makeappx.exe')) or ''
    if not sdk:
        cand = os.path.join(os.path.dirname(ROOT), 'shell_menu', 'sdk_tools')
        if os.path.isfile(os.path.join(cand, 'makeappx.exe')):
            sdk = cand
    makeappx = os.path.join(sdk, 'makeappx.exe') if sdk else 'makeappx.exe'
    signtool = os.path.join(sdk, 'signtool.exe') if sdk else 'signtool.exe'
    if not os.path.isfile(makeappx):
        raise SystemExit('makeappx.exe not found; pass --sdk-dir')

    # Sign the COM DLL itself as well (Authenticode) so the deployed external file is signed.
    dll = os.path.abspath(args.dll)
    if not os.path.isfile(dll):
        raise SystemExit('DLL not found: %s' % dll)

    sign_base = [signtool, 'sign', '/fd', 'SHA256']
    if args.pfx:
        if not args.pfx_password:
            raise SystemExit('--pfx requires --pfx-password')
        sign_base += ['/f', args.pfx, '/p', args.pfx_password]
    elif args.thumbprint:
        sign_base += ['/sha1', args.thumbprint]
    else:
        sign_base += ['/a']

    print(_run(sign_base + [dll]))
    # Timestamp optional (best-effort; offline machines still produce valid signatures).
    try:
        _run([signtool, 'sign', '/fd', 'SHA256'] + (['/sha1', args.thumbprint] if not args.pfx else ['/f', args.pfx, '/p', args.pfx_password]) + ['/tr', 'http://timestamp.digicert.com', '/td', 'SHA256', dll], timeout=30)
    except Exception:
        pass

    os.makedirs(args.out_dir, exist_ok=True)
    stage = os.path.join(args.out_dir, 'msix_stage')
    if os.path.isdir(stage):
        shutil.rmtree(stage)
    os.makedirs(os.path.join(stage, 'shell_ext', 'Assets'), exist_ok=True)

    manifest = MANIFEST_TMPL.format(pkg_name=PKG_NAME, publisher=args.publisher, clsid=CLSID_STR)
    with open(os.path.join(stage, 'AppxManifest.xml'), 'w', encoding='utf-8', newline='\n') as f:
        f.write(manifest)

    shutil.copy2(dll, os.path.join(stage, 'shell_ext', 'lp_shell_ext.dll'))
    # Also place assets in both repo assets dir and stage dir.
    assets_out = os.path.join(stage, 'shell_ext', 'Assets')
    make_logos(assets_out)
    repo_assets = os.path.join(ROOT, 'shell_ext', 'assets')
    if os.path.isdir(repo_assets):
        shutil.rmtree(repo_assets)
    shutil.copytree(assets_out, repo_assets)

    # Export public cert (.cer) for TrustedPeople import (never private key).
    cer_out = os.path.join(args.out_dir, 'LightPress-SelfSigned-Public.cer')
    ps_export = (
        "$c = Get-Item 'Cert:\\CurrentUser\\My\\%s'; "
        "if ($c) { [IO.File]::WriteAllBytes('%s', $c.RawData) }"
    ) % (args.thumbprint.replace("'", ''), cer_out.replace("'", "''"))
    enc = base64.b64encode(ps_export.encode('utf-16-le')).decode('ascii')
    _run(['powershell.exe', '-NoLogo', '-NoProfile', '-NonInteractive', '-EncodedCommand', enc])
    if not os.path.isfile(cer_out):
        raise RuntimeError('Failed to export public certificate')

    msix_out = os.path.join(args.out_dir, PKG_NAME + '.msix')
    if os.path.isfile(msix_out):
        os.remove(msix_out)
    print(_run([makeappx, 'pack', '/o', '/h', 'SHA256', '/d', stage, '/p', msix_out, '/nv']))
    print(_run(sign_base + [msix_out]))

    # Verify MSIX contains signature block
    import zipfile
    with zipfile.ZipFile(msix_out) as z:
        names = set(z.namelist())
        for req in ('AppxManifest.xml', 'AppxBlockMap.xml', '[Content_Types].xml', 'AppxSignature.p7x'):
            assert req in names, 'Missing %s in MSIX' % req

    # Prepare payload folder that gets bundled into OneDir (_internal/shell_ext_payload)
    payload = os.path.join(ROOT, 'shell_ext', 'payload')
    if os.path.isdir(payload):
        shutil.rmtree(payload)
    os.makedirs(os.path.join(payload, 'Assets'), exist_ok=True)
    shutil.copy2(msix_out, os.path.join(payload, PKG_NAME + '.msix'))
    shutil.copy2(dll, os.path.join(payload, 'lp_shell_ext.dll'))
    shutil.copy2(cer_out, os.path.join(payload, 'LightPress-SelfSigned-Public.cer'))
    shutil.copy2(os.path.join(stage, 'AppxManifest.xml'), os.path.join(payload, 'AppxManifest.xml'))
    for fn in os.listdir(assets_out):
        shutil.copy2(os.path.join(assets_out, fn), os.path.join(payload, 'Assets', fn))

    print('Built signed MSIX: %s (%d bytes)' % (msix_out, os.path.getsize(msix_out)))
    print('Runtime payload ready at: %s' % payload)
    return 0


if __name__ == '__main__':
    sys.exit(main())
