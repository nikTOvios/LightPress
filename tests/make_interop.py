#!/usr/bin/env python3
"""Cross-platform archive interoperability fixture generator and verifier.

Mode 1 (generate):
  python tests/make_interop.py --gen <out_dir> [--core <zfuse-core path>] [--pack <zfuse-pack path>]
  Produces deterministic test inputs, compresses them with the local engine into several
  archives (enhanced L1/L4/L5 CPU, auto-GPU fallback L5, legacy .zp, pack .pak, encrypted
  .zpg/.zp), and writes manifest.json with expected file SHA-256 digests.

Mode 2 (verify):
  python tests/make_interop.py --verify <interop_dir> [--core <zfuse-core path>] [--pack <zfuse-pack path>]
  Extracts every archive in <interop_dir> with the local engine and verifies the SHA-256
  of every restored file against manifest.json.
"""
import argparse
import hashlib
import json
import re
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXT = '.exe' if sys.platform == 'win32' else ''


def default_core():
    return os.environ.get('LP_CORE') or os.path.join(HERE, 'build', 'zfuse-core' + EXT)


def default_pack():
    return os.environ.get('LP_PACK') or os.path.join(HERE, 'build', 'zfuse-pack' + EXT)


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def tree_digests(root):
    out = {}
    for dp, _, fns in os.walk(root):
        for f in sorted(fns):
            p = os.path.join(dp, f)
            rel = os.path.relpath(p, root).replace(os.sep, '/')
            out[rel] = sha256_file(p)
    return out


def build_sources(src):
    os.makedirs(os.path.join(src, 'sub dir'), exist_ok=True)
    os.makedirs(os.path.join(src, '嵌套-目录'), exist_ok=True)
    with open(os.path.join(src, 'hello.txt'), 'wb') as f:
        f.write(('LightPress cross-platform archive test 0123456789\n' * 12000).encode('utf-8'))
    with open(os.path.join(src, '中文 文件.txt'), 'wb') as f:
        f.write(('中文内容测试 LightPress\n' * 8000).encode('utf-8'))
    with open(os.path.join(src, 'sub dir', 'random.bin'), 'wb') as f:
        # Deterministic pseudo-random bytes (fixed LCG so archives are reproducible)
        x = 123456789
        buf = bytearray()
        for _ in range(180000):
            x = (1103515245 * x + 12345) & 0x7FFFFFFF
            buf.append(x & 0xFF)
        f.write(bytes(buf))
    with open(os.path.join(src, 'sub dir', 'seq.bin'), 'wb') as f:
        f.write(b''.join(((i * 7) % 256).to_bytes(1, 'little') for i in range(60000)))
    with open(os.path.join(src, '嵌套-目录', '数据.dat'), 'wb') as f:
        f.write(bytes((i * 37 + 11) & 0xFF for i in range(50000)))
    with open(os.path.join(src, 'sub dir', 'int32_seq.bin'), 'wb') as f:
        f.write(b''.join(((i * 13 + 100) & 0xFFFFFFFF).to_bytes(4, 'little') for i in range(80000)))
    os.makedirs(os.path.join(src, 'empty_dir'), exist_ok=True)


def run_cli(exe, args, env_extra=None):
    env = dict(os.environ)
    env.pop('ZFUSE_PASS', None)
    env.pop('ZFUSE_PASS', None)
    env['ZFUSE_KDF_ITERS'] = '1000'
    if env_extra:
        env.update(env_extra)
    p = subprocess.run([exe] + args, env=env, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=180)
    return p


