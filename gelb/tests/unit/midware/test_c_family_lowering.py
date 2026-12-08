"""C-family preparation preserves Stage 2 and registers typed, ordered lifts."""

import copy
import pickle

import pytest
from click.testing import CliRunner

from gelb import compiler_pipeline as pipeline
from gelb.frontend.ASTInvariantValidator import check_c_lowering, check_stage2
from gelb.gelb_ast import ASTNodes as A
from gelb.midware.c_family_lowering import (
    expand_literal_slice_stores, lift_matmul_args, lift_upstream_dfs, prepare_c_family_ast,
)
from gelb.tests.test_utils import minimal_gelb_program_1d
from gelb.utils.exceptions import GeLBInternalInvariantError


def source(kind='real', body=None):
    body = body or f'''array[{kind}, N] a = {{ {kind}(x), {kind}(1) }};
        array[{kind}, N] r = matmul(M, matmul(M, a + a));
        r = matmul(M, a + a); val = int(r[0]);'''
    return minimal_gelb_program_1d(gauge_content=body) + f'''
        global_constants {{ const int N = 2;
          const array[{kind}, {{2, 2}}] M = {{{{1, 0}}, {{0, 1}}}}; }}
    '''


def stage2(text=None, **options):
    return pipeline.compile_source(text or source(), pipeline.PipelineProfile.CODEGEN,
                                   pipeline.PipelineOptions(**options)).ast


def temps(block):
    return [s for s in block.stmts if isinstance(s, A.VariableDeclarationStmt_N)
            and s.name.name.startswith('gelb_matmul_in_')]


@pytest.mark.parametrize('kind', ['real32', 'int32', 'int', 'real'])
def test_copy_postorder_types_and_symbols(kind):
    ast = stage2(source(kind))
    before = pickle.dumps(ast)
    captures = []
    lowered = prepare_c_family_ast(ast, capture_ast=lambda a, s: captures.append((a, s)))
    assert lowered is not ast and pickle.dumps(ast) == before
    assert pipeline.prepare_c_family_ast is prepare_c_family_ast
    assert 'prepare_c_family_ast' in pipeline.__all__
    assert captures == [(lowered, 'c_lowering')]
    block = lowered.gauges[0]
    lifted = temps(block)
    assert [d.name.name for d in lifted] == [f'gelb_matmul_in_{i}' for i in range(3)]
    assert isinstance(lifted[0].initial_value, A.Add_N)
    assert isinstance(lifted[1].initial_value, A.IntrinsicFunctionCall_N)
    assert lifted[1].initial_value.arguments[1].name == lifted[0].name.name
    for decl in lifted:
        assert decl.data_type.canonical_type.dtype == kind
        assert decl.data_type.canonical_type.dims == (2,)
        assert block.symbol_defs.get_symbol_definition(decl.name.name).value is decl
    check_c_lowering(lowered)
    check_stage2(lowered)
    with pytest.raises(GeLBInternalInvariantError, match='matmul vector'):
        check_c_lowering(ast)
    lifted[1].initial_value.arguments[1].name = 'missing'
    with pytest.raises(GeLBInternalInvariantError, match='matmul vector'):
        check_c_lowering(lowered)


def test_all_blocks_restart_and_avoid_collisions():
    ast = stage2()
    # Exercise identical statements in each executable block, including a
    # lexical name collision, independently of frontend restrictions.
    for block in (ast.initializers[0], ast.dynamics[0]):
        block.stmts = copy.deepcopy(ast.gauges[0].stmts)
        block.symbol_defs = copy.deepcopy(ast.gauges[0].symbol_defs)
    from gelb.midware.BlockMutationHelper import declare_temp
    for block in (ast.initializers[0], ast.dynamics[0], ast.gauges[0]):
        occupied = copy.deepcopy(block.stmts[0])
        occupied.name.name = 'gelb_matmul_in_0'
        declare_temp(block, occupied)
    lift_matmul_args(ast)
    for block in (ast.initializers[0], ast.dynamics[0], ast.gauges[0]):
        assert [d.name.name for d in temps(block)] == [f'gelb_matmul_in_{i}' for i in (1, 2, 3)]


def test_iterative_expression_walk():
    ast = stage2()
    block = ast.gauges[0]
    value = block.stmts[-1].rhs
    for _ in range(2500):
        value = A.Add_N(None, value, A.IntLiteral_N(None, 0))
    block.stmts[-1].rhs = value
    lift_matmul_args(ast)
    assert len(temps(block)) == 3


@pytest.mark.parametrize('profile', list(pipeline.PipelineProfile))
def test_profiles_do_not_prepare_c_ast(profile):
    ast = pipeline.compile_source(source(), profile).ast
    assert not temps(ast.gauges[0])


@pytest.mark.parametrize('backend', ['cpu_highway', 'gpu_cuda_cpp', 'cpu_fortran_serial'])
@pytest.mark.parametrize('stage', ['c_lowering', 'all'])
def test_cli_stage_capture_and_context(tmp_path, monkeypatch, backend, stage):
    import gelb.gelbc as driver
    path = tmp_path / 'p.gelb'
    path.write_text(source())
    captures, contexts = {}, []
    monkeypatch.setattr(driver, 'generate_ast_visualization',
                        lambda ast, *args: captures.update({args[-1]: ast}))
    original = driver.build_backend_context
    def build(result, **kw):
        context = original(result, **kw)
        contexts.append(context)
        return context
    monkeypatch.setattr(driver, 'build_backend_context', build)
    result = CliRunner().invoke(driver.cli, [str(path), '-b', backend,
        '-o', str(tmp_path / 'out'), '--visualize-ast', '--ast-stage', stage])
    if backend == 'cpu_fortran_serial' and stage == 'c_lowering':
        assert result.exit_code == 1 and 'C-family' in result.output
        assert not contexts and not (tmp_path / 'out').exists()
    else:
        assert result.exit_code == 0, result.output
        if backend == 'cpu_fortran_serial':
            assert 'c_lowering' not in captures
            assert contexts[0].ast is captures['midware']
        else:
            assert contexts[0].ast is captures['c_lowering']
            if stage == 'all':
                assert captures['midware'] is not captures['c_lowering']
                assert not temps(captures['midware'].gauges[0])


