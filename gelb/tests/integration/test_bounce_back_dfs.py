"""The wall intrinsic's values, guards, wrapping and full-way timing."""

import itertools

import numpy as np
import pytest

from gelb.tests.integration.test_tutorial_regressions import BACKENDS, run_source
from gelb.tests.integration._toolchain import requires_cpp_highway_compiler
from gelb.tests.integration.test_constant_coefficients import (
    CONFIGS as STREAMING_CONFIGS, _skip_cbt_without_avx512,
)


def probe_source(d, periodic, speed=1):
    # A wide x axis exercises Highway vector bodies, scalar heads and tails.
    sizes = [21, 4, 3][:d]
    velocities = list(itertools.product([0, speed, -speed], repeat=d))
    q = len(velocities)
    coords = ", ".join("xyz"[:d])
    axes = ["EX", "EY", "EZ"][:d]
    arrays = "\n".join(
        f"const array[real, {q}] {name} = {{" +
        ", ".join(str(v[a]) + ".0" for v in velocities) + "};"
        for a, name in enumerate(axes))
    shape = str(sizes[0]) if d == 1 else "{" + ", ".join(map(str, sizes)) + "}"
    per = [str(p).lower() for p in periodic]
    per = per[0] if d == 1 else "{" + ", ".join(per) + "}"
    vel = axes[0] if d == 1 else "{" + ", ".join(axes) + "}"
    fields = ", ".join(f"real p{i}" for i in range(q))
    writes = "\n".join(f"p{i} = f.in[{coords} | {i}];" for i in range(q))
    cell = " + ".join(f"{10**a}.0 * real({c})" for a, c in enumerate("xyz"[:d]))
    initial = "\n".join(f"f.out[{coords} | {i}] = {1000*i}.0 + ({cell});"
                         for i in range(q))
    source = f'''
simulation_description("guarded bounce back");
global_constants {{ {arrays} }}
lattices {{ lattice f({d}, {q}, real, {shape}, {per}); }}
initializer I {{ {initial} }}
dynamic D {{
    array[real, {q}] reflected = bounce_back_dfs(f, {coords}, {vel});
    f.out[{coords} | :] = reflected;
}}
gauge G -> ({fields}) {{ {writes} }}
node_classes {{ node_class B(I, D, G); }}
geometry {{ nodes[{", ".join(":" for _ in sizes)}] = B; }}
'''
    return source, sizes, velocities


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("d,periodic,speed", [
    (1, [False], 1), (1, [True], 2),
    (1, [False], 30), (1, [True], 30),
    (2, [False, False], 1), (2, [True, False], 2),
    (3, [False, False, False], 1), (3, [False, True, True], 1),
])
def test_guarded_values(tmp_path, backend, d, periodic, speed):
    source, sizes, velocities = probe_source(d, periodic, speed)
    data = run_source(tmp_path, backend, source, timesteps=3)
    values = np.stack([data[f"p{i}"][0] for i in range(len(velocities))], axis=-1)
    for step in range(1, 4):
        expected = np.empty_like(values)
        for cell in itertools.product(*(range(n) for n in sizes)):
            for i, v in enumerate(velocities):
                target = tuple(c + off for c, off in zip(cell, v))
                if any(not per and not 0 <= c < n
                       for c, n, per in zip(target, sizes, periodic)):
                    target = cell
                else:
                    target = tuple(c % n for c, n in zip(target, sizes))
                opposite = velocities.index(tuple(-off for off in v))
                expected[(*reversed(cell), i)] = values[(*reversed(target), opposite)]
        for i in range(len(velocities)):
            np.testing.assert_array_equal(data[f"p{i}"][step], expected[..., i])
        values = expected


