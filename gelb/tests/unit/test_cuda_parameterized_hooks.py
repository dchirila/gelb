"""CUDA storage choices are made while emitting typed addresses and declarations."""

import itertools
from pathlib import Path
import re

import pytest

from gelb.backends.highway.addressing import AxisOffset, ConstCoord, ExprCoord, LatticeAddress
from gelb.backends.highway.common import _lname
from gelb.backends.stage3_backend_cpu_highway import HighwayCodeGenerator
from gelb.backends.stage3_backend_gpu_cuda_cpp import CudaCppCodeGenerator
from gelb.compiler_pipeline import (
    PipelineOptions, PipelineProfile, build_backend_context, compile_source,
    prepare_c_family_ast,
)


def program(dynamic=None):
    return '''
    simulation_description("CUDA storage hooks");
    global_constants {
        const real SCALE = sqrt(2.0);
        const array[int, 9] EX = {0, 1, 0, -1, 0, 1, -1, -1, 1};
        const array[int, 9] EY = {0, 0, 1, 0, -1, 1, 1, -1, -1};
        const array[real, 9] W = {0.0, 0.5, 0.0, 0.25, 0.0, 0.75, 0.0, 0.125, 0.0};
        const array[real, {2, 2}] M = {{0.5, 0.25}, {0.125, 0.75}};
    }
    lattices { lattice f(2, 9, real, {300, 20}, {true, true}); }
    initializer I { f.out[x, y | :] = 1.0 + real(x) + real(y); }
    dynamic D { ''' + (dynamic or '''
        array[real, 9] streamed = upstream_dfs(f, x, y, {EX, EY});
        real total = dot_prod(W, streamed);
        f.out[x, y | :] = streamed + total;
    ''') + ''' }
    gauge G -> (real value, real other) {
        array[real, 2] pair = f.in[x, y | 0:1];
        array[real, 2] product = matmul(M, pair);
        value = product[0]; other = sum(f.in[x, y | :]);
    }
    node_classes { node_class B(I, D, G); }
    geometry { nodes[:, :] = B; }
    '''


def generator(source=None, backend='cuda', slice_simplify=True, **options):
    result = compile_source(source or program(), PipelineProfile.CODEGEN,
                            PipelineOptions(require_stencils=True, require_geometry=True,
                                            enable_slice_simplify=slice_simplify))
    result.ast = prepare_c_family_ast(result.ast)
    cls = CudaCppCodeGenerator if backend == 'cuda' else HighwayCodeGenerator
    if backend != 'cuda':
        options['storage_layout'] = 'soa'
    return cls(result.ast, backend_context=build_backend_context(result), **options)


def kernels(code):
    """Kernel definitions only, excluding main and its launch code."""
    return re.findall(r'__global__ void (\w+)\([^\n]*\) \{\n(.*?)\n\}', code, re.S)


@pytest.mark.parametrize('backend,qualifier', [('cuda', '__device__ constexpr'),
                                              ('highway', 'static constexpr')])
def test_array_qualifiers_cover_global_deferred_and_opposite_tables(backend, qualifier):
    source = program('f.out[x, y | :] = bounce_back_dfs(f, x, y, {EX, EY});')
    # Keep a non-unit dot product as well as a matmul to exercise both deferred arrays.
    source = source.replace('other = sum(f.in[x, y | :]);',
                            'other = dot_prod(W, f.in[x, y | :]);')
    gen = generator(source, backend)
    # The shared registration hook also accepts coefficient arrays for matmul.
    gen._register_constexpr_array('gelb_mm_coeff', 'double', (0.5, 0.25))
    code = gen.generate()
    for pattern in (r'int64_t g_EX\[9\]', r'double g_W\[9\]',
                    r'double g_M\[2\]\[2\]', r'int gelb_opp_EX_EY\[9\]',
                    r'\w+ gelb_dp_\w+\[\]', r'double gelb_mm_\w+\[\]'):
        assert re.search(re.escape(qualifier) + ' ' + pattern, code), pattern
    assert re.search(r'static constexpr double g_SCALE = ', code)
    if backend == 'cuda':
        assert not re.search(r'static constexpr [^\n=]+\[', code)


def test_gauge_hook_changes_only_the_device_buffer_fill():
    code = generator().generate()
    gauge = '\n'.join(body for name, body in kernels(code) if 'gauge' in name)
    for name in ('value', 'other'):
        assert f'gelb_buf_{name}_d[g_y][g_x] = g_{name};' in gauge
        assert f'gelb_buf_{name}[' not in gauge
        assert re.search(rf'double gelb_buf_{name}\[', code)
        assert re.search(rf'nc_put_vara_double\([^;]+\(gelb_buf_{name}\)\)\)', code)


