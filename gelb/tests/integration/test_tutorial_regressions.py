"""Compile and run compiler regressions on every backend: logical negation,
boolean locals, node classes that use different gauges on one lattice, and
the grouping of the power operator."""

import os
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest

from gelb.tests.integration._toolchain import (
    requires_compiler,
    requires_cpp_highway_compiler,
    requires_gpu_cuda_cpp_compiler,
)

netCDF4 = pytest.importorskip("netCDF4")
ROOT = Path(__file__).resolve().parents[3]
BACKENDS = [
    pytest.param("cpu_fortran_serial", marks=requires_compiler),
    pytest.param("cpu_highway", marks=requires_cpp_highway_compiler),
    pytest.param("gpu_cuda_cpp", marks=requires_gpu_cuda_cpp_compiler),
]


def run_source(tmp_path, backend, source, *, timesteps=1, write_every=1, python=None):
    path = tmp_path / "probe.gelb"
    path.write_text(source)
    result = subprocess.run(
        [str(ROOT / "scripts/gelb-run"), "-b", backend,
         "-n", str(timesteps), "-w", str(write_every), str(path)],
        cwd=tmp_path, env=dict(os.environ, GELB_PYTHON=python or sys.executable),
        capture_output=True, text=True, timeout=600,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    with netCDF4.Dataset(next(tmp_path.glob("*.nc"))) as nc:
        return {name: np.asarray(var[:]) for name, var in nc.variables.items()}


@pytest.mark.parametrize("backend", BACKENDS)
def test_logical_negation(tmp_path, backend):
    # Seventeen cells exercise both full SIMD chunks and the scalar tail.
    data = run_source(tmp_path, backend, """
simulation_description("logical negation");
lattices { lattice f(1, 1, real, 17, false); }
initializer I { f.out[x | 0] = real(x); }
dynamic D { f.out[x | 0] = real(!(f.in[x | 0] < 4.0)); }
gauge G -> (real value, real negated, real double_negated) {
    bool flag = t == 0;
    value = f.in[x | 0];
    negated = real(!flag);
    double_negated = real(!!flag);
}
node_classes { node_class B(I, D, G); }
geometry { nodes[:] = B; }
""")
    expected = (np.arange(17) >= 4).astype(float)
    np.testing.assert_array_equal(data["value"][-1], expected)
    np.testing.assert_array_equal(data["negated"][-1], np.ones(17))
    np.testing.assert_array_equal(data["double_negated"][-1], np.zeros(17))


@pytest.mark.parametrize("backend", BACKENDS)
def test_bool_locals(tmp_path, backend):
    data = run_source(tmp_path, backend, """
simulation_description("boolean locals in vector bodies");
lattices { lattice f(1, 4, real, 17, false); }
initializer I { f.out[x | :] = real(x); }
dynamic D {
    bool cond = f.in[x | 0] < 4.0;
    f.out[x | 0] = real(cond) * 10.0 + (1.0 - real(cond)) * 20.0;
    bool other;
    other = !cond;
    f.out[x | 1] = real(other);
    bool enabled = true;
    enabled = false;
    cond = (other || enabled) && (t > 0);
    f.out[x | 2] = real(cond);
    other = true;
    f.out[x | 3] = real(other);
}
gauge G -> (real chosen, real negated, real combined, real uniform) {
    chosen = f.in[x | 0];
    negated = f.in[x | 1];
    combined = f.in[x | 2];
    uniform = f.in[x | 3];
}
node_classes { node_class B(I, D, G); }
geometry { nodes[:] = B; }
""")
    high = np.arange(17) >= 4
    np.testing.assert_array_equal(data["chosen"][-1], np.where(high, 20, 10))
    np.testing.assert_array_equal(data["negated"][-1], high)
    np.testing.assert_array_equal(data["combined"][-1], high)
    np.testing.assert_array_equal(data["uniform"][-1], np.ones(17))


@pytest.mark.parametrize("backend", BACKENDS)
def test_mixed_gauges(tmp_path, backend):
    source = (ROOT / "gelb/tests/fixtures/regressions/mixed_gauges.gelb").read_text()
    data = run_source(tmp_path, backend, source)
    expected_local = np.ones((2, 8))
    expected_local[:, [2, 3]] = np.nan
    np.testing.assert_array_equal(data["local"], expected_local)
    for name, values in {"a": [7, 7], "b": [0, 9], "c": [0, 0]}.items():
        expected = np.full((2, 8), np.nan)
        expected[:, 2] = values
        assert name in data, f"missing output from the second gauge: {name}"
        np.testing.assert_array_equal(data[name], expected)


@pytest.mark.parametrize("backend", BACKENDS)
def test_mixed_gauges_dense_shared_output(tmp_path, backend):
    # Both classes have dense SIMD-sized runs and different gauge bodies.
    # The shared output must be declared once and filled by the right body.
    data = run_source(tmp_path, backend, """
simulation_description("different dense gauges with a shared output");
lattices { lattice f(1, 1, real, 34, false); }
initializer I { f.out[x | 0] = real(x); }
dynamic D { f.out[x | 0] = f.in[x | 0] + 1.0; }
gauge A -> (real shared, real first) {
    shared = f.in[x | 0]; first = shared * 2.0;
}
gauge B -> (real shared, real second) {
    shared = -f.in[x | 0]; second = shared * 3.0;
}
node_classes { node_class C1(I, D, A); node_class C2(I, D, B); }
geometry { nodes[:] = C1; nodes[17:33] = C2; }
""", timesteps=3, write_every=2)
    np.testing.assert_array_equal(data["time"], [0, 2, 3])
    expected = np.arange(34)[None, :] + np.array([0, 2, 3])[:, None]
    expected[:, 17:] *= -1
    np.testing.assert_array_equal(data["shared"], expected)
    for name, factor, absent in [("first", 2, slice(17, None)),
                                  ("second", 3, slice(None, 17))]:
        field = (expected * factor).astype(float)
        field[:, absent] = np.nan
        np.testing.assert_array_equal(data[name], field)


@pytest.mark.parametrize("backend", BACKENDS)
def test_power_precedence(tmp_path, backend):
    # ``^`` is right-associative and binds tighter than unary minus (tutorial,
    # "Expressions and control flow").  The operands are lattice values, so
    # nothing folds: the emitted code must group the operations itself.
    data = run_source(tmp_path, backend, """
simulation_description("power operator precedence");
lattices { lattice f(1, 3, real, 17, false); }
initializer I { f.out[x | :] = {2.0, 3.0, 2.0}; }
dynamic D { f.out[x | :] = f.in[x | :]; }
gauge G -> (real chained, real left_grouped, real right_grouped,
            real neg_power, real power_of_neg) {
    real a = f.in[x | 0];
    real b = f.in[x | 1];
    real c = f.in[x | 2];
    chained = a^b^c;
    left_grouped = (a^b)^c;
    right_grouped = a^(b^c);
    neg_power = -b^c;
    power_of_neg = (-b)^c;
}
node_classes { node_class B(I, D, G); }
geometry { nodes[:] = B; }
""")
    for name, value in {"chained": 512, "left_grouped": 64, "right_grouped": 512,
                        "neg_power": -9, "power_of_neg": 9}.items():
        np.testing.assert_array_equal(data[name], np.full((2, 17), value), err_msg=name)


INITIALIZATION_CONFIGS = [
    pytest.param("cpu_fortran_serial", None, id="fortran", marks=requires_compiler),
    pytest.param("cpu_highway", "soa", id="soa", marks=requires_cpp_highway_compiler),
    pytest.param("cpu_highway", "aos", id="aos", marks=requires_cpp_highway_compiler),
    pytest.param("cpu_highway", "cbt", id="cbt", marks=requires_cpp_highway_compiler),
    pytest.param("gpu_cuda_cpp", None, id="cuda", marks=requires_gpu_cuda_cpp_compiler),
]


def configure_initialization_run(monkeypatch, layout):
    from gelb.backends.highway import common

    if layout == "cbt":
        monkeypatch.setattr(common._detect_avx512_available, "_cached", None, raising=False)
        if not common._detect_avx512_available():
            pytest.skip("the cbt layout needs an AVX-512 host")
    monkeypatch.setenv("GELBC_EXTRA", f"--storage-layout {layout}" if layout else "")
    monkeypatch.setenv("OMP_NUM_THREADS", "4")


@pytest.mark.parametrize("backend,layout", INITIALIZATION_CONFIGS)
def test_single_cell_call_arguments(tmp_path, monkeypatch, backend, layout):
    configure_initialization_run(monkeypatch, layout)
    data = run_source(tmp_path, backend, """
simulation_description("calls on a single cell region");
lattices { lattice f(1, 1, real, 17, false); }
initializer I { f.out[x | 0] = 1.0; }
dynamic D { f.out[x | 0] = f.in[x | 0]; }
gauge G -> (int minus, int plus, int zero) {
    minus = abs(x - 5); plus = abs(x + 5); zero = abs(x);
}
node_classes { node_class B(I, D, G); node_class ONE(I, D, G); }
geometry { nodes[:] = B; nodes[0:0] = ONE; }
""")
    for name, expected in [("minus", 5), ("plus", 5), ("zero", 0)]:
        np.testing.assert_array_equal(data[name][:, 0], [expected, expected])


@pytest.mark.parametrize("backend,layout", INITIALIZATION_CONFIGS)
@pytest.mark.parametrize("kind,minimum", [("int8", -128), ("int16", -32768),
                                         ("int32", -2147483648)])
def test_narrow_constant_array_minima(tmp_path, monkeypatch, backend, layout, kind, minimum):
    configure_initialization_run(monkeypatch, layout)
    data = run_source(tmp_path, backend, f"""
simulation_description("narrow constant array reads");
global_constants {{
    const array[{kind}, 2] K = {{{minimum}, 1}};
    const array[{kind}, {{2, 2}}] K2 = {{{{{minimum}, 1}}, {{2, 3}}}};
}}
lattices {{ lattice f(1, 1, real, 17, false); }}
initializer I {{ f.out[x | 0] = 1.0; }}
dynamic D {{ f.out[x | 0] = f.in[x | 0]; }}
gauge G -> (int one, int two, int control) {{
    array[{kind}, 2] local = K;
    array[{kind}, 2] basis = {{1, 0}};
    array[{kind}, 2] product = matmul(K2, basis);
    one = local[0]; two = product[0]; control = product[1];
}}
node_classes {{ node_class B(I, D, G); }}
geometry {{ nodes[:] = B; }}
""")
    for name in ("one", "two"):
        np.testing.assert_array_equal(data[name], np.full((2, 17), minimum))
    np.testing.assert_array_equal(data["control"], np.full((2, 17), 2))


@pytest.mark.parametrize("backend,layout", INITIALIZATION_CONFIGS)
def test_initializer_reads_zero_timestep(tmp_path, monkeypatch, backend, layout):
    configure_initialization_run(monkeypatch, layout)
    if backend == "cpu_fortran_serial":
        monkeypatch.setenv("GELB_FFLAGS", "-O2 -finit-integer=12345")
    data = run_source(tmp_path, backend, """
simulation_description("timestep before initialization");
lattices { lattice f(1, 1, real, 17, false); }
initializer I { f.out[x | 0] = real(t) + 5.0; }
dynamic D { f.out[x | 0] = f.in[x | 0]; }
gauge G -> (real value) { value = f.in[x | 0]; }
node_classes { node_class B(I, D, G); }
geometry { nodes[:] = B; }
""", timesteps=3)
    np.testing.assert_array_equal(data["value"], np.full((4, 17), 5.0))


@pytest.mark.parametrize("backend,layout", INITIALIZATION_CONFIGS)
@pytest.mark.parametrize("mode", ["static_random", "masked_random", "masked_deterministic"])
def test_static_buffers_hold_initializer_values(tmp_path, monkeypatch, backend, layout, mode):
    configure_initialization_run(monkeypatch, layout)
    masked = mode.startswith("masked")
    drawing = mode != "masked_deterministic"
    initializer = "random()" if drawing else "37.25"
    static = "M(InitRand) masked" if masked else "STATIC_R(InitRand, G)"
    geometry = ("nodes[16:31] = M; nodes[32:32] = NB;" if masked
                else "nodes[0:15] = STATIC_R;")
    data = run_source(tmp_path, backend, f"""
simulation_description("static populations across swaps");
lattices {{ lattice f(1, 2, real, 64, false); }}
initializer InitRand {{ f.out[x | :] = {initializer}; }}
initializer InitZero {{ f.out[x | :] = 0.0; }}
dynamic Copy {{ f.out[x | :] = f.in[x | :]; }}
gauge G -> (real value) {{ value = f.in[x | 0]; }}
gauge GN -> (real value) {{ value = f.in[x - 1 | 0]; }}
node_classes {{
    node_class {static}; node_class B(InitZero, Copy, G);
    node_class NB(InitZero, Copy, GN);
}}
geometry {{ nodes[:] = B; {geometry} }}
""", timesteps=4, write_every=1)
    np.testing.assert_array_equal(data["time"], [0, 1, 2, 3, 4])
    values = data["value"][:, 32:33] if masked else data["value"][:, :16]
    if drawing:
        assert np.all((values[0] > 0.0) & (values[0] < 1.0))
        # Compare the bits, including the even/odd buffer swaps.
        for record in values[1:]:
            np.testing.assert_array_equal(record.view(np.uint64), values[0].view(np.uint64))
    else:
        np.testing.assert_array_equal(values, np.full((5, 1), 37.25))


@pytest.mark.parametrize("backend", BACKENDS)
def test_trt_poiseuille_steady_velocity(tmp_path, backend):
    program = ROOT / "examples/lbm/2d/poiseuille_flow_2d_trt.gelb"
    subprocess.run([str(ROOT / "scripts/gelb-run"), "-b", backend, "-D", "NX=8",
                    "-D", "NY=16", "-n", "80000", "-w", "80000", str(program)],
                   cwd=tmp_path, env=dict(os.environ, GELB_PYTHON=sys.executable,
                                          OMP_NUM_THREADS="1"), check=True, timeout=600)
    with netCDF4.Dataset(next(tmp_path.glob("*.nc"))) as nc:
        ux = np.asarray(nc["ux"][-1, 1:-1, :])
        rho = np.asarray(nc["rho"][-1, 1:-1, :])
    g, nu = 1e-5, (0.54 - 0.5) / 3
    y = np.arange(14) + 0.5
    parabola = g / (2 * nu) * y * (14 - y)
    expected = np.broadcast_to(parabola[:, None], ux.shape)
    assert np.linalg.norm(ux - expected) / np.linalg.norm(expected) < 1e-3
    midpoint = ux - 0.5 * g / rho
    assert np.linalg.norm(midpoint - expected) / np.linalg.norm(expected) < 1e-9


from gelb.tests.integration.test_simd_vector_body import CONFIGS as _MATRIX_DRAW_CONFIGS


@pytest.mark.parametrize('config', _MATRIX_DRAW_CONFIGS)
@pytest.mark.parametrize('strict', [False, True], ids=['default', 'strict'])
@pytest.mark.parametrize('form', ['declaration', 'expression', 'slice'])
def test_matrix_random_draws_match_scalar_order(tmp_path, config, strict, form):
    """Matrix draws consume one value per element, row by row, before the next draw."""
    from gelb.tests.integration.test_midware import _matrix_program
    from gelb.tests.integration.test_real_width_contract import _run
    bodies = {
        'declaration': 'array[real,{2,2}] m=random();',
        'expression': 'array[real,{2,2}] m; m=H+random();',
        'slice': 'array[real,{2,3}] m=0.; m[0:1,0:1]=random();',
    }
    matrix = bodies[form] + 'o0=m[0,0]; o1=m[0,1]; o2=m[1,0]; o3=m[1,1];'
    control = 'real a=random(); real b=random(); real c=random(); real d=random(); '
    control += ('o0=1.+a; o1=2.+b; o2=3.+c; o3=4.+d;' if form == 'expression' else
                'o0=a; o1=b; o2=c; o3=d;')
    backend = {'fortran':'cpu_fortran_serial', 'cuda':'gpu_cuda_cpp'}.get(config, 'cpu_highway')
    extra = f'--storage-layout {config}' if config in ('soa','aos','cbt') else ''
    runs = []
    for name, body in [('matrix', matrix), ('scalars', control)]:
        with _run(tmp_path/name, _matrix_program(body), backend, threads=1, strict_cuda=False,
                  extra=extra, run_args=('-s','7',* (('--strict-fp',) if strict else ()))) as nc:
            nc.set_auto_mask(False)
            runs.append([np.asarray(nc.variables[f'o{i}'][:]) for i in range(4)])
    for i, (actual, expected) in enumerate(zip(*runs)):
        assert actual.tobytes() == expected.tobytes(), i
        draw = actual - (i+1 if form == 'expression' else 0)
        assert np.all((draw >= 0) & (draw < 1))
    for i in range(4):
        for j in range(i):
            assert np.all(runs[0][i] != runs[0][j])
