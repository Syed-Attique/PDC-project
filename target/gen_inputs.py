#!/usr/bin/env python3
"""Generate FZIMG inputs.

  seeds/  -> valid, NON-crashing files the fuzzer starts from
  pocs/   -> one proof-of-concept per planted bug (to verify the bugs are real;
             NEVER give these to the fuzzer, that would be cheating)

usage: python3 gen_inputs.py <out_dir>
"""
import struct
import sys
from pathlib import Path


def chunk(ctype: bytes, body: bytes, version: int) -> bytes:
    out = ctype + struct.pack("<H", len(body)) + body
    if version == 2:
        out += bytes([sum(body) & 0xFF])
    return out


def image(version: int, *chunks) -> bytes:
    return b"FZIMG" + bytes([version]) + b"".join(chunk(t, b, version) for t, b in chunks)


HEAD = (b"HEAD", struct.pack("<HH", 4, 4))                 # 4x4 = 16 pixels
PALT = (b"PALT", bytes([255, 0, 0, 0, 255, 0, 0, 0, 255, 255, 255, 255]))  # 4 colours
DATA_V1 = (b"DATA", bytes([0, 1, 2, 3] * 4))
DATA_V2 = (b"DATA", bytes([4, 0, 4, 1, 4, 2, 4, 3]))       # 4 runs of 4 = 16 pixels
TEXT = (b"TEXT", b"author\x00fuzzing-team-2026")
END = (b"END!", b"")

SEEDS = {
    "v1_full.fzi": image(1, HEAD, PALT, DATA_V1, TEXT, END),
    "v2_full.fzi": image(2, HEAD, PALT, DATA_V2, TEXT, END),
    "v1_min.fzi":  image(1, HEAD, END),
}

POCS = {
    "bug1_stack_overflow.fzi": image(1, HEAD, (b"TEXT", b"A" * 40 + b"\x00x"), END),
    "bug2_heap_oob_read.fzi":  image(1, HEAD, PALT, (b"DATA", bytes([0, 1, 2, 4])), END),
    "bug3_heap_oob_write.fzi": image(2, HEAD, PALT, (b"DATA", bytes([200, 0])), END),
    "bug4_use_after_free.fzi": image(1, HEAD, (b"TEXT", b"dbg\x00\xde\xad\xbe\xef"), END),
}


def main() -> None:
    root = Path(sys.argv[1])
    for sub, files in (("seeds", SEEDS), ("pocs", POCS)):
        d = root / sub
        d.mkdir(parents=True, exist_ok=True)
        for name, data in files.items():
            (d / name).write_bytes(data)
            print(f"{sub}/{name}: {len(data)} bytes")


if __name__ == "__main__":
    main()