@pytest.mark.parametrize('block,dynamic', [(32, False), (256, True)])
def test_tile_load_barrier_precedes_returns_and_uses_local_coordinates(block, dynamic):
    code = generator(cuda_tiled=True, cuda_block_size=block).generate()
    body, = [body for name, body in kernels(code) if '_dyn_' in name]
    assert ('extern __shared__' in body) is dynamic
    assert ('cudaFuncSetAttribute' in code) is dynamic
    if dynamic:
        assert '55728' in code
    assert body.index('__syncthreads();') < body.index('return;')
    assert '_storage[' in body[:body.index('__syncthreads();')]
    reads = re.findall(r's_f\[[^;\n]+', body[body.index('__syncthreads();'):])
    assert reads
    for axis in ('x', 'y'):
        for suffix in ('', ' + 1', ' + 2'):
            assert f'[threadIdx.{axis}{suffix}]' in '\n'.join(reads)
    assert not any('g_x' in read or 'g_y' in read or ' - ' in read for read in reads)


@pytest.mark.parametrize('offsets', list(itertools.product((-1, 0, 1), repeat=2)))
def test_tile_subscripts_are_slowest_axis_first(offsets):
    gen = generator(cuda_tiled=True)
    gen._cuda_body_context, gen._cuda_tiling_active = 'dynamic', True
    addr = LatticeAddress('f', f'{_lname("f")}_old',
                          tuple(AxisOffset(axis, offset) for axis, offset in zip('xy', offsets)), '7')
    expected = 's_f[7]' + ''.join(
        f'[threadIdx.{axis}' + ('', ' + 1', ' + 2')[offset + 1] + ']'
        for axis, offset in reversed(list(zip('xy', offsets))))
    assert gen._emit_scalar_lattice_load(addr) == expected


@pytest.mark.parametrize('coords,df', [
    ((ConstCoord(0), AxisOffset('y')), '1'),
    ((ExprCoord('g_x'), AxisOffset('y')), '1'),
    ((AxisOffset('x', policy='wrap'), AxisOffset('y')), '1'),
    ((AxisOffset('x', policy='clamp'), AxisOffset('y')), '1'),
    ((AxisOffset('y'), AxisOffset('x')), '1'),
    ((AxisOffset('x', 2), AxisOffset('y')), '1'),
    ((AxisOffset('x', -2), AxisOffset('y')), '1'),
    ((AxisOffset('x'),), '1'),
    ((AxisOffset('x'), AxisOffset('y')), None),
])
def test_unsafe_tile_addresses_keep_global_storage(coords, df):
    gen = generator(cuda_tiled=True, cuda_ldg=True)
    gen._cuda_body_context, gen._cuda_tiling_active = 'dynamic', True
    addr = LatticeAddress('f', f'{_lname("f")}_old', coords, df)
    assert gen._emit_scalar_lattice_load(addr) == str(addr)


@pytest.mark.parametrize('context', [None, 'initializer', 'gauge', 'dynamic'])
@pytest.mark.parametrize('tiled', [False, True])
@pytest.mark.parametrize('buffer', ['old', 'new'])
def test_hints_are_scoped_to_dynamic_global_reads_and_new_stores(context, tiled, buffer):
    gen = generator(cuda_ldg=True, cuda_stwt=True)
    gen._cuda_body_context, gen._cuda_tiling_active = context, tiled
    addr = LatticeAddress('f', f'{_lname("f")}_{buffer}',
                          (AxisOffset('x'), AxisOffset('y')), '3')
    load = str(addr)
    if context == 'dynamic' and buffer == 'old':
        load = 's_f[3][threadIdx.y + 1][threadIdx.x + 1]' if tiled else f'__ldg(&{addr})'
    assert gen._emit_scalar_lattice_load(addr) == load
    gen._emit_scalar_lattice_store(addr, 'value')
    expected = (f'__stwt(&{addr}, value);' if context == 'dynamic' and not tiled and buffer == 'new'
                else f'{addr} = value;')
    assert gen._lines[-1].strip() == expected


@pytest.mark.parametrize('ldg,stwt,tiled', [
    (False, False, False), (True, False, False), (False, True, False),
    (True, True, False), (True, True, True),
])
@pytest.mark.parametrize('body', [
    'f.out[x, y | :] = f.in[x - 1, y + 1 | :];',
    'f.out[x, y | :] = bounce_back_dfs(f, x, y, {EX, EY});',
    'f.out[x, y | 0] = f.in[x - 1, y | 0]; f.out[x, y | 1:] = f.in[x, y | 1:];',
])
def test_direct_and_bounce_stores_keep_rhs_load_hints(body, ldg, stwt, tiled):
    code = generator(program(body), cuda_ldg=ldg, cuda_stwt=stwt, cuda_tiled=tiled).generate()
    for name, body_code in kernels(code):
        if '_dyn_' not in name or tiled:
            assert '__ldg(' not in body_code and '__stwt(' not in body_code
        else:
            assert ('__ldg(' in body_code) is ldg
            assert ('__stwt(' in body_code) is stwt
            if ldg and stwt:
                stores = [line for line in body_code.splitlines() if '__stwt(' in line]
                assert stores and all('__ldg(' in line for line in stores)


