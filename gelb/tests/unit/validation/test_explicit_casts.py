#!/usr/bin/env python3
"""
Tests for explicit type-cast intrinsics: int(x), real(x), int8(x), ...

These let users opt into lossy downcasts (like real -> int) that the
implicit-promotion system rejects.  Behavior:

- Casts are available for integer, real, and boolean types.
- Casts work element-wise on arrays (the result preserves shape).
- real -> int truncates toward zero (Fortran's int() semantics).
- bool -> int: true -> 1, false -> 0.
"""

import pytest
from gelb.compiler_pipeline import (
    PipelineOptions, PipelineProfile, compile_source, build_backend_context,
)
from gelb.tests.test_utils import get_typed_ast
from gelb.gelb_ast.ASTNodes import (
    IntrinsicFunctionCall_N, IntLiteral_N, RealLiteral_N, BoolLiteral_N,
)


def _make_program(global_const_body, init_body="f.out[x | 0] = 0;"):
    return f"""
    simulation_description("test");
    global_constants {{
        {global_const_body}
    }}
    lattices {{ lattice f(1, 1, int, 16, false); }}
    initializer Init {{ {init_body} }}
    dynamic Dyn {{ f.out[x | 0] = f.in[x | 0]; }}
    gauge Out -> (int v) {{ v = f.in[x | 0]; }}
    node_classes {{ node_class BULK(Init, Dyn, Out); }}
    geometry {{ nodes[:] = BULK; }}
    """


# ----------------------------------------------------------------------
# Parsing
# ----------------------------------------------------------------------

class TestCastParsing:

    def test_int_call_parses_as_intrinsic(self):
        """Verify the parser produces an IntrinsicFunctionCall_N for int()."""
        from gelb.frontend.stage1_frontend import get_ast as raw_get_ast
        code = _make_program("const real PI = 3.14; const int N = int(PI);")
        raw_ast = raw_get_ast("gelb_program", code)
        n_stmt = raw_ast.global_constants.stmts.elements[1]
        # ConstantDefinitionStmt_N has a 'value' field holding the RHS expr
        rhs = n_stmt.value
        assert isinstance(rhs, IntrinsicFunctionCall_N)
        assert rhs.function_name == 'int'

    def test_real_call_parses_as_intrinsic(self):
        from gelb.frontend.stage1_frontend import get_ast as raw_get_ast
        code = _make_program("const int N = 5; const real X = real(N);")
        raw_ast = raw_get_ast("gelb_program", code)
        x_stmt = raw_ast.global_constants.stmts.elements[1]
        assert isinstance(x_stmt.value, IntrinsicFunctionCall_N)
        assert x_stmt.value.function_name == 'real'

    def test_all_cast_variants_parse(self):
        # real16 is not in this version (user manual, Numerical semantics:
        # Not in this version): the
        # parser rejects the cast, see test_type_rules.py.
        for target in ['int', 'int8', 'int16', 'int32', 'int64',
                       'real', 'real32', 'real64']:
            code = _make_program(
                f"const real PI = 3.14; const {target} N = {target}(PI);"
                if target.startswith('int') else
                f"const int X = 5; const {target} Y = {target}(X);"
            )
            # Just check it doesn't error out
            ast = get_typed_ast(code)
            assert ast is not None, f"Failed for {target}"


# ----------------------------------------------------------------------
# Constant folding
# ----------------------------------------------------------------------