@pytest.mark.parametrize('report', ['--stencils', '--show-mapping'])
def test_cli_report_rejects_c_lowering(tmp_path, report):
    from gelb.gelbc import cli
    path = tmp_path / 'p.gelb'
    path.write_text(source())
    result = CliRunner().invoke(cli, [str(path), report, '--ast-stage', 'c_lowering'])
    assert result.exit_code == 1 and 'C-family' in result.output
    assert sorted(p.name for p in tmp_path.iterdir()) == ['p.gelb']


@pytest.mark.parametrize('size', [2, 9])
@pytest.mark.parametrize('role', ['slice_store', 'declaration'])
@pytest.mark.parametrize('form', ['bare', 'partial', 'shifted', 'negated', 'cast'])
def test_slice_vector_temporary_has_declared_shape(size, role, form):
    dtype = 'real32' if form == 'cast' else 'real'
    count = size + 2 if form == 'partial' else size
    vector = {
        'bare': 'f.in[x | :]',
        'partial': f'f.in[x | 1:{size}]',
        'shifted': 'f.in[x - 1 | :]',
        'negated': '-f.in[x | :]',
        'cast': 'real32(f.in[x | :])',
    }[form]
    call = f'matmul(M, {vector})'
    body = (f'array[{dtype}, {size}] r = {call}; g.out[x | :] = r;'
            if role == 'declaration' else f'g.out[x | :] = {call};')
    matrix = '{' + ','.join('{' + ','.join(
        '1.0' if i == j else '0.0' for j in range(size)) + '}'
        for i in range(size)) + '}'
    text = f'''simulation_description("slice vector shapes");
        global_constants {{ const array[{dtype}, {{{size}, {size}}}] M = {matrix}; }}
        lattices {{ lattice f(1, {count}, real, 16, true);
                    lattice g(1, {size}, {dtype}, 16, true); }}
        initializer I {{ f.out[x | :] = 1.0; g.out[x | :] = 0.0; }}
        dynamic D {{ {body} }}
        gauge G -> (real p) {{ p = real(g.in[x | 0]); }}
        node_classes {{ node_class B(I, D, G); }}
        geometry {{ nodes[:] = B; }}'''
    ast = stage2(text)
    before = pickle.dumps(ast)
    lowered = prepare_c_family_ast(ast)
    assert pickle.dumps(ast) == before
    block = lowered.dynamics[0]
    [decl] = temps(block)
    assert isinstance(decl.data_type.shape, A.IntLiteral_N)
    assert decl.data_type.shape.value == size
    assert decl.data_type.canonical_type.dtype == dtype
    assert decl.data_type.canonical_type.dims == (size,)
    assert vars(decl.data_type.code_range) == vars(decl.initial_value.inferred_type.code_range)
    assert block.symbol_defs.get_symbol_definition(decl.name.name).value is decl
    check_c_lowering(lowered)
    check_stage2(lowered)


def literal_source(body, *, q=3, dtype='real', gauge='p = f.in[x | 0];'):
    return f'''simulation_description("literal preparation");
    global_constants {{
        const array[real, 2] C = {{2.0, 0.5}};
        const array[real, {{2, 2}}] M = {{{{1.0, 2.0}}, {{0.5, -1.0}}}};
        const array[real, 3] EX = {{0.0, 1.0, -1.0}};
    }}
    lattices {{ lattice f(1, {q}, {dtype}, 64, true);
                lattice h(1, 1, real, 64, true); }}
    initializer I {{ f.out[x | :] = 1.0; h.out[x | :] = 2.0; }}
    dynamic D {{ {body} h.out[x | :] = h.in[x | :]; }}
    gauge G -> (real p) {{ {gauge} }}
    node_classes {{ node_class B(I, D, G); }}
    geometry {{ nodes[:] = B; }}'''


def prepared_unchanged(text, **options):
    ast = stage2(text, **options)
    before = pickle.dumps(ast)
    result = prepare_c_family_ast(ast)
    assert pickle.dumps(ast) == before
    check_c_lowering(result)
    check_stage2(result)
    return ast, result


def value_nodes(root):
    # Independent structural traversal, including type and name slots.
    stack = [root]
    while stack:
        node = stack.pop()
        if isinstance(node, A.Node_N):
            yield node
            stack.extend(node.get_children())
        elif isinstance(node, (list, tuple)):
            stack.extend(node)


@pytest.mark.parametrize('expression,size,indices', [
    ('w[1:]', 2, [1, 2]), ('w[0:2]', 3, [0, 1, 2]),
    ('w[:]', 3, [0, 1, 2]), ('2.0 * w[1:]', 2, [1, 2]),
    ('matmul(M, w[1:])', 2, [1, 2]),
])
def test_desugared_slice_elements(expression, size, indices):
    before, after = prepared_unchanged(literal_source(f'''
        array[real, 3] w = f.in[x | :];
        array[real, {size}] u = {expression};
        f.out[x | 0] = u[0]; f.out[x | 1:2] = f.in[x | 1:2];'''))
    with pytest.raises(GeLBInternalInvariantError):
        check_c_lowering(before)
    literals = [n for n in value_nodes(after.dynamics[0]) if isinstance(n, A.Array1DLiteral_N)]
    [literal] = literals
    assert literal.canonical_type.dims == (size,)
    assert [n.element_ranges[0].low.value for n in literal.value] == indices
    assert all(n.canonical_type.is_scalar for n in literal.value)