def generate(out_dir, core, pack):
    if os.path.isdir(out_dir):
        shutil.rmtree(out_dir)
    os.makedirs(out_dir)
    work = tempfile.mkdtemp(prefix='lp-interop-gen-')
    src = os.path.join(work, 'src')
    build_sources(src)
    want = tree_digests(src)
    shutil.copytree(src, os.path.join(out_dir, 'expected_files'))

    # Detect generator version to tag minimum reader version for default enhanced payloads
    ver_out = ''
    try:
        vr = subprocess.run([core, '--version'], capture_output=True, text=True, timeout=20)
        ver_out = vr.stdout
    except Exception:
        pass
    mver = re.search(r'(\d+)\.(\d+)\.(\d+)', ver_out)
    gen_ver = tuple(int(x) for x in mver.groups()) if mver else (1, 8, 0)

    cases = [
        ('enh_l1_cpu', core, ['c', '{src}', '{arc}', '4', '1', '--cpu-pipeline', '-y', '--json'], {}, 'core', '1.8'),
        ('compat_v18', core, ['c', '{src}', '{arc}', '4', '5', '--cpu-pipeline', '--v18', '-y', '--json'], {}, 'core', '1.8'),
        ('compat_l5', core, ['c', '{src}', '{arc}', '4', '5', '-y', '--json'], {}, 'core', '1.8'),
        ('enc_compat_l3', core, ['c', '{src}', '{arc}', '4', '3', '-y', '--json'], {'ZFUSE_PASS': 'Legacy-Pw-测试'}, 'core', '1.8'),
        ('pack_only', pack, ['c', '{src}', '{arc}', '-y'], {}, 'pack', '1.8'),
    ]
    # --v18 and --v16 flags exist only on v1.9+ generator
    if gen_ver >= (1, 9, 0):
        cases.append(('compat_v16', core, ['c', '{src}', '{arc}', '4', '5', '--cpu-pipeline', '--v16', '-y', '--json'], {}, 'core', '1.8'))
    # Modern enhanced payloads (ZBW5 / adaptive CM on L4/L5) require >=1.9 reader when gen >= 1.9
    modern_min = '1.9' if gen_ver >= (1, 9, 0) else '1.8'
    cases.extend([
        ('enh_l4_cpu', core, ['c', '{src}', '{arc}', '4', '4', '--cpu-pipeline', '-y', '--json'], {}, 'core', modern_min),
        ('enh_l5_cpu', core, ['c', '{src}', '{arc}', '4', '5', '--cpu-pipeline', '-y', '--json'], {}, 'core', modern_min),
        ('enh_l5_autogpu', core, ['c', '{src}', '{arc}', '4', '5', '--gpu', '-y', '--json'], {}, 'core_or_cpu_fallback', modern_min),
        ('enh_l5_gpu_strict', core, ['c', '{src}', '{arc}', '4', '5', '--gpu-required', '-y', '--json'], {}, 'core_or_gpu_strict', modern_min),
        ('enc_enh_l4', core, ['c', '{src}', '{arc}', '4', '4', '--cpu-pipeline', '-y', '--json'], {'ZFUSE_PASS': 'Interop-Pw-2026-测试'}, 'core', modern_min),
    ])

    records = []
    for name, exe, tmpl, env_extra, kind, min_reader in cases:
        # Only include strict GPU fixture when generated on a GPU-capable Windows host (skip elsewhere if unsupported)
        is_strict = (name == 'enh_l5_gpu_strict')
        ext = '.pak' if kind == 'pack' else '.zp' if name == 'compat_l5' else '.zpg'
        if name in ('compat_v18', 'compat_v16'):
            ext = '.zpg'
        arc = os.path.join(out_dir, name + ext)
        args = [a.replace('{src}', src).replace('{arc}', arc) for a in tmpl]
        p = run_cli(exe, args, env_extra)
        if p.returncode != 0:
            if is_strict:
                print(f'[interop gen] Skipping optional GPU-strict fixture (host lacks GPU): {p.stderr[:120]}')
                continue
            raise SystemExit(f'Generate {name} failed rc={p.returncode}: {p.stderr[-400:]}')
        # Also verify extraction on generating machine
        dec_dir = tempfile.mkdtemp(prefix='lp-interop-self-')
        dec_args = ['d', arc, dec_dir, '-y'] if kind == 'pack' else ['d', arc, dec_dir, '4', '-y', '--json']
        dp = run_cli(core if kind != 'pack' else pack, dec_args, env_extra)
        if dp.returncode != 0 or tree_digests(dec_dir) != want:
            shutil.rmtree(dec_dir, ignore_errors=True)
            raise SystemExit(f'Self-verify {name} failed on generating platform: {dp.stderr[-400:]}')
        shutil.rmtree(dec_dir, ignore_errors=True)
        records.append({
            'name': name,
            'file': os.path.basename(arc),
            'kind': kind if kind == 'pack' else 'core',
            'pw': 'Interop-Pw-2026-测试' if name == 'enc_enh_l4' else ('Legacy-Pw-测试' if name == 'enc_compat_l3' else ''),
            'min_reader': min_reader,
        })
        print(f'[interop gen] OK {name}: {os.path.getsize(arc):,} bytes')

    manifest = {'files_sha256': want, 'archives': records, 'generator_platform': sys.platform}
    with open(os.path.join(out_dir, 'manifest.json'), 'w', encoding='utf-8') as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    shutil.rmtree(work, ignore_errors=True)
    print(f'[interop gen] Wrote {len(records)} test archives to {out_dir}')


