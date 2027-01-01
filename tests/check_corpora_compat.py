"""Exercise complete corpora with both versions, including the GPU writer.

1.9 --v18 must reproduce the corresponding 1.8 archive. The new default
GPU format must round-trip on 1.9. Full CPU archives from 1.8 must open
on 1.9. No benchmark timings are recorded.
"""
import argparse
import json
import tempfile
from pathlib import Path

from bench_corpora import ROOT, SUITES, check, invoke, manifests, sha, snapshot, verify


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory", type=Path, nargs="?", default=ROOT / "build/corpora")
    p.add_argument("--base", type=Path, default=ROOT / "build/v18/zfuse-core.exe")
    p.add_argument("--new", type=Path, default=ROOT / "build/zfuse-core.exe")
    p.add_argument("--output", required=True, type=Path)
    args = p.parse_args()
    root = args.directory.resolve(strict=True)
    out = args.output.resolve()
    check(not out.exists() and not out.is_relative_to(root), "choose a new report outside the inputs")
    files = manifests()
    bins = {"base": args.base.resolve(strict=True), "new": args.new.resolve(strict=True)}
    hashes = {k: sha(v) for k, v in bins.items()}
    rows = []
    for name, (count, size) in SUITES.items():
        src = root / name
        verify(src, name, files[name])
        pairs = [("base", "new", "--cpu-pipeline", False),
                 ("new", "base", "--gpu-required", True),
                 ("new", "new", "--gpu-required", False)]
        for writer, reader, flag, compat in pairs:
            with tempfile.TemporaryDirectory(prefix="lp-cross-") as tmp:
                pak = Path(tmp) / "archive.zpg"
                target = Path(tmp) / "restore"
                options = ["--v18"] if compat else []
                ev, _, log = invoke(bins[writer], ["c", src, pak, 24, 5, flag, *options])
                check(ev["files"] == count and ev["bytes_in"] == size and
                      ev["bytes_out"] == pak.stat().st_size, "compression mismatch")
                gpu = flag == "--gpu-required"
                check(ev["gpu_fallback"] == 0 and bool(ev["gpu_tiles"]) == gpu, "backend mismatch")
                if gpu:
                    check("ACCEL device=" in log and "device=CPU " not in log, "GPU required")
                restored, _, _ = invoke(bins[reader], ["d", pak, target, 24])
                check(restored["restored_bytes"] == size and snapshot(target) == files[name],
                      f"cross-version restore mismatch for {name}")
                digest = sha(pak)
                if writer == "base":
                    baseline = digest
                if compat:
                    check(digest == baseline, f"1.8 reproduction mismatch for {name}")
                rows.append(dict(suite=name, writer=writer, reader=reader, flag=flag, v18=compat,
                                 gpu_tiles=ev["gpu_tiles"], gpu_fallback=ev["gpu_fallback"],
                                 archive_bytes=pak.stat().st_size, archive_sha256=digest,
                                 files=count, restored_bytes=size, sha256_ok=True))
                print(f"{name}: L5 {writer} {flag} v18={compat} -> {reader}, {count} files SHA256 OK", flush=True)
        verify(src, name, files[name])
    check({k: sha(v) for k, v in bins.items()} == hashes, "engine changed")
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", encoding="utf8", newline="\n") as f:
        json.dump(dict(level=5, threads=24, program_sha256=hashes, checks=rows), f, indent=2)
        f.write("\n")


if __name__ == "__main__":
    main()