@pytest.mark.parametrize('lhs', ['w[1]', 'w[0:1]'])
def test_array_store_lhs_and_scalar_reads_untouched(lhs):
    text = literal_source(f'''array[real, 3] w = f.in[x | :];
        {lhs} = 2.0; array[real, 1] w1 = h.in[x | :];
        f.out[x | :] = w[1] + w1[:];''')
    before, after = prepared_unchanged(text)
    if lhs == 'w[1]':
        assert str(before.dynamics[0]) == str(after.dynamics[0])
    else:
        block = after.dynamics[0]
        temp = next(s for s in block.stmts if isinstance(s, A.VariableDeclarationStmt_N)
                    and s.name.name == 'gelb_store_0')
        assert temp.data_type.canonical_type.dims == (2,)
        stores = [s for s in block.stmts if isinstance(s, A.ArraySelectionAssignmentStmt_N)]
        assert [s.lhs.element_ranges[0].low.value for s in stores] == [0, 1]
        assert all(s.rhs.array_name.name == 'gelb_store_0' for s in stores)


@pytest.mark.parametrize('q,lo', [(3, 0), (3, 1), (9, 0)])
def test_literal_stores_are_independent_scalar_directions(q, lo):
    n = q - lo
    literal = '{' + ','.join(f'int(w[{i}])' for i in range(n)) + '}'
    text = literal_source(f'''array[real, {q}] w = f.in[x | :];
        f.out[x | {lo}:{q-1}] = real({literal});''', q=q)
    before, after = prepared_unchanged(text, enable_slice_simplify=False, enable_scalar_cse=False)
    with pytest.raises(GeLBInternalInvariantError, match='Array1DLiteral'):
        check_c_lowering(before)
    stores = [s for s in after.dynamics[0].stmts if isinstance(s, A.LatticeOutSelectionAssignmentStmt_N)
              and s.lhs.lattice_name.name == 'f']
    assert len(stores) == n
    for i, s in enumerate(stores):
        assert s.lhs.canonical_type.is_scalar and s.rhs.canonical_type.is_scalar
        assert s.lhs.element_ranges[-1].low.value == lo + i
        [read] = [v for v in value_nodes(s.rhs) if isinstance(v, A.RectSelOfArrayElems_N)]
        assert read.element_ranges[0].low.value == i
    node_sets = [{id(v) for v in value_nodes(s.rhs)} for s in stores]
    assert all(not a.intersection(b) for i, a in enumerate(node_sets) for b in node_sets[i+1:])


@pytest.mark.parametrize('in_lo,out_lo', [(1, 0), (2, 1), (1, 2)])
def test_literal_store_reads_use_their_own_slice_origin(in_lo, out_lo):
    text = literal_source(f'''f.out[x | {out_lo}:{out_lo + 1}] =
        f.in[x | {in_lo}:{in_lo + 1}] * {{2.0, 3.0}};''', q=5)
    _, after = prepared_unchanged(text, enable_slice_simplify=False, enable_scalar_cse=False)
    stores = [s for s in after.dynamics[0].stmts if isinstance(s, A.LatticeOutSelectionAssignmentStmt_N)
              and s.lhs.lattice_name.name == 'f']
    assert len(stores) == 2
    for offset, stmt in enumerate(stores):
        out_range = stmt.lhs.element_ranges[-1]
        assert out_range.low.value == out_range.high.value == out_lo + offset
        [read] = [v for v in value_nodes(stmt.rhs) if isinstance(v, A.RectSelOfLatticeInDFs_N)]
        in_range = read.element_ranges[-1]
        assert in_range.low.value == in_range.high.value == in_lo + offset
        assert read.canonical_type.is_scalar


def test_synthetic_one_direction_full_slice():
    from gelb.midware.c_family_lowering import expand_literal_slice_stores
    from gelb.frontend.ASTInvariantValidator import canonicalize_types
    ast = stage2(literal_source('f.out[x | :] = f.in[x | :];', q=1))
    stmt = ast.dynamics[0].stmts[0]
    values = A.List_N(stmt.code_range)
    values.append(copy.deepcopy(stmt.rhs))
    stmt.rhs = A.Array1DLiteral_N(stmt.code_range, values)
    array_type = A.ArrayDataType_N(stmt.code_range, 'real', A.IntLiteral_N(stmt.code_range, 1))
    stmt.rhs.inferred_type = array_type
    stmt.lhs.inferred_type = copy.deepcopy(array_type)
    stmt.lhs.element_ranges[-1] = A.Range_N(stmt.code_range, None, None)
    expand_literal_slice_stores(ast)
    canonicalize_types(ast)
    check_c_lowering(ast)
    check_stage2(ast)
    stmt = ast.dynamics[0].stmts[0]
    assert stmt.lhs.canonical_type.is_scalar
    assert stmt.lhs.element_ranges[-1].low.value == 0


