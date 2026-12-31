"""Prepare complete reference corpora, without changing a single input byte.

Run python tests/get_corpora.py for all five, or pass --suites and names.
Use --archives PATH --offline to prepare from local downloads only.
"""
import argparse
import contextlib
import hashlib
import shutil
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

from bench_corpora import ROOT, SUITES, check, manifests, sha, verify

CANT = "https://corpus.canterbury.ac.nz/resources/"
MIRROR = "https://www.data-compression.info/files/corpora/"
WIKI = "https://mattmahoney.net/dc/"
URLS = {
    "enwik9": [WIKI + "enwik9.zip"],
    "enwik8": [WIKI + "enwik8.zip"],
    "canterbury": [CANT + "cantrbry.tar.gz", CANT + "cantrbry.zip", MIRROR + "canterburycorpus.zip"],
    "calgary": [CANT + "calgary.tar.gz", CANT + "calgary.zip", MIRROR + "calgarycorpus.zip"],
    "silesia": ["https://sun.aei.polsl.pl/~sdeor/corpus/silesia.zip"],
}
# Published at https://mattmahoney.net/dc/textdata.html
WIKI_SHA1 = {"enwik8": "57b8363b814821dc9d47aa4d41f58733519076b2",
             "enwik9": "2996e86fb978f93cca8f566cc56998923e7fe581"}


def copy_exact(src, dst, expected, prefix=False):
    size, digest = expected
    with dst.open("xb") as out:
        rest = size
        while rest:
            chunk = src.read(min(rest, 1 << 20))
            check(chunk, f"truncated {dst.name}")
            out.write(chunk)
            rest -= len(chunk)
        check(prefix or not src.read(1), f"extra data in {dst.name}")
    check(sha(dst) == digest, f"SHA-256 mismatch for {dst.name}")


def unpack(archive, folder, expected):
    # Never use paths supplied by a ZIP or tar as output paths.
    with contextlib.ExitStack() as stack:
        if zipfile.is_zipfile(archive):
            z = stack.enter_context(zipfile.ZipFile(archive))
            members = ((m.filename, m.file_size, m) for m in z.infolist() if not m.is_dir())
            reader = z.open
        else:
            z = stack.enter_context(tarfile.open(archive, mode="r:gz"))
            members = ((m.name, m.size, m) for m in z if m.isfile())
            reader = z.extractfile
        seen = set()
        for member, size, info in members:
            name = member.replace("\\", "/").split("/")[-1]
            if name not in expected:
                continue
            check(name not in seen and size == expected[name][0], f"unexpected member {name}")
            with reader(info) as src:
                copy_exact(src, folder / name, expected[name])
            seen.add(name)
        check(seen == expected.keys(), f"missing entries {set(expected) - seen}")


def obtain(args, name, folder, expected, work):
    urls = URLS[name]
    if args.archives:
        for url in urls:
            archive = args.archives / url.rsplit("/", 1)[1]
            if archive.is_file():
                print(f"Reading {archive.name}", flush=True)
                unpack(archive, folder, expected)
                return
    check(not args.offline, f"missing local archive for {name}")
    errors = []
    for index, url in enumerate(urls):
        archive = work / f"download-{index}"
        print(f"Fetching {url}", flush=True)
        try:
            with urllib.request.urlopen(url, timeout=90) as response, archive.open("xb") as out:
                check(response.geturl().startswith("https://"), "insecure redirect")
                while chunk := response.read(1 << 20):
                    check(out.tell() + len(chunk) <= 2 * SUITES[name][1] + 1048576,
                          "unexpected download length")
                    out.write(chunk)
        except (OSError, RuntimeError) as exc:
            errors.append(str(exc))
            continue
        if not (zipfile.is_zipfile(archive) or tarfile.is_tarfile(archive)):
            errors.append(f"{url} did not return an archive")
            continue
        # Treat an archive with different content as an error, even if a mirror exists.
        unpack(archive, folder, expected)
        return
    raise RuntimeError(f"Unable to fetch {name}. Use --archives. {errors}")


def prepare(args, name, expected):
    dest = args.directory / name
    single = name in WIKI_SHA1
    if not dest.exists():
        with tempfile.TemporaryDirectory(dir=args.directory, prefix=".preparing-") as tmp:
            work = Path(tmp)
            folder = work / "data"
            folder.mkdir()
            wiki9 = args.directory / "enwik9"
            if name == "silesia" and args.silesia:
                verify(args.silesia, name, expected)
                for filename in expected:
                    shutil.copyfile(args.silesia / filename, folder / filename)
            elif name == "enwik8" and wiki9.is_file():
                with wiki9.open("rb") as src:
                    copy_exact(src, folder / name, expected[name], prefix=True)
            else:
                obtain(args, name, folder, expected, work)
            source = folder / name if single else folder
            verify(source, name, expected)
            check(not dest.exists(), "output already exists")
            source.rename(dest)
    verify(dest, name, expected)
    if single:
        with dest.open("rb") as f:
            check(hashlib.file_digest(f, "sha1").hexdigest() == WIKI_SHA1[name],
                  f"{name} reference checksum mismatch")
    print(f"{name} {len(expected)} files {SUITES[name][1]:,} bytes SHA256 OK", flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory", nargs="?", type=Path, default=ROOT / "build/corpora")
    p.add_argument("--archives", type=Path, help="directory of original ZIP or tar.gz downloads")
    p.add_argument("--offline", action="store_true", help="disable all downloads")
    p.add_argument("--silesia", type=Path, help="existing directory with all 12 Silesia files")
    p.add_argument("--suites", nargs="+", choices=SUITES, default=list(SUITES))
    args = p.parse_args()
    args.directory.mkdir(exist_ok=True, parents=True)
    expected = manifests()
    # Derive enwik8 only when enwik9 is available and the prefix passes both digests.
    for name in ("canterbury", "calgary", "silesia", "enwik9", "enwik8"):
        if name in args.suites:
            prepare(args, name, expected[name])


if __name__ == "__main__":
    main()
