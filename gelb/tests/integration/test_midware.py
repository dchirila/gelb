#!/usr/bin/env python3
"""
Integration tests for the midware stage.

Tests the midware stage in the context of the full compilation pipeline,
ensuring it integrates correctly with frontend and prepares for backend.
"""

import pytest
from gelb.frontend.stage1_frontend import (
    get_ast,
    validate_ast_root_is_program,
    build_symbols_tables,
    add_implicit_symbols,
    resolve_all_constants,
    resolve_ranges,
    infer_types,
    promote_types,
    validate_types,
    validate_constant_assignments
)
from gelb.midware.stage2_midware import validate_midware_input, fold_constants, validate_division_by_zero
from gelb.gelb_ast.ASTNodes import Program_N
from gelb.tests.test_utils import minimal_gelb_program_1d, get_fully_validated_ast
from gelb.utils.exceptions import GeLBExTypeError


class TestMidwareIntegration:
    """Integration tests for midware in the compilation pipeline."""
    
    def test_frontend_to_midware_pipeline(self):
        """Test that midware integrates correctly with frontend output."""
        gelb_code = minimal_gelb_program_1d(
            global_constants_content="const int N = 32;",
            initializer_content='f.out[x | 0] = 0;',
            dynamic_content='f.out[x | 0] = 1;',
            gauge_content='val = f.in[x | 0];',
            geometry_content='nodes[:] = BULK;'
        )
        
        # Complete frontend pipeline
        ast = get_ast("gelb_program", gelb_code)
        validate_ast_root_is_program(ast)
        ast = build_symbols_tables(ast)
        ast = add_implicit_symbols(ast)
        ast = resolve_all_constants(ast)
        ast = resolve_ranges(ast)
        ast = infer_types(ast)
        ast = validate_constant_assignments(ast)
        
        # Process through midware
        validate_midware_input(ast)
        processed_ast = fold_constants(ast)
        
        # Verify output is suitable for backend
        assert isinstance(processed_ast, Program_N)
        assert processed_ast.global_constants is not None
        assert processed_ast.lattices is not None
        assert processed_ast.node_classes is not None
        assert processed_ast.geometry is not None
    
    def test_midware_with_ex0_example_structure(self):
        """Test midware with a structure similar to ex0_int_vec_setto_one.gelb."""
        gelb_code = '''
        simulation_description("Pretty much the hello world of GeLB");

        lattices {
          lattice f(1, 1, int, 32, false);
        }

        initializer SetDFsToZero {
          f.out[x | 0] = 0;
        }

        dynamic SetDFsToOne {
          f.out[x | 0] = 1;
        }

        gauge CurrentState -> (int state) {
          state = f.in[x | 0];
        }

        node_classes {
          node_class BULK(SetDFsToZero, SetDFsToOne, CurrentState);
        }

        geometry {
          nodes[:] = BULK;
        }
        '''
        
        # Complete frontend pipeline
        ast = get_ast("gelb_program", gelb_code)
        validate_ast_root_is_program(ast)
        ast = build_symbols_tables(ast)
        ast = add_implicit_symbols(ast)
        ast = resolve_all_constants(ast)
        ast = resolve_ranges(ast)
        ast = infer_types(ast)
        ast = validate_constant_assignments(ast)
        
        # Process through midware
        validate_midware_input(ast)
        processed_ast = fold_constants(ast)
        
        # Verify key structures for backend
        assert isinstance(processed_ast, Program_N)
        
        # Should have lattice definition
        assert processed_ast.lattices is not None
        assert len(processed_ast.lattices.stmts) == 1
        
        # Should have one of each block type
        assert len(processed_ast.initializers) == 1
        assert len(processed_ast.dynamics) == 1
        assert len(processed_ast.gauges) == 1
        
        # Should have node class definition
        assert processed_ast.node_classes is not None
        assert len(processed_ast.node_classes.stmts) == 1
        
        # Should have geometry setup
        assert processed_ast.geometry is not None
    
    def test_midware_preserves_type_information(self):
        """Test that midware preserves type inference information."""
        gelb_code = '''
        simulation_description("Test type preservation");
        
        global_constants {
            const int N = 16;
            const real PI = 3.14;
        }
        
        lattices {
            lattice f(1, 1, real, N, true);
        }
        
        initializer Init {
            f.out[x | 0] = PI;
        }
        
        dynamic Update {
            f.out[x | 0] = f.in[x | 0] + 1.0;
        }
        
        gauge Output -> (real value) {
            value = f.in[x | 0];
        }
        
        node_classes {
            node_class BULK(Init, Update, Output);
        }
        
        geometry {
            nodes[:] = BULK;
        }
        '''
        
        # Complete frontend pipeline with type inference
        ast = get_ast("gelb_program", gelb_code)
        validate_ast_root_is_program(ast)
        ast = build_symbols_tables(ast)
        ast = add_implicit_symbols(ast)
        ast = resolve_all_constants(ast)
        ast = resolve_ranges(ast)
        ast = infer_types(ast)
        ast = validate_constant_assignments(ast)
        
        # Verify type information exists before midware
        initializer_stmt = ast.initializers[0].stmts[0]
        assert hasattr(initializer_stmt.rhs, 'inferred_type')
        
        # Process through midware
        validate_midware_input(ast)
        processed_ast = fold_constants(ast)
        
        # Verify type information is preserved
        processed_initializer_stmt = processed_ast.initializers[0].stmts[0]
        assert hasattr(processed_initializer_stmt.rhs, 'inferred_type')
        
        # For pass-through, should be the same object
        assert processed_initializer_stmt is initializer_stmt
    
    def test_midware_error_handling(self):
        """Test that midware properly handles invalid input."""
        # Test with non-Program_N input
        from gelb.gelb_ast.ASTNodes import IntLiteral_N
        invalid_ast = IntLiteral_N(code_range=None, value=42)
        
        with pytest.raises(TypeError) as excinfo:
            validate_midware_input(invalid_ast)
        
        assert "Expected Program_N, got IntLiteral_N" in str(excinfo.value)
    
    def test_division_by_zero_detection_integration(self):
        """Test that division by zero detection works in the full pipeline."""
        
        # Test case: constant that evaluates to zero through folding
        gelb_code = minimal_gelb_program_1d(
            global_constants_content="const int ZERO = 3 - 3;",
            initializer_content="f.out[x | 0] = 1 / ZERO;"
        )
        
        # Run through frontend
        ast = get_ast("gelb_program", gelb_code)
        validate_ast_root_is_program(ast)
        ast = build_symbols_tables(ast)
        ast = add_implicit_symbols(ast)
        ast = resolve_all_constants(ast)
        ast = resolve_ranges(ast) 
        ast = infer_types(ast)
        ast = validate_constant_assignments(ast)
        
        # Process through midware stages
        validate_midware_input(ast)
        folded_ast = fold_constants(ast)  # This should fold ZERO to 0
        
        # Division by zero detection should catch the error
        with pytest.raises(GeLBExTypeError) as excinfo:
            validate_division_by_zero(folded_ast)
        
        assert "Division by zero" in str(excinfo.value.error)
        assert "divisor is" in str(excinfo.value.error)
    
    def test_division_by_zero_valid_cases_integration(self):
        """Test that valid divisions pass through the full pipeline."""
        # Test case: valid division after constant folding
        gelb_code = minimal_gelb_program_1d(
            global_constants_content="const int FIVE = 2 + 3;",
            initializer_content="f.out[x | 0] = 10 / FIVE;"
        )
        
        # Run through frontend
        ast = get_ast("gelb_program", gelb_code)
        validate_ast_root_is_program(ast)
        ast = build_symbols_tables(ast)
        ast = add_implicit_symbols(ast)
        ast = resolve_all_constants(ast)
        ast = resolve_ranges(ast)
        ast = infer_types(ast)
        ast = validate_constant_assignments(ast)
        
        # Process through midware stages
        validate_midware_input(ast)
        folded_ast = fold_constants(ast)  # This should fold FIVE to 5
        validated_ast = validate_division_by_zero(folded_ast)  # Should not raise error
        
        # Verify the AST is returned successfully
        assert isinstance(validated_ast, Program_N)

    def test_intrinsic_function_through_full_pipeline(self):
        """Test that intrinsic functions (sum, dot_prod) work through the full pipeline.

        TypePromotionVisitor, TypeValidationVisitor, ConstantFoldingVisitor and
        DivisionByZeroValidator each need a visitIntrinsicFunctionCall_N; a missing
        one raises GeLBExMissingASTVisitationMethod in a downstream stage.
        """
        gelb_code = '''
        simulation_description("Intrinsic function pipeline test");

        lattices {
            lattice f(1, 3, real, 8, false);
        }

        initializer Init {
            f.out[x | 0] = 0.0;
            f.out[x | 1] = 0.0;
            f.out[x | 2] = 0.0;
        }

        dynamic Dyn {
            real f0 = f.in[x | 0];
            real f1 = f.in[x | 1];
            real f2 = f.in[x | 2];
            real rho = f0 + f1 + f2;
            f.out[x | 0] = f0;
            f.out[x | 1] = f1;
            f.out[x | 2] = f2;
        }

        gauge Out -> (real val) {
            val = sum({f.in[x | 0], f.in[x | 1], f.in[x | 2]});
        }

        node_classes {
            node_class BULK(Init, Dyn, Out);
        }

        geometry {
            nodes[:] = BULK;
        }
        '''

        # Run through full frontend pipeline, including type promotion & validation
        ast = get_ast("gelb_program", gelb_code)
        validate_ast_root_is_program(ast)
        ast = build_symbols_tables(ast)
        ast = add_implicit_symbols(ast)
        ast = resolve_all_constants(ast)
        ast = resolve_ranges(ast)
        ast = infer_types(ast)
        ast = promote_types(ast)
        ast = validate_types(ast)
        ast = validate_constant_assignments(ast)

        # Process through the full midware pipeline
        validate_midware_input(ast)
        folded_ast = fold_constants(ast)
        validated_ast = validate_division_by_zero(folded_ast)

        assert isinstance(validated_ast, Program_N)


