"""Comparisons in the Highway vector body: ``!=`` with a NaN, and
``==`` / ``!=`` between per-cell bools.

A comparison is one of the IEEE basic operations, defined exactly on
every backend (user manual, Numerical semantics: What must agree), so
``v != v`` is true and ``v == v`` false exactly where ``v`` is a NaN,
on the scalar paths and in the vector body alike.  Two ``bool`` values
compare with ``==`` and ``!=`` only (Types and promotion), and a
per-cell ``bool`` in the vector body, a mask, compares like one on the
scalar paths, also against a uniform ``bool`` (a local, or ``t > 0``
written inline) and under ``!`` and ``&&``.  Every backend and layout,
Fortran among them, is checked against the closed form of the
program, exactly.  The checks on the generated code pin the emitter's
spelling, an implementation choice the manual does not define: the
unordered ``hn::Not(hn::Eq(..))`` for ``!=`` on vectors (Highway's
``hn::Ne`` is the ordered comparison with AVX2 or AVX-512, false for a
NaN lane), ``hn::Xor`` for ``!=`` on masks, with an inline uniform
operand broadcast inside the comparison.
"""

import os
import pathlib
import re
import subprocess
import sys

import numpy as np
import pytest
from click.testing import CliRunner

from gelb.backends.highway import common
from gelb.compiler_pipeline import PipelineProfile, compile_source
from gelb.gelbc import cli
from gelb.tests.integration._toolchain import (
    requires_compiler, requires_cpp_highway_compiler,
    requires_gpu_cuda_cpp_compiler)
from gelb.utils.exceptions import GeLBExTypeError

netCDF4 = pytest.importorskip("netCDF4")

_ROOT = pathlib.Path(__file__).resolve().parents[3]
_GELB_RUN = _ROOT / "scripts" / "gelb-run"

NX = 67   # a vector body of eight lanes and a remainder
NY = 4
_X = np.arange(NX, dtype=np.float64)


def _run(directory, backend, source, layout=None):
    directory.mkdir()
    path = directory / "probe.gelb"
    path.write_text(source)
    env = dict(os.environ, GELB_PYTHON=sys.executable)
    if layout is not None:
        env["GELBC_EXTRA"] = f"--storage-layout {layout}"
    result = subprocess.run(
        [str(_GELB_RUN), "-b", backend, "-n", "1", "-w", "1", str(path)],
        cwd=directory, env=env, capture_output=True, text=True, timeout=600)
    assert result.returncode == 0, result.stdout + result.stderr
    with netCDF4.Dataset(next(directory.glob("*.nc"))) as nc:
        return {name: np.asarray(var[:]) for name, var in nc.variables.items()
                if name not in ("x", "y", "time")}


def _source(tmp_path, source, layout="soa"):
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "prog.gelb"
    path.write_text(source)
    out = tmp_path / "prog.cpp"
    result = CliRunner().invoke(
        cli, [str(path), "-o", str(out), "-b", "cpu_highway",
              "--storage-layout", layout])
    assert result.exit_code == 0, result.output
    return out.read_text()


def _skip_cbt_without_avx512(layout):
    if layout == "cbt" and not common._detect_avx512_available():
        pytest.skip("the cbt layout needs an AVX-512 host")


def _assert_field(data, name, expected):
    """The field ``name`` at the last step equals ``expected`` along x
    in every row."""
    field = data[name][-1]
    assert field.shape == (NY, NX)
    np.testing.assert_array_equal(
        field, np.broadcast_to(np.asarray(expected, dtype=np.float64),
                               field.shape))


CONFIGS = [
    pytest.param("cpu_fortran_serial", None, marks=requires_compiler,
                 id="fortran"),
    *(pytest.param("cpu_highway", layout, marks=requires_cpp_highway_compiler,
                   id=f"highway-{layout}")
      for layout in ("soa", "aos", "cbt")),
    pytest.param("gpu_cuda_cpp", None,
                 marks=[pytest.mark.gpu, requires_gpu_cuda_cpp_compiler],
                 id="cuda"),
]