class TestCastFolding:

    def _fold(self, source):
        from gelb.midware.ConstantFoldingVisitor import ConstantFoldingVisitor
        ast = get_typed_ast(source)
        return ConstantFoldingVisitor().visit(ast, ast)

    def test_int_of_real_truncates_toward_zero(self):
        ast = self._fold(_make_program(
            "const int A = int(3.7);"
            "const int B = int(-3.7);"
            "const int C = int(0.99);"
            "const int D = int(-0.99);"
        ))
        consts = ast.global_constants.stmts.elements
        assert consts[0].value.value == 3
        assert consts[1].value.value == -3
        assert consts[2].value.value == 0
        assert consts[3].value.value == 0
        for c in consts:
            assert isinstance(c.value, IntLiteral_N)

    def test_int_of_int_is_identity(self):
        ast = self._fold(_make_program(
            "const int A = int(42);"
            "const int B = int(-7);"
        ))
        consts = ast.global_constants.stmts.elements
        assert consts[0].value.value == 42
        assert consts[1].value.value == -7
        assert isinstance(consts[0].value, IntLiteral_N)

    def test_real_of_int_promotes(self):
        ast = self._fold(_make_program(
            "const real A = real(5);"
            "const real B = real(-7);"
        ))
        consts = ast.global_constants.stmts.elements
        assert consts[0].value.value == 5.0
        assert consts[1].value.value == -7.0
        assert isinstance(consts[0].value, RealLiteral_N)

    def test_int_of_bool(self):
        ast = self._fold(_make_program(
            "const int A = int(true);"
            "const int B = int(false);"
        ))
        consts = ast.global_constants.stmts.elements
        assert consts[0].value.value == 1
        assert consts[1].value.value == 0
        assert isinstance(consts[0].value, IntLiteral_N)

    def test_real_of_bool(self):
        ast = self._fold(_make_program(
            "const real A = real(true);"
            "const real B = real(false);"
        ))
        consts = ast.global_constants.stmts.elements
        assert consts[0].value.value == 1.0
        assert consts[1].value.value == 0.0
        assert isinstance(consts[0].value, RealLiteral_N)

    def test_explicit_width_int_casts(self):
        ast = self._fold(_make_program(
            "const int8  A = int8(127);"
            "const int16 B = int16(1000);"
            "const int32 C = int32(100000);"
            "const int64 D = int64(1000000000);"
        ))
        consts = ast.global_constants.stmts.elements
        assert consts[0].value.value == 127
        assert consts[1].value.value == 1000
        assert consts[2].value.value == 100000
        assert consts[3].value.value == 1000000000

    def test_explicit_width_real_casts(self):
        ast = self._fold(_make_program(
            "const real32 A = real32(3.14);"
            "const real64 B = real64(2.71);"
        ))
        consts = ast.global_constants.stmts.elements
        assert abs(consts[0].value.value - 3.14) < 1e-6
        assert consts[1].value.value == 2.71


# ----------------------------------------------------------------------
# Backend code generation
# ----------------------------------------------------------------------

class TestCastCodeGen:

    def _generate(self, source):
        from gelb.backends.stage3_backend_cpu_fortran_serial import generate_fortran
        result = compile_source(source, PipelineProfile.CODEGEN,
                                PipelineOptions(require_stencils=True, require_geometry=True))
        return generate_fortran(result.ast, num_timesteps=1,
                                backend_context=build_backend_context(result))

    def test_int_cast_of_runtime_value_emits_int8(self):
        """Casting a non-foldable expression must emit Fortran int(...,8)."""
        # Use a runtime variable so the cast can't be folded away
        source = """
        simulation_description("test");
        lattices { lattice f(1, 1, real, 16, false); }
        initializer Init { f.out[x | 0] = 1.0; }
        dynamic Dyn {
            real r = f.in[x | 0];
            int truncated = int(r);
            f.out[x | 0] = real(truncated);
        }
        gauge Out -> (real v) { v = f.in[x | 0]; }
        node_classes { node_class BULK(Init, Dyn, Out); }
        geometry { nodes[:] = BULK; }
        """
        code = self._generate(source)
        # int(real_var) -> int(gelb_b1_g_r, 8)  (default int kind = 8)
        assert 'int(gelb_b1_g_r, 8)' in code
        # real(int_var) -> dble(gelb_b1_g_truncated)
        assert 'dble(gelb_b1_g_truncated)' in code

    def test_explicit_width_casts_emit_correct_kind(self):
        """int8/16/32 casts must emit the right Fortran kind."""
        source = """
        simulation_description("test");
        lattices { lattice f(1, 1, real, 16, false); }
        initializer Init { f.out[x | 0] = 1.0; }
        dynamic Dyn {
            real r = f.in[x | 0];
            int8  a = int8(r);
            int16 b = int16(r);
            int32 c = int32(r);
            f.out[x | 0] = real(a) + real(b) + real(c);
        }
        gauge Out -> (real v) { v = f.in[x | 0]; }
        node_classes { node_class BULK(Init, Dyn, Out); }
        geometry { nodes[:] = BULK; }
        """
        code = self._generate(source)
        assert 'int(gelb_b1_g_r, 1)' in code
        assert 'int(gelb_b1_g_r, 2)' in code
        assert 'int(gelb_b1_g_r, 4)' in code