class TestTypePromotionIntegration:
    """End-to-end tests for type promotion through the full pipeline.

    These tests verify that programs with mixed-type arithmetic,
    comparisons, and assignments compile through the full frontend +
    midware pipeline without errors.  Derived from former standalone
    example files (test_type_promotion*.gelb).
    """

    def test_arithmetic_promotion_int_real(self):
        """int + real promotes correctly through full pipeline."""
        code = minimal_gelb_program_1d(
            initializer_content="real x1; x1 = 1 + 2.5;\nf.out[x | 0] = 0;")
        ast = get_fully_validated_ast(code)
        assert isinstance(ast, Program_N)

    def test_bool_int_promotion(self):
        """bool + int promotes correctly."""
        code = minimal_gelb_program_1d(
            initializer_content="int x2; x2 = true + 5;\nf.out[x | 0] = 0;")
        ast = get_fully_validated_ast(code)
        assert isinstance(ast, Program_N)

    def test_bool_real_promotion(self):
        """bool * real promotes correctly."""
        code = minimal_gelb_program_1d(
            initializer_content="real x3; x3 = false * 3.14;\nf.out[x | 0] = 0;")
        ast = get_fully_validated_ast(code)
        assert isinstance(ast, Program_N)

    def test_comparison_with_promotion(self):
        """int < real promotes correctly."""
        code = minimal_gelb_program_1d(
            initializer_content="bool b1; b1 = 1 < 2.5;\nf.out[x | 0] = 0;")
        ast = get_fully_validated_ast(code)
        assert isinstance(ast, Program_N)

    def test_assignment_promotion(self):
        """int assigned to real promotes correctly."""
        code = minimal_gelb_program_1d(
            initializer_content="real z; z = 42;\nf.out[x | 0] = 0;")
        ast = get_fully_validated_ast(code)
        assert isinstance(ast, Program_N)

    def test_const_with_promotion(self):
        """const real = int promotes correctly."""
        code = minimal_gelb_program_1d(
            global_constants_content="const real PI = 3.14159;",
            initializer_content=(
                "const real radius = 10;\n"
                "real area; area = PI * radius * radius;\n"
                "bool big; big = area > 100;\n"
                "f.out[x | 0] = 0;"))
        ast = get_fully_validated_ast(code)
        assert isinstance(ast, Program_N)

    def test_mixed_chain(self):
        """Complex mixed-type chain through full pipeline."""
        code = minimal_gelb_program_1d(
            dynamic_content=(
                "real result; result = 2 * 3.14;\n"
                "f.out[x | 0] = f.in[x | 0];"))
        ast = get_fully_validated_ast(code)
        assert isinstance(ast, Program_N)