# ``sqrt(real(x) - 31.5)`` is a NaN for x < 32 and a positive real from
# x = 32 on; the control subtracts without the square root.
_NAN_PROGRAMS = {
    "initializer": """\
simulation_description("!= and == with a run-time NaN, in an initializer");
lattices {{ lattice f(2, 2, real, {{{nx}, {ny}}}, {{false, false}}); }}
initializer Init {{
    real v = {value};
    f.out[x, y | 0] = real(v != v);
    f.out[x, y | 1] = real(v == v);
}}
dynamic Dyn {{ f.out[x, y | :] = f.in[x, y | :]; }}
gauge G -> (real ne, real eq) {{ ne = f.in[x, y | 0]; eq = f.in[x, y | 1]; }}
node_classes {{ node_class A(Init, Dyn, G); }}
geometry {{ nodes[:, :] = A; }}
""",
    "dynamic": """\
simulation_description("!= and == with a run-time NaN, in a dynamic");
lattices {{ lattice f(2, 2, real, {{{nx}, {ny}}}, {{false, false}}); }}
initializer Init {{ f.out[x, y | :] = {value}; }}
dynamic Dyn {{
    real v = f.in[x, y | 0];
    f.out[x, y | 0] = real(v != v);
    f.out[x, y | 1] = real(v == v);
}}
gauge G -> (real ne, real eq) {{ ne = f.in[x, y | 0]; eq = f.in[x, y | 1]; }}
node_classes {{ node_class A(Init, Dyn, G); }}
geometry {{ nodes[:, :] = A; }}
""",
    "gauge": """\
simulation_description("!= and == with a run-time NaN, in a gauge");
lattices {{ lattice f(2, 2, real, {{{nx}, {ny}}}, {{false, false}}); }}
initializer Init {{ f.out[x, y | :] = {value}; }}
dynamic Dyn {{ f.out[x, y | :] = f.in[x, y | :]; }}
gauge G -> (real ne, real eq) {{
    real v = f.in[x, y | 0];
    ne = real(v != v);
    eq = real(v == v);
}}
node_classes {{ node_class A(Init, Dyn, G); }}
geometry {{ nodes[:, :] = A; }}
""",
}

_NAN_VALUE = "sqrt(real(x) - 31.5)"
_FINITE_VALUE = "real(x) - 31.5"
IS_NAN = (_X < 32).astype(np.float64)


def _nan_program(block, with_nan):
    return _NAN_PROGRAMS[block].format(
        nx=NX, ny=NY, value=_NAN_VALUE if with_nan else _FINITE_VALUE)


@pytest.mark.parametrize("backend, layout", CONFIGS)
@pytest.mark.parametrize("block", ["initializer", "dynamic", "gauge"])
@pytest.mark.parametrize("with_nan", [True, False], ids=["nan", "control"])
def test_not_equal_is_true_for_a_nan(tmp_path, backend, layout, block,
                                     with_nan):
    """``v != v`` is 1 and ``v == v`` is 0 exactly in the cells where
    ``v`` is a NaN, whichever block computes it; the control without a
    NaN gives 0 and 1 everywhere."""
    _skip_cbt_without_avx512(layout)
    data = _run(tmp_path / "run", backend, _nan_program(block, with_nan),
                layout)
    expected = IS_NAN if with_nan else np.zeros(NX)
    _assert_field(data, "ne", expected)
    _assert_field(data, "eq", 1.0 - expected)


def test_not_equal_on_vectors_is_spelled_unordered(tmp_path):
    """The vector body spells ``!=`` as ``hn::Not(hn::Eq(..))`` and
    never ``hn::Ne``, the ordered comparison with AVX2 or AVX-512."""
    cpp = _source(tmp_path, _nan_program("dynamic", True))
    assert "hn::Not(hn::Eq(" in cpp
    assert "hn::Ne(" not in cpp