@pytest.mark.parametrize('phase', ['initializer', 'dynamic', 'gauge'])
def test_body_hook_state_is_restored_even_when_emission_raises(monkeypatch, phase):
    gen = generator(cuda_tiled=True)
    emit_body = gen._emit_block_body
    def fail(block, context):
        assert gen._cuda_body_context == context
        assert gen._cuda_tiling_active is (context == 'dynamic')
        if context == phase:
            raise RuntimeError('stop emission')
        return emit_body(block, context=context)
    monkeypatch.setattr(gen, '_emit_block_body', fail)
    with pytest.raises(RuntimeError, match='stop emission'):
        gen.generate()
    assert gen._cuda_body_context is None
    assert not gen._cuda_tiling_active


def test_text_surgery_methods_are_absent():
    for name in ('_swap_array_constexpr', '_apply_tile_substitution', '_tile_substitute_line',
                 '_apply_cache_hints', '_cache_hint_line'):
        assert not hasattr(CudaCppCodeGenerator, name)
    from gelb.backends.cuda import tiling
    assert not re.search(r'^\s*(?:import re\b|from re\b)', Path(tiling.__file__).read_text(), re.M)


def test_scalar_initializer_is_not_requalified_as_device_storage(monkeypatch):
    gen = generator()
    monkeypatch.setattr(gen, '_emit_expression', lambda value: 'std::sqrt(2.0)')
    gen._emit_global_constant(gen.ast.global_constants.stmts[0])
    assert gen._lines[-1].strip() == 'static constexpr double g_SCALE = std::sqrt(2.0);'


def test_rolled_slice_store_composes_both_cache_hints():
    gen = generator(program('f.out[x, y | :] = f.in[x - 1, y | :];'),
                    slice_simplify=False, cuda_ldg=True, cuda_stwt=True)
    body, = [body for name, body in kernels(gen.generate()) if '_dyn_' in name]
    assert 'for (int gelb_df = 0;' in body
    stores = [line for line in body.splitlines() if '__stwt(' in line]
    assert stores and all('__ldg(' in line and 'gelb_df' in line for line in stores)


@pytest.mark.parametrize('coarsening', [1, 4])
def test_every_dynamic_store_uses_streaming_hint(coarsening):
    code = generator(program('f.out[x, y | :] = f.in[x - 1, y | :];'),
                     cuda_coarsening=coarsening, cuda_ldg=True, cuda_stwt=True).generate()
    body, = [body for name, body in kernels(code) if '_dyn_' in name]
    assert '__ldg(' in body and '__stwt(' in body
    assert not re.search(r'\w+_storage\[[^;\n]*_new[^;\n]*\]\s*=', body)


@pytest.mark.parametrize('dtype,size', [('bool', 1), ('int8', 1), ('int16', 2),
                                       ('int32', 4), ('int', 8), ('real32', 4), ('real', 8)])
@pytest.mark.parametrize('block', [32, 256, 512, 1024])
def test_shared_tile_bytes_and_dynamic_launch(dtype, size, block):
    source = f'''simulation_description("typed shared tiles");
    lattices {{ lattice n(2, 4, {dtype}, {{1200, 12}}, {{true, true}}); }}
    initializer I {{ n.out[x, y | :] = {'true' if dtype == 'bool' else '1'}; }}
    dynamic D {{ n.out[x, y | :] = n.in[x - 1, y + 1 | :]; }}
    gauge G -> ({dtype} value) {{ value = n.in[x, y | 0]; }}
    node_classes {{ node_class B(I, D, G); }}
    geometry {{ nodes[:, :] = B; }}'''
    gen = generator(source, cuda_tiled=True, cuda_block_size=block)
    code = gen.generate()
    expected = (block + 2) * 3 * 4 * size
    assert gen._shared_tile_bytes() == expected
    dynamic = expected > 49152
    assert ('extern __shared__' in code) is dynamic
    assert ('cudaFuncSetAttribute' in code) is dynamic
    if dynamic:
        assert re.search(r'cudaFuncSetAttribute\([^;]*\b' + str(expected) + r'\)', code)
        assert re.search(r'<<<[^>]*\b' + str(expected) + r'>>>', code)
    else:
        assert f's_n[4][3][{block + 2}]' in code
