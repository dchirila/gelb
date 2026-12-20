"""Module-level constants and host-detection helpers for the
cpu_highway backend.

Shared by the concern modules that together form
:class:`~gelb.backends.stage3_backend_cpu_highway.HighwayCodeGenerator`:
the GeLB->C++ type maps, the CBT tile width, the NT-store threshold
machinery (L3 detection + env overrides), the AVX-512 probe behind the
``auto`` storage-layout heuristic, and the C++ identifier encoding.
"""

from __future__ import annotations

from gelb.type_table import UnifiedTypeTable as Types

import os
import struct
import sys
from pathlib import Path

from gelb.utils.toolchain import compiler_env, default_cxx


# ----------------------------------------------------------------------
# Type mapping: GeLB scalar dtype -> C++ type spelling
# ----------------------------------------------------------------------

def int64_literal(value: int) -> str:
    """The C++ spelling of an ``int64_t`` value.  A decimal literal
    takes the first of int, long, long long that holds it, so every
    value but the minimum is spelled bare; the minimum's magnitude is
    not a signed literal (the compilers read it as unsigned: g++ warns
    and keeps the value, nvcc rejects it in a braced initializer, and
    clang's negation keeps the wrong sign), so it is the negative
    maximum minus one.  A native literal must express its GeLB value."""
    value = int(value)
    if value == -2 ** 63:
        return '(-9223372036854775807LL - 1LL)'
    return str(value)


def int64_typed_literal(value: int) -> str:
    """The C++ spelling of an ``int64_t`` value that carries its width
    into an expression: a bare literal that fits an ``int`` is an
    ``int``, so ``(2147483647 * 2)`` overflows before the value reaches
    an int64 variable, where GeLB's ``int`` arithmetic gives
    4294967294.  The suffix makes it a long long; a negative value is
    parenthesised so that no caller writes ``--``, and the minimum is
    spelled as above.  Used where a folded constant's element is
    written into arithmetic (an unrolled array operation, a ``matmul``
    entry, a coefficient array)."""
    value = int(value)
    if value == -2 ** 63:
        return '(-9223372036854775807LL - 1LL)'
    return f'({value}LL)' if value < 0 else f'{value}LL'


_TYPE_MAP = Types.cpp

# Tile width for the cell-block-tiled (CBT) storage layout.  Equals the
# AVX-512 SIMD width (Vec8d = 8 doubles).  Storage shape under CBT:
# ``[buf][...y][x_tile][df][TILE]`` so that lane 0 of (x_tile, df) is
# 64-byte-aligned and a single ``Vec8d.load_a`` covers 8 consecutive
# cells of one DF.
_CBT_TILE = 8

# Streaming (nontemporal) store gate.  When the per-buffer byte count
# exceeds this threshold, lattice writes use ``Vec8d.store_nt`` (skip
# L1, write through the write-combining buffer) instead of
# ``Vec8d.store_a``.  Empirically on a Zen4 host with 32 MB L3:
#
#   buffer=19 MB  (LDC-2D N=512 D2Q9):  NT regresses 12x
#   buffer=44 MB  (TGV-3D N=64 D3Q19):  NT regresses 31%
#   buffer=333 MB (TGV-3D N=128 D3Q19): NT wins +47%
#
# The crossover is at ~4x L3.  When the buffer is only "marginally
# past L3" (1-2x L3), the just-written cache lines partially survive
# in L3 and warm the next-timestep reads; NT bypasses cache so this
# benefit is lost, and the gain from skipping write-allocate is
# smaller than the loss from cold next-timestep reads.  Only when
# the buffer is so large that the freshly-written lines are evicted
# anyway does NT become net-positive.
#
# The 4x multiplier is **empirically tuned on Zen4** and may not
# generalise.  Cross-machine validation (laptop CPU + ideally
# Intel Xeon / AMD EPYC) is required before publishing the
# heuristic; until then the same shape (some N*L3) is used on every
# host with L3 detected at codegen time.  Override via
# ``GELB_NT_STORE_THRESHOLD_BYTES`` env var if you have a different
# tuning point.

_NT_STORE_THRESHOLD_L3_MULTIPLIER = 4


def _positive_int_env(name: str) -> int | None:
    """Return a positive integer env-var value, or None if unset/invalid."""
    raw = os.environ.get(name)
    if raw is None:
        return None

    try:
        value = int(raw)
    except ValueError:
        return None

    return value if value > 0 else None


_RELATION_CACHE = 2
_FALLBACK_L3 = 32 * 1024 * 1024


def _cpu0_l3(records: bytes) -> int | None:
    """Find the cache covering bit zero of processor group zero."""
    # SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX header, CACHE_RELATIONSHIP
    # through GroupCount, then one or more GROUP_AFFINITY entries.
    cache = struct.Struct('<IIB3xI22xH')
    affinity = struct.Struct('@PH6x')
    offset = 0
    while offset + cache.size <= len(records):
        relation, size, level, capacity, count = cache.unpack_from(records, offset)
        end = offset + size
        if size < cache.size or end > len(records):
            break
        if relation == _RELATION_CACHE and level == 3 and capacity:
            # Older Windows versions have a single mask and no GroupCount.
            start = offset + cache.size
            for index in range(count or 1):
                entry = start + index * affinity.size
                if entry + affinity.size > end:
                    break
                mask, group = affinity.unpack_from(records, entry)
                if group == 0 and mask & 1:
                    return capacity
        offset = end
    return None


