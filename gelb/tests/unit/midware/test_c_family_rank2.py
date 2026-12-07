"""Row-major C-family lowering and its Stage 2.5 boundary contracts."""

import copy
import pickle

import pytest

from gelb.compiler_pipeline import PipelineOptions, PipelineProfile, compile_source
from gelb.frontend.ASTInvariantValidator import (
    _walk, canonicalize_types, check_c_lowering, check_stage2, c_value_nodes,
)
from gelb.gelb_ast import ASTNodes as A
from gelb.midware.c_family_lowering import prepare_c_family_ast
from gelb.midware.c_family_rank2 import flatten_rank2_locals
from gelb.tests.test_utils import minimal_gelb_program_1d
from gelb.utils.exceptions import GeLBInternalInvariantError


def _stage(body):
    source = minimal_gelb_program_1d(
        initializer_content='f.out[x | :] = 1.0;',
        dynamic_content='f.out[x | :] = f.in[x | :];', gauge_content=body + ' val = 0;') + '''
    global_constants {
      const array[real, {2, 3}] M = {{1., 2., 3.}, {4., 5., 6.}};
      const array[int, {2, 3}] MI = {{1, 2, 3}, {4, 5, 6}};
      const array[real, 3] V = {2., 3., 4.};
      const array[int, 3] EX = {0, 1, -1};
    }'''
    source = source.replace('lattice f(1, 1, int, 32, false)', 'lattice f(1, 3, real, 32, true)')
    return compile_source(source, PipelineProfile.CODEGEN,
                          PipelineOptions(enable_slice_simplify=False, enable_scalar_cse=False)).ast


def _flat(body):
    ast = _stage(body)
    before = pickle.dumps(ast)
    lowered = prepare_c_family_ast(ast)
    assert pickle.dumps(ast) == before
    check_stage2(lowered)
    assert all(not hasattr(n, 'flat_indices') for n, *_ in _walk(lowered))
    return lowered


def _decl(ast, name):
    return next(s for s in ast.gauges[0].stmts if isinstance(s, A.VariableDeclarationStmt_N)
                and s.name.name == name)


def _indices(expr):
    return [tuple(r.low.value for r in n.element_ranges)
            for n in c_value_nodes(expr) if isinstance(n, A.RectSelOfArrayElems_N)]


@pytest.mark.parametrize('selection,indices', [
    ('m[1, 2]', [(5,)]), ('m[1, :]', [(3,), (4,), (5,)]),
    ('m[:, 1]', [(1,), (4,)]), ('m[0:1, 1:2]', [(1,), (2,), (4,), (5,)]),
])
def test_local_selections_follow_row_major_indices(selection, indices):
    dims = {1: 'real', 2: 'array[real, 2]', 3: 'array[real, 3]', 4: 'array[real, {2, 2}]'}
    ast = _flat(f'array[real, {{2, 3}}] m = M; {dims[len(indices)]} r = {selection};')
    assert _decl(ast, 'm').data_type.canonical_type.dims == (6,)
    assert _indices(_decl(ast, 'r').initial_value) == indices


@pytest.mark.parametrize('selection,indices', [
    ('M', [(0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2)]),
    ('M[1, :]', [(1, 0), (1, 1), (1, 2)]),
    ('M[:, 1]', [(0, 1), (1, 1)]),
    ('M[0:1, 1:2]', [(0, 1), (0, 2), (1, 1), (1, 2)]),
])
def test_global_matrix_values_keep_two_scalar_indices(selection, indices):
    shape = {2: '2', 3: '3', 4: '{2, 2}', 6: '{2, 3}'}[len(indices)]
    ast = _flat(f'array[real, {shape}] r = {selection};')
    value = _decl(ast, 'r').initial_value
    if selection == 'M':
        assert _indices(value) == indices
    else:
        # Constant slices fold before Stage 2.5.
        assert [n.value for n in value.value] == [float(r * 3 + c + 1) for r, c in indices]
    assert ast.global_constants.stmts[0].data_type.canonical_type.dims == (2, 3)