@pytest.mark.parametrize("backend", BACKENDS)
def test_obstacle_returns_a_population_after_two_steps(tmp_path, backend):
    data = run_source(tmp_path, backend, """
simulation_description("full-way reflection at an interior obstacle");
global_constants { const array[real, 3] EX = {0.0, 1.0, -1.0}; }
lattices { lattice f(1, 3, real, 25, false); }
initializer I {
    f.out[x | 0] = 0.0;
    f.out[x | 1] = real(x == 10);
    f.out[x | 2] = 0.0;
}
dynamic Fluid {
    array[real, 3] pulled = upstream_dfs(f, x, EX);
    f.out[x | :] = pulled;
}
dynamic Wall { f.out[x | :] = bounce_back_dfs(f, x, EX); }
gauge G -> (real rightward, real leftward) {
    rightward = f.in[x | 1]; leftward = f.in[x | 2];
}
node_classes { node_class F(I, Fluid, G); node_class W(I, Wall, G); }
geometry { nodes[:] = F; nodes[0] = W; nodes[11] = W; nodes[24] = W; }
""", timesteps=3)
    expected_right = np.zeros((4, 25))
    expected_left = np.zeros((4, 25))
    expected_right[0, 10] = 1
    expected_left[1, 11] = 1
    expected_left[2, 10] = 1
    expected_left[3, 9] = 1
    np.testing.assert_array_equal(data["rightward"], expected_right)
    np.testing.assert_array_equal(data["leftward"], expected_left)


@pytest.mark.parametrize("backend", BACKENDS)
def test_bounce_back_in_a_gauge(tmp_path, backend):
    source, sizes, velocities = probe_source(2, [True, False])
    source = source.replace(
        "array[real, 9] reflected = bounce_back_dfs(f, x, y, {EX, EY});",
        "array[real, 9] reflected = f.in[x, y | :];")
    source = source.replace("p0 = f.in[x, y | 0];",
        "array[real, 9] bb = bounce_back_dfs(f, x, y, {EX, EY}); p0 = bb[0];")
    for i in range(1, 9):
        source = source.replace(f"p{i} = f.in[x, y | {i}];", f"p{i} = bb[{i}];")
    data = run_source(tmp_path, backend, source)
    for i, (dx, dy) in enumerate(velocities):
        opposite = velocities.index((-dx, -dy))
        expected = np.empty(tuple(reversed(sizes)))
        for y, x in np.ndindex(expected.shape):
            target = ((x + dx) % sizes[0], y + dy) if 0 <= y + dy < sizes[1] else (x, y)
            expected[y, x] = 1000*opposite + target[0] + 10*target[1]
        np.testing.assert_array_equal(data[f"p{i}"][0], expected)
        np.testing.assert_array_equal(data[f"p{i}"][1], expected)


@requires_cpp_highway_compiler
@pytest.mark.parametrize("layout", ["soa", "cbt"])
def test_highway_vector_paths(tmp_path, layout):
    from gelb.backends.highway.common import _detect_avx512_available
    from gelb.tests.integration.test_real_width_contract import _run, _generated
    if layout == "cbt" and not _detect_avx512_available():
        pytest.skip("CBT requires AVX-512")
    source, sizes, velocities = probe_source(2, [True, False])
    # Exercise the direct slice assignment, including periodic x-edge
    # tiles; the other value tests initialize an array from the call.
    source = source.replace(
        "array[real, 9] reflected = bounce_back_dfs(f, x, y, {EX, EY});\n"
        "    f.out[x, y | :] = reflected;",
        "f.out[x, y | :] = bounce_back_dfs(f, x, y, {EX, EY});")
    with _run(tmp_path, source, "cpu_highway", extra=f"--storage-layout {layout}") as data:
        for i, (dx, dy) in enumerate(velocities):
            opposite = velocities.index((-dx, -dy))
            for y, x in np.ndindex(tuple(reversed(sizes))):
                target = ((x + dx) % sizes[0], y + dy) if 0 <= y + dy < sizes[1] else (x, y)
                assert data[f"p{i}"][1, y, x] == 1000*opposite + target[0] + 10*target[1]
    code = _generated(tmp_path, "cpu_highway")
    assert "// x = SIMD body" in code
    if layout == "cbt":
        assert "hn::TwoTablesLookupLanes" in code