def _windows_l3_size_bytes() -> int | None:
    import ctypes
    from ctypes import wintypes

    query = ctypes.WinDLL('kernel32').GetLogicalProcessorInformationEx
    query.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
    query.restype = wintypes.BOOL
    length = wintypes.DWORD()
    query(_RELATION_CACHE, None, ctypes.byref(length))
    if length.value:
        buffer = ctypes.create_string_buffer(length.value)
        if query(_RELATION_CACHE, buffer, ctypes.byref(length)):
            return _cpu0_l3(buffer.raw[:length.value])
    return None


def _detect_l3_size_bytes() -> int:
    """Detect the host's L3 cache size in bytes.  Used to scale the
    NT-store activation threshold to the machine.  Falls back to
    32 MB (representative Zen4 L3 size) if all detection methods fail.

    Detection order:
      1. ``GELB_L3_SIZE_BYTES`` env var (test / override).
      On Windows, query the cache serving logical processor 0 and stop.
      On POSIX, continue with:
      2. ``getconf LEVEL3_CACHE_SIZE`` (POSIX standard, fast,
         returns bytes directly).
      3. ``/sys/devices/system/cpu/cpu0/cache/index3/size`` (Linux
         sysfs, format like ``32768K`` or ``32M``).
      4. ``sysctl -n hw.l3cachesize`` (macOS, returns bytes).
    """
    import subprocess

    # 1. Env var override.
    value = _positive_int_env('GELB_L3_SIZE_BYTES')
    if value is not None:
        return value

    if sys.platform == 'win32':
        try:
            return _windows_l3_size_bytes() or _FALLBACK_L3
        except (AttributeError, OSError):
            return _FALLBACK_L3

    # 2. getconf
    try:
        out = subprocess.check_output(
            ['getconf', 'LEVEL3_CACHE_SIZE'],
            stderr=subprocess.DEVNULL, timeout=2).decode().strip()
        v = int(out)
        if v > 0:
            return v
    except (OSError, subprocess.SubprocessError, ValueError):
        pass

    # 3. Linux sysfs
    sysfs = '/sys/devices/system/cpu/cpu0/cache/index3/size'
    try:
        with open(sysfs) as f:
            val = f.read().strip()
        if val.endswith('K'):
            return int(val[:-1]) * 1024
        if val.endswith('M'):
            return int(val[:-1]) * 1024 * 1024
        return int(val)
    except (OSError, ValueError):
        pass

    # 4. macOS sysctl
    try:
        out = subprocess.check_output(
            ['sysctl', '-n', 'hw.l3cachesize'],
            stderr=subprocess.DEVNULL, timeout=2).decode().strip()
        v = int(out)
        if v > 0:
            return v
    except (OSError, subprocess.SubprocessError, ValueError):
        pass

    # Conservative fallback for a representative Zen4 L3.
    return _FALLBACK_L3


# Preprocessed with the build's compiler and flags, this fails
# unless Highway's static target is one of its 512-bit x86 targets
# (AVX3, AVX3_DL, AVX3_ZEN4, AVX3_SPR, AVX10_2: the bits up to HWY_AVX3,
# third_party/highway/hwy/detect_targets.h), the ones that give
# CappedTag<double, 8> eight lanes.  Predefined AVX-512 macros are not
# enough: Highway also gates these targets on its SSE4 baseline, which
# needs AES and PCLMUL, so GCC's -march=x86-64-v4 and -mavx512f get the
# two-lane SSSE3 target.
_AVX3_PROBE = b'''#include "hwy/detect_targets.h"
#if (HWY_STATIC_TARGET & (HWY_AVX3 | (HWY_AVX3 - 1))) == 0
#error not a 512-bit Highway target
#endif
'''