@pytest.mark.parametrize('call,q', [('matmul(M, w)', 2), ('bounce_back_dfs(f, x, EX)', 3)])
def test_store_call_is_registered_before_scalar_stores(call, q):
    literal = '{' + ','.join(f'w[{i}]' for i in range(q)) + '}'
    _, after = prepared_unchanged(literal_source(f'''array[real, {q}] w = f.in[x | :];
        real gelb_tmp_0 = 1.0;
        f.out[x | :] = {call} + {literal} * gelb_tmp_0;''', q=q))
    block = after.dynamics[0]
    [decl] = [s for s in block.stmts if isinstance(s, A.VariableDeclarationStmt_N)
              and s.name.name == 'gelb_tmp_1']
    assert decl.initial_value.function_name == call.split('(')[0]
    assert isinstance(decl.data_type.shape, A.IntLiteral_N) and decl.data_type.shape.value == q
    assert block.symbol_defs.get_symbol_definition('gelb_tmp_1').value is decl
    stores = [s for s in block.stmts if isinstance(s, A.LatticeOutSelectionAssignmentStmt_N)
              and s.lhs.lattice_name.name == 'f']
    for i, stmt in enumerate(stores):
        [read] = [v for v in value_nodes(stmt.rhs) if isinstance(v, A.RectSelOfArrayElems_N)
                  and v.array_name.name == 'gelb_tmp_1']
        assert read.element_ranges[0].low.value == i
        assert block.stmts.elements.index(decl) < block.stmts.elements.index(stmt)


def test_scalar_reductions_singletons_globals_and_store_conversion():
    text = literal_source('''array[real, 2] w = f.in[x | :];
        f.out[x | :] = C * {h.in[x | :], dot_prod(C, w)} + sum(w);''', q=2)
    _, after = prepared_unchanged(text)
    stores = [s for s in after.dynamics[0].stmts if isinstance(s, A.LatticeOutSelectionAssignmentStmt_N)
              and s.lhs.lattice_name.name == 'f']
    coercions = [v for v in value_nodes(stores[0].rhs)
                 if isinstance(v, A.TypePromotionNode_N) and v.is_singleton_coercion()]
    assert len(coercions) == 1
    for stmt in stores:
        for call in value_nodes(stmt.rhs):
            if isinstance(call, A.IntrinsicFunctionCall_N) and call.function_name in ('sum', 'dot_prod'):
                assert all(isinstance(a, A.Identifier_N) and a.canonical_type.is_array for a in call.arguments)
    _, narrow = prepared_unchanged(literal_source('''int k = x + 18014399583223809;
        f.out[x | :] = {k, 7};''', q=2, dtype='real32'))
    for stmt in narrow.dynamics[0].stmts:
        if isinstance(stmt, A.LatticeOutSelectionAssignmentStmt_N) and stmt.lhs.lattice_name.name == 'f':
            assert stmt.lhs.canonical_type.dtype == 'real32'
            assert stmt.rhs.canonical_type.dtype in ('int', 'real32')
            assert all(n.canonical_type is None or n.canonical_type.dtype != 'real'
                       for n in value_nodes(stmt.rhs))


@pytest.mark.parametrize('body', [
    'array[real, 3] u = upstream_dfs(f, x, EX) + {1.0, 2.0, 3.0};',
    'array[real, 3] u; u = upstream_dfs(f, x, EX) + {1.0, 2.0, 3.0};',
])
def test_upstream_beside_inline_literal_is_prepared_and_emits(body):
    from gelb.backends.stage3_backend_cpu_highway import generate_cpu_highway
    from gelb.backends.stage3_backend_gpu_cuda_cpp import generate_cuda_cpp
    from gelb.utils.exceptions import GeLBExTypeError

    text = literal_source(f'{body}\nf.out[x | :] = u;')
    result = pipeline.compile_source(
        text, pipeline.PipelineProfile.CODEGEN,
        pipeline.PipelineOptions(require_stencils=True, require_geometry=True))
    original = result.ast
    with pytest.raises(GeLBExTypeError) as error:
        expand_literal_slice_stores(copy.deepcopy(original))
    line, col = error.value._source_location()
    assert line > 0 and col >= 0
    assert 'local array[...] variable' in error.value.hint

    before = pickle.dumps(original)
    result.ast = prepare_c_family_ast(original)
    assert pickle.dumps(original) == before
    temp, = _upstream_temps(result.ast.dynamics[0])
    assert temp.name.name == 'gelb_upstream_0'
    context = pipeline.build_backend_context(result)
    for generate in (generate_cpu_highway, generate_cuda_cpp):
        assert 'g_gelb_upstream_0' in generate(result.ast, backend_context=context)


@pytest.mark.parametrize('argument', ['{w[0], 2.0}', 'w[1:]', '2.0 * w[1:]'])
def test_inline_1d_sum_binds_a_typed_array(argument):
    from gelb.backends.stage3_backend_cpu_highway import generate_cpu_highway
    from gelb.backends.stage3_backend_gpu_cuda_cpp import generate_cuda_cpp

    source = literal_source(f'array[real, 3] w = f.in[x | :]; '
                            f'real s = sum({argument}); f.out[x | :] = w;')
    result = pipeline.compile_source(
        source, pipeline.PipelineProfile.CODEGEN,
        pipeline.PipelineOptions(require_stencils=True, require_geometry=True))
    original = result.ast
    before = pickle.dumps(original)
    result.ast = prepare_c_family_ast(original)
    assert pickle.dumps(original) == before
    block = result.ast.dynamics[0]
    temp = next(stmt for stmt in block.stmts if isinstance(stmt, A.VariableDeclarationStmt_N)
                and stmt.name.name == 'gelb_sum_in_0')
    call = next(node for node in value_nodes(block.stmts)
                if isinstance(node, A.IntrinsicFunctionCall_N) and node.function_name == 'sum')
    assert call.arguments[0].name == temp.name.name
    assert temp.data_type.canonical_type.dims == (2,)
    assert block.symbol_defs.get_symbol_definition(temp.name.name).value is temp
    context = pipeline.build_backend_context(result)
    for generate in (generate_cpu_highway, generate_cuda_cpp):
        assert 'gelb::gelb_sum(' in generate(result.ast, backend_context=context)