def test_promotion_and_broadcast_targets_flatten_with_their_values():
    ast = _flat('array[real, {2, 3}] m = MI; array[real, {2, 3}] b = real(x); '
                'array[bool, {2, 3}] c = bool(m > b);')
    promotion = _decl(ast, 'm').initial_value
    assert isinstance(promotion, A.TypePromotionNode_N)
    assert promotion.target_type.canonical_type.dims == (6,)
    assert promotion.expr.canonical_type.dtype == 'int'
    broadcast = _decl(ast, 'b').initial_value
    assert isinstance(broadcast, A.BroadcastNode_N)
    assert broadcast.target_array_type.canonical_type.dims == (6,)
    assert _decl(ast, 'c').initial_value.canonical_type.dims == (6,)


@pytest.mark.parametrize('lhs,rhs,indices', [
    ('m[0, :]', 'm[:, 0]', [0, 1]),
    ('m[:, 1]', 'm[1, :]', [1, 3]),
    ('m[0:1, 0:1]', 'transpose(m)', [0, 1, 2, 3]),
    ('a[1:2]', 'a[0:1]', [1, 2]),
    ('a[0:1]', '{a[2], 2.0}', [0, 1]),
])
def test_slice_rhs_is_saved_before_any_target_store(lhs, rhs, indices):
    ast = _flat('array[real, {2, 2}] m = {{real(x), 2.}, {3., 4.}}; '
                f'array[real, 3] a = V; {lhs} = {rhs};')
    block = ast.gauges[0]
    temp = _decl(ast, 'gelb_store_0')
    stores = [s for s in block.stmts if isinstance(s, A.ArraySelectionAssignmentStmt_N)]
    assert block.stmts.elements.index(temp) < block.stmts.elements.index(stores[0])
    assert [s.lhs.element_ranges[0].low.value for s in stores] == indices
    assert [s.rhs.element_ranges[0].low.value for s in stores] == list(range(len(indices)))
    assert all(s.rhs.array_name.name == temp.name.name for s in stores)
    assert temp.data_type.canonical_type.dims == (len(indices),)


def test_transpose_and_nested_matmul_keep_dependency_order_and_width():
    ast = _flat('array[real, {2, 3}] m = MI; '
                'array[real, {2, 2}] r = transpose(matmul(m, transpose(m)));')
    names = [s.name.name for s in ast.gauges[0].stmts if isinstance(s, A.VariableDeclarationStmt_N)]
    assert names.index('gelb_matmul_in_0') < names.index('gelb_trans_in_0') < names.index('r')
    assert _indices(_decl(ast, 'r').initial_value) == [(0,), (2,), (1,), (3,)]


def test_local_matmul_with_global_vector_expands_ordered_inner_products():
    ast = _flat('array[real, {2, 3}] m = MI; array[real, 2] r = matmul(m, V);')
    literal = _decl(ast, 'r').initial_value
    assert isinstance(literal, A.Array1DLiteral_N)
    first = literal.value[0]
    assert isinstance(first, A.Add_N) and isinstance(first.left, A.Add_N)
    assert isinstance(first.left.left, A.Mul_N)
    assert _indices(first) == [(0,), (0,), (1,), (1,), (2,), (2,)]
    assert all(n.canonical_type.dtype == 'real' for n in c_value_nodes(first)
               if isinstance(n, (A.Add_N, A.Mul_N)))


def test_constant_matrix_vector_call_is_untouched_by_flattening():
    ast = _stage('array[real, 3] v = V + real(x); array[real, 2] r = matmul(M, v);')
    call = _decl(ast, 'r').initial_value
    declarations = list(ast.gauges[0].stmts.elements)
    flatten_rank2_locals(ast)
    assert _decl(ast, 'r').initial_value is call
    assert call.function_name == 'matmul'
    assert [arg.name for arg in call.arguments] == ['M', 'v']
    assert call.arguments[0].canonical_type.dims == (2, 3)
    assert ast.gauges[0].stmts.elements == declarations


