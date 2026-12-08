#!/usr/bin/env python3
"""Tests for LatticeAccessContextValidator."""

import pytest

from gelb.frontend.stage1_frontend import get_ast, validate_lattice_access_context
from gelb.tests.test_utils import minimal_gelb_program_1d, minimal_gelb_program_2d
from gelb.utils.exceptions import GeLBExTypeError
import gelb.utils.config as config


def _validate(gelb_code):
    """Parse and run lattice access validation."""
    config.GELB_SRC_RAW = gelb_code
    ast = get_ast("gelb_program", gelb_code)
    validate_lattice_access_context(ast)
    return ast


class TestValidCases:
    """Programs with correct lattice access patterns should pass."""

    def test_fout_in_initializer(self):
        code = minimal_gelb_program_1d(initializer_content="f.out[x | 0] = 1;")
        _validate(code)

    def test_fout_in_dynamic(self):
        code = minimal_gelb_program_1d(dynamic_content="f.out[x | 0] = f.in[x | 0];")
        _validate(code)

    def test_fin_in_dynamic(self):
        code = minimal_gelb_program_1d(dynamic_content="f.out[x | 0] = f.in[x | 0];")
        _validate(code)

    def test_fin_in_gauge(self):
        code = minimal_gelb_program_1d(gauge_content="val = f.in[x | 0];")
        _validate(code)

    def test_all_valid_patterns(self):
        """A complete program with all valid access patterns."""
        code = minimal_gelb_program_1d(
            initializer_content="f.out[x | 0] = 0;",
            dynamic_content="f.out[x | 0] = f.in[x | 0];",
            gauge_content="val = f.in[x | 0];",
        )
        _validate(code)

    def test_valid_2d(self):
        code = minimal_gelb_program_2d(
            initializer_content="f.out[x, y | 0] = 0;",
            dynamic_content="f.out[x, y | 0] = f.in[x, y | 0];",
            gauge_content="val = f.in[x, y | 0];",
        )
        _validate(code)


class TestInvalidFoutInGauge:
    """f.out[...] in gauge should be rejected."""

    def test_fout_in_gauge_1d(self):
        code = minimal_gelb_program_1d(gauge_content="f.out[x | 0] = 1;")
        with pytest.raises(GeLBExTypeError, match="f.out"):
            _validate(code)

    def test_fout_in_gauge_2d(self):
        code = minimal_gelb_program_2d(gauge_content="f.out[x, y | 0] = 1;")
        with pytest.raises(GeLBExTypeError, match="f.out"):
            _validate(code)


class TestInvalidFinInInitializer:
    """f.in[...] in initializer should be rejected."""

    def test_fin_in_initializer_1d(self):
        code = minimal_gelb_program_1d(
            initializer_content="f.out[x | 0] = f.in[x | 0];"
        )
        with pytest.raises(GeLBExTypeError, match="f.in"):
            _validate(code)

    def test_fin_in_initializer_2d(self):
        code = minimal_gelb_program_2d(
            initializer_content="f.out[x, y | 0] = f.in[x, y | 0];"
        )
        with pytest.raises(GeLBExTypeError, match="f.in"):
            _validate(code)


_STREAMING_READS = ['upstream_dfs', 'bounce_back_dfs']


def _streaming_program(dim, **contents):
    if dim == 1:
        return minimal_gelb_program_1d(
            global_constants_content="const array[int, 3] EX = {0, 1, -1};",
            **contents,
        ).replace("lattice f(1, 1, int, 32, false)", "lattice f(1, 3, int, 32, true)")
    return minimal_gelb_program_2d(
        global_constants_content=(
            "const int N = 32; const array[int, 5] EX = {0, 1, -1, 0, 0}; "
            "const array[int, 5] EY = {0, 0, 0, 1, -1};"
        ),
        **contents,
    ).replace("lattice f(2, 9, int, {N, N}, {false, false})",
              "lattice f(2, 5, int, {N, N}, {true, true})")


def _assert_located_call(error, name, source):
    line, column = error._source_location()
    assert source.splitlines()[line - 1][column:].startswith(f"{name}(")


@pytest.mark.parametrize("name", _STREAMING_READS)
@pytest.mark.parametrize("dim", [1, 2])
@pytest.mark.parametrize("position", ["store", "declaration", "arithmetic", "argument"])
def test_streaming_read_in_initializer_is_located(name, dim, position):
    coords, velocity, q = ("x", "EX", 3) if dim == 1 else ("x, y", "{EX, EY}", 5)
    call = f"{name}(f, {coords}, {velocity})"
    rhs = {"store": call, "declaration": "a", "arithmetic": f"{call} + 1",
           "argument": f"Copy({call})"}[position]
    before = f"array[int, {q}] a = {call};" if position == "declaration" else ""
    code = _streaming_program(dim, initializer_content=f"{before} f.out[{coords} | :] = {rhs};")
    if position == "argument":
        code += f"function Copy(array[int, {q}] a) -> (array[int, {q}] r) {{ r = a; }}"
    with pytest.raises(GeLBExTypeError) as error:
        _validate(code)
    assert error.value.error == f"'{name}(...)' cannot appear in initializer block"
    assert error.value.hint == (
        f"{name}(...) can only be used in dynamic and gauge blocks (it reads from the lattice)"
    )
    _assert_located_call(error.value, name, code)


@pytest.mark.parametrize("name", _STREAMING_READS)
def test_streaming_read_in_function_is_a_side_effect(name):
    code = _streaming_program(1) + (
        f"function Read(int a) -> (array[int, 3] r) {{ r = {name}(f, a, EX); }}"
    )
    with pytest.raises(GeLBExTypeError) as error:
        _validate(code)
    assert error.value.error == "GeLB functions cannot have side effects"
    assert error.value.hint == (
        f"Functions cannot read from lattices ({name}(...)). "
        "Pass lattice data through function parameters instead."
    )
    _assert_located_call(error.value, name, code)


@pytest.mark.parametrize("name", _STREAMING_READS)
def test_streaming_read_in_global_constants_is_located(name):
    code = _streaming_program(1).replace(
        "EX = {0, 1, -1};", f"EX = {{0, 1, -1}}; const array[int, 3] R = {name}(f, x, EX);"
    )
    with pytest.raises(GeLBExTypeError) as error:
        _validate(code)
    assert error.value.error == f"'{name}(...)' cannot appear in global constants block"
    _assert_located_call(error.value, name, code)


@pytest.mark.parametrize("name", _STREAMING_READS)
def test_streaming_reads_are_allowed_in_dynamic_and_gauge(name):
    _validate(_streaming_program(
        1, dynamic_content=f"f.out[x | :] = {name}(f, x, EX);",
        gauge_content=f"val = sum({name}(f, x, EX));",
    ))


@pytest.mark.parametrize("name", _STREAMING_READS)
def test_pipeline_profiles_refuse_streaming_reads_in_initializer(name):
    from gelb.compiler_pipeline import PipelineProfile, compile_source

    code = _streaming_program(1, initializer_content=f"f.out[x | :] = {name}(f, x, EX);")
    for profile in PipelineProfile:
        with pytest.raises(GeLBExTypeError) as error:
            compile_source(code, profile)
        assert error.value.error == f"'{name}(...)' cannot appear in initializer block"
        _assert_located_call(error.value, name, code)