@pytest.mark.parametrize('argument,kind', [
    ('w', A.Identifier_N),
    ('f.in[x | :]', A.RectSelOfLatticeInDFs_N),
])
def test_sum_keeps_an_array_name_or_direct_lattice_slice(argument, kind):
    _, prepared = prepared_unchanged(literal_source(
        f'array[real, 3] w = f.in[x | :]; '
        f'real s = sum({argument}); f.out[x | :] = w;'))
    block = prepared.dynamics[0]
    assert not any(isinstance(stmt, A.VariableDeclarationStmt_N)
                   and stmt.name.name.startswith('gelb_sum_in_') for stmt in block.stmts)
    call, = (node for node in value_nodes(block.stmts)
             if isinstance(node, A.IntrinsicFunctionCall_N) and node.function_name == 'sum')
    assert isinstance(call.arguments[0], kind)


def test_c_lowering_requires_a_prepared_1d_sum_argument():
    ast = stage2(literal_source('array[real, 3] w = f.in[x | :]; '
                                'real s = sum(2.0 * w); f.out[x | :] = w;'))
    with pytest.raises(GeLBInternalInvariantError, match='C-family sum argument'):
        check_c_lowering(ast)


def test_multidimensional_syntax_rows_are_not_value_literals():
    before, after = prepared_unchanged(literal_source('''array[real, 3] w = f.in[x | :];
        array[real, {2, 2}] m = {{w[0], 1.0}, {2.0, w[1]}};
        f.out[x | :] = w;'''))
    original = next(s for s in before.dynamics[0].stmts if isinstance(s, A.VariableDeclarationStmt_N)
                    and s.name.name == 'm')
    flat = next(s for s in after.dynamics[0].stmts if isinstance(s, A.VariableDeclarationStmt_N)
                and s.name.name == 'm')
    assert original.data_type.canonical_type.dims == (2, 2)
    assert isinstance(original.initial_value, A.Array2DLiteral_N)
    assert flat.data_type.canonical_type.dims == (4,)
    assert isinstance(flat.initial_value, A.Array1DLiteral_N)
    assert len(flat.initial_value.value) == 4


def test_preparation_walks_deep_expression_iteratively():
    from gelb.midware.c_family_lowering import desugar_local_array_slices, expand_literal_slice_stores
    ast = stage2(literal_source('array[real, 3] w = f.in[x | :]; f.out[x | 1:2] = w[1:];'))
    stmt = ast.dynamics[0].stmts[1]
    for _ in range(2500):
        node = A.Add_N(stmt.code_range, stmt.rhs, A.RealLiteral_N(stmt.code_range, 0.0))
        node.inferred_type = stmt.rhs.inferred_type
        stmt.rhs = node
    # Only the traversal is under test; deepcopy itself is Python-recursive.
    desugar_local_array_slices(ast)
    with pytest.raises(GeLBInternalInvariantError, match='Array1DLiteral'):
        check_c_lowering(ast)


def test_direct_generator_rejects_unprepared_literal_store():
    from gelb.backends.stage3_backend_cpu_highway import generate_cpu_highway
    result = pipeline.compile_source(literal_source('f.out[x | 0] = f.in[x | 0]; f.out[x | 1:2] = {1.0, 2.0} + real(x);'),
                                     pipeline.PipelineProfile.CODEGEN,
                                     pipeline.PipelineOptions(require_stencils=True))
    geometry, _ = pipeline.resolve_geometry_for_compile(result.ast, result.stencils)
    context = pipeline.build_backend_context(result, geometry=geometry)
    with pytest.raises(NotImplementedError, match='prepare the C-family AST'):
        generate_cpu_highway(result.ast, backend_context=context)


def _self_assignment_temps(block):
    return [stmt for stmt in block.stmts if isinstance(stmt, A.VariableDeclarationStmt_N)
            and stmt.name.name.startswith('gelb_self_')]


@pytest.mark.parametrize('rhs', [
    'matmul(M, r)', 'r + sum(r)', 'W * dot_prod(W, r)',
    '{r[1], r[0]}', 'r + r[0]', 'r[0:1]',
])
def test_cross_index_self_assignments_are_isolated(rhs):
    text = source(body=f'array[real, 2] r = {{real(x), 2.0}}; r = {rhs}; val = int(r[0]);')
    text = text.replace('const int N = 2;', 'const int N = 2; const array[real, 2] W = {1., 2.};')
    ast = stage2(text)
    with pytest.raises(GeLBInternalInvariantError, match='residual self-aliased array assignment'):
        check_c_lowering(ast)

    lowered = prepare_c_family_ast(ast)
    block = lowered.gauges[0]
    temporary, = _self_assignment_temps(block)
    assert temporary.name.name == 'gelb_self_0'
    assert isinstance(temporary.data_type.shape, A.IntLiteral_N)
    assert temporary.data_type.canonical_type.dims == (2,)
    assert temporary.data_type.canonical_type.dtype == 'real'
    assert block.symbol_defs.get_symbol_definition('gelb_self_0').value is temporary
    store = block.stmts[2]
    assert store.lhs.name == 'r'
    assert store.lhs.symbol_tag == ast.gauges[0].stmts[1].lhs.symbol_tag
    assert store.rhs.name == 'gelb_self_0'
    check_stage2(lowered)


