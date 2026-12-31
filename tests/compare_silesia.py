"""Paired full-directory LightPress comparison. Only the project Silesia manifest is accepted."""
import argparse
import json
import statistics
import tempfile
from pathlib import Path

from bench_silesia_gpu import ROOT, check, invoke, sha, snapshot

FLAGS = {"cpu": "--cpu-pipeline", "gpu": "--gpu-required"}
BASE = ROOT / "build/baseline/zfuse-core.exe"
NEW = ROOT / "build/zfuse-core.exe"


def compress(exe, source, pak, threads, level, device, legacy=False):
    args = ["c", source, pak, threads, level, FLAGS[device]]
    if legacy:
        args.append("--v16")
    event, seconds, log = invoke(exe, args)
    size = pak.stat().st_size
    check(event["files"] == 12 and event["bytes_in"] == 211938580
          and event["bytes_out"] == size, "incomplete input or archive")
    calls = sum(event.get(k, 0) for k in ("gpu_tiles", "gpu_links", "gpu_delta"))
    check(event["gpu_fallback"] == 0 and bool(calls) == (device == "gpu"), "device mismatch")
    if device == "gpu":
        check("ACCEL device=" in log and "device=CPU " not in log, "GPU unavailable")
    return event, seconds


def extract(exe, pak, target, threads, expected):
    event, seconds, _ = invoke(exe, ["d", pak, target, threads])
    check(event["restored_bytes"] == 211938580 and snapshot(target) == expected,
          "incomplete restore or SHA-256 mismatch")
    return seconds


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("corpus", type=Path)
    p.add_argument("--base", type=Path, default=BASE)
    p.add_argument("--new", type=Path, default=NEW)
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--work", type=Path, default=Path(tempfile.gettempdir()))
    p.add_argument("--rounds", type=int, default=3)
    p.add_argument("--threads", type=int, default=24)
    p.add_argument("--levels", type=int, choices=[4, 5], nargs="+", default=[4, 5])
    p.add_argument("--devices", choices=FLAGS, nargs="+", default=list(FLAGS))
    p.add_argument("--compat", action="store_true", help="additional untimed cross-version checks")
    a = p.parse_args()
    check(1 <= a.threads <= 24 and a.rounds > 0, "invalid thread or round count")
    check(len(a.devices) == len(set(a.devices)) and len(a.levels) == len(set(a.levels)),
          "repeated device or level")
    src = a.corpus.resolve(strict=True)
    out, work = a.output.resolve(), a.work.resolve()
    check(not out.exists() and not out.is_relative_to(src) and not work.is_relative_to(src),
          "use fresh paths outside the corpus")
    manifest = ROOT / "reports/silesia-sha256.json"
    expected = json.loads(manifest.read_text(encoding="utf-8"))
    n = sum(v[0] for v in expected.values())
    check(n == 211938580 and len(expected) == 12 and snapshot(src) == expected,
          "requires all 12 official Silesia files, unmodified")
    engines = {"base": a.base.resolve(strict=True), "new": a.new.resolve(strict=True)}
    runs, summary, compat = [], {}, []
    data = {"corpus": "Silesia", "manifest_sha256": sha(manifest), "input_bytes": n,
            "manifest": expected, "threads": a.threads, "rounds": a.rounds,
            "program_sha256": {k: sha(v) for k, v in engines.items()},
            "timer": "wall time including process startup and I/O, excluding verification",
            "trials": runs, "summary": summary, "compatibility": compat}
    out.parent.mkdir(exist_ok=True, parents=True)
    work.mkdir(exist_ok=True, parents=True)
    cases = [(lv, device) for lv in a.levels for device in a.devices]
    for r in range(a.rounds):
        start = r % len(cases)
        for lv, device in cases[start:] + cases[:start]:
            # Alternate which engine goes first on each pair in successive rounds.
            first = (r + cases.index((lv, device))) % 2
            for version in (["new", "base"] if first else ["base", "new"]):
                exe = engines[version]
                with tempfile.TemporaryDirectory(dir=work, prefix="lp-silesia-") as tmp:
                    pak = Path(tmp) / "complete.zpg"
                    event, t = compress(exe, src, pak, a.threads, lv, device)
                    td = extract(exe, pak, Path(tmp) / "restore", a.threads, expected)
                    size = pak.stat().st_size
                    runs.append({"round": r + 1, "level": lv, "device": device, "version": version,
                                 "bytes": size, "ratio": n / size, "compress_s": t, "extract_s": td,
                                 "MiB_s": n / t / (1 << 20), "archive_sha256": sha(pak),
                                 "sha256_ok": True, "engine": event})
                    print(f"R{r+1} L{lv} {device} {version:<4} {size:,} B  {n/size:.5f}x  "
                          f"{t:.4f}s  extract {td:.4f}s  SHA256 OK", flush=True)

    for lv, device in cases:
        result = summary[f"L{lv}-{device}"] = {}
        for version in engines:
            rows = [x for x in runs if (x["level"], x["device"], x["version"]) == (lv, device, version)]
            check(len(rows) == a.rounds and len({x["archive_sha256"] for x in rows}) == 1,
                  "unstable archive")
            result[version] = {k: statistics.median(x[k] for x in rows)
                               for k in ("bytes", "ratio", "compress_s", "extract_s", "MiB_s")}
        old, new = result["base"], result["new"]
        result.update(speedup=old["compress_s"] / new["compress_s"],
                      ratio_gain=old["bytes"] / new["bytes"],
                      size_reduction=1 - new["bytes"] / old["bytes"])
        print(f"L{lv} {device}  speed {result['speedup']:.4f}x  "
              f"size reduction {result['size_reduction']:.2%}", flush=True)

    if a.compat:
        # Outside all timed pairs. Both directions use full, independent archives.
        for lv, device in cases:
            for writer, reader in [("base", "new"), ("new", "base")]:
                with tempfile.TemporaryDirectory(dir=work, prefix="lp-compat-") as tmp:
                    pak = Path(tmp) / "compat.zpg"
                    v16 = writer == "new"
                    compress(engines[writer], src, pak, a.threads, lv, device, legacy=v16)
                    extract(engines[reader], pak, Path(tmp) / "restore", a.threads, expected)
                    compat.append({"level": lv, "device": device, "writer": writer, "v16": v16,
                                   "reader": reader, "bytes": pak.stat().st_size,
                                   "archive_sha256": sha(pak), "sha256_ok": True})
                    print(f"L{lv} {device} {writer}{' --v16' if v16 else ''} -> {reader} SHA256 OK",
                          flush=True)

    check(snapshot(src) == expected and sha(manifest) == data["manifest_sha256"],
          "input changed during test")
    check(all(sha(exe) == data["program_sha256"][key] for key, exe in engines.items()),
          "executable changed during test")
    with out.open("x", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")


if __name__ == "__main__":
    main()