def _detect_avx512_available() -> bool:
    """Return True iff ``GELB_CXX`` (clang++ on Windows, g++ elsewhere by default) with
    ``GELB_CXXFLAGS`` (default ``-march=native``) compiles Highway for
    AVX-512 (eight double lanes).

    This predicts the build gelb-run makes with the same settings, not
    every build: gelb-run's own compiler choice on macOS and its extra
    build options are not passed to the probe.  A False therefore does
    not prove that another build could not use CBT.

    Used by the ``auto`` storage-layout heuristic
    (``_decide_storage_layout``) to decide whether to default to CBT
    (AVX-512 only -- single-instruction ``valignq`` for cross-tile lane
    shifts wins over SoA's plain load) or to SoA, and by gelbc to
    reject ``--storage-layout cbt`` where CBT cannot work: its
    cross-tile shuffles assume eight lanes and give wrong results
    with fewer.

    Detection order (mirrors ``_detect_l3_size_bytes``):

      1. ``GELB_HAS_AVX512`` env var (``1`` / ``true`` / ``yes``
         force True; ``0`` / ``false`` / ``no`` force False).
         For testing and for cross-compilation scenarios where the
         build host's compiler doesn't reflect the deploy host's
         capabilities.
      2. Probe: preprocess ``_AVX3_PROBE`` with that compiler and
         those flags against the vendored Highway headers.  It
         succeeds iff Highway's static target has eight double lanes.
      3. Conservative fallback: assume **no** AVX-512 (returns
         False) if the probe fails or times out, or the Highway
         headers are missing (an installed wheel).  A wrong False is
         at most a missed optimisation (SoA instead of CBT), never a
         wrong result.

    Neither answer is trusted for correctness: every CBT program
    carries a ``static_assert`` on the lane count, so a CBT program
    compiled for a narrower target fails to compile instead of
    running wrongly.

    The first answer, including a failed probe, is cached for the
    process; a later change to the environment is not seen.
    """
    import subprocess

    cached = getattr(_detect_avx512_available, '_cached', None)
    if cached is not None:
        return cached

    # 1. Env var override.
    raw = os.environ.get('GELB_HAS_AVX512')
    if raw is not None:
        v = raw.strip().lower()
        if v in ('1', 'true', 'yes'):
            _detect_avx512_available._cached = True
            return True
        if v in ('0', 'false', 'no'):
            _detect_avx512_available._cached = False
            return False
        # Other / garbage values fall through.

    # 2. Compiler probe.
    # As in gelb-run: an empty GELB_CXX or GELB_CXXFLAGS counts as
    # unset, and the flags are split on whitespace.
    cxx = default_cxx()
    highway = Path(__file__).resolve().parents[3] / 'third_party' / 'highway'
    if (highway / 'hwy' / 'detect_targets.h').is_file():
        try:
            flags = (os.environ.get('GELB_CXXFLAGS') or '-march=native').split()
            probe = subprocess.run(
                [cxx, *flags, f'-I{highway}', '-x', 'c++', '-E', '-'],
                env=compiler_env(cxx),
                input=_AVX3_PROBE, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=10)
            result = probe.returncode == 0
            _detect_avx512_available._cached = result
            return result
        except (OSError, subprocess.SubprocessError, ValueError):
            pass

    # 3. Conservative fallback.
    _detect_avx512_available._cached = False
    return False


def _nt_store_threshold_l3_multiplier() -> int:
    """Return the NT-store activation L3-size multiplier.

    Default ``_NT_STORE_THRESHOLD_L3_MULTIPLIER`` (=4 -- tuned on Zen4
    and checked on an AVX2 laptop CPU in May 2026 cross-machine
    measurements).  Override via
    ``GELB_NT_STORE_THRESHOLD_L3_MULTIPLIER`` env var when porting to
    a host whose buffer-vs-cache crossover doesn't sit at 4x L3 -- for
    example on a CPU with very small L3 (older Xeon, mobile parts) or
    very large L3 (Sapphire Rapids, Genoa-X with VCache) the multiplier
    may need to be re-fit.  This knob is the convenient form;
    ``GELB_NT_STORE_THRESHOLD_BYTES`` is the absolute-bytes form (which
    bypasses both the multiplier and the L3-detection logic).
    """
    value = _positive_int_env('GELB_NT_STORE_THRESHOLD_L3_MULTIPLIER')
    if value is not None:
        return value
    return _NT_STORE_THRESHOLD_L3_MULTIPLIER


def _nt_store_threshold_bytes() -> int:
    """Return the NT-store activation threshold (bytes).  Computed
    once per process from the detected L3 size and the empirical
    multiplier; can be overridden via
    ``GELB_NT_STORE_THRESHOLD_BYTES`` (absolute) or
    ``GELB_NT_STORE_THRESHOLD_L3_MULTIPLIER`` (multiple of L3) env
    vars.  When both are set, the absolute-bytes form wins."""
    value = _positive_int_env('GELB_NT_STORE_THRESHOLD_BYTES')
    if value is not None:
        return value
    return _nt_store_threshold_l3_multiplier() * _detect_l3_size_bytes()


_NT_STORE_THRESHOLD_BYTES = _nt_store_threshold_bytes()


_NETCDF_TYPE_MAP = Types.netcdf_c


def _uname(name: str) -> str:
    """Encode a GeLB identifier for C++ emission.

    C++ is case-sensitive, so unlike the Fortran backend we don't
    need underscore escaping.  We just prefix ``g_`` to avoid
    clashing with C++ keywords / runtime symbols.
    """
    return f'g_{name}'


def _lname(name: str) -> str:
    """Internal lattice symbols cannot collide with ``g_`` user symbols.

    The source-name length also separates different lattice names when
    buffer/type suffixes are appended to this base.
    """
    return f'g0_{len(name)}_{name}'
