"""Reproducible, synthetic, little-endian timestamp column. No external data."""
import argparse
from array import array
from pathlib import Path
import sys

def generate(target, mib, gap=65521, period=1_000_000):
    if mib < 1 or gap < 0 or period < 1:
        raise ValueError("use positive sizes and intervals, nonnegative gap")
    count = mib * 131072
    start = 1_700_000_000_000_000_000
    # Use NumPy for speed when available. The integer expression is identical.
    try:
        import numpy as np
    except ImportError:
        np = None
    with Path(target).open("xb") as out:
        for a in range(0, count, 1 << 20):
            b = min(count, a + (1 << 20))
            if np is not None:
                x = np.arange(a, b, dtype=np.uint64)
                if gap:
                    x += x // gap
                x *= period
                x += start
                x.astype("<u8", copy=False).tofile(out)
            else:
                batch = array('Q', (start + (i + (i // gap if gap else 0)) * period
                                    for i in range(a, b)))
                if sys.byteorder != 'little':
                    batch.byteswap()
                batch.tofile(out)

if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output")
    p.add_argument("--mib", type=int, default=2048)
    p.add_argument("--gap", type=int, default=65521, help="drop every Nth sample (0 disables)")
    p.add_argument("--period", type=int, default=1_000_000, help="sample period in ns")
    args = p.parse_args()
    generate(args.output, args.mib, args.gap, args.period)