def _streaming_source(widths, intrinsic, moving_lid):
    d = len(widths)
    source, _, velocities = probe_source(d, [True] * d)
    for axis, (name, width) in enumerate(zip(('EX', 'EY', 'EZ'), widths)):
        values = ', '.join(str(v[axis]) for v in velocities)
        start = source.index(f'const array[real, {len(velocities)}] {name}')
        end = source.index(';', start)
        source = source[:start] + f'const array[{width}, {len(velocities)}] {name} = {{{values}}}' + source[end:]
    if intrinsic == 'upstream_dfs':
        source = source.replace('bounce_back_dfs(', 'upstream_dfs(')
    if moving_lid:
        source = source.replace('= reflected;', '= reflected + 0.125 * (EX * real(x));')
    return source


@pytest.mark.parametrize('backend,layout', STREAMING_CONFIGS)
@pytest.mark.parametrize('intrinsic,widths,moving_lid', [
    (intrinsic, widths, False)
    for intrinsic in ('upstream_dfs', 'bounce_back_dfs')
    for widths in (
        ('int32', 'int'), ('int', 'int32'), ('int8', 'int16'), ('int16', 'int8'),
        ('int', 'int64'), ('int64', 'int'), ('int32', 'real'), ('real', 'int32'),
        ('real32', 'real'), ('int8', 'int32', 'int'),
    )
] + [('bounce_back_dfs', ('int32', 'int'), True)])
def test_mixed_velocity_sets_match_uniform_controls(tmp_path, monkeypatch, backend, layout,
                                                    intrinsic, widths, moving_lid):
    _skip_cbt_without_avx512(layout)
    optimized = _streaming_source(widths, intrinsic, moving_lid)
    control = _streaming_source(('int',) * len(widths), intrinsic, moving_lid)
    if moving_lid:
        # EX also participates in arithmetic outside the velocity set.
        from gelb.compiler_pipeline import PipelineProfile, compile_source
        ast = compile_source(optimized, PipelineProfile.CODEGEN).ast
        ex = next(s for s in ast.global_constants.stmts if s.name.name == 'EX')
        assert ex.data_type.canonical_type.dtype == 'int32'
    results = []
    for name, source, plain in [
        ('mixed', optimized, False), ('mixed-plain', optimized, True),
        ('uniform-plain', control, True),
    ]:
        flags = [f'--storage-layout {layout}'] if layout else []
        if plain:
            flags += ['--no-slice-simplify', '--no-scalar-cse']
        monkeypatch.setenv('GELBC_EXTRA', ' '.join(flags))
        directory = tmp_path / name
        directory.mkdir()
        results.append(run_source(directory, backend, source, timesteps=2))
    expected = results[-1]
    for actual in results[:-1]:
        assert actual.keys() == expected.keys()
        for name, array in actual.items():
            assert (array.shape, array.dtype) == (expected[name].shape, expected[name].dtype)
            assert array.tobytes() == expected[name].tobytes(), name