@pytest.mark.parametrize(('expression', 'expected'), [
    ('0', False), ('-5', True), ('0.0', False), ('-0.0', False),
    ('0.5', True), ('1.0e-310', True), ('true', True), ('false', False),
    ('int8(256)', False), ('int16(-32768)', True),
    ('int32(-2147483648)', True), ('int64(-9223372036854775808)', True),
    ('real32(1.0e-46)', False), ('real64(-0.5)', True),
    ('real32(1.0e300)', True), ('sqrt(-1.0)', True),
    ('exp(1000.0)', True), ('log(0.0)', True),
])
def test_bool_folding_keeps_literal_type(expression, expected):
    from gelb.frontend.ASTInvariantValidator import ASTInvariantValidator

    result = compile_source(_make_program(f'const bool B = bool({expression});'),
                            PipelineProfile.CODEGEN)
    literal = result.ast.global_constants.stmts.elements[0].value
    assert isinstance(literal, BoolLiteral_N)
    assert literal.value == ('true' if expected else 'false')
    assert literal.inferred_type.element_dtype == 'bool'
    ASTInvariantValidator.check_stage2(result.ast)


@pytest.mark.parametrize(('shape', 'values'), [
    ('3', '{0, 1, 2}'),
    ('{2, 2}', '{{0, 1}, {2, 0}}'),
])
def test_bool_array_cast_preserves_shape(shape, values):
    ast = get_typed_ast(_make_program(
        f'const array[int, {shape}] A = {values}; '
        f'const array[bool, {shape}] B = bool(A);'))
    a, b = ast.global_constants.stmts.elements
    assert isinstance(b.value, IntrinsicFunctionCall_N)
    assert b.value.function_name == 'bool'
    assert b.value.canonical_type.dims == a.value.canonical_type.dims
    assert b.value.inferred_type.element_dtype == 'bool'


@pytest.mark.parametrize(('body', 'message'), [
    ('bool b = bool();', 'expects exactly 1 argument, got 0'),
    ('bool b = bool(1, 2);', 'expects exactly 1 argument, got 2'),
    ('bool b = bool(f);', 'directly as a value'),
    ('bool b = 1;', 'bool'),
    ('const bool B = 1;', 'bool'),
    ('bool b = Keep(1);', 'bool'),
])
def test_bool_cast_type_errors(body, message):
    from gelb.utils.exceptions import GeLBExTypeError

    source = _make_program('const int K = 2;', body + ' f.out[x | 0] = 0;')
    source += '\nfunction Keep(bool a) -> (bool r) { r = a; }'
    with pytest.raises(GeLBExTypeError, match=message):
        compile_source(source, PipelineProfile.CODEGEN)


@pytest.mark.parametrize('template', [
    'v = f.in[x | {}];',
    'v = A[{}];',
    'v = f.in[x + {} | 0];',
])
def test_bool_requires_integer_cast_in_index(template):
    from gelb.utils.exceptions import GeLBExStencilError, GeLBExTypeError

    source = _make_program('const array[int, 2] A = {0, 1};').replace(
        'lattice f(1, 1, int, 16, false)', 'lattice f(1, 2, int, 16, true)'
    ).replace('f.out[x | 0] = 0;', 'f.out[x | :] = 0;').replace(
        'f.out[x | 0] = f.in[x | 0];', 'f.out[x | :] = f.in[x | :];')
    options = PipelineOptions(require_stencils=True, require_geometry=True)
    error = GeLBExStencilError if 'x +' in template else GeLBExTypeError
    with pytest.raises(error):
        compile_source(source.replace('v = f.in[x | 0];', template.format('bool(1)')),
                       PipelineProfile.CODEGEN, options)
    compile_source(source.replace('v = f.in[x | 0];', template.format('int(bool(2))')),
                   PipelineProfile.CODEGEN, options)