def test_upstream_assignment_is_bound_to_a_fresh_declaration():
    ast = _flat('array[real, 3] gelb_store_0 = V; array[real, 3] r; '
                'r = upstream_dfs(f, x, EX);')
    temp = _decl(ast, 'gelb_store_1')
    assert temp.initial_value.function_name == 'upstream_dfs'
    assignment = next(s for s in ast.gauges[0].stmts if isinstance(s, A.VariableAssignmentStmt_N)
                      and s.lhs.name == 'r')
    assert assignment.rhs.name == 'gelb_store_1'
    assert ast.gauges[0].symbol_defs.get_symbol_definition('gelb_store_1').value is temp


@pytest.mark.parametrize('damage,message', [
    ('declaration', 'rank-2 declaration'), ('expression', 'rank-2 expression'),
    ('literal', 'Array2DLiteral_N'), ('transpose', 'residual transpose'),
    ('matmul', 'non-legacy matmul'), ('local-selection', 'two-index array selection'),
    ('global-slice', 'two-index array selection'), ('store', 'multi-element array store'),
    ('array-store', 'multi-element array store'),
])
def test_flattening_boundary_rejects_each_unprepared_form(damage, message):
    raw = _stage('array[real, {2, 3}] m = M; array[real, {3, 2}] tr = transpose(m); '
                 'array[real, 3] v = V; array[real, 2] mm = matmul(m, v); m[0, :] = V;')
    ast = prepare_c_family_ast(raw)
    block = ast.gauges[0]
    target = _decl(ast, 'm')
    cr = target.code_range
    if damage == 'declaration':
        target.data_type = copy.deepcopy(_decl(raw, 'm').data_type)
    elif damage == 'expression':
        target.initial_value = copy.deepcopy(_decl(raw, 'm').initial_value)
    elif damage == 'literal':
        target.initial_value = A.Array2DLiteral_N(cr, A.List_N(cr))
    elif damage in ('transpose', 'matmul'):
        target.initial_value = copy.deepcopy(_decl(raw, 'tr' if damage == 'transpose' else 'mm').initial_value)
    elif damage in ('local-selection', 'global-slice'):
        name = 'm' if damage == 'local-selection' else 'M'
        high = 0 if damage == 'local-selection' else 1
        sel = A.RectSelOfArrayElems_N(cr, A.Identifier_N(cr, name), [
            A.Range_N(cr, A.IntLiteral_N(cr, 0), A.IntLiteral_N(cr, high)),
            A.Range_N(cr, A.IntLiteral_N(cr, 0), A.IntLiteral_N(cr, 0))])
        sel.inferred_type = A.ArrayDataType_N(cr, 'real', A.List_N(cr))
        target.initial_value = sel
    else:
        store = next(s for s in block.stmts if isinstance(s, A.ArraySelectionAssignmentStmt_N))
        if damage == 'store':
            store.lhs.element_ranges[0].high.value += 1
        else:
            store.lhs.inferred_type = A.ArrayDataType_N(cr, 'real', A.IntLiteral_N(cr, 1))
    canonicalize_types(ast)
    with pytest.raises(GeLBInternalInvariantError, match=message):
        check_c_lowering(ast)


@pytest.mark.parametrize('body,shape', [
    ('array[real, {2, 3}] m = random();', (2, 3)),
    ('array[real, {2, 3}] m; m = M + random();', (2, 3)),
    ('array[real, {2, 3}] m = M; m[0:1, 1:2] = random();', (2, 2)),
])
def test_draw_temporaries_retain_matrix_shape_until_c_family_preparation(body, shape):
    ast = _stage(body)
    draw = _decl(ast, '_gelb_draw_0')
    assert draw.data_type.canonical_type.dims == shape
    assert isinstance(draw.initial_value, A.BroadcastNode_N)
    assert draw.initial_value.scalar_expr.function_name == 'random'
    flat = prepare_c_family_ast(ast)
    assert _decl(flat, '_gelb_draw_0').data_type.canonical_type.dims == (shape[0] * shape[1],)