@pytest.mark.parametrize('backend,layout', STREAMING_CONFIGS)
@pytest.mark.parametrize('case,dim,q,dtype,plain', [
    pytest.param('direct', 1, 3, 'real', False, id='d1q3'),
    pytest.param('direct', 2, 5, 'real', False, id='d2q5'),
    pytest.param('direct', 2, 5, 'real', True, id='d2q5-plain'),
    pytest.param('direct', 2, 9, 'real', False, id='d2q9'),
    pytest.param('direct', 2, 9, 'real', True, id='d2q9-plain'),
    pytest.param('direct', 3, 7, 'real', False, id='d3q7'),
    pytest.param('direct', 2, 5, 'real32', False, id='real32'),
    pytest.param('direct', 2, 5, 'int', False, id='int'),
    pytest.param('direct', 1, 3, 'int8', False, id='int8'),
    pytest.param('direct', 1, 3, 'bool', False, id='bool'),
    pytest.param('q9-literal', 2, 9, 'real', False, id='d2q9-literal'),
    *(pytest.param(case, 1, 3, dtype, False, id=case) for case, dtype in [
        ('expressions', 'real'), ('literal-locals', 'real'), ('two-lattices', 'real'),
        ('mixed', 'real'), ('bool-logical', 'bool'), ('widen', 'real32'),
        ('nonperiodic', 'real'), ('partial', 'real'), ('cast', 'real'),
        ('compare', 'real'), ('destructure', 'real'), ('gauge', 'real'),
        ('matrix', 'real'), ('bounce-positions', 'real'),
    ]),
])
def test_streaming_expression_matches_bound_fortran(tmp_path, monkeypatch, backend, layout,
                                                   case, dim, q, dtype, plain):
    _skip_cbt_without_avx512(layout)
    flags = [f'--storage-layout {layout}'] if layout else []
    if plain:
        flags.extend(['--no-slice-simplify', '--no-scalar-cse'])
    main = tmp_path / 'expression'
    main.mkdir()
    monkeypatch.setenv('GELBC_EXTRA', ' '.join(flags))
    actual = run_source(main, backend, _streaming_expression_source(case, dim, q, dtype),
                        timesteps=2)
    control = tmp_path / 'bound'
    control.mkdir()
    monkeypatch.delenv('GELBC_EXTRA')
    expected = run_source(control, 'cpu_fortran_serial',
                          _streaming_expression_source(case, dim, q, dtype, bound=True),
                          timesteps=2)
    fields = [name for name in expected if name.startswith('p')]
    assert fields and any(np.unique(expected[name][-1]).size > 1 for name in fields)
    for name in fields:
        a, b = actual[name], expected[name]
        assert (a.shape, a.dtype) == (b.shape, b.dtype)
        assert a.tobytes() == b.tobytes(), name


