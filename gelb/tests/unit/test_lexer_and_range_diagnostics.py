"""Lexer boundaries, literal ranges and command-line constant overrides."""

import json
import os
import re
import subprocess
import sys
from types import SimpleNamespace

import pytest
from antlr4 import InputStream
from antlr4.Token import Token

from gelb.antlr_part.generated_code.GeLBLexer import GeLBLexer
from gelb.compiler_pipeline import PipelineOptions, PipelineProfile, compile_source
from gelb.frontend.constant_overrides import _parse_value_to_literal, parse_overrides
from gelb.frontend.stage1_frontend import get_ast
from gelb.gelb_ast.ASTNodes import IntLiteral_N, UnaryMinusExpr_N
from gelb.tests.test_utils import minimal_gelb_program_1d
from gelb.utils.CodeRange import code_range_from_ctx
from gelb.utils.exceptions import GeLBException, GeLBExEmptyInputFile, GeLBExStencilError, GeLBExTypeError


def _gelbc(path, *args):
    env = os.environ.copy()
    env.pop("PYTEST_CURRENT_TEST", None)
    return subprocess.run(
        [sys.executable, "-P", "-m", "gelb.gelbc", str(path), "-b", "cpu_fortran_serial",
         "-o", str(path.with_suffix(".f90")), *args],
        cwd=path.parent, env=env, capture_output=True, text=True, timeout=30,
    )


@pytest.mark.parametrize("comment", ["//", "// final comment", "// one\r\n// two"])
def test_line_comment_can_end_at_eof(comment):
    get_ast("gelb_program", minimal_gelb_program_1d() + comment)


@pytest.mark.parametrize("source", ["", " \n\t", "// comment", "// comment\n", "/* comment */"])
def test_no_on_channel_tokens_reports_empty_input(source):
    with pytest.raises(GeLBExEmptyInputFile):
        get_ast("gelb_program", source)


def test_comment_only_file_diagnostic_names_the_file(tmp_path):
    path = tmp_path / "comment_only.gelb"
    path.write_text("// No program")
    result = _gelbc(path)
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert f"{path.name} does not contain any GeLB code." in result.stdout


def test_code_range_is_inclusive_for_token_text_and_offsets():
    lexer = GeLBLexer(InputStream('example "first\nlast"'))
    name, _, string = lexer.getAllTokens()
    eof = lexer.nextToken()
    assert eof.type == Token.EOF
    first = SimpleNamespace(start=name, stop=name)
    second = SimpleNamespace(start=string, stop=string)

    assert code_range_from_ctx(first).stop_col == 6
    cr = code_range_from_ctx([first, second])
    assert (cr.start_line, cr.start_col, cr.stop_line, cr.stop_col) == (1, 0, 2, 4)
    for context in (
        SimpleNamespace(start=eof, stop=eof),
        SimpleNamespace(start=eof, stop=None),
    ):
        cr = code_range_from_ctx(context)
        assert (cr.stop_line, cr.stop_col) == (2, 5)
    fallback = SimpleNamespace(line=3, column=8, text="name", type=GeLBLexer.ID)
    cr = code_range_from_ctx(SimpleNamespace(start=fallback, stop=None))
    assert (cr.stop_line, cr.stop_col) == (3, 11)


@pytest.mark.parametrize("expr", ["x - kvar", "x + 1.0", "x + 2.5"])
def test_stencil_error_quotes_entire_spatial_expression(expr):
    source = minimal_gelb_program_1d(
        global_constants_content="const real kvar = 0.5;",
        gauge_content=f"val = f.in[{expr} | 0];",
    )
    with pytest.raises(GeLBExStencilError, match=f"'{expr.replace('+', '[+]')}'"):
        compile_source(source, PipelineProfile.CODEGEN, PipelineOptions(require_stencils=True))


def test_signed_int64_bounds_preserve_literal_ast():
    maximum = get_ast("expr", "9223372036854775807")
    assert isinstance(maximum, IntLiteral_N) and maximum.value == (1 << 63) - 1
    minimum = get_ast("expr", "-9223372036854775808")
    assert isinstance(minimum, UnaryMinusExpr_N)
    assert isinstance(minimum.value, IntLiteral_N) and minimum.value.value == 1 << 63
    assert (minimum.value.code_range.start_col, minimum.value.code_range.stop_col) == (1, 19)


def test_minimum_periodic_offset_uses_unary_minus(tmp_path):
    path = tmp_path / "periodic.gelb"
    source = minimal_gelb_program_1d(
        gauge_content="val = f.in[x - 9223372036854775808 | 0];",
    ).replace("lattice f(1, 1, int, 32, false);", "lattice f(1, 1, int, 32, true);")
    path.write_text(source)
    binary = _gelbc(path)
    assert binary.returncode == 1, (binary.stdout, binary.stderr)
    assert "Integer literal 9223372036854775808 is outside the range of int" in binary.stdout

    path.write_text(source.replace("x - 9223372036854775808", "x + (-9223372036854775808)"))
    unary = _gelbc(path)
    assert unary.returncode == 0, (unary.stdout, unary.stderr)
    assert path.with_suffix(".f90").is_file()


