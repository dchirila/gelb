"""Compiler diagnostic tests for invalid shapes, references, and matrices."""

import json
import os
import subprocess
import sys

import pytest

from gelb.compiler_pipeline import PipelineProfile, compile_source
from gelb.frontend.ImplicitsRefsClashPreventerVisitor import ImplicitsRefsClashPreventerVisitor
from gelb.frontend.stage1_frontend import get_ast
from gelb.utils.exceptions import GeLBExSymbolNotAllowedHere, GeLBExTypeError


_MATRIX = "const array[real, {2, 2}] M = {{2.0, -1.0}, {0.5, 3.0}};"


def _program(gauge, *, constants="", functions="", second_lattice=""):
    globals_block = f"global_constants {{ {constants} }}" if constants else ""
    return f'''simulation_description("Diagnostic checks");
{globals_block}
{functions}
lattices {{
  lattice f(1, 3, real, 16, true);
  {second_lattice}
}}
initializer Init {{ f.out[x | :] = 1.0 + real(x); }}
dynamic Step {{ f.out[x | :] = f.in[x | :]; }}
gauge Out -> (real v) {{
  {gauge}
}}
node_classes {{ node_class A(Init, Step, Out); }}
geometry {{ nodes[:] = A; }}
'''


def _gelbc(path, *, seed=1, machine=False):
    env = dict(os.environ, PYTHONHASHSEED=str(seed))
    env.pop("PYTEST_CURRENT_TEST", None)
    args = [sys.executable, "-P", "-m", "gelb.gelbc", str(path),
            "-b", "cpu_fortran_serial", "-o", str(path.with_suffix(".f90"))]
    if machine:
        args.append("--diagnostics-json")
    result = subprocess.run(args, cwd=path.parent, env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "Traceback" not in result.stdout + result.stderr
    return result


@pytest.mark.parametrize("profile", list(PipelineProfile))
@pytest.mark.parametrize(("call", "message"), [
    ("matmul(1.0, V)", "First argument to 'matmul' must be a 2D array"),
    ("matmul(V, V)", "First argument to 'matmul' must be a 2D array"),
    ("matmul(M, 1.0)", "Second argument to 'matmul' must be a 1D or 2D array"),
    ("matmul(M, f.in[x | 2:2])", "Second argument to 'matmul' must be a 1D or 2D array"),
])
def test_matmul_invalid_ranks_are_located(profile, call, message):
    source = _program(
        f"array[real, 2] r = {call}; v = r[0];",
        constants=_MATRIX + "const array[real, 2] V = {1.0, 4.0};",
    )
    with pytest.raises(GeLBExTypeError, match=message) as error:
        compile_source(source, profile)
    line, column = error.value._source_location()
    assert source.splitlines()[line - 1][column:].startswith(call)


@pytest.mark.parametrize(("declaration", "needles"), [
    ("v = w[Ix(4)];", ["the call Ix(4)"]),
    ("array[real, 3] u = w[Lo():Hi()]; v = u[0];", ["the call Lo()", "the call Hi()"]),
])
def test_folded_index_error_names_each_bound_call_once(declaration, needles):
    source = _program(
        "array[real, 3] w = {1.0, 2.0, 3.0}; " + declaration,
        functions="function Ix(int k) -> (int r) { r = k; }\n"
        "function Lo() -> (int r) { r = 3; }\nfunction Hi() -> (int r) { r = 5; }",
    )
    with pytest.raises(GeLBExTypeError, match="Array index range") as error:
        compile_source(source, PipelineProfile.CODEGEN)
    text = str(error.value)
    for needle in needles:
        assert text.count(needle) == 1
    assert [text.index(needle) for needle in needles] == sorted(text.index(needle) for needle in needles)


@pytest.mark.parametrize("index", ["i - i", "j + i - j"])
@pytest.mark.parametrize("seed", [1, 2, 7, 11])
def test_array_index_error_marks_first_reference_in_source(tmp_path, index, seed):
    function = f"function F(int i, int j) -> (real r) {{ array[real, 3] w = {{1.0, 2.0, 3.0}}; r = w[{index}]; }}"
    source = _program("v = F(x, x);", functions=function)
    path = tmp_path / "source.gelb"
    path.write_text(source)
    line = source.splitlines().index(function)
    column = function.index(f"w[{index}") + 2
    text = _gelbc(path, seed=seed)
    assert f"{line + 1:>4}->{function}" in text.stdout
    assert " " * (column + 6) + "^^\n" in text.stdout.split(function, 1)[1]
    result = _gelbc(path, seed=seed, machine=True)
    [error] = json.loads(result.stdout)["diagnostics"]
    assert error["range"] == {
        "startLine": line, "startCol": column, "endLine": line, "endCol": column + 1,
    }


@pytest.mark.parametrize("seed", [1, 2, 7, 11])
@pytest.mark.parametrize(("source", "expected"), [
    (_program("v = zzz_missing + aaa_missing + zzz_missing;"), "zzz_missing"),
    (_program("v = F();",
              functions="function F() -> (real r) { r = real(y + x + t + y); }"), "y"),
])
def test_undefined_references_report_first_in_source_order(tmp_path, seed, source, expected):
    path = tmp_path / "source.gelb"
    path.write_text(source)
    line, column = next(
        (i, text.index(expected, text.index(" = ")))
        for i, text in enumerate(source.splitlines())
        if " = " in text and expected in text.split(" = ", 1)[1]
    )
    result = _gelbc(path, seed=seed, machine=True)
    [error] = json.loads(result.stdout)["diagnostics"]
    assert f"You mention {expected}." in error["message"]
    assert error["range"]["startLine"] == line
    assert error["range"]["startCol"] == column


def test_geometry_reports_first_implicit_clash_in_source_order(monkeypatch):
    # Geometry permits coordinates such as x, but rejects every reference to t.
    source = _program("v = f.in[x | 0];").replace(
        "nodes[:] = A;", "nodes[:] = A; nodes[where t + x + t > 0] = A;",
    )
    ast = get_ast("gelb_program", source)
    paint = ast.geometry.stmts.elements[-1]
    refs = sorted(paint.get_referenced_symbols(),
                  key=lambda ref: ref.code_range.start_col, reverse=True)
    # Make the input order independent of the set's iteration on this host.
    monkeypatch.setattr(paint, "get_referenced_symbols", lambda: refs)
    time_refs = [ref for ref in refs if ref.name == "t"]
    assert len(time_refs) == 2
    with pytest.raises(GeLBExSymbolNotAllowedHere, match="time-dependent geometry") as error:
        ImplicitsRefsClashPreventerVisitor().visitGeometryBlock_N(ast.geometry, ast)
    assert error.value._source_location() == (
        time_refs[-1].code_range.start_line, time_refs[-1].code_range.start_col,
    )


@pytest.mark.parametrize(("lattice", "problem"), [
    ("lattice g(1, 1, real, 32, true);", "grid_size"),
    ("lattice g(1, 1, real, 16, false);", "periodicity"),
])
def test_lattice_consistency_error_points_at_offending_declaration(tmp_path, lattice, problem):
    source = _program("v = f.in[x | 0];", second_lattice=lattice)
    line = source.splitlines().index("  " + lattice)
    path = tmp_path / "source.gelb"
    path.write_text(source)

    text = _gelbc(path)
    assert f"{line + 1:>4}->  {lattice}" in text.stdout
    assert f"Lattice 'g' has different {problem} than lattice 'f'." in text.stdout
    assert "[Hint] All lattices must have identical" in text.stdout
    assert "(Identifier" not in text.stdout and "(CodeRange" not in text.stdout

    machine = _gelbc(path, machine=True)
    [error] = json.loads(machine.stdout)["diagnostics"]
    assert error["range"] == {
        "startLine": line, "startCol": 2, "endLine": line, "endCol": 2 + len(lattice),
    }
    assert "(Identifier" not in machine.stdout and "(CodeRange" not in machine.stdout


@pytest.mark.parametrize("arg", ["M", "{{1.0, 2.0}, {2.0, 4.0}}"])
def test_singular_inverse_is_a_located_type_error(arg):
    call = f"inverse({arg})"
    source = _program("v = R[0, 0];", constants=
        "const array[real, {2, 2}] M = {{1.0, 2.0}, {2.0, 4.0}}; "
        f"const array[real, {{2, 2}}] R = {call};")
    with pytest.raises(GeLBExTypeError, match="Singular matrix: cannot compute inverse") as error:
        compile_source(source, PipelineProfile.CODEGEN)
    line, column = error.value._source_location()
    assert source.splitlines()[line - 1][column:].startswith(call)


@pytest.mark.parametrize("profile", list(PipelineProfile))
@pytest.mark.parametrize("name", ["inverse", "determinant"])
@pytest.mark.parametrize("argument", ["M", "local_matrix"])
def test_unfolded_matrix_intrinsics_report_where_to_compute_them(profile, name, argument):
    call = f"{name}({argument})"
    statement = f"array[real, {{2, 2}}] R = {call}; v = R[0, 0];" if name == "inverse" else f"v = {call};"
    source = _program(
        "array[real, {2, 2}] local_matrix = M * f.in[x | 0]; " + statement,
        constants=_MATRIX,
    )
    with pytest.raises(GeLBExTypeError, match=f"Evaluate {name}\\(\\) in global_constants") as error:
        compile_source(source, profile)
    line, column = error.value._source_location()
    assert source.splitlines()[line - 1][column:].startswith(call)


@pytest.mark.parametrize("profile", list(PipelineProfile))
def test_global_matrix_intrinsics_still_fold(profile):
    source = _program("v = d + R[0, 0];", constants=_MATRIX +
        "const array[real, {2, 2}] R = inverse(M); const real d = determinant(M);")
    compile_source(source, profile)


@pytest.mark.parametrize(("name", "declaration"), [
    ("inverse", "const array[real, {2, 2}] R = inverse(M / (1.0 - 1.0));"),
    ("determinant", "const real D = determinant(M / (1.0 - 1.0));"),
])
def test_unfolded_matrix_diagnostic_also_fits_global_constants(name, declaration):
    source = _program("v = f.in[x | 0];", constants=_MATRIX + declaration)
    with pytest.raises(GeLBExTypeError, match=rf"Cannot evaluate {name}\(\) at compile time") as error:
        compile_source(source, PipelineProfile.CODEGEN)
    assert "in a block" not in str(error.value)
    assert f"Evaluate {name}() in global_constants" in str(error.value)
    line, column = error.value._source_location()
    assert source.splitlines()[line - 1][column:].startswith(f"{name}(")


@pytest.mark.parametrize("profile", list(PipelineProfile))
def test_global_matrix_intrinsics_fold_array_expressions(profile):
    constants = (_MATRIX + "const array[real, {2, 2}] R = inverse(2.0 * M); "
                 "const array[real, {2, 2}] S = inverse(-M); "
                 "const real D = determinant(M + M);")
    compile_source(_program("v = R[0, 0] + S[0, 0] + D;", constants=constants), profile)


@pytest.mark.parametrize('profile', list(PipelineProfile))
@pytest.mark.parametrize('rank', [3, 16])
@pytest.mark.parametrize('scope', ['global', 'initializer', 'dynamic', 'gauge', 'parameter', 'output'])
def test_declared_rank_limit_before_type_inference(profile, rank, scope):
    """The rank limit covers declarations and signatures in every profile."""
    shape = '{' + ', '.join(['2'] * rank) + '}'
    dtype = f'array[real, {shape}]'
    source = _program('v = 1.0;')
    if scope == 'global':
        # Pass 15 rejects the type before checking the initializer's shape.
        source = _program('v = 1.0;', constants=f'const {dtype} M = {{1.0, 2.0}};')
    elif scope == 'parameter':
        source = _program('v = 1.0;', functions=f'function F({dtype} m) -> (real r) {{ r = 0.0; }}')
    elif scope == 'output':
        source = _program('v = 1.0;', functions=f'function F() -> ({dtype} r) {{ r = 0.0; }}')
    else:
        anchor = {'initializer': 'initializer Init {', 'dynamic': 'dynamic Step {',
                  'gauge': 'gauge Out -> (real v) {'}[scope]
        source = source.replace(anchor, anchor + f' {dtype} m;')
    with pytest.raises(GeLBExTypeError, match=rf'Arrays have rank at most 2 \(got {rank} dimensions\)') as error:
        compile_source(source, profile)
    line, column = error.value._source_location()
    assert source.splitlines()[line - 1][column:].startswith(dtype)


@pytest.mark.parametrize('profile', list(PipelineProfile))
@pytest.mark.parametrize('rank', [3, 4])
def test_bare_literal_rank_limit_remains_reachable(profile, rank):
    """An undeclared higher-rank literal still reaches the literal validator."""
    value = '{1.0, 2.0}'
    for _ in range(rank - 1):
        value = '{' + value + ', ' + value + '}'
    with pytest.raises(GeLBExTypeError, match='Array literals have rank at most 2'):
        compile_source(_program(f'v = sum({value});'), profile)


@pytest.mark.parametrize('profile', list(PipelineProfile))
@pytest.mark.parametrize('rhs', ['m', '{{1.0, 2.0}, {3.0, 4.0}}'])
def test_destructuring_matrix_names_its_rank(profile, rhs):
    """A matrix is not a one-dimensional destructuring source."""
    body = 'array[real, {2, 2}] m = 1.0; real a; real b; ' + f'{{a, b}} = {rhs}; v = a;'
    with pytest.raises(GeLBExTypeError, match='Destructuring RHS must be a 1D array; got an array with 2 dimensions'):
        compile_source(_program(body), profile)


@pytest.mark.parametrize('profile', list(PipelineProfile))
@pytest.mark.parametrize('name', ['m', 'M'], ids=['local', 'global'])
@pytest.mark.parametrize('index', ['1', '0:1'], ids=['element', 'slice'])
@pytest.mark.parametrize('store', [False, True], ids=['read', 'store'])
def test_matrix_selection_requires_an_index_for_each_axis(profile, name, index, store):
    """Both reads and stores must name every axis before shape reduction."""
    selection = f'{name}[{index}]'
    use = f'{selection} = 1.0; v = 0.0;' if store else f'v = sum({selection});'
    source = _program('array[real, {2, 2}] m = M; ' + use, constants=_MATRIX)
    with pytest.raises(GeLBExTypeError, match=f"Cannot index 2D array '{name}' with 1 indices") as error:
        compile_source(source, profile)
    line, column = error.value._source_location()
    assert source.splitlines()[line - 1][column:].startswith(selection)
    assert 'Add 1 index(es)' in str(error.value)


@pytest.mark.parametrize('backend', ['cpu_fortran_serial', 'cpu_highway', 'gpu_cuda_cpp'])
@pytest.mark.parametrize('name', ['m', 'M'], ids=['local', 'global'])
@pytest.mark.parametrize('index', ['1', '0:1'], ids=['element', 'slice'])
@pytest.mark.parametrize('store', [False, True], ids=['read', 'store'])
def test_matrix_missing_axis_is_located_before_backend_emission(tmp_path, backend, name, index, store):
    selection = f'{name}[{index}]'
    use = f'{selection} = 1.0; v = 0.0;' if store else f'v = sum({selection});'
    path = tmp_path / 'source.gelb'
    path.write_text(_program('array[real, {2, 2}] m = M; ' + use, constants=_MATRIX))
    output = tmp_path / 'generated'
    env = dict(os.environ)
    env.pop('PYTEST_CURRENT_TEST', None)
    result = subprocess.run(
        [sys.executable, '-P', '-m', 'gelb.gelbc', str(path), '-b', backend, '-o', str(output)],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 1
    assert f"Cannot index 2D array '{name}' with 1 indices" in result.stdout
    assert '[Problem]' in result.stdout and '->' in result.stdout
    assert 'Traceback' not in result.stdout + result.stderr
    assert not output.exists()
