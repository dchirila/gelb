"""Dead inliner stores can go away while observable evaluations stay."""

import pytest
from click.testing import CliRunner

from gelb.compiler_pipeline import compile_source, PipelineOptions, PipelineProfile
from gelb.frontend.ASTInvariantValidator import check_stage2
from gelb.gelb_ast import ASTNodes as A
from gelb.gelbc import cli
from gelb.midware.DeadStoreElimination import eliminate_dead_stores
from gelb.tests.test_utils import minimal_gelb_program_1d
from gelb.utils.exceptions import GeLBException


_MATRIX = 'function Matrix() -> (array[real, {2, 2}] o) { o = {{1.0, 2.0}, {3.0, 4.0}}; }'
_MATRIX_CASES = [
    pytest.param(
        _MATRIX + ' function F() -> (real r) { array[real, {2, 2}] q = Matrix(); r = q[1, 0]; }',
        'F()', id='nested-output'),
    pytest.param(
        _MATRIX + ' function Copy() -> (array[real, {2, 2}] o) { o = Matrix(); }'
        ' function F() -> (real r) { array[real, {2, 2}] q = Copy(); r = q[1, 0]; }',
        'F()', id='three-deep'),
    pytest.param(
        'function F(real a) -> (real r) { array[real, {2, 2}] q; q[0, 0] = 1.0;'
        ' q[0, 1] = a; q[1, 0] = 3.0; q[1, 1] = 4.0; r = a + 1.0; }',
        'F(real(x))', id='element-stores'),
    pytest.param(
        'function F(real a) -> (real r) {'
        ' const array[real, {2, 2}] q = {{1.0, 2.0}, {3.0, 4.0}}; r = a + q[0, 1]; }',
        'F(real(x))', id='constant-local'),
]


def _program(body, functions='', constants=''):
    return minimal_gelb_program_1d(global_constants_content=constants, gauge_content=body) + functions


def _compile(text, **options):
    return compile_source(text, PipelineProfile.CODEGEN, PipelineOptions(**options)).ast


def _inlined(block, suffix):
    return [stmt for stmt in block.stmts if isinstance(stmt, A.VariableDeclarationStmt_N)
            and getattr(stmt, 'inline_binding', None) is not None
            and stmt.name.name.endswith('_' + suffix)]


@pytest.mark.parametrize('plain', [False, True])
@pytest.mark.parametrize('functions,call', _MATRIX_CASES)
def test_dead_matrix_bindings_are_removed_before_emission(tmp_path, functions, call, plain):
    text = _program(f'val = int({call});', functions)
    ast = _compile(text, enable_slice_simplify=not plain, enable_scalar_cse=not plain)
    block = ast.gauges[0]
    assert not any(isinstance(stmt, A.VariableDeclarationStmt_N)
                   and stmt.data_type.canonical_type.rank == 2 for stmt in block.stmts)
    assert not any(isinstance(stmt, A.ArraySelectionAssignmentStmt_N) for stmt in block.stmts)
    check_stage2(ast)
    path = tmp_path / 'matrix.gelb'
    path.write_text(text)
    flags = ['--no-slice-simplify', '--no-scalar-cse'] if plain else []
    for backend, ext in [('cpu_highway', '.cpp'), ('gpu_cuda_cpp', '.cu')]:
        result = CliRunner().invoke(cli, [str(path), '-b', backend, '-o', str(path.with_suffix(ext)), *flags])
        assert result.exit_code == 0, (result.output, result.exception)


def test_dead_random_draw_is_kept_but_its_pure_consumer_is_removed():
    ast = _compile(_program(
        'val = F(x);',
        'function F(int a) -> (int r) { real draw = random(); real unused = draw * 2.0; r = a; }',
    ))
    block = ast.gauges[0]
    assert not _inlined(block, 'unused')
    assert any(isinstance(stmt, A.VariableDeclarationStmt_N)
               and isinstance(stmt.initial_value, A.IntrinsicFunctionCall_N)
               and stmt.initial_value.function_name == 'random' for stmt in block.stmts)
    check_stage2(ast)