class TestTypeErrorIntegration:
    """End-to-end tests for type errors through the full pipeline.

    These tests verify that invalid type combinations are correctly
    rejected.  Derived from former standalone example file
    (test_type_errors.gelb).
    """

    def test_logical_and_on_int_rejects(self):
        """int && int should be rejected by type validation."""
        code = minimal_gelb_program_1d(
            initializer_content="bool b; b = 1 && 2;\nf.out[x | 0] = 0;")
        with pytest.raises(GeLBExTypeError):
            get_fully_validated_ast(code)

# Exercise executable values and both optimized and plain compilation paths.
from gelb.tests.integration._toolchain import (
    requires_compiler, requires_cpp_highway_compiler, requires_gpu_cuda_cpp_compiler,
)
import numpy as np


_SLICE_CONFIGS = [
    pytest.param('cpu_fortran_serial', None, marks=requires_compiler, id='fortran'),
    *(pytest.param('cpu_highway', layout, marks=requires_cpp_highway_compiler, id=layout)
      for layout in ('soa', 'aos', 'cbt')),
    pytest.param('gpu_cuda_cpp', None, marks=[pytest.mark.gpu, requires_gpu_cuda_cpp_compiler], id='cuda'),
]


_ARRAY_WEIGHTS = '{1.0,2.0,3.0,4.0,5.0,6.0,7.0,8.0,9.0}'
_RUNTIME_INTS = 'array[int, 9] k = A + x; '
_LOCAL_SQUARE = 'array[real, 9] q = W * W; '
_TAIL = ',1.0,2.0,3.0,4.0,5.0,6.0,7.0,8.0}'


def _slice_program(body):
    return f'''simulation_description("Slice scalarization");
    global_constants {{
      const array[real, 9] W = {_ARRAY_WEIGHTS};
      const array[int, 9] A = {{1,2,3,4,5,6,7,8,9}};
      const array[int, 9] EX = {{0,1,0,-1,0,1,-1,-1,1}};
      const array[int, 9] EY = {{0,0,1,0,-1,1,1,-1,-1}};
    }}
    lattices {{ lattice f(2,9,real,{{8,4}},{{true,true}}); }}
    initializer I {{ f.out[x,y|:] = real(x) + W; }}
    dynamic D {{ {body} }}
    gauge G -> ({', '.join(f'real v{i}' for i in range(9))}) {{
      {' '.join(f'v{i} = f.in[x,y|{i}];' for i in range(9))}
    }}
    node_classes {{ node_class B(I,D,G); }}
    geometry {{ nodes[:,:] = B; }}
    function Cast(array[int,9] arg) -> (array[real,9] result) {{ result = real(arg); }}
    '''


