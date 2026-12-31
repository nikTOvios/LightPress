"""Paired, full-corpus ZPG benchmarks. Verify all inputs and every restored file."""
import argparse
import json
import statistics
import tempfile
from pathlib import Path

from bench_silesia_gpu import ROOT, check, invoke, sha, snapshot

SUITES = {"canterbury": (11, 2810784), "calgary": (14, 3141622),
          "enwik8": (1, 100000000), "silesia": (12, 211938580), "enwik9": (1, 1000000000)}
DEVICES = {"cpu": "--cpu-pipeline", "gpu": "--gpu-required"}


def manifests():
    folder = ROOT / "reports"
    data = json.loads((folder / "corpora-sha256.json").read_text(encoding="utf8"))
    data["silesia"] = json.loads((folder / "silesia-sha256.json").read_text(encoding="utf8"))
    check(data.keys() == SUITES.keys(), "unexpected corpus list")
    for name, files in data.items():
        check((len(files), sum(v[0] for v in files.values())) == SUITES[name], name)
        check(all(Path(f).name == f and f not in ("", ".", "..") for f in files), name)
    return data


def verify(source, name, files):
    if name.startswith("enwik"):
        check(source.is_file(), source)
        actual = {source.name: [source.stat().st_size, sha(source)]}
    else:
        check(source.is_dir(), source)
        actual = snapshot(source)
    check(actual == files, f"Size, filename or SHA-256 mismatch in {name}")


def trial(exe, src, expected, work, threads, level, device):
    total = sum(v[0] for v in expected.values())
    with tempfile.TemporaryDirectory(dir=work, prefix="lp-corpus-") as tmp:
        pak = Path(tmp) / "complete.zpg"
        restored = Path(tmp) / "restored"
        event, enc, log = invoke(exe, ["c", src, pak, threads, level, DEVICES[device]])
        size = pak.stat().st_size
        check(event["files"] == len(expected) and event["bytes_in"] == total
              and event["bytes_out"] == size, "byte count or file count mismatch")
        calls = sum(event.get(k, 0) for k in ("gpu_tiles", "gpu_links", "gpu_delta"))
        check(event["gpu_fallback"] == 0 and bool(calls) == (device == "gpu"), "device mismatch")
        if device == "gpu":
            check("ACCEL device=" in log and "device=CPU " not in log, "GPU required")
        dec, sec, _ = invoke(exe, ["d", pak, restored, threads])
        check(dec["restored_bytes"] == total and snapshot(restored) == expected,
              f"restore mismatch in {src.name}")
        return dict(bytes=size, input_bytes=total, ratio=total / size, compress_s=enc,
                    extract_s=sec, MiB_s=total / (1 << 20) / enc, archive_sha256=sha(pak),
                    sha256_ok=True, engine=event)


def summarize(rows, rounds):
    result = {}
    for version in ("base", "new"):
        tests = [r for r in rows if r["version"] == version]
        check(len(tests) == rounds and len({t["archive_sha256"] for t in tests}) == 1,
              "missing or nondeterministic archive")
        result[version] = {key: statistics.median(r[key] for r in tests)
                           for key in ("bytes", "ratio", "compress_s", "extract_s", "MiB_s")}
    old, new = result["base"], result["new"]
    result["speedup"] = old["compress_s"] / new["compress_s"]
    result["ratio_gain"] = old["bytes"] / new["bytes"]
    result["saved_bytes"] = old["bytes"] - new["bytes"]
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory", type=Path, nargs="?", default=ROOT / "build/corpora")
    p.add_argument("--base", type=Path, default=ROOT / "build/v17/zfuse-core.exe")
    p.add_argument("--new", type=Path, default=ROOT / "build/zfuse-core.exe")
    p.add_argument("--suites", choices=SUITES, nargs="+", default=list(SUITES))
    p.add_argument("--levels", type=int, choices=(4, 5), nargs="+", default=[5])
    p.add_argument("--device", choices=DEVICES, default="cpu")
    p.add_argument("--threads", type=int, default=24)
    p.add_argument("--rounds", type=int, default=3)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--work", type=Path, default=Path(tempfile.gettempdir()))
    a = p.parse_args()
    root = a.directory.resolve(strict=True)
    out, work = a.output.resolve(), a.work.resolve()
    check(not out.exists() and not out.is_relative_to(root) and not work.is_relative_to(root),
          "choose a new output file and work directory outside the corpus directory")
    check(a.rounds > 0 and 1 <= a.threads <= 24, "invalid rounds or threads")
    check(all(len(seq) == len(set(seq)) for seq in (a.suites, a.levels)), "duplicate selection")
    bins = {"base": a.base.resolve(strict=True), "new": a.new.resolve(strict=True)}
    files = manifests()
    for name in a.suites:
        verify(root / name, name, files[name])
    work.mkdir(parents=True, exist_ok=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    data = dict(device=a.device, threads=a.threads, rounds=a.rounds, levels=a.levels,
                program_sha256={k: sha(v) for k, v in bins.items()},
                manifest={s: files[s] for s in a.suites}, trials=[], summary={})
    for rnd in range(a.rounds):
        for idx, name in enumerate(a.suites):
            for level in a.levels:
                order = list(bins)
                if (rnd + idx + level) % 2 == 0:
                    order.reverse()
                for version in order:
                    row = trial(bins[version], root / name, files[name], work, a.threads, level, a.device)
                    row.update(round=rnd + 1, suite=name, level=level, device=a.device, version=version)
                    data["trials"].append(row)
                    print(f"R{rnd+1} {name:10} L{level} {version:4} {row['bytes']:,} B "
                          f"{row['ratio']:.5f}x {row['compress_s']:.4f} s "
                          f"extract {row['extract_s']:.4f} s SHA256 OK", flush=True)
    for name in a.suites:
        verify(root / name, name, files[name])
        summary = data["summary"][name] = {}
        for level in a.levels:
            rows = [r for r in data["trials"] if r["suite"] == name and r["level"] == level]
            summary[str(level)] = summarize(rows, a.rounds)
    check({k: sha(v) for k, v in bins.items()} == data["program_sha256"], "engine changed")
    with out.open("x", encoding="utf8", newline="\n") as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