# Per-cell bools from f = x - 31.5: a is true from x = 32, b from x = 33,
# so a != b only at x = 32; c = (t > 0) is a uniform bool, true after
# the first step.
_BOOL_PROGRAM = """\
simulation_description("== and != between per-cell bools in the vector body");
lattices {{ lattice f(2, 2, real, {{{nx}, {ny}}}, {{false, false}}); }}
initializer Init {{ f.out[x, y | :] = real(x) - 31.5; }}
dynamic Dyn {{ f.out[x, y | :] = f.in[x, y | :]; }}
gauge G -> (real ne, real eq, real mixed, real notted, real anded,
            real inline_left, real inline_right) {{
    bool a = f.in[x, y | 0] > 0.0;
    bool b = f.in[x, y | 0] > 1.0;
    bool c = t > 0;
    ne = real(a != b);
    eq = real(a == b);
    mixed = real(c != b);
    notted = real(!(a == b));
    anded = real((a != b) && c);
    inline_left = real((t > 0) != b);     // a uniform bool operand, not a local
    inline_right = real(b == (t > 0));
}}
node_classes {{ node_class A(Init, Dyn, G); }}
geometry {{ nodes[:, :] = A; }}
"""

A = (_X > 31.5).astype(np.float64)
B = (_X > 32.5).astype(np.float64)


@pytest.mark.parametrize("backend, layout", CONFIGS)
def test_bool_locals_compare_with_equal_and_not_equal(tmp_path, backend,
                                                      layout):
    """``a != b`` and ``a == b`` between two per-cell bools build and
    give the scalar paths' values in the vector body, also against a
    uniform bool (a local, and ``t > 0`` written inline on either
    side), under ``!`` and inside ``&&``."""
    _skip_cbt_without_avx512(layout)
    data = _run(tmp_path / "run", backend, _BOOL_PROGRAM.format(nx=NX, ny=NY),
                layout)
    ne = np.abs(A - B)
    _assert_field(data, "ne", ne)
    _assert_field(data, "eq", 1.0 - ne)
    _assert_field(data, "mixed", 1.0 - B)        # c is true after step 1
    _assert_field(data, "notted", ne)
    _assert_field(data, "anded", ne)
    _assert_field(data, "inline_left", 1.0 - B)   # true != b
    _assert_field(data, "inline_right", B)        # b == true


def test_bool_comparisons_are_spelled_with_xor(tmp_path):
    """The vector body spells ``!=`` on masks as ``hn::Xor`` and ``==``
    as ``hn::Not(hn::Xor(..))``; an inline uniform bool operand is
    broadcast with ``hn::FirstN`` inside the comparison, on either
    side."""
    cpp = _source(tmp_path, _BOOL_PROGRAM.format(nx=NX, ny=NY))
    assert "hn::Not(hn::Xor(" in cpp
    assert "hn::Xor(" in cpp
    assert "hn::Xor(hn::FirstN(d, (" in cpp                    # (t > 0) != b
    assert re.search(r"hn::Not\(hn::Xor\(\w+, hn::FirstN\(d, \(", cpp)   # b == (t > 0)


_BOOL_VECTOR_SOURCE = f"""
simulation_description("Boolean casts in a vector body");
lattices {{ lattice f(2, 9, real, {{{NX}, {NY}}}, {{false, false}}); }}
initializer I {{
    f.out[x, y | 0] = 0.0;
    f.out[x, y | 1] = -0.0;
    f.out[x, y | 2] = 0.5;
    f.out[x, y | 3] = -0.5;
    f.out[x, y | 4] = 1.0e-310;
    f.out[x, y | 5] = exp(1000.0);
    f.out[x, y | 6] = -exp(1000.0);
    f.out[x, y | 7] = real(x) - 31.5;
    f.out[x, y | 8] = 2.0;
}}
dynamic D {{
    array[bool, 2] flags = bool(f.in[x, y | 1:2]);
    f.out[x, y | 0:7] = f.in[x, y | 0:7];
    f.out[x, y | 8] = real(flags[0]) + 2.0 * real(flags[1]);
}}
gauge VectorCast -> (real bits, real coord, real mask, real roundtrip, real pair) {{
    bool positive = f.in[x, y | 7] > 0.0;
    bool nan_or_positive = bool(sqrt(f.in[x, y | 7]));
    bits = real(bool(f.in[x, y | 0])) + 2.0 * real(bool(f.in[x, y | 1]))
         + 4.0 * real(bool(f.in[x, y | 2])) + 8.0 * real(bool(f.in[x, y | 3]))
         + 16.0 * real(bool(f.in[x, y | 4])) + 32.0 * real(bool(f.in[x, y | 5]))
         + 64.0 * real(bool(f.in[x, y | 6])) + 128.0 * real(nan_or_positive);
    coord = real(bool(x));
    mask = real(bool(positive));
    roundtrip = real(bool(int(positive)));
    pair = f.in[x, y | 8];
}}
node_classes {{ node_class A(I, D, VectorCast); }}
geometry {{ nodes[:, :] = A; }}
"""