def test_self_assignment_temporary_numbering_restarts_and_skips_occupied_names():
    body = ('real gelb_self_0 = real(x); array[real, 2] r = {gelb_self_0, 2.0}; '
            'r = r + r[0]; r = {r[1], r[0]}; ')
    ast = stage2(minimal_gelb_program_1d(
        initializer_content=body + 'f.out[x | 0] = int(r[0]);',
        dynamic_content=body + 'f.out[x | 0] = int(r[0]);',
        gauge_content=body + 'val = int(r[0]);',
    ))
    lowered = prepare_c_family_ast(ast)
    for block in (lowered.initializers[0], lowered.dynamics[0], lowered.gauges[0]):
        assert [decl.name.name for decl in _self_assignment_temps(block)] == [
            'gelb_self_0', 'gelb_self_1', 'gelb_self_2',
        ]
    check_stage2(lowered)


@pytest.mark.parametrize('rhs', [
    'r + 1.0', '(1.0 - S) * r + S * W', '-r * r',
    'matmul(M, r + 1.0)', 'r + sum(2.0 * r)',
])
def test_aligned_or_already_lifted_assignments_need_no_self_temporary(rhs):
    text = source(body=f'array[real, 2] r = {{real(x), 2.0}}; r = {rhs}; val = int(r[0]);')
    text = text.replace('const int N = 2;', 'const int N = 2; const array[real, 2] W = {1., 2.}; const real S = 0.5;')
    assert not _self_assignment_temps(prepare_c_family_ast(stage2(text)).gauges[0])


@pytest.mark.parametrize('layout', ['soa', 'cbt'])
@pytest.mark.parametrize('kind,simd', [('real', True), ('bool', False)])
def test_self_alias_preserves_supported_vector_body(tmp_path, monkeypatch, layout, kind, simd):
    from gelb.backends.highway.common import _detect_avx512_available
    from gelb.gelbc import cli

    monkeypatch.setattr(_detect_avx512_available, '_cached', None, raising=False)
    monkeypatch.setenv('GELB_HAS_AVX512', '1')
    rhs = 'r + r[0]' if kind == 'real' else 'r || r[0]'
    program = f'''simulation_description("cross-index vector body");
lattices {{ lattice f(1,9,{kind},64,true); }}
initializer I {{ f.out[x | :] = {kind}(x); }}
dynamic D {{
    array[{kind}, 9] r = f.in[x | :];
    r = {rhs};
    f.out[x | :] = r;
}}
gauge G -> (int value) {{ value = int(f.in[x | 0]); }}
node_classes {{ node_class B(I,D,G); }}
geometry {{ nodes[:] = B; }}
'''
    source_path = tmp_path / 'probe.gelb'
    source_path.write_text(program)
    output = tmp_path / 'probe.cpp'
    result = CliRunner().invoke(cli, [str(source_path), '--backend', 'cpu_highway',
                                      '--storage-layout', layout, '-o', str(output)])
    assert result.exit_code == 0, result.output
    assert ('// Dynamic: D (B) -- SIMD' in output.read_text()) == simd


def test_destructuring_binds_the_rhs_once_and_converts_each_target():
    body = "real gelb_destr_0; real a; real32 b; {a, b} = {1, 2};"
    text = literal_source(body + " f.out[x | :] = a + real(b);")
    text = text.replace("initializer I {", "initializer I { real a; real b; {a, b} = {2, 1};")
    stage, result = prepared_unchanged(text)
    with pytest.raises(GeLBInternalInvariantError, match="residual DestructuringAssignmentStmt_N"):
        check_c_lowering(stage)
    for block, name in [(result.initializers[0], "gelb_destr_0"), (result.dynamics[0], "gelb_destr_1")]:
        stmts = block.stmts.elements
        decl = block.symbol_defs.get_symbol_definition_local(name).value
        assert decl.initial_value.canonical_type.dims == (2,)
        index = stmts.index(decl)
        for i, stmt in enumerate(stmts[index + 1:index + 3]):
            assert isinstance(stmt.rhs, A.TypePromotionNode_N)
            assert stmt.rhs.canonical_type == stmt.lhs.canonical_type
            assert stmt.rhs.expr.array_name.name == name
            assert stmt.rhs.expr.element_ranges[0].low.value == i


@pytest.mark.parametrize("rhs,size", [
    ("r[1:2]", 2), ("matmul(M, r + 1.0)", 2), ("r * sum(2.0 * r)", 2),
])
def test_destructuring_composes_with_array_argument_lowering(rhs, size):
    body = ("array[real, 2] r = {real(x), real(x + 1)}; real a; real b; "
            "{a, b} = " + rhs + "; val = int(a + b);")
    if rhs == "r[1:2]":
        body = body.replace("array[real, 2] r = {real(x), real(x + 1)}",
                            "array[real, 3] r = {real(x), real(x + 1), real(x + 2)}")
    _, prepared = prepared_unchanged(source(body=body))
    block = prepared.gauges[0]
    decl = block.symbol_defs.get_symbol_definition_local("gelb_destr_0").value
    assert decl.initial_value.canonical_type.dims == (size,)
    if rhs.startswith("matmul"):
        assert decl.initial_value.arguments[1].name == "gelb_matmul_in_0"
    elif "sum" in rhs:
        assert block.symbol_defs.contains_local("gelb_sum_in_0")
    else:
        assert isinstance(decl.initial_value, A.Array1DLiteral_N)


@pytest.mark.parametrize("layout", ["soa", "cbt"])
def test_swap_keeps_the_dynamic_vector_body(tmp_path, monkeypatch, layout):
    from gelb.backends.highway.common import _detect_avx512_available
    from gelb.gelbc import cli

    monkeypatch.setattr(_detect_avx512_available, "_cached", None, raising=False)
    monkeypatch.setenv("GELB_HAS_AVX512", "1")
    body = "real a = f.in[x | 0]; real b = f.in[x | 1]; {a,b} = {b,a}; f.out[x | :] = a + b;"
    path = tmp_path / "swap.gelb"
    out = tmp_path / "swap.cpp"
    path.write_text(literal_source(body))
    result = CliRunner().invoke(cli, [str(path), "--storage-layout", layout, "-o", str(out)])
    assert result.exit_code == 0, result.output
    assert "// Dynamic: D (B) -- SIMD" in out.read_text()