@pytest.mark.parametrize("literal", [
    "9223372036854775808", "+9223372036854775808", "-(9223372036854775808)",
    "-9223372036854775809", "987654321012345678901234567890",
])
def test_source_rejects_out_of_range_integer_and_marks_full_end(tmp_path, literal):
    with pytest.raises(GeLBExTypeError, match="Integer literal .* outside the range"):
        get_ast("expr", literal)
    source = minimal_gelb_program_1d(global_constants_content=f"const int K = {literal};")
    path = tmp_path / "source.gelb"
    path.write_text(source)
    result = _gelbc(path, "--diagnostics-json")
    assert result.returncode == 1, (result.stdout, result.stderr)
    [error] = json.loads(result.stdout)["diagnostics"]
    assert error["severity"] == "error"
    line = next(i for i, text in enumerate(source.splitlines()) if literal in text)
    column = source.splitlines()[line].index(literal)
    assert error["range"]["startLine"] == error["range"]["endLine"] == line
    assert error["range"]["endCol"] == column + len(literal.rstrip(")"))
    if literal == "-9223372036854775809":
        assert error["range"]["startCol"] == column


@pytest.mark.parametrize(("dtype", "value"), [
    ("real", "1_0.5"), ("real", "1_0"), ("int", "1_000"), ("int8", "1_0"),
    ("int16", "0x10"), ("real", "1e+"),
])
def test_overrides_require_literal_syntax(dtype, value):
    with pytest.raises(GeLBException, match=f"Cannot parse '{re.escape(value)}'"):
        _parse_value_to_literal(value, dtype, "N")


@pytest.mark.parametrize(("text", "value"), [("1", 1.0), ("1e5", 1e5), ("5.", 5.0), (".5", 0.5)])
def test_real_override_accepts_gelb_number_spellings(text, value):
    assert _parse_value_to_literal(text, "real", "R").value == value


@pytest.mark.parametrize("text", ["9223372036854775808", "-9223372036854775809"])
def test_integer_override_rejects_values_outside_int64(text):
    with pytest.raises(GeLBException, match="outside the range of int"):
        _parse_value_to_literal(text, "int", "K")


def test_integer_override_accepts_leading_zeros():
    assert _parse_value_to_literal("0000000000000000000007", "int", "K").value == 7


def test_minimum_wide_and_wrapping_narrow_overrides():
    assert parse_overrides(("N= 7",)) == {"N": "7"}
    source = minimal_gelb_program_1d(
        global_constants_content="const int K = 1; const int8 B = 0;",
        gauge_content="val = int(B);",
    )
    result = compile_source(source, PipelineProfile.CODEGEN, PipelineOptions(
        defines=("K=-9223372036854775808", "B=200"),
    ))
    minimum, _ = result.ast.global_constants.stmts
    [assignment] = result.ast.gauges.elements[0].stmts
    assert minimum.value.value == -(1 << 63)
    assert assignment.rhs.value == -56


def test_duplicate_override_warns_at_declaration_and_last_value_wins(tmp_path):
    source = minimal_gelb_program_1d(
        global_constants_content="const int N = 8;",
        gauge_content="val = N;",
    )
    path = tmp_path / "source.gelb"
    path.write_text(source)
    line = next(i for i, text in enumerate(source.splitlines(), 1) if "const int N" in text)
    control = _gelbc(path, "-D", "N=7")
    assert control.returncode == 0, (control.stdout, control.stderr)
    expected = path.with_suffix(".f90").read_bytes()
    text = _gelbc(path, "-D", "N=5", "-D", "N=7")
    assert text.returncode == 0, (text.stdout, text.stderr)
    assert "[Warning] Constant 'N' is overridden" in text.stderr
    assert path.with_suffix(".f90").read_bytes() == expected
    machine = _gelbc(path, "--diagnostics-json", "-D", "N=5", "-D", "N=7")
    assert machine.returncode == 0, (machine.stdout, machine.stderr)
    [warning] = [d for d in json.loads(machine.stdout)["diagnostics"] if "'N' is overridden" in d["message"]]
    assert warning["severity"] == "warning"
    assert warning["range"]["startLine"] == line - 1
    result = compile_source(source, PipelineProfile.DIAGNOSTICS, PipelineOptions(defines=("N=5", "N=7")))
    assert any("'N' is overridden" in msg and source_line == line for msg, _, source_line in result.warnings)


def test_three_overrides_of_same_name_emit_one_warning():
    source = minimal_gelb_program_1d(global_constants_content="const int N = 8;")
    result = compile_source(source, PipelineProfile.DIAGNOSTICS,
                            PipelineOptions(defines=("N=5", "N=6", "N=7")))
    matching = [msg for msg, _, _ in result.warnings if "'N' is overridden" in msg]
    assert len(matching) == 1