@pytest.mark.parametrize('backend,layout', CONFIGS)
def test_bool_cast_vector_and_scalar_remainder(tmp_path, backend, layout):
    _skip_cbt_without_avx512(layout)
    data = _run(tmp_path / 'value', backend, _BOOL_VECTOR_SOURCE, layout)
    _assert_field(data, 'bits', 252)
    _assert_field(data, 'coord', _X != 0)
    _assert_field(data, 'mask', _X >= 32)
    _assert_field(data, 'roundtrip', _X >= 32)
    _assert_field(data, 'pair', 2)
    if layout in ('soa', 'cbt'):
        cpp = _source(tmp_path / 'emission', _BOOL_VECTOR_SOURCE, layout)
        assert re.search(r'// Gauge: VectorCast .* -- SIMD', cpp)
        assert not re.search(r'// Dynamic: D .* -- SIMD', cpp)
        assert 'hn::Not(hn::Eq(' in cpp
        assert 'hn::Ne(' not in cpp


@pytest.mark.parametrize('backend,layout', CONFIGS)
def test_inline_1d_sum_across_backends(tmp_path, backend, layout):
    _skip_cbt_without_avx512(layout)
    source = f"""
    simulation_description("Inline array reductions");
    global_constants {{
        const array[real, {{3, 3}}] M = {{{{1.0, 0.0, 0.0}}, {{0.0, 2.0, 0.0}}, {{0.0, 0.0, 3.0}}}};
    }}
    lattices {{ lattice f(2, 3, real, {{{NX}, {NY}}}, {{false, false}}); }}
    initializer I {{
        f.out[x, y | 0] = real(x);
        f.out[x, y | 1] = real(x) + 10.0;
        f.out[x, y | 2] = 2.0;
    }}
    dynamic D {{ f.out[x, y | :] = f.in[x, y | :]; }}
    gauge G -> (real a, real b, real c, real d, real e) {{
        array[real, 3] w = f.in[x, y | :];
        a = sum(real(f.in[x, y | 0:1] > 10.0));
        b = sum(real(f.in[x, y | 0:1] > {{10.0, 20.0}}));
        c = sum(w[1:]);
        d = sum(2.0 * w[1:]);
        e = sum(matmul(M, w));
    }}
    node_classes {{ node_class B(I, D, G); }}
    geometry {{ nodes[:, :] = B; }}
    """
    data = _run(tmp_path / 'values', backend, source, layout)
    for name, value in {
        'a': (_X > 10).astype(int) + (_X > 0),
        'b': 2 * (_X > 10),
        'c': _X + 12,
        'd': 2 * (_X + 12),
        'e': 3 * _X + 26,
    }.items():
        _assert_field(data, name, value)


