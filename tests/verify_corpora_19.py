"""Verify the published 1.9 result files and recompute both aggregate comparisons.

This checks recorded evidence offline. Recreate the archives with bench_corpora.py
to exercise the engines against all five original inputs.
"""
import csv
import json
from pathlib import Path

from bench_corpora import ROOT, SUITES, check, manifests, sha, summarize

REPORTS = ROOT / "reports"
INCLUDED = [name for name in SUITES if name != "enwik8"]


def load(file):
    return json.loads((REPORTS / file).read_text(encoding="utf8"))


def main():
    expected = manifests()
    binaries = {"base": sha(ROOT / "build/v18/zfuse-core.exe"),
                "new": sha(ROOT / "build/zfuse-core.exe")}
    check(load("Corpora-1.8.json")["program_sha256"]["new"] == binaries["base"], "baseline changed")
    total = sum(SUITES[k][1] for k in INCLUDED)
    digests = {}
    with (REPORTS / "Corpora-1.9-trials.csv").open(encoding="utf8", newline="") as f:
        table = list(csv.DictReader(f))
    check(len(table) == 60, "missing CSV rows")
    index = 0
    for level, file in [(5, "Corpora-1.9.json"), (4, "Corpora-L4-1.9.json")]:
        data = load(file)
        check(data["program_sha256"] == binaries and data["manifest"] == expected, "different inputs")
        check(data["threads"] == 24 and data["rounds"] == 3 and data["levels"] == [level]
              and data["device"] == "cpu" and len(data["trials"]) == 30, "unexpected test setup")
        summary = data["summary"]
        for row in data["trials"]:
            item, event = table[index], row["engine"]
            index += 1
            for key in ("level", "suite", "round", "input_bytes", "bytes", "ratio", "compress_s",
                        "extract_s", "MiB_s", "sha256_ok", "archive_sha256"):
                check(item[key] == str(row[key]), f"CSV mismatch at row {index}: {key}")
            check(item["version"] == {"base": "1.8", "new": "1.9"}[row["version"]]
                  and int(item["threads"]) == event["threads"]
                  and float(item["extract_MiB_s"]) == row["input_bytes"] / 2**20 / row["extract_s"],
                  "CSV version, threads or throughput mismatch")
            check(row["level"] == level and row["device"] == "cpu" and row["sha256_ok"]
                  and event["status"] == "ok" and event["gpu_fallback"] == 0
                  and event["gpu_tiles"] == event["gpu_links"] == event["gpu_delta"] == 0
                  and (event["files"], event["bytes_in"]) == SUITES[row["suite"]]
                  and row["bytes"] == event["bytes_out"] and row["input_bytes"] == event["bytes_in"]
                  and row["ratio"] == row["input_bytes"] / row["bytes"]
                  and row["MiB_s"] == row["input_bytes"] / 2**20 / row["compress_s"], "bad trial")
            digests[level, row["suite"], row["version"]] = (row["archive_sha256"], row["bytes"])
        for name in SUITES:
            rows = [row for row in data["trials"] if row["suite"] == name]
            check({(r["round"], r["version"]) for r in rows}
                  == {(i, v) for i in range(1, 4) for v in binaries}, "missing trial")
            check(summarize(rows, 3) == summary[name][str(level)], f"bad summary for {name}")
        for version in binaries:
            group = [summary[k][str(level)][version] for k in INCLUDED]
            size = sum(i["bytes"] for i in group)
            sec = sum(i["compress_s"] for i in group)
            extract = sum(i["extract_s"] for i in group)
            print(f"L{level} {version:4s} {size:,} B {total/size:.5f}x "
                  f"{total/2**20/sec:.2f} MiB/s encode {sec:.3f}s decode {extract:.3f}s")
    compat = load("Corpora-compat-1.9.json")
    check(compat["program_sha256"] == binaries and len(compat["checks"]) == 15, "bad cross check")
    cases = {("base", "new", False), ("new", "base", True), ("new", "new", False)}
    for name, info in SUITES.items():
        rows = [r for r in compat["checks"] if r["suite"] == name]
        check({(r["writer"], r["reader"], r["v18"]) for r in rows} == cases, "missing compatibility case")
        for row in rows:
            version = "base" if row["v18"] else row["writer"]
            check(row["sha256_ok"] and not row["gpu_fallback"]
                  and (row["gpu_tiles"] > 0) == (row["writer"] == "new")
                  and (row["files"], row["restored_bytes"]) == info
                  and (row["archive_sha256"], row["archive_bytes"]) == digests[5, name, version],
                  "different cross-version result")
    print("OK: 60 CPU trials, 15 compatibility and GPU checks")


if __name__ == "__main__":
    main()