# Each expected value depends on the direction; runtime casts also depend on x.
_SLICE_CASES = [
    ('cast-local', _RUNTIME_INTS + 'array[real,9] r; r = real(k); f.out[x,y|:] = r;', lambda w,x: w+x, 'all'),
    ('cast-global', 'array[real,9] r; r = real(A); f.out[x,y|:] = r;', lambda w,x: w, 'all'),
    ('cast-narrow', _RUNTIME_INTS + 'array[real32,9] r; r = real32(k); f.out[x,y|:] = r;', lambda w,x: w+x, 'all'),
    ('cast-integer', 'array[int32,9] r; r = int32(W); f.out[x,y|:] = r;', lambda w,x: w, 'all'),
    ('cast-function', _RUNTIME_INTS + 'array[real,9] r = Cast(k); f.out[x,y|:] = r;', lambda w,x: w+x, 'all'),
    ('cast-whole', _RUNTIME_INTS + 'int s = sum(k); array[real,9] r; r = real(k); f.out[x,y|:] = r + real(s);', lambda w,x: w+10*x+45, 'all'),
    ('cast-declaration', _RUNTIME_INTS + 'array[real,9] r = real(k); f.out[x,y|:] = r;', lambda w,x: w+x, 'all'),
    ('cast-slice', 'f.out[x,y|:] = real(f.in[x,y|:]) * 0.5;', lambda w,x: (w+x)*0.5, 'all'),
    ('cast-nested', 'f.out[x,y|:] = real(real32(f.in[x,y|:])) * 0.5;', lambda w,x: (w+x)*0.5, 'all'),
    ('cast-bare', 'f.out[x,y|:] = real(f.in[x,y|:]);', lambda w,x: w+x, 'all'),
    ('element-cast', 'array[int,9] q = A*A; f.out[x,y|:] = W + real(q[8]);', lambda w,x: w+81, 'all'),
    ('element-math', 'array[int,9] q = A*A; f.out[x,y|:] = W + sqrt(real(q[8]));', lambda w,x: w+9, 'all'),
    ('slice-open', _LOCAL_SQUARE + 'f.out[x,y|:] = f.in[x,y|:] + q[:];', lambda w,x: w+x+w*w, 'fortran'),
    ('slice-explicit', _LOCAL_SQUARE + 'f.out[x,y|:] = f.in[x,y|:] + q[0:8];', lambda w,x: w+x+w*w, 'fortran'),
    ('collision', 'array[real,9] a = W*W; real b_0 = 1.0; array[real,9] b = a*2.0; f.out[x,y|:] = b+b_0;', lambda w,x: 2*w*w+1, 'all'),
    ('reduction-sum', _LOCAL_SQUARE + 'f.out[x,y|:] = q + sum(q);', lambda w,x: w*w+285, 'all'),
    ('reduction-dot', _LOCAL_SQUARE + 'f.out[x,y|:] = W * dot_prod(W,q);', lambda w,x: w*2025, 'all'),
    ('literal-store', 'f.out[x,y|:] = 2.0 * {f.in[x,y|0]' + _TAIL + ';', lambda w,x: np.where(w==1,2*(x+1),2*(w-1)), 'literal'),
    ('literal-declaration', 'array[real,9] q = 2.0 * {f.in[x,y|0]' + _TAIL + '; f.out[x,y|:] = q;', lambda w,x: np.where(w==1,2*(x+1),2*(w-1)), 'literal'),
    ('literal-cast', 'f.out[x,y|:] = real({x,1,2,3,4,5,6,7,8});', lambda w,x: np.where(w==1,x,w-1), 'all'),
    ('literal-repeated', 'f.out[x,y|:] = 2.0 * {' + ','.join(['f.in[x,y|0]*3.0']*9) + '};', lambda w,x: 6*(x+1), 'literal'),
    ('singleton', _LOCAL_SQUARE + 'array[real,9] c = {q[8:8]' + _TAIL + '; f.out[x,y|:] = f.in[x,y|:] + c;', lambda w,x: w+x+np.where(w==1,81,w-1), 'all'),
    ('streaming', 'array[real,9] g = upstream_dfs(f,x,y,{EX,EY}); f.out[x,y|:] = g;', lambda w,x: (x-np.array([0,1,0,-1,0,1,-1,-1,1])[:,None,None])%8+w, 'all'),
]


@pytest.mark.parametrize('backend,layout', _SLICE_CONFIGS)
@pytest.mark.parametrize('name,body,expected,plain', _SLICE_CASES, ids=[c[0] for c in _SLICE_CASES])
def test_slice_scalarization_values(tmp_path, monkeypatch, backend, layout, name, body, expected, plain):
    from gelb.backends.highway.common import _detect_avx512_available
    from gelb.tests.integration.test_tutorial_regressions import run_source
    if layout == 'cbt' and not _detect_avx512_available():
        pytest.skip('the cbt layout needs AVX-512')
    w = np.arange(1,10,dtype=float)[:,None,None]
    x = np.arange(8,dtype=float)[None,None,:]
    target = np.broadcast_to(expected(w,x), (9,4,8))
    flags = f'--storage-layout {layout}' if layout else ''
    results = []
    modes = ['default']
    if (plain == 'all' or (plain == 'fortran' and backend == 'cpu_fortran_serial')
            or (plain == 'literal' and layout not in ('soa', 'cbt'))):
        modes.append('plain')
    for mode in modes:
        monkeypatch.setenv('GELBC_EXTRA', flags + (' --no-slice-simplify --no-scalar-cse' if mode == 'plain' else ''))
        directory = tmp_path / mode
        directory.mkdir()
        fields = run_source(directory, backend, _slice_program(body))
        actual = np.stack([fields[f'v{i}'][-1] for i in range(9)])
        np.testing.assert_array_equal(actual, target)
        results.append(actual)
    if len(results) == 2:
        assert results[0].tobytes() == results[1].tobytes()


@pytest.mark.parametrize('body,expected', [
    (_LOCAL_SQUARE + 'f.out[x,y|:] = f.in[x,y|:] + W*sum(q*2.0) + dot_prod(q*2.0,W);', lambda w,x: w+x+570*w+4050),
    ('array[real,9] a = W*W; array[real,9] b = W*2.0; real u = sum(a+b)*2.0; real v = sum(a+b)*2.0; f.out[x,y|:] = W+u+v;', lambda w,x: w+1500),
])
def test_reductions_keep_array_expression_operands(tmp_path, monkeypatch, body, expected):
    from gelb.tests.integration._toolchain import HAS_GFORTRAN
    if not HAS_GFORTRAN:
        pytest.skip('gfortran is required')
    test_slice_scalarization_values(tmp_path, monkeypatch, 'cpu_fortran_serial', None,
                                    'reduction-expression', body, expected, 'all')