def _upstream_temps(block):
    return [s for s in block.stmts if isinstance(s, A.VariableDeclarationStmt_N)
            and s.name.name.startswith('gelb_upstream_')
            and isinstance(s.initial_value, A.IntrinsicFunctionCall_N)
            and s.initial_value.function_name == 'upstream_dfs']


@pytest.mark.parametrize('right_lattice', ['f', 'g'])
def test_upstream_temporaries_follow_source_order_and_avoid_names(right_lattice):
    text = literal_source(
        f'real gelb_upstream_1 = real(x); '
        f'f.out[x | :] = 0.5 * (upstream_dfs(f, x, EX) + upstream_dfs({right_lattice}, x, EX)) '
        f'+ gelb_upstream_1 + gelb_upstream_0; g.out[x | :] = g.in[x | :];',
        gauge='p = sum(2.0 * upstream_dfs(f, x, EX));')
    text = text.replace('global_constants {', 'global_constants { const real gelb_upstream_0 = 1.0;')
    text = text.replace('lattice h(', 'lattice g(1, 3, real, 64, true); lattice h(')
    text = text.replace('initializer I {', 'initializer I { g.out[x | :] = 2.0;')
    _, lowered = prepared_unchanged(text)
    dynamic, gauge = lowered.dynamics[0], lowered.gauges[0]
    left, right = _upstream_temps(dynamic)
    assert [s.name.name for s in (left, right)] == ['gelb_upstream_2', 'gelb_upstream_3']
    assert [s.initial_value.arguments[0].name for s in (left, right)] == ['f', right_lattice]
    assert left.initial_value.code_range.start_col < right.initial_value.code_range.start_col
    gauge_temp, = _upstream_temps(gauge)
    assert gauge_temp.name.name == 'gelb_upstream_1'
    for block, decl in [(dynamic, left), (dynamic, right), (gauge, gauge_temp)]:
        assert block.symbol_defs.get_symbol_definition(decl.name.name).value is decl
        assert decl.data_type.canonical_type.dims == (3,)


@pytest.mark.parametrize('dtype', ['real', 'int'])
def test_upstream_keeps_direct_rank1_declarations_and_existing_assignment_bind(dtype):
    text = literal_source('array[real, 3] a = upstream_dfs(f, x, EX); '
                          'array[real, 3] r; r = upstream_dfs(f, x, EX); '
                          'f.out[x | :] = ' + ('r + a;' if dtype == 'real' else 'int(r + a);'),
                          dtype=dtype).replace('f.out[x | :] = 1.0;', 'f.out[x | :] = 1;')
    _, lowered = prepared_unchanged(text)
    block = lowered.dynamics[0]
    assert not _upstream_temps(block)
    a, = [s for s in block.stmts if isinstance(s, A.VariableDeclarationStmt_N) and s.name.name == 'a']
    call = a.initial_value
    if dtype == 'int':
        assert isinstance(call, A.TypePromotionNode_N)
        call = call.expr
    assert call.function_name == 'upstream_dfs'
    store, = [s for s in block.stmts if isinstance(s, A.VariableDeclarationStmt_N)
              and s.name.name == 'gelb_store_0']
    assert any(isinstance(n, A.IntrinsicFunctionCall_N) and n.function_name == 'upstream_dfs'
               for n in value_nodes(store.initial_value))


def test_upstream_lifts_children_before_their_parent():
    # Build a synthetic value dependency. The source language requires a
    # coordinate identifier, so no valid stencil can nest calls this way.
    ast = stage2(literal_source('f.out[x | :] = upstream_dfs(f, x, EX);'))
    store = ast.dynamics[0].stmts[0]
    outer = store.rhs
    inner = copy.deepcopy(outer)
    outer.arguments[1] = inner
    lift_upstream_dfs(ast)
    first, second = _upstream_temps(ast.dynamics[0])
    assert first.initial_value is inner
    assert second.initial_value is outer
    assert outer.arguments[1].name == first.name.name
    assert store.rhs.name == second.name.name


@pytest.mark.parametrize('dims', [None, (), (1, 3)])
def test_upstream_exemption_requires_a_rank1_declaration(dims):
    from gelb.gelb_ast.CanonicalType import CanonicalType

    ast = stage2(literal_source('array[real, 3] a = upstream_dfs(f, x, EX); f.out[x | :] = a;'))
    block = ast.dynamics[0]
    stmt = block.stmts[0]
    stmt.data_type.canonical_type = CanonicalType('real', dims) if dims is not None else None
    lift_upstream_dfs(ast)
    temp, = _upstream_temps(block)
    assert stmt.initial_value.name == temp.name.name


def test_upstream_lift_types_a_reference_before_global_refresh():
    ast = stage2(literal_source('f.out[x | :] = 2.0 * upstream_dfs(f, x, EX);'))
    store = ast.dynamics[0].stmts[0]
    call, = [n for n in value_nodes(store) if isinstance(n, A.IntrinsicFunctionCall_N)]
    # The call's canonical type is the source of truth even when its
    # inferred type syntax has not itself been canonicalized.
    call.inferred_type.canonical_type = None
    lift_upstream_dfs(ast)
    decl, = _upstream_temps(ast.dynamics[0])
    use, = [n for n in value_nodes(store) if isinstance(n, A.Identifier_N)
            and n.name == decl.name.name]
    assert decl.data_type.canonical_type == use.canonical_type == call.canonical_type
    assert use.inferred_type.canonical_type == call.canonical_type
    assert decl.data_type.shape.value == 3