@pytest.mark.parametrize(('source_type', 'suffix'), [
    ('bool', None), ('int8', '0_1'), ('int16', '0_2'), ('int32', '0_4'),
    ('int', '0_8'), ('int64', '0_8'), ('real32', '0.0_4'),
    ('real', '0.0d0'), ('real64', '0.0d0'),
])
def test_fortran_bool_cast_uses_operand_kind(source_type, suffix):
    from gelb.backends.stage3_backend_cpu_fortran_serial import FortranCodeGenerator

    # This conversion depends only on the operand expression and its type.
    emit = FortranCodeGenerator._emit_cast
    expected = 'logical(value, 1)' if suffix is None else f'logical((value /= {suffix}), 1)'
    assert emit(None, 'value', source_type, 'bool') == expected


def test_fortran_bool_array_cast_syntax(tmp_path):
    import shutil
    import subprocess

    if shutil.which('gfortran') is None or shutil.which('nf-config') is None:
        pytest.skip('gfortran or NetCDF-Fortran not found')
    source = _make_program('const int K = 2;', '''
        array[bool, 2] a = bool({x, 0});
        array[real, {2, 2}] m = {{real(x), 0.0}, {0.5, -0.5}};
        array[bool, {2, 2}] flags = bool(m);
        f.out[x | 0] = int(a[0]) + int(flags[0, 1]);
    ''')
    code = TestCastCodeGen()._generate(source)
    assert '/= 0_8), 1)' in code
    assert '/= 0.0d0), 1)' in code
    path = tmp_path / 'cast.f90'
    path.write_text(code)
    flags = subprocess.check_output(['nf-config', '--fflags'], text=True).split()
    result = subprocess.run(['gfortran', '-fsyntax-only', *flags, str(path)],
                            cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize('backend', ['fortran', 'highway', 'cuda'])
def test_expanded_bool_constants_emit_boolean_literals(backend):
    from gelb.backends.stage3_backend_cpu_highway import generate_cpu_highway
    from gelb.backends.stage3_backend_cpu_fortran_serial import generate_fortran
    from gelb.backends.stage3_backend_gpu_cuda_cpp import generate_cuda_cpp
    from gelb.compiler_pipeline import prepare_c_family_ast

    source = """
    simulation_description("Boolean constants in a slice store");
    global_constants {
        const array[bool, 9] B = {bool(0), bool(1), bool(-0.5), false,
                                  true, false, true, false, true};
    }
    lattices { lattice b(1, 9, bool, 16, false); }
    initializer I { b.out[x | :] = B; }
    dynamic D { b.out[x | :] = bool(B); }
    gauge G -> (real v) { v = real(b.in[x | 0]); }
    node_classes { node_class Bulk(I, D, G); }
    geometry { nodes[:] = Bulk; }
    """
    result = compile_source(source, PipelineProfile.CODEGEN,
                            PipelineOptions(require_stencils=True, require_geometry=True))
    expected = ('false', 'true', 'true', 'false', 'true',
                'false', 'true', 'false', 'true')
    if backend == 'fortran':
        code = generate_fortran(result.ast, backend_context=build_backend_context(result))
        for df, value in enumerate(expected):
            assert f'g_b({df}, g_x, g_b_old) = .{value}.\n' in code
            assert f'g_b({df}, g_x, g_b_new) = logical(.{value}., 1)\n' in code
    else:
        result.ast = prepare_c_family_ast(result.ast)
        generate = generate_cpu_highway if backend == 'highway' else generate_cuda_cpp
        code = generate(result.ast, backend_context=build_backend_context(result))
        for df, value in enumerate(expected):
            old = f'g0_1_b_storage[g0_1_b_old][{df}][(g_x) + 1]'
            new = f'g0_1_b_storage[g0_1_b_new][{df}][(g_x) + 1]'
            assert f'{old} = {value};' in code
            assert f'{new} = static_cast<bool>({value});' in code


def test_bool_cast_in_where_predicate():
    source = _make_program('const int K = 2;').replace(
        'node_classes { node_class BULK(Init, Dyn, Out); }',
        'node_classes { node_class BULK(Init, Dyn, Out); node_class Zero() masked; }',
    ).replace('nodes[:] = BULK;', 'nodes[:] = Zero; nodes[where bool(x)] = BULK;')
    options = PipelineOptions(require_geometry=True, require_stencils=True)
    result = compile_source(source, PipelineProfile.CODEGEN, options)
    geometry = build_backend_context(result).geometry
    assert geometry.nc_map.tolist() == [geometry.nc_order.index('Zero') + 1] + [
        geometry.nc_order.index('BULK') + 1] * 15