def _run_slice_repair_modes(tmp_path, monkeypatch, backend, layout, source, expected):
    from gelb.backends.highway.common import _detect_avx512_available
    from gelb.tests.integration.test_tutorial_regressions import run_source

    if layout == 'cbt' and not _detect_avx512_available():
        pytest.skip('the cbt layout needs AVX-512')
    flags = f'--storage-layout {layout}' if layout else ''
    values = []
    for mode, extra in [('default', ''), ('plain', ' --no-slice-simplify --no-scalar-cse')]:
        monkeypatch.setenv('GELBC_EXTRA', flags + extra)
        directory = tmp_path / mode
        directory.mkdir()
        fields = run_source(directory, backend, source)
        actual = np.stack([fields[f'v{i}'] for i in range(9)])
        target = np.broadcast_to(expected, actual[:, -1].shape)
        assert actual[:, -1].tobytes() == target.tobytes()
        values.append(actual)
    assert values[0].tobytes() == values[1].tobytes()


def _with_matmul_matrix(source):
    matrix = '{' + ','.join(
        '{' + ','.join('1.' if row == col else '0.' for col in range(9)) + '}'
        for row in range(9)
    ) + '}'
    return source.replace('global_constants {', f'global_constants {{ const array[real, {{9, 9}}] M = {matrix};')


@pytest.mark.parametrize('backend,layout', _SLICE_CONFIGS)
@pytest.mark.parametrize('case', ['reassigned', 'chain', 'function', 'bounce'])
def test_whole_array_reassignment_values(tmp_path, monkeypatch, backend, layout, case):
    w = np.arange(1, 10, dtype=float)[:, None, None]
    x = np.arange(8, dtype=float)[None, None, :]
    body = 'array[real, 9] a = f.in[x,y|:]; '
    if case == 'reassigned':
        body += 'array[real, 9] r; r = matmul(M, a); f.out[x,y|:] = r;'
        expected = w + x
    elif case == 'chain':
        body += 'array[real, 9] b = W * real(x); array[real, 9] r = b; r = matmul(M, a); f.out[x,y|:] = r + b;'
        expected = w + x + w * x
    elif case == 'function':
        body += 'array[real, 9] r = Transform(a); f.out[x,y|:] = r;'
        expected = w + x
    else:
        body += 'array[real, 9] r; r = bounce_back_dfs(f,x,y,{EX,EY}); f.out[x,y|:] = r;'
        offsets = np.array([0, 1, 0, -1, 0, 1, -1, -1, 1])[:, None, None]
        expected = w[[0, 3, 4, 1, 2, 7, 8, 5, 6]] + (x + offsets) % 8
    source = _with_matmul_matrix(_slice_program(body))
    if case == 'function':
        source += 'function Transform(array[real, 9] v) -> (array[real, 9] outv) { outv = matmul(M, v); }'
    _run_slice_repair_modes(tmp_path, monkeypatch, backend, layout, source, expected)


@pytest.mark.parametrize('backend,layout', _SLICE_CONFIGS)
@pytest.mark.parametrize('case', [
    'lattice', 'array-slice', 'array-name', 'array-name-offset', 'mixed-width', 'negative-zero',
])
def test_singleton_slice_coercion_values(tmp_path, monkeypatch, backend, layout, case):
    dtype = 'real32' if case == 'mixed-width' else 'real'
    use_local = case in ('array-name', 'array-name-offset')
    read = 'a1' if use_local else 'g.in[x,y|:]'
    element = 'q[8:8]' if case == 'array-slice' else 'q[8]'
    zero = case == 'negative-zero'
    qfactor = '-0.0' if zero else 'real(x) * 0.125'
    local = 'array[real, 1] a1 = g.in[x,y|:]; ' if use_local else ''
    entries = (f'{read} + {element}, 1.' if case != 'array-name-offset' else '1., a1 + q[1]')
    body = (f'array[real, 9] q = W * ({qfactor}); {local}'
            f'f.out[x,y|:] = {{{entries}, 2., 3., 4., 5., 6., 7., 8.}}; '
            'g.out[x,y|0] = g.in[x,y|0];')
    initial = '-0.0' if zero else f'{dtype}(1.25) + {dtype}(x) * {dtype}(0.125)'
    source = _slice_program(body).replace(
        'lattice f(2,9,real,{8,4},{true,true});',
        f'lattice f(2,9,real,{{8,4}},{{true,true}}); lattice g(2,1,{dtype},{{8,4}},{{true,true}});',
    ).replace('f.out[x,y|:] = real(x) + W;', f'f.out[x,y|:] = real(x) + W; g.out[x,y|0] = {initial};')
    expected = np.broadcast_to(np.arange(9, dtype=float)[:, None, None], (9, 4, 8)).copy()
    if case == 'array-name-offset':
        expected[0] = 1.0
        expected[1] = 1.25 + 0.375 * np.arange(8)
    else:
        expected[0] = -0.0 if zero else 1.25 + 1.25 * np.arange(8)
    _run_slice_repair_modes(tmp_path, monkeypatch, backend, layout, source, expected)