@pytest.mark.parametrize('rhs', [
    'upstream_dfs(f, x, EX)', '2.0 * upstream_dfs(f, x, EX)',
    '{1.0, 2.0, 3.0} + upstream_dfs(f, x, EX)',
])
def test_check_c_lowering_refuses_unprepared_upstream(rhs):
    ast = stage2(literal_source(f'f.out[x | :] = {rhs};'))
    with pytest.raises(GeLBInternalInvariantError, match='upstream_dfs must initialize a rank-1'):
        check_c_lowering(ast)


def test_check_c_lowering_refuses_unprepared_gauge_upstream():
    ast = stage2(literal_source(
        'f.out[x | :] = f.in[x | :];',
        gauge='array[real, 3] values = 2.0 * upstream_dfs(f, x, EX); p = values[0];',
    ))
    with pytest.raises(GeLBInternalInvariantError, match='upstream_dfs must initialize a rank-1'):
        check_c_lowering(ast)


def test_check_c_lowering_refuses_even_a_bound_upstream_in_initializer():
    ast = stage2(literal_source('array[real, 3] a = upstream_dfs(f, x, EX); f.out[x | :] = a;'))
    ast.initializers[0].stmts = ast.dynamics[0].stmts
    with pytest.raises(GeLBInternalInvariantError, match='upstream_dfs must initialize a rank-1'):
        check_c_lowering(ast)


def test_highway_expression_emitter_requires_bound_upstream():
    from gelb.backends.stage3_backend_cpu_highway import generate_cpu_highway

    result = pipeline.compile_source(
        literal_source('f.out[x | :] = upstream_dfs(f, x, EX);'),
        pipeline.PipelineProfile.CODEGEN,
        pipeline.PipelineOptions(require_stencils=True, require_geometry=True))
    context = pipeline.build_backend_context(result)
    with pytest.raises(GeLBInternalInvariantError, match='upstream_dfs must initialize a rank-1') as error:
        generate_cpu_highway(result.ast, storage_layout='aos', backend_context=context)
    assert type(error.value) is GeLBInternalInvariantError


@pytest.mark.parametrize('config', ['soa', 'aos', 'cbt', 'cuda'])
@pytest.mark.parametrize('grid,build', [
    (grid, build) for grid in ('D1Q3', 'D2Q5', 'D3Q7') for build in ('default', 'strict')
] + [('D2Q9', 'plain'), ('D2Q9', 'default')])
def test_upstream_direct_store_matches_bound_emission(grid, build, config, monkeypatch):
    from itertools import product
    import re

    from gelb.backends.stage3_backend_cpu_highway import generate_cpu_highway
    from gelb.backends.stage3_backend_gpu_cuda_cpp import generate_cuda_cpp

    monkeypatch.setenv('GELB_HAS_AVX512', '1')
    dim, q = int(grid[1]), int(grid[3])
    coords = ', '.join('xyz'[:dim])
    axes = ('EX', 'EY', 'EZ')[:dim]
    velocities = [(0,) * dim]
    for axis in range(dim):
        for sign in (1, -1):
            velocities.append(tuple(sign if i == axis else 0 for i in range(dim)))
    if q == 9:
        velocities.extend(product((1, -1), repeat=2))
    constants = ' '.join(
        f'const array[int, {q}] {axis} = {{{", ".join(str(v[i]) for v in velocities)}}};'
        for i, axis in enumerate(axes)
    )
    velocity = axes[0] if dim == 1 else '{' + ', '.join(axes) + '}'
    shape = ('64', '{64, 8}', '{64, 8, 4}')[dim - 1]
    periodic = ('true', '{true, true}', '{true, true, true}')[dim - 1]
    bounds = ', '.join(':' for _ in range(dim))
    pull = f'upstream_dfs(f, {coords}, {velocity})'
    options = pipeline.PipelineOptions(
        require_stencils=True, require_geometry=True,
        enable_slice_simplify=build != 'plain', enable_scalar_cse=build != 'plain',
    )

    def emit(binding, rhs):
        text = f'''
        simulation_description("streaming");
        global_constants {{ {constants} }}
        lattices {{ lattice f({dim}, {q}, real, {shape}, {periodic}); }}
        initializer I {{ f.out[{coords} | :] = real(x); }}
        dynamic D {{ {binding} f.out[{coords} | :] = {rhs}; }}
        gauge G -> (real p) {{ p = f.in[{coords} | 0]; }}
        node_classes {{ node_class B(I, D, G); }}
        geometry {{ nodes[{bounds}] = B; }}
        '''
        result = pipeline.compile_source(text, pipeline.PipelineProfile.CODEGEN, options)
        result.ast = prepare_c_family_ast(result.ast)
        context = pipeline.build_backend_context(result)
        kwargs = {'backend_context': context, 'strict_fp': build == 'strict'}
        if config == 'cuda':
            return generate_cuda_cpp(result.ast, **kwargs)
        return generate_cpu_highway(result.ast, storage_layout=config, **kwargs)

    direct = emit('', pull)
    bound = emit(f'array[real, {q}] fIn = {pull};', 'fIn')
    assert 'g_gelb_upstream_0' in direct
    direct = direct.replace('g_gelb_upstream_0', 'g_fIn')
    if grid == 'D2Q9' and build == 'default':
        reads = r'^\s*g_fIn\[\d+\] = [^\n]+;'
        bound_reads = re.findall(reads, bound, re.MULTILINE)
        assert bound_reads
        assert re.findall(reads, direct, re.MULTILINE) == bound_reads
    else:
        assert direct.encode() == bound.encode()