def _streaming_expression_source(case, dim, q, dtype, *, bound=False):
    coords = ', '.join('xyz'[:dim])
    axes = ('EX', 'EY', 'EZ')[:dim]
    velocities = [(0,) * dim]
    for axis in range(dim):
        for sign in (1, -1):
            velocities.append(tuple(sign if i == axis else 0 for i in range(dim)))
    if q == 9:
        velocities.extend(itertools.product((1, -1), repeat=2))
    constants = ' '.join(
        f'const array[int, {q}] {axis} = {{{", ".join(str(v[i]) for v in velocities)}}};'
        for i, axis in enumerate(axes)
    )
    velocity = axes[0] if dim == 1 else '{' + ', '.join(axes) + '}'
    shape = ('64', '{64, 8}', '{64, 8, 4}')[dim - 1]
    periodic = ('true', '{true, true}', '{true, true, true}')[dim - 1]
    bounds = ', '.join(':' for _ in range(dim))
    out, local = f'f.out[{coords} | :]', f'f.in[{coords} | :]'
    other = f'g.out[{coords} | :]'

    dynamic = {
        'direct': f'{out} = PULL;',
        'q9-literal': f'{out} = {{1.0, 0.5, 0.25, 1.0, 0.5, 1.0, 0.5, 0.25, 1.0}} * PULL;',
        'expressions': f'{out} = 2.0 * PULL + (-PULL + 1.0) + PULL + {local};',
        'literal-locals': (
            f'array[real, 3] a = PULL + {{1.0, 2.0, 3.0}}; '
            f'array[real, 3] b; b = PULL + {{4.0, 5.0, 6.0}}; {out} = a + b;'
        ),
        'two-lattices': f'{out} = 0.5 * (PULL + SECOND); {other} = g.in[{coords} | :];',
        'mixed': f'{out} = 0.5 * (PULL + BOUNCE);',
        'bool-logical': f'{out} = !PULL && {{true, true, false}};',
        'widen': f'{out} = {local}; {other} = PULL;',
        'nonperiodic': f'{out} = PULL;',
        'partial': f'{out} = {local}; g.out[x | 0] = 0.0; g.out[x | 1:3] = PULL;',
        'cast': f'{out} = {local}; {other} = real32(PULL);',
        'compare': f'{out} = {local}; {other} = PULL > 0.5;',
        'destructure': f'real a; real b; real c; {{a, b, c}} = 2.0 * PULL; {out} = {{c, a, b}};',
        'gauge': f'{out} = {local};',
        'matrix': (
            'array[real, {2, 3}] m = {{1.0, 2.0, 3.0}, {0.0, 0.0, 0.0}}; '
            f'm[1, :] = 2.0 * PULL; {out} = m[0, :] + PULL + m[1, :];'
        ),
        'bounce-positions': (
            f'{out} = BOUNCE; g.out[x | 0:2] = 2.0 * BOUNCE; '
            'g.out[x | 3:5] = {1.0, 0.5, 0.25} * BOUNCE;'
        ),
    }[case]
    other_type, other_q = {
        'two-lattices': ('real', q), 'widen': ('real', q), 'cast': ('real32', q),
        'compare': ('bool', q), 'partial': ('real', 4), 'bounce-positions': ('real', 6),
    }.get(case, (None, 0))

    def initial(lattice, count, kind, offset):
        cell = ' + '.join(f'{2 ** axis} * {coord}' for axis, coord in enumerate('xyz'[:dim]))
        return ' '.join(
            f'{lattice}.out[{coords} | {i}] = ' +
            ((f'mod({cell} + {i}, {i + 2}) == 0;') if kind == 'bool'
             else f'{kind}({cell} + {i + offset})' + (' * 0.25;' if kind == 'real' else ';'))
            for i in range(count)
        )

    lattice = f'lattice f({dim}, {q}, {dtype}, {shape}, '
    lattice += f'{"false" if case == "nonperiodic" else periodic});'
    initializer = initial('f', q, dtype, 0)
    if other_type is not None:
        lattice += f' lattice g({dim}, {other_q}, {other_type}, {shape}, {periodic});'
        initializer += initial('g', other_q, other_type, 7)

    readings = [('f', i) for i in range(q)]
    readings.extend(('g', i) for i in range(other_q))
    fields = [f'p{i}' for i in range(len(readings))]
    gauge = ' '.join(f'{name} = real({lat}.in[{coords} | {i}]);'
                     for name, (lat, i) in zip(fields, readings))
    if case == 'gauge':
        fields.append('pulled')
        gauge += ' pulled = sum(2.0 * PULL);'

    def place_reads(body):
        declarations = []
        for label, fn, lat in [('PULL', 'upstream_dfs', 'f'), ('SECOND', 'upstream_dfs', 'g'),
                               ('BOUNCE', 'bounce_back_dfs', 'f')]:
            if label in body:
                call = f'{fn}({lat}, {coords}, {velocity})'
                if bound:
                    name = label.lower()
                    declarations.append(f'array[{dtype}, {q}] {name} = {call};')
                    body = body.replace(label, name)
                else:
                    body = body.replace(label, call)
        return ' '.join([*declarations, body])

    wall = (f'dynamic Keep {{ {out} = {local}; }}' if case == 'nonperiodic' else '')
    wall_class = 'node_class Wall(I, Keep, G);' if wall else ''
    paint = 'nodes[0] = Wall; nodes[63] = Wall;' if wall else ''
    outputs = ', '.join(f'real {name}' for name in fields)
    return f'''
    simulation_description("streaming expressions");
    global_constants {{ {constants} }}
    lattices {{ {lattice} }}
    initializer I {{ {initializer} }}
    dynamic D {{ {place_reads(dynamic)} }}
    {wall}
    gauge G -> ({outputs}) {{ {place_reads(gauge)} }}
    node_classes {{ node_class Bulk(I, D, G); {wall_class} }}
    geometry {{ nodes[{bounds}] = Bulk; {paint} }}
    '''