@pytest.mark.parametrize('case,body', [
    ('row', 'array[real, {2, 9}] m; m = 3.0; f.out[x,y|:] = m[1, :] * 2.0;'),
    ('column', 'array[real, {9, 2}] m; m = 3.0; f.out[x,y|:] = m[:, 1] * 2.0;'),
    ('partial', 'array[real, {2, 10}] m; m = 3.0; f.out[x,y|:] = m[1, 1:9] * 2.0;'),
    ('declaration', 'array[real, {2, 9}] m; m = 3.0; array[real, 9] r = m[1, :] * 2.0; f.out[x,y|:] = r;'),
    ('narrow-cast', 'array[real, {2, 9}] m; m = 3.0; f.out[x,y|:] = real32(m[1, :]) * real32(2.0);'),
    ('sum', 'array[real, {2, 9}] m; m = 3.0; array[real, 9] q = W * real(x); f.out[x,y|:] = m[1, :] + q;'),
    ('row-store', 'array[real, {2, 9}] u2; u2[1, :] = W; f.out[x,y|:] = u2[1, :] * 2.0;'),
    ('upstream', 'array[real, 9] r; r = upstream_dfs(f,x,y,{EX,EY}); f.out[x,y|:] = r;'),
    ('element-store', 'array[real, 9] r = f.in[x,y|:]; r[0] = 42.0; f.out[x,y|:] = r;'),
])
@requires_compiler
def test_fortran_store_and_multidimensional_slice_values(tmp_path, monkeypatch, case, body):
    w = np.arange(1, 10, dtype=float)[:, None, None]
    x = np.arange(8, dtype=float)[None, None, :]
    if case == 'sum':
        expected = 3.0 + w * x
    elif case == 'row-store':
        expected = 2.0 * w
    elif case == 'upstream':
        offsets = np.array([0, 1, 0, -1, 0, 1, -1, -1, 1])[:, None, None]
        expected = (x - offsets) % 8 + w
    elif case == 'element-store':
        expected = w + x
        expected[0] = 42.0
    else:
        expected = np.full((9, 4, 8), 6.0)
    _run_slice_repair_modes(tmp_path, monkeypatch, 'cpu_fortran_serial', None, _slice_program(body), expected)


@pytest.mark.parametrize('backend,layout', _SLICE_CONFIGS)
@pytest.mark.parametrize('case', ['literal', 'slice', 'scaled', 'read', 'pair', 'combined', 'singleton'])
def test_short_lattice_stores_read_whole_locals(tmp_path, monkeypatch, backend, layout, case):
    from gelb.backends.highway.common import _detect_avx512_available
    from gelb.tests.integration.test_tutorial_regressions import run_source

    if layout == 'cbt' and not _detect_avx512_available():
        pytest.skip('the cbt layout needs AVX-512')
    stores = {
        'literal': '{q[8], 1.0}',
        'slice': 'q[7:8]',
        'scaled': '2.0 * q[7:8]',
        'read': '{f.in[x, y | 0] + q[8], 1.0}',
    }
    declaration = 'array[real, 9] q = W * real(x + 1); '
    x = np.arange(8, dtype=float)
    expected = {}
    if case in stores:
        source = _slice_program(
            declaration + f'f.out[x, y | 0:1] = {stores[case]}; '
            'f.out[x, y | 2:8] = f.in[x, y | 2:8];')
        first, second = {
            'literal': (9 * (x + 1), np.ones_like(x)),
            'slice': (8 * (x + 1), 9 * (x + 1)),
            'scaled': (16 * (x + 1), 18 * (x + 1)),
            'read': (10 * (x + 1), np.ones_like(x)),
        }[case]
        expected = {'v0': first, 'v1': second}
    else:
        singleton = case == 'singleton'
        extra = 'q[8]' if singleton else '{q[7], q[8]}'
        update = 'q' if case == 'combined' else 'f.in[x, y | :]'
        source = _slice_program(declaration + f'g.out[x, y | :] = {extra}; f.out[x, y | :] = {update};')
        source = source.replace('lattices {', f'lattices {{ lattice g(2,{1 if singleton else 2},real,{{8,4}},{{true,true}});')
        source = source.replace('= real(x) + W;', '= real(x) + W; g.out[x, y | :] = 0.0;')
        source = source.replace('real v8)', 'real v8, real w0)' if singleton else 'real v8, real w0, real w1)')
        source = source.replace('v8 = f.in[x,y|8];', 'v8 = f.in[x,y|8]; w0 = g.in[x,y|0];'
                                + ('' if singleton else ' w1 = g.in[x,y|1];'))
        expected = {'w0': (9 if singleton else 8) * (x + 1)}
        if not singleton:
            expected['w1'] = 9 * (x + 1)
        if case == 'combined':
            expected['v8'] = 9 * (x + 1)

    flags = f'--storage-layout {layout}' if layout else ''
    values = []
    for mode, extra_flags in [('default', ''), ('plain', ' --no-slice-simplify --no-scalar-cse')]:
        monkeypatch.setenv('GELBC_EXTRA', flags + extra_flags)
        directory = tmp_path / mode
        directory.mkdir()
        data = run_source(directory, backend, source)
        for name, value in expected.items():
            actual = data[name][-1]
            assert actual.tobytes() == np.broadcast_to(value, actual.shape).tobytes()
        values.append({name: field.tobytes() for name, field in data.items()})
    assert values[0] == values[1]


@pytest.mark.parametrize('rank', [3, 16])
def test_multidimensional_declarations_report_rank_limit(rank):
    from gelb.compiler_pipeline import PipelineProfile, compile_source
    from gelb.utils.exceptions import GeLBExTypeError

    shape = '{' + ','.join(['2'] * rank) + '}'
    source = _slice_program(f'array[real, {shape}] m; f.out[x,y|:] = W;')
    with pytest.raises(GeLBExTypeError, match=rf'Arrays have rank at most 2 \(got {rank} dimensions\)') as error:
        compile_source(source, PipelineProfile.CODEGEN)
    line, column = error.value._source_location()
    assert source.splitlines()[line - 1][column:].startswith(f'array[real, {shape}]')


