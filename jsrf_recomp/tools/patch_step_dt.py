#!/usr/bin/env python3
"""Post-process generated recomp_*.c for true high-Hz (LOGIC_HZ > 60) steps.

1. Rewrite MEMF(0x1C4548) reads to jsrf_guest_dt().
   Leave the guest .rdata word as IEEE 1/60 — some paths compare its bit
   pattern; jsrf_guest_dt() still returns 1/LOGIC_HZ (via STEP_SCALE).

2. Guard loc_000636BB integer divides: with half-dt, ecx can be 0 and the
   recomp idiv raises STATUS_INTEGER_DIVIDE_BY_ZERO (0xC0000094). Clamp
   ecx to 1 before each idiv in that block.

3. Scale frame-unit skate constants (do NOT rewrite the .rdata words — they
   are also used in compares):
   - fmul MEMF(0x1CA428)  (cruise probe length 5.0) *= jsrf_step_scale()
   - fadd MEMF(0x1CD478)  (per-flip CD4 accel)      *= jsrf_step_scale()

Run after generate_code.py (or on an existing gen/ tree):

  python tools/patch_step_dt.py [path/to/gen]
"""
from __future__ import annotations

import pathlib
import re
import sys

PAT = re.compile(r"MEMF\(\s*0x0*1[Cc]4548\s*\)")

# Cruise probe / accel: only rewrite arithmetic uses, leave fcomp alone.
PROBE_FMUL = re.compile(
    r"fp_top\(\)\s*\*\s*MEMF\(\s*0x0*1[Cc]A428\s*\)"
    r"(?!\s*\*\s*jsrf_step_scale)"
)
PROBE_FMUL_REPL = "fp_top() * (MEMF(0x1CA428) * jsrf_step_scale())"
ACCEL_FADD = re.compile(
    r"fp_top\(\)\s*\+\s*MEMF\(\s*0x0*1[Cc]D478\s*\)"
    r"(?!\s*\*\s*jsrf_step_scale)"
)
ACCEL_FADD_REPL = "fp_top() + (MEMF(0x1CD478) * jsrf_step_scale())"

# loc_000636BB: insert ecx==0 guards before each idiv-style block.
GUARD_MARKER = "High-Hz dt: ecx can be 0"
IDIV_BLOCK = re.compile(
    r"(loc_000636BB:\s*;\s*\n"
    r"\s*eax = 0x3C;\s*\n"
    r"\s*fp_pop\(\);[^\n]*\n"
    r"\s*edx = \(\(int32_t\)eax < 0\) \? 0xFFFFFFFF : 0;[^\n]*\n)"
    r"(?!\s*/\* High-Hz dt:)",
    re.MULTILINE,
)
IDIV_FIRST = (
    "    /* High-Hz dt: ecx can be 0 here; avoid STATUS_INTEGER_DIVIDE_BY_ZERO. */\n"
    "    if (ecx == 0) ecx = 1;\n"
)
SECOND_IDIV = re.compile(
    r"(loc_000636BB:.*?ecx = eax;\s*\n)"
    r"(?!\s*if \(ecx == 0\))"
    r"(\s*eax = MEM32\(esi \+ 0x14D0\);)",
    re.DOTALL,
)
SECOND_GUARD = "    if (ecx == 0) ecx = 1;\n"


def patch_idiv_guard(text: str) -> tuple[str, int]:
    n = 0
    if GUARD_MARKER in text and "loc_000636BB" in text:
        if "if (ecx == 0) ecx = 1;" in text:
            return text, 0

    def inject_first(m: re.Match[str]) -> str:
        nonlocal n
        n += 1
        return m.group(1) + IDIV_FIRST

    text2, c1 = IDIV_BLOCK.subn(inject_first, text, count=1)
    n = c1

    def inject_second(m: re.Match[str]) -> str:
        nonlocal n
        n += 1
        return m.group(1) + SECOND_GUARD + m.group(2)

    text3, c2 = SECOND_IDIV.subn(inject_second, text2, count=1)
    n += c2
    return text3, n


def main() -> int:
    if len(sys.argv) > 1:
        root = pathlib.Path(sys.argv[1])
    else:
        root = pathlib.Path(__file__).resolve().parents[1] / "src" / "recomp" / "gen"
    if not root.is_dir():
        print(f"gen dir not found: {root}", file=sys.stderr)
        return 1
    n_files = n_hits = n_guards = n_probe = n_accel = 0
    types = root / "recomp_types.h"
    if types.is_file():
        th = types.read_text(encoding="utf-8", errors="ignore")
        if "jsrf_step_scale" not in th:
            th = th.replace(
                "float jsrf_guest_dt(void);",
                "float jsrf_guest_dt(void);\n"
                "float jsrf_step_scale(void);  "
                "/* 60/LOGIC_HZ; scales frame-unit skate step */",
            )
            types.write_text(th, encoding="utf-8")
            print(f"{types.name}: declared jsrf_step_scale")
    for path in sorted(root.glob("recomp_*.c")):
        text = path.read_text(encoding="utf-8", errors="ignore")
        new, k = PAT.subn("jsrf_guest_dt()", text)
        new, p = PROBE_FMUL.subn(PROBE_FMUL_REPL, new)
        new, a = ACCEL_FADD.subn(ACCEL_FADD_REPL, new)
        new2, g = patch_idiv_guard(new)
        if k or g or p or a:
            path.write_text(new2, encoding="utf-8")
            n_files += 1
            n_hits += k
            n_guards += g
            n_probe += p
            n_accel += a
            print(
                f"{path.name}: {k} dt-reads, {p} probe-fmuls, "
                f"{a} accel-fadds, idiv-guards={g}"
            )
    print(
        f"patched {n_hits} dt + {n_probe} probe + {n_accel} accel + "
        f"{n_guards} idiv guards in {n_files} files under {root}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