@pytest.mark.parametrize('rhs', ['7 / a', 'mod(7, a)'])
def test_dead_runtime_integer_operations_keep_pending_declaration(rhs):
    ast = _compile(_program(
        'val = F(x);', f'function F(int a) -> (int r) {{ int unused; unused = {rhs}; r = a; }}',
    ))
    block = ast.gauges[0]
    decl, = _inlined(block, 'unused')
    assert decl.initial_value is None
    store, = [stmt for stmt in block.stmts if isinstance(stmt, A.VariableAssignmentStmt_N)
              and stmt.lhs.name == decl.name.name]
    assert isinstance(store.rhs, A.Div_N if rhs == '7 / a' else A.IntrinsicFunctionCall_N)
    check_stage2(ast)


def test_untyped_dead_division_is_retained():
    ast = _compile(_program('real unused = 7.0 / real(x + 1); val = x;'))
    block = ast.gauges[0]
    declaration = block.stmts[0]
    assert isinstance(declaration.initial_value, A.Div_N)
    declaration.inline_binding = 'local'
    divisor = declaration.initial_value
    dtype = divisor.canonical_type
    divisor.canonical_type = None
    eliminate_dead_stores(ast)
    assert block.stmts[0] is declaration
    divisor.canonical_type = dtype
    check_stage2(ast)


def test_unused_argument_keeps_lattice_access_validation():
    source = _program(
        'val = F(x, f.in[x + 10 | 0]);',
        'function F(int a, int b) -> (int r) { r = a; }',
    )
    ast = _compile(source)
    assert any(isinstance(stmt, A.VariableDeclarationStmt_N)
               and isinstance(stmt.initial_value, A.RectSelOfLatticeInDFs_N)
               for stmt in ast.gauges[0].stmts)
    with pytest.raises(GeLBException, match='Out-of-bounds lattice access'):
        _compile(source, require_stencils=True, require_geometry=True)


def test_unused_argument_keeps_streaming_lattice_read():
    text = _program(
        'val = F(x, upstream_dfs(f, x, EX));',
        'function F(int a, array[int, 3] b) -> (int r) { r = a; }',
        'const array[int, 3] EX = {0, 0, 0};',
    ).replace('lattice f(1, 1, int, 32, false)', 'lattice f(1, 3, int, 32, false)')
    ast = _compile(text)
    assert any(isinstance(stmt, A.VariableDeclarationStmt_N)
               and isinstance(stmt.initial_value, A.IntrinsicFunctionCall_N)
               and stmt.initial_value.function_name == 'upstream_dfs'
               for stmt in ast.gauges[0].stmts)
    check_stage2(ast)


def test_division_exposed_by_inlining_is_reported_before_dead_store_elimination():
    source = _program(
        'val = F(x, 0.0);',
        'function F(int a, real divisor) -> (int r) { real unused = 1.0 / divisor; r = a; }',
    )
    with pytest.raises(GeLBException, match='Division by zero'):
        _compile(source)


def test_user_declarations_and_local_constants_are_not_candidates():
    ast = _compile(_program('int unused = x + 1; const int k = 7; val = x;'))
    block = ast.gauges[0]
    assert {'unused', 'k'} <= {stmt.name.name for stmt in block.stmts
                              if isinstance(stmt, A.VariableDeclarationStmt_N)}
    check_stage2(ast)


def test_partial_store_keeps_the_whole_store_of_an_inlined_array():
    ast = _compile(_program(
        'val = int(F(real(x + 1)));',
        'function F(real a) -> (real r) { array[real, 3] w; w = W * a;'
        ' w[0] = 5.0; r = w[0] + w[1] + w[2]; }',
        'const array[real, 3] W = {1.0, 2.0, 4.0};',
    ))
    block = ast.gauges[0]
    declaration, = _inlined(block, 'w')
    name = declaration.name.name
    stores = [type(stmt) for stmt in block.stmts
              if (isinstance(stmt, A.VariableAssignmentStmt_N) and stmt.lhs.name == name)
              or (isinstance(stmt, A.ArraySelectionAssignmentStmt_N) and stmt.lhs.array_name.name == name)]
    assert stores == [A.VariableAssignmentStmt_N, A.ArraySelectionAssignmentStmt_N]
    check_stage2(ast)