def _matrix_program(body):
    return f'''simulation_description("Matrix locals and stores");
    global_constants {{
      const array[real, {{2, 2}}] H = {{{{1., 2.}}, {{3., 4.}}}};
      const array[int, {{2, 2}}] HI = {{{{1, 2}}, {{3, 4}}}};
      const array[int, 2] VI = {{2, 3}};
      const array[int, 3] EX3 = {{0, 1, -1}};
      const array[int, 3] EY3 = {{0, 0, 0}};
    }}
    lattices {{ lattice f(2, 3, real, {{64, 8}}, {{true, true}}); }}
    initializer I {{ f.out[x,y|:] = {{1., 2., 3.}} + real(x)*0.125 + real(y)*0.5; }}
    dynamic D {{ f.out[x,y|:] = f.in[x,y|:]; }}
    gauge G -> (real o0, real o1, real o2, real o3) {{
      real v = f.in[x,y|0]; real w = v + 1.;
      {body}
    }}
    function Flip(array[real, {{2, 2}}] a) -> (array[real, {{2, 2}}] r) {{ r = transpose(a); }}
    function Row(array[real, {{2, 2}}] a) -> (array[real, 2] r) {{ r = a[:, 0]; }}
    node_classes {{ node_class B(I,D,G); }}
    geometry {{ nodes[:,:] = B; }}
    '''


_MATRIX_LOCAL = 'array[real, {2, 2}] m = {{v, 2.}, {3., w}}; '
_MATRIX_READ = 'o0=m[0,0]; o1=m[0,1]; o2=m[1,0]; o3=m[1,1];'
_MATRIX_CASES = [
    ('broadcast', 'array[real, {2,2}] m; m=v; ' + _MATRIX_READ, lambda v: [v,v,v,v]),
    ('local-copy', _MATRIX_LOCAL + 'array[real, {2,2}] n=m; m=n; ' + _MATRIX_READ,
     lambda v: [v,2.,3.,v+1]),
    ('global-int-promotion', 'array[real, {2,2}] m=HI; m=m+v; ' + _MATRIX_READ,
     lambda v: [v+1,v+2,v+3,v+4]),
    ('int-literal-promotion', 'array[real, {2,2}] m={{1,2},{3,4}}; m=m+v; ' + _MATRIX_READ,
     lambda v: [v+1,v+2,v+3,v+4]),
    ('self-reduction', _MATRIX_LOCAL + 'm=m+sum(m); ' + _MATRIX_READ,
     lambda v: [3*v+6,2*v+8,2*v+9,3*v+7]),
    ('bool', _MATRIX_LOCAL + 'array[bool, {2,2}] b=bool(m>2.); b=b && true; '
     'o0=real(b[0,0]); o1=real(b[0,1]); o2=real(b[1,0]); o3=real(b[1,1]);',
     lambda v: [v>2,False,True,v+1>2]),
    ('row-column-reads', _MATRIX_LOCAL + 'array[real,2] a=m[0,:]; array[real,2] b=m[:,1]; '
     'o0=a[0]; o1=a[1]; o2=b[0]; o3=b[1];', lambda v: [v,2,2,v+1]),
    ('global-slices', 'array[real,2] a=H[:,1]; array[real,{2,2}] b=H[0:1,0:1]; '
     'o0=a[0]; o1=a[1]; o2=b[1,0]; o3=b[1,1];', lambda v: [2,4,3,4]),
    ('element-store', _MATRIX_LOCAL + 'm[1,0]=v+2.; ' + _MATRIX_READ, lambda v: [v,2,v+2,v+1]),
    ('row-overlap', _MATRIX_LOCAL + 'm[0,:]=m[:,0]; ' + _MATRIX_READ, lambda v: [v,3,3,v+1]),
    ('column-overlap', _MATRIX_LOCAL + 'm[:,1]=m[1,:]; ' + _MATRIX_READ, lambda v: [v,3,3,v+1]),
    ('submatrix-store', 'array[real,{2,3}] m={{v,2.,3.},{4.,5.,w}}; '
     'm[0:1,1:2]=m[0:1,0:1]; o0=m[0,1]; o1=m[0,2]; o2=m[1,1]; o3=m[1,2];',
     lambda v: [v,2,4,5]),
    ('vector-overlap', 'array[real,3] a={v,2.,w}; a[1:2]=a[0:1]; '
     'o0=a[0]; o1=a[1]; o2=a[2]; o3=sum(a);', lambda v: [v,v,2,2*v+2]),
    ('vector-literal-store', 'array[real,3] a={v,2.,w}; a[0:1]={a[2],2.}; '
     'a[2]=v; o0=a[0]; o1=a[1]; o2=a[2]; o3=sum(a);', lambda v: [v+1,2,v,2*v+3]),
    ('transpose-self', _MATRIX_LOCAL + 'm=transpose(m); ' + _MATRIX_READ, lambda v: [v,3,2,v+1]),
    ('transpose-global', 'array[real,{2,2}] m=transpose(H); ' + _MATRIX_READ, lambda v: [1,3,2,4]),
    ('local-matmul-global-vector', _MATRIX_LOCAL + 'array[real,2] a=matmul(m,VI); '
     'o0=a[0]; o1=a[1]; o2=sum(m); o3=sum(m+1.);', lambda v: [2*v+6,3*v+9,2*v+6,2*v+10]),
    ('matmul-self', _MATRIX_LOCAL + 'm=matmul(m,m); ' + _MATRIX_READ,
     lambda v: [v*v+6,4*v+2,6*v+3,(v+1)*(v+1)+6]),
    ('nested-matrix', _MATRIX_LOCAL + 'm=transpose(matmul(m,H)); ' + _MATRIX_READ,
     lambda v: [v+6,3*v+6,2*v+8,4*v+10]),
    ('function-matrix', _MATRIX_LOCAL + 'm=Flip(m); ' + _MATRIX_READ, lambda v: [v,3,2,v+1]),
    ('function-row', _MATRIX_LOCAL + 'm[0,:]=Row(m); ' + _MATRIX_READ, lambda v: [v,3,3,v+1]),
]