@pytest.mark.parametrize('backend,layout', CONFIGS)
@pytest.mark.parametrize('q', [3, 9])
def test_array_scalar_comparisons_and_logicals(tmp_path, backend, layout, q):
    _skip_cbt_without_avx512(layout)
    ops = [('<', np.less), ('<=', np.less_equal), ('>', np.greater),
           ('>=', np.greater_equal), ('==', np.equal), ('!=', np.not_equal)]
    fields = []
    code = []
    for i, (op, compare) in enumerate(ops):
        for reverse in (False, True):
            name = f'o{i}_{int(reverse)}'
            arr, scalar = 'w', '10.0'
            left, right = (scalar, arr) if reverse else (arr, scalar)
            code.append(f'array[int, {q}] v{i}_{int(reverse)} = int({left} {op} {right});')
            temp = f'v{i}_{int(reverse)}'
            code.append(f'{name} = real({temp}[0] + 2 * {temp}[1]);')
            vals = [compare(10, a) if reverse else compare(a, 10)
                    for a in (_X, _X - 1)]
            fields.append((name, vals[0].astype(int) + 2 * vals[1]))
    source = f"""
    simulation_description("Element-wise comparisons");
    lattices {{
        lattice f(2, {q}, real, {{{NX}, {NY}}}, {{false, false}});
        lattice h(2, 2, real, {{{NX}, {NY}}}, {{false, false}});
    }}
    initializer I {{
        f.out[x, y | :] = 0.0;
        f.out[x, y | 0] = real(x);
        f.out[x, y | 1] = real(x) - 1.0;
        f.out[x, y | 2] = 2.0;
        h.out[x, y | :] = 0.0;
    }}
    dynamic D {{
        array[real, 2] r = real(f.in[x, y | 0:1] > 10.0);
        h.out[x, y | 0:1] = real(f.in[x, y | 0:1] > 10.0);
        f.out[x, y | :] = f.in[x, y | :];
        f.out[x, y | 2] = r[0] + 2.0;
    }}
    gauge G -> ({', '.join('real ' + n for n, _ in fields)}, real disp, real logic) {{
        array[real, {q}] w = f.in[x, y | :];
        {' '.join(code)}
        array[bool, 2] flags = (bool(f.in[x, y | 1:2]) == true && true) || false;
        array[bool, 2] negated = !flags;
        disp = h.in[x, y | 0] + 2.0 * h.in[x, y | 1];
        logic = real(negated[0]) + 2.0 * real(negated[1]);
    }}
    node_classes {{ node_class B(I, D, G); }}
    geometry {{ nodes[:, :] = B; }}
    """
    data = _run(tmp_path / 'values', backend, source, layout)
    for name, value in fields + [('disp', (_X > 10).astype(int) + 2 * (_X > 11)),
                                 ('logic', _X == 1)]:
        _assert_field(data, name, value)
    if layout in ('soa', 'cbt'):
        cpp = _source(tmp_path / 'emission', source, layout)
        assert re.search(r'// Dynamic: D .* -- SIMD', cpp)
        assert 'hn::Gt(' in cpp
        assert not re.search(r'// Gauge: G .* -- SIMD', cpp)


@pytest.mark.parametrize('backend,layout', CONFIGS)
def test_boolean_constant_arrays_and_scalar_where(tmp_path, backend, layout):
    _skip_cbt_without_avx512(layout)
    source = f"""
    simulation_description("Constant array comparisons");
    global_constants {{
        const array[real, {{2, 2}}] M = {{{{1.0, 2.0}}, {{3.0, 4.0}}}};
        const array[bool, {{2, 2}}] R = M > 2.0;
        const array[bool, {{2, 2}}] S = !(R && true);
        const array[int, 2] K = {{1, 2}};
        const array[bool, 2] T = K > 1.5;
    }}
    function Paint(int cell) -> (bool flag) {{
        array[int, 2] a = {{cell, 0}};
        array[bool, 2] bits = a > 32;
        flag = bits[0];
    }}
    lattices {{ lattice f(2, 1, real, {{{NX}, {NY}}}, {{false, false}}); }}
    initializer I {{ f.out[x, y | 0] = 0.0; }}
    dynamic D {{ f.out[x, y | 0] = f.in[x, y | 0]; }}
    gauge G -> (real v) {{ v = real(R[0, 0]) + 2.0 * real(R[1, 0])
                               + 4.0 * real(S[0, 0]) + 8.0 * real(T[1]); }}
    gauge Q -> (real v) {{ v = 1.0; }}
    node_classes {{ node_class B(I, D, Q); node_class C(I, D, G); }}
    geometry {{ nodes[:, :] = B; nodes[where Paint(x)] = C; }}
    """
    data = _run(tmp_path / 'values', backend, source, layout)
    _assert_field(data, 'v', np.where(_X > 32, 14.0, 1.0))