def verify(in_dir, core, pack, legacy_core=None, legacy_pack=None):
    manifest_path = os.path.join(in_dir, 'manifest.json')
    if not os.path.isfile(manifest_path):
        raise SystemExit(f'manifest.json not found in {in_dir}')
    manifest = json.load(open(manifest_path, encoding='utf-8'))
    want = manifest['files_sha256']
    all_ok = True
    print(f'[interop verify] Verifying {len(manifest["archives"])} archives from {manifest.get("generator_platform")} on {sys.platform}')
    for rec in manifest['archives']:
        arc = os.path.join(in_dir, rec['file'])
        out_dir = tempfile.mkdtemp(prefix='lp-interop-ver-')
        try:
            use_legacy = (rec.get('min_reader', '1.8') != '1.9' and legacy_core is not None)
            c_use = legacy_core if use_legacy else core
            p_use = (legacy_pack or pack) if use_legacy else pack
            exe = p_use if rec['kind'] == 'pack' else c_use
            env_extra = {'ZFUSE_PASS': rec['pw']} if rec.get('pw') else {}
            dec_args = ['d', arc, out_dir, '-y'] if rec['kind'] == 'pack' else ['d', arc, out_dir, '4', '-y', '--json']
            p = run_cli(exe, dec_args, env_extra)
            got = tree_digests(out_dir)
            ok = (p.returncode == 0 and got == want_digests_clean(want))
            tag_reader = 'legacy-engine' if use_legacy else 'current-engine'
            if not ok:
                diff = [k for k in set(want) | set(got) if want.get(k) != got.get(k)][:5]
                print(f'  FAIL {rec["file"]} [{tag_reader}]: rc={p.returncode}, diff sample={diff}, stderr={p.stderr[-200:]}')
                all_ok = False
            else:
                print(f'  PASS {rec["file"]} [{tag_reader}] ({len(want)} files SHA-256 verified)')
        finally:
            shutil.rmtree(out_dir, ignore_errors=True)
    if not all_ok:
        raise SystemExit(1)
    print('[interop verify] ALL ARCHIVES MATCH')


def want_digests_clean(w):
    return {k: v for k, v in w.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--gen', help='Output directory to generate fixtures into')
    ap.add_argument('--verify', help='Directory with manifest.json and archives to verify')
    ap.add_argument('--core', default=default_core())
    ap.add_argument('--pack', default=default_pack())
    ap.add_argument('--legacy-core', default=None)
    ap.add_argument('--legacy-pack', default=None)
    a = ap.parse_args()
    if a.gen:
        generate(a.gen, os.path.abspath(a.core), os.path.abspath(a.pack))
    elif a.verify:
        verify(a.verify, os.path.abspath(a.core), os.path.abspath(a.pack),
               os.path.abspath(a.legacy_core) if a.legacy_core else None,
               os.path.abspath(a.legacy_pack) if a.legacy_pack else None)
    else:
        ap.error('Pass --gen or --verify')


if __name__ == '__main__':
    main()
