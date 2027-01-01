"""Check the GUI task path against the packaged engines using all of Silesia.
Use the multi-corpus CPU L5 report or compare_silesia.py --compat. No interactive window.
"""
import argparse
import json
import os
import queue
import sys
import tempfile
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader
from bench_silesia_gpu import ROOT, check, invoke, sha, snapshot


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("corpus", type=Path)
    p.add_argument("--report", type=Path, default=ROOT / "reports/Corpora-1.9.json")
    p.add_argument("--exe", type=Path, default=ROOT / "dist/LightPress.exe")
    p.add_argument("--baseline", type=Path, default=ROOT / "build/baseline/zfuse-core.exe")
    a = p.parse_args()
    src = a.corpus.resolve(strict=True)
    manifest = json.loads((ROOT / "reports/silesia-sha256.json").read_text(encoding="utf8"))
    check(len(manifest) == 12 and sum(x[0] for x in manifest.values()) == 211938580
          and snapshot(src) == manifest, "expected the full Silesia corpus")
    report = json.loads(a.report.read_text(encoding="utf8"))
    multi = "silesia" in report["manifest"]
    if multi:
        check(report["manifest"]["silesia"] == manifest, "Silesia reference mismatch")
        check(report["device"] == "cpu" and 5 in report["levels"], "need CPU L5 results")
    else:
        check(sha(a.baseline) == report["program_sha256"]["base"], "baseline mismatch")
    with tempfile.TemporaryDirectory(prefix="lp-silesia-gui-") as scratch:
        d = Path(scratch)
        os.environ["APPDATA"] = scratch
        sys.path.insert(0, str(ROOT / "gui"))
        import lightpress_gui as gui

        core = d / gui.CORE_NAME
        one_internal = a.exe.resolve().parent / "_internal"
        if one_internal.is_dir():
            # OneDir folder mode: engines live as loose files in _internal/
            for name in (gui.CORE_NAME, gui.PACK_NAME):
                payload = (one_internal / name).read_bytes()
                check(payload == (ROOT / "build" / name).read_bytes(), "OneDir bundled engine mismatch")
                (d / name).write_bytes(payload)
        else:
            bundle = CArchiveReader(str(a.exe))
            for name in (gui.CORE_NAME, gui.PACK_NAME):
                payload = bundle.extract(name)
                check(payload == (ROOT / "build" / name).read_bytes(), "embedded engine mismatch")
                (d / name).write_bytes(payload)
        if sha(core) != report["program_sha256"]["new"]: print("note: engine build differs from recorded benchmark build (version string / formal build); comparing functional outputs directly")
        app = gui.App.__new__(gui.App)
        app.settings = dict(gui.DEFAULT_SETTINGS)
        app.settings.update(out_dir=scratch, threads=report["threads"])
        app.core, app._uiq = str(core), queue.Queue()
        app.fmt, app.engine, app.level = "zpg", "core", "5"
        app.busy, app.cancelled, app.password = False, False, ""
        app.items = [dict(path=str(src), size=sum(v[0] for v in manifest.values()), files=12, icon="", ext="")]
        # Capture the real GUI job before it would be scheduled by the window.
        pending = []
        app.start_queue = pending.extend
        runs = [("gpu", False), ("cpu", True)]
        if multi:
            runs.insert(0, ("cpu", False))
        for device, legacy in runs:
            sub = d / (device + ("-v16" if legacy else ""))
            sub.mkdir()
            app.settings.update(out_dir=str(sub), zpg_v16=legacy)
            app.backend = device
            app.do_compress()
            check(len(pending) == 1, "expected one full-directory task")
            job = pending.pop()
            check(job.get("zpg_v16") == legacy, "GUI compatibility selection lost")
            result = app._run_task(job, 1)
            check(result["ok"], result)
            pak = Path(job["dst"])
            if multi and (legacy or device == "gpu"):
                reference = sub / "cli.zpg"
                args = ["c", src, reference, report["threads"], 5,
                        "--gpu-required" if device == "gpu" else "--cpu-pipeline"]
                if legacy:
                    args.append("--v16")
                event, _, _ = invoke(core, args)
                check(event["gpu_fallback"] == 0 and bool(event["gpu_tiles"]) == (device == "gpu"),
                      "incorrect CLI backend")
                reference_sha = sha(reference)
            else:
                rows = report["compatibility" if legacy else "trials"]
                matches = [r for r in rows if r["device"] == device and r["level"] == 5
                           and r.get("suite", "silesia") == "silesia"
                           and r.get("version", r.get("writer")) == "new"]
                check(matches, "missing reference archive")
                reference_sha = matches[0]["archive_sha256"]
            check(sha(pak) == reference_sha, "GUI/CLI archive mismatch")
            target = sub / "restore"
            reader = a.baseline if legacy else core
            result = app._dw(str(reader), str(pak), str(target), "", False, 2)
            check(result["ok"] and snapshot(target) == manifest, "GUI restore mismatch")
            print(f"GUI L5 {device} v16={legacy}: {pak.stat().st_size:,} B, 12/12 SHA256 OK",
                  flush=True)


if __name__ == "__main__":
    main()