@pytest.mark.parametrize('backend,layout', _SLICE_CONFIGS)
@pytest.mark.parametrize('strict', [False, True], ids=['default', 'strict'])
@pytest.mark.parametrize('case,body,expected', _MATRIX_CASES, ids=[c[0] for c in _MATRIX_CASES])
def test_matrix_local_values(tmp_path, backend, layout, strict, case, body, expected):
    """Matrix expressions and simultaneous stores preserve every selected value."""
    from gelb.backends.highway.common import _detect_avx512_available
    from gelb.tests.integration.test_real_width_contract import _run

    if layout == 'cbt' and not _detect_avx512_available():
        pytest.skip('the cbt layout needs AVX-512')
    with _run(tmp_path, _matrix_program(body), backend, threads=1, strict_cuda=False,
              extra=f'--storage-layout {layout}' if layout else '',
              run_args=('--strict-fp',) if strict else ()) as nc:
        nc.set_auto_mask(False)
        v = 1. + np.arange(64)[None,:]*0.125 + np.arange(8)[:,None]*0.5
        for i, value in enumerate(expected(v)):
            actual = np.asarray(nc.variables[f'o{i}'][:])
            target = np.broadcast_to(np.asarray(value, dtype=np.float64), actual.shape)
            assert actual.tobytes() == target.tobytes(), (case, i)


@pytest.mark.parametrize('backend,layout', _SLICE_CONFIGS)
@pytest.mark.parametrize('strict', [False, True], ids=['default', 'strict'])
@pytest.mark.parametrize('row_store', [False, True], ids=['whole', 'row'])
def test_upstream_into_local_assignment(tmp_path, backend, layout, strict, row_store):
    from gelb.backends.highway.common import _detect_avx512_available
    from gelb.tests.integration.test_real_width_contract import _run

    if layout == 'cbt' and not _detect_avx512_available():
        pytest.skip('the cbt layout needs AVX-512')
    prefix = 'array[real,{2,3}] m=0.; m[0,:]' if row_store else 'array[real,3] r; r'
    values = ['m[0,0]', 'm[0,1]', 'm[0,2]'] if row_store else ['r[0]', 'r[1]', 'r[2]']
    body = prefix + '=upstream_dfs(f,x,y,{EX3,EY3}); '
    body += ' '.join(f'o{i}={value};' for i,value in enumerate(values)) + ' o3=v;'
    with _run(tmp_path, _matrix_program(body), backend, threads=1, strict_cuda=False,
              extra=f'--storage-layout {layout}' if layout else '',
              run_args=('--strict-fp',) if strict else ()) as nc:
        nc.set_auto_mask(False)
        v = 1. + np.arange(64)[None,:]*0.125 + np.arange(8)[:,None]*0.5
        expected = [v, np.roll(v,1,axis=1)+1, np.roll(v,-1,axis=1)+2, v]
        for i,value in enumerate(expected):
            actual = np.asarray(nc.variables[f'o{i}'][:])
            assert actual.tobytes() == np.broadcast_to(value,actual.shape).tobytes()


@pytest.mark.parametrize('backend,layout', _SLICE_CONFIGS)
@pytest.mark.parametrize('strict', [False, True], ids=['default', 'strict'])
@pytest.mark.parametrize('right', ['vector', 'matrix'])
def test_local_matmul_uses_promoted_product_type(tmp_path, backend, layout, strict, right):
    """Fractions survive products of an integer matrix and real operands."""
    body = 'int k=int(v); array[int,{2,2}] mi=HI*k; '
    if right == 'vector':
        body += ('array[real,2] r=matmul(mi,{v,0.5}); '
                 'o0=r[0]; o1=r[1]; o2=v; o3=0.5;')
        expected = lambda v: [np.trunc(v)*(v+1.), np.trunc(v)*(3.*v+2.), v, .5]
    else:
        body += ('array[real,{2,2}] m=matmul(mi,{{v,0.5},{0.5,w}}); '
                 + _MATRIX_READ)
        expected = lambda v: [np.trunc(v)*(v+1.), np.trunc(v)*(.5+2.*(v+1.)),
                              np.trunc(v)*(3.*v+2.), np.trunc(v)*(1.5+4.*(v+1.))]
    test_matrix_local_values(tmp_path, backend, layout, strict, right, body, expected)


@pytest.mark.parametrize('backend,layout', _SLICE_CONFIGS)
@pytest.mark.parametrize('strict', [False, True], ids=['default', 'strict'])
def test_global_matrix_times_local_matrix(tmp_path, backend, layout, strict):
    """A matrix RHS must not use the constant-matrix vector fast path."""
    body = _MATRIX_LOCAL + 'm=matmul(H,m); ' + _MATRIX_READ
    expected = lambda v: [v+6., 2.*v+4., 3.*v+12., 4.*v+10.]
    test_matrix_local_values(tmp_path, backend, layout, strict, 'global-local', body, expected)