@requires_compiler
def test_fortran_runtime_2d_comparison(tmp_path):
    source = f"""
    simulation_description("Matrix comparison");
    lattices {{ lattice f(2, 1, real, {{{NX}, {NY}}}, {{false, false}}); }}
    initializer I {{ f.out[x, y | 0] = real(x); }}
    dynamic D {{ f.out[x, y | 0] = f.in[x, y | 0]; }}
    gauge G -> (real v) {{
        real a = f.in[x, y | 0];
        array[real, {{2, 2}}] m = {{{{a, 0.0}}, {{10.0, a - 1.0}}}};
        array[bool, {{2, 2}}] bits = m > 10.0;
        v = real(bits[0, 0]) + 2.0 * real(bits[1, 1]);
    }}
    node_classes {{ node_class B(I, D, G); }}
    geometry {{ nodes[:, :] = B; }}
    """
    data = _run(tmp_path / 'values', 'cpu_fortran_serial', source)
    _assert_field(data, 'v', (_X > 10).astype(int) + 2 * (_X > 11))


@pytest.mark.parametrize('backend,layout', CONFIGS)
def test_array_not_equal_has_unordered_nan_and_equal_zeros(tmp_path, backend, layout):
    _skip_cbt_without_avx512(layout)
    source = f"""
    simulation_description("Array comparisons of NaN and signed zeros");
    lattices {{ lattice f(2, 3, real, {{{NX}, {NY}}}, {{false, false}}); }}
    initializer I {{
        f.out[x, y | 0] = sqrt(real(x) - 31.5);
        f.out[x, y | 1] = -0.0;
        f.out[x, y | 2] = 0.0;
    }}
    dynamic D {{ f.out[x, y | :] = f.in[x, y | :]; }}
    gauge G -> (real v) {{
        array[real, 3] bits = real(f.in[x, y | :] != 0.0);
        v = bits[0] + 2.0 * bits[1] + 4.0 * bits[2];
    }}
    node_classes {{ node_class B(I, D, G); }}
    geometry {{ nodes[:, :] = B; }}
    """
    data = _run(tmp_path / 'values', backend, source, layout)
    _assert_field(data, 'v', 1.0)
    if layout in ('soa', 'cbt'):
        cpp = _source(tmp_path / 'emission', source, layout)
        assert re.search(r'// Gauge: G .* -- SIMD', cpp)
        assert 'hn::Not(hn::Eq(' in cpp
        assert 'hn::Ne(' not in cpp


@pytest.mark.parametrize('profile', list(PipelineProfile))
@pytest.mark.parametrize('declarations,paint,message', [
    (
        'array[bool, 3] bits = f.in[x | 0:1] > {10.0, 20.0};',
        '',
        r'shape \[3\].*shape \[2\]',
    ),
    (
        'array[real, 2] w = f.in[x | 0:1]; bool b = w > 10.0;',
        '',
        r'shape scalar.*shape \[2\]',
    ),
    (
        'array[bool, 2] a = {true, false}; array[bool, 3] c = {true, false, true};'
        ' array[bool, 2] b = a && c;',
        '',
        r'array\[bool, 2\].*array\[bool, 3\]',
    ),
    ('', 'nodes[where A > {0.0, 5.0}] = B;', 'where.*scalar bool'),
])
def test_misshaped_boolean_operations_are_rejected(profile, declarations, paint, message):
    source = f"""
    simulation_description("Reject a mis-shaped boolean operation");
    global_constants {{ const array[real, 2] A = {{1.0, 2.0}}; }}
    lattices {{ lattice f(1, 3, real, 8, false); }}
    initializer I {{ f.out[x | :] = 0.0; }}
    dynamic D {{ f.out[x | :] = f.in[x | :]; }}
    gauge G -> (real v) {{ {declarations} v = real(x); }}
    node_classes {{ node_class B(I, D, G); }}
    geometry {{ nodes[:] = B; {paint} }}
    """
    with pytest.raises(GeLBExTypeError, match=message) as error:
        compile_source(source, profile)
    line, column = error.value._source_location()
    assert line > 0 and column > 0
