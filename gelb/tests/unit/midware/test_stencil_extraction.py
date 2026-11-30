#!/usr/bin/env python3
"""
Unit tests for stencil extraction (gelb.midware.stencil + StencilExtractionVisitor).
"""

import pytest

from gelb.tests.test_utils import (
    get_typed_ast,
    minimal_gelb_program_1d,
    minimal_gelb_program_2d,
)
from gelb.midware.stage2_midware import fold_constants, extract_stencils
from gelb.utils.exceptions import GeLBExStencilError


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _extract(gelb_code):
    """Run the full pipeline up to stencil extraction."""
    ast = get_typed_ast(gelb_code)
    ast = fold_constants(ast)
    return extract_stencils(ast)


# ---------------------------------------------------------------------------
# 2D pull-streaming dynamic
# ---------------------------------------------------------------------------

class TestPullStreamingDynamic2D:
    """Stencils for a D2Q9 pull-streaming dynamic block."""

    PROGRAM = minimal_gelb_program_2d(
        dynamic_content="""
            real f0 = f.in[x,   y   | 0];
            real f1 = f.in[x-1, y   | 1];
            real f2 = f.in[x,   y-1 | 2];
            real f3 = f.in[x+1, y   | 3];
            real f4 = f.in[x,   y+1 | 4];
            real f5 = f.in[x-1, y-1 | 5];
            real f6 = f.in[x+1, y-1 | 6];
            real f7 = f.in[x+1, y+1 | 7];
            real f8 = f.in[x-1, y+1 | 8];
            f.out[x, y | 0] = f0;
            f.out[x, y | 1] = f1;
            f.out[x, y | 2] = f2;
            f.out[x, y | 3] = f3;
            f.out[x, y | 4] = f4;
            f.out[x, y | 5] = f5;
            f.out[x, y | 6] = f6;
            f.out[x, y | 7] = f7;
            f.out[x, y | 8] = f8;
        """,
    )

    def test_read_offsets_cover_d2q9(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Dyn"]
        expected = {
            (0, 0), (-1, 0), (0, -1), (1, 0), (0, 1),
            (-1, -1), (1, -1), (1, 1), (-1, 1),
        }
        assert bs.read_offsets == expected

    def test_write_offsets_are_local(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Dyn"]
        assert bs.write_offsets == {(0, 0)}

    def test_nine_reads(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Dyn"]
        assert len(bs.reads) == 9

    def test_nine_writes(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Dyn"]
        assert len(bs.writes) == 9

    def test_read_df_indices(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Dyn"]
        df_indices = sorted(a.df_index for a in bs.reads)
        assert df_indices == list(range(9))

    def test_is_not_local(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Dyn"]
        assert not bs.is_local

    def test_specific_offset_for_df1(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Dyn"]
        df1_reads = [a for a in bs.reads if a.df_index == 1]
        assert len(df1_reads) == 1
        assert df1_reads[0].spatial_offsets == (-1, 0)


# ---------------------------------------------------------------------------
# Bounce-back (local) dynamic
# ---------------------------------------------------------------------------

class TestBounceBackDynamic:
    """Stencils for a local bounce-back dynamic (reads and writes at (0,0))."""

    PROGRAM = minimal_gelb_program_2d(
        dynamic_content="""
            f.out[x, y | 0] = f.in[x, y | 0];
            f.out[x, y | 1] = f.in[x, y | 3];
            f.out[x, y | 2] = f.in[x, y | 4];
            f.out[x, y | 3] = f.in[x, y | 1];
            f.out[x, y | 4] = f.in[x, y | 2];
            f.out[x, y | 5] = f.in[x, y | 7];
            f.out[x, y | 6] = f.in[x, y | 8];
            f.out[x, y | 7] = f.in[x, y | 5];
            f.out[x, y | 8] = f.in[x, y | 6];
        """,
    )

    def test_is_local(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Dyn"]
        assert bs.is_local

    def test_read_offsets(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Dyn"]
        assert bs.read_offsets == {(0, 0)}

    def test_write_offsets(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Dyn"]
        assert bs.write_offsets == {(0, 0)}


# ---------------------------------------------------------------------------
# Initializer (writes only)
# ---------------------------------------------------------------------------

class TestInitializer:
    """Stencils for an initializer block (writes f.out, no f.in)."""

    PROGRAM = minimal_gelb_program_2d(
        initializer_content="f.out[x, y | 0] = 42;",
    )

    def test_no_reads(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Init"]
        assert len(bs.reads) == 0

    def test_has_writes(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Init"]
        assert len(bs.writes) == 1

    def test_block_type(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Init"]
        assert bs.block_type == "initializer"


# ---------------------------------------------------------------------------
# Gauge (reads only)
# ---------------------------------------------------------------------------

class TestGauge:
    """Stencils for a gauge block (reads f.in, no f.out)."""

    PROGRAM = minimal_gelb_program_2d()  # default gauge: val = f.in[x, y | 0]

    def test_no_writes(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Out"]
        assert len(bs.writes) == 0

    def test_has_reads(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Out"]
        assert len(bs.reads) == 1

    def test_read_at_origin(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Out"]
        assert bs.reads[0].spatial_offsets == (0, 0)

    def test_block_type(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Out"]
        assert bs.block_type == "gauge"


# ---------------------------------------------------------------------------
# Full-range DF access (`:` syntax)
# ---------------------------------------------------------------------------

class TestFullRangeDF:
    """Full-range DF access should expand to individual DF indices 0..q-1."""

    PROGRAM = minimal_gelb_program_2d(
        dynamic_content="f.out[x, y | :] = f.in[x, y | :];",
    )

    def test_read_covers_all_dfs(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Dyn"]
        df_indices = sorted(
            a.df_index for a in bs.reads if a.df_index is not None
        )
        assert df_indices == list(range(9))

    def test_write_covers_all_dfs(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Dyn"]
        df_indices = sorted(
            a.df_index for a in bs.writes if a.df_index is not None
        )
        assert df_indices == list(range(9))


# ---------------------------------------------------------------------------
# Per-DF access (specific index)
# ---------------------------------------------------------------------------

class TestPerDFAccess:
    """Per-DF access like f.in[x, y | 3] should record the specific index."""

    PROGRAM = minimal_gelb_program_2d(
        dynamic_content="""
            f.out[x, y | 5] = f.in[x, y | 3];
        """,
    )

    def test_read_df_index(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Dyn"]
        assert len(bs.reads) == 1
        assert bs.reads[0].df_index == 3

    def test_write_df_index(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Dyn"]
        assert len(bs.writes) == 1
        assert bs.writes[0].df_index == 5


# ---------------------------------------------------------------------------
# 1D stencil
# ---------------------------------------------------------------------------

class TestStencil1D:
    """Stencil extraction for a 1D program."""

    PROGRAM = minimal_gelb_program_1d(
        dynamic_content="""
            real fl = f.in[x-1 | 0];
            real fc = f.in[x   | 0];
            real fr = f.in[x+1 | 0];
            f.out[x | 0] = fc;
        """,
    )

    def test_read_offsets(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Dyn"]
        offsets = bs.read_offsets
        assert offsets == {(-1,), (0,), (1,)}

    def test_write_offset(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Dyn"]
        assert bs.write_offsets == {(0,)}

    def test_one_dimensional_offsets(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Dyn"]
        for a in bs.reads:
            assert len(a.spatial_offsets) == 1


# ---------------------------------------------------------------------------
# Multi-block program
# ---------------------------------------------------------------------------

class TestMultiBlock:
    """All blocks in a program should be extracted."""

    PROGRAM = minimal_gelb_program_2d()  # has Init, Dyn, Out

    def test_all_blocks_present(self):
        stencils = _extract(self.PROGRAM)
        assert "Init" in stencils.blocks
        assert "Dyn" in stencils.blocks
        assert "Out" in stencils.blocks

    def test_block_types(self):
        stencils = _extract(self.PROGRAM)
        assert stencils.blocks["Init"].block_type == "initializer"
        assert stencils.blocks["Dyn"].block_type == "dynamic"
        assert stencils.blocks["Out"].block_type == "gauge"


# ---------------------------------------------------------------------------
# Node class -> block mapping
# ---------------------------------------------------------------------------

class TestNodeClassMapping:
    """Node classes should map to their initializer, dynamic, and gauge."""

    PROGRAM = minimal_gelb_program_2d()  # BULK and WALL, both -> (Init, Dyn, Out)

    def test_node_classes_populated(self):
        stencils = _extract(self.PROGRAM)
        assert "BULK" in stencils.node_classes
        assert "WALL" in stencils.node_classes

    def test_mapping_values(self):
        stencils = _extract(self.PROGRAM)
        nc = stencils.node_classes["BULK"]
        assert nc.initializer == "Init"
        assert nc.dynamic == "Dyn"
        assert nc.gauge == "Out"


# ---------------------------------------------------------------------------
# Geometry paints
# ---------------------------------------------------------------------------

class TestGeometryPaints:
    """Geometry paint statements should be captured in order."""

    PROGRAM = minimal_gelb_program_2d(
        geometry_content="""
            nodes[:, :] = BULK;
            nodes[:, 0] = WALL;
            nodes[:, 31] = WALL;
        """,
    )

    def test_paint_count(self):
        stencils = _extract(self.PROGRAM)
        assert len(stencils.geometry_paints) == 3

    def test_paint_order(self):
        stencils = _extract(self.PROGRAM)
        assert stencils.geometry_paints[0].node_class == "BULK"
        assert stencils.geometry_paints[1].node_class == "WALL"
        assert stencils.geometry_paints[2].node_class == "WALL"

    def test_full_range_paint(self):
        stencils = _extract(self.PROGRAM)
        p = stencils.geometry_paints[0]
        # Full range in both dimensions -> None entries
        assert p.ranges[0] is None
        assert p.ranges[1] is None

    def test_single_index_paint(self):
        stencils = _extract(self.PROGRAM)
        p = stencils.geometry_paints[1]
        # nodes[:, 0] -> first dim full, second dim (0, 0)
        assert p.ranges[0] is None
        assert p.ranges[1] == (0, 0)

    def test_get_node_class_at(self):
        stencils = _extract(self.PROGRAM)
        # Interior point -> BULK (first paint)
        assert stencils.get_node_class_at(5, 5) == "BULK"
        # Boundary -> WALL (second paint overwrites)
        assert stencils.get_node_class_at(5, 0) == "WALL"
        assert stencils.get_node_class_at(5, 31) == "WALL"


# ---------------------------------------------------------------------------
# Lattice metadata
# ---------------------------------------------------------------------------

class TestLatticeMetadata:
    """Lattice info (d, q) should be extracted."""

    PROGRAM = minimal_gelb_program_2d()

    def test_lattice_present(self):
        stencils = _extract(self.PROGRAM)
        assert "f" in stencils.lattices

    def test_dimensionality(self):
        stencils = _extract(self.PROGRAM)
        assert stencils.lattices["f"].d == 2

    def test_num_speeds(self):
        stencils = _extract(self.PROGRAM)
        assert stencils.lattices["f"].q == 9

    def test_list_periodicity(self):
        stencils = _extract(self.PROGRAM)
        assert stencils.lattices["f"].periodic == (False, False)

    @pytest.mark.parametrize("flag", ["true", "false"])
    def test_scalar_periodicity_1d(self, flag):
        """A 1-D lattice gives its periodicity as a scalar, not a list."""
        prog = minimal_gelb_program_1d().replace("32, false", f"32, {flag}")
        stencils = _extract(prog)
        assert stencils.lattices["f"].periodic == (flag == "true",)


# ---------------------------------------------------------------------------
# Index forms: every lattice index is its axis coordinate plus a constant
# ---------------------------------------------------------------------------

class TestIndexForms:
    """Offsets are read from any constant affine form of the axis's own
    coordinate; any other index is an error rather than offset 0."""

    @pytest.mark.parametrize("index, offset", [
        ("x", 0), ("x + 2", 2), ("x - 3", -3), ("2 + x", 2),
        ("(x + 1) + 1", 2), ("(x - 1) - 1", -2), ("x - (-1)", 1),
        ("x + 2 * 1", 2), ("(x + 3) - 1", 2),
    ])
    def test_affine_offsets(self, index, offset):
        prog = minimal_gelb_program_1d(
            dynamic_content=f"f.out[x | 0] = f.in[{index} | 0];")
        [read] = _extract(prog).blocks["Dyn"].reads
        assert read.spatial_offsets == (offset,)

    def test_2d_affine_offsets(self):
        prog = minimal_gelb_program_2d(
            dynamic_content="f.out[x, y | 0] = f.in[(x + 1) + 1, 1 + y | 0];")
        reads = _extract(prog).blocks["Dyn"].reads
        assert [r.spatial_offsets for r in reads] == [(2, 1)]

    @pytest.mark.parametrize("index", ["0", "2 * x", "x * x", "31 - x"])
    def test_non_offset_index_is_an_error(self, index):
        prog = minimal_gelb_program_1d(
            dynamic_content=f"f.out[x | 0] = f.in[{index} | 0];")
        with pytest.raises(GeLBExStencilError, match="along x"):
            _extract(prog)

    @pytest.mark.parametrize("read", ["f.in[y, x | 0]", "f.in[x + y, y | 0]"])
    def test_wrong_axis_is_an_error(self, read):
        prog = minimal_gelb_program_2d(
            dynamic_content=f"f.out[x, y | 0] = {read};")
        with pytest.raises(GeLBExStencilError, match="along x"):
            _extract(prog)

    def test_write_index_is_checked_too(self):
        prog = minimal_gelb_program_1d(
            dynamic_content="f.out[0 | 0] = f.in[x | 0];")
        with pytest.raises(GeLBExStencilError, match="along x"):
            _extract(prog)

    def test_error_points_at_the_line(self):
        prog = minimal_gelb_program_1d(
            dynamic_content="f.out[x | 0] = f.in[2 * x | 0];")
        with pytest.raises(GeLBExStencilError) as info:
            _extract(prog)
        line = next(i for i, text in enumerate(prog.splitlines(), 1)
                    if "2 * x" in text)
        assert info.value.source_line == line


# ---------------------------------------------------------------------------
# Text report formatting
# ---------------------------------------------------------------------------

class TestFormatReport:
    """BlockStencil.format_report() should produce readable output."""

    PROGRAM = minimal_gelb_program_2d()

    def test_report_contains_block_name(self):
        stencils = _extract(self.PROGRAM)
        report = stencils.blocks["Dyn"].format_report()
        assert "Dyn" in report

    def test_report_contains_block_type(self):
        stencils = _extract(self.PROGRAM)
        report = stencils.blocks["Dyn"].format_report()
        assert "dynamic" in report

    def test_full_report_contains_all_blocks(self):
        stencils = _extract(self.PROGRAM)
        report = stencils.format_report()
        assert "Init" in report
        assert "Dyn" in report
        assert "Out" in report


# ---------------------------------------------------------------------------
# Deduplication of stencil accesses
# ---------------------------------------------------------------------------

class TestDeduplication1D:
    """When a block reads the same DF multiple times, stencil should deduplicate."""

    PROGRAM = minimal_gelb_program_1d(
        dynamic_content="""
            real a = f.in[x | 0];
            real b = f.in[x | 0];
            f.out[x | 0] = a + b;
        """,
    )

    def test_read_deduplicated(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Dyn"]
        # f.in[x | 0] appears twice but should be deduplicated to one entry
        assert len(bs.reads) == 1
        assert bs.reads[0].df_index == 0
        assert bs.reads[0].spatial_offsets == (0,)

    def test_write_deduplicated(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Dyn"]
        assert len(bs.writes) == 1


class TestDeduplication2D:
    """Deduplication for 2D programs with repeated accesses."""

    PROGRAM = minimal_gelb_program_2d(
        dynamic_content="""
            real a = f.in[x, y | 0];
            real b = f.in[x, y | 0];
            real c = f.in[x-1, y | 1];
            real d = f.in[x-1, y | 1];
            f.out[x, y | 0] = a + b;
            f.out[x, y | 0] = c + d;
            f.out[x, y | 1] = a;
        """,
    )

    def test_reads_deduplicated(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Dyn"]
        # Two unique reads: (0,0)|0 and (-1,0)|1
        assert len(bs.reads) == 2

    def test_writes_deduplicated(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Dyn"]
        # Two unique writes: (0,0)|0 and (0,0)|1
        assert len(bs.writes) == 2

    def test_read_offsets(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Dyn"]
        assert bs.read_offsets == {(0, 0), (-1, 0)}

    def test_dedup_preserves_order(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Dyn"]
        # First unique read encountered should come first
        assert bs.reads[0].df_index == 0
        assert bs.reads[0].spatial_offsets == (0, 0)
        assert bs.reads[1].df_index == 1
        assert bs.reads[1].spatial_offsets == (-1, 0)


class TestDeduplicationGauge:
    """Gauge blocks that read the same DF for multiple computations."""

    PROGRAM = minimal_gelb_program_2d(
        gauge_content="""
            val = f.in[x, y | 0] + f.in[x, y | 0];
        """,
    )

    def test_gauge_reads_deduplicated(self):
        stencils = _extract(self.PROGRAM)
        bs = stencils.blocks["Out"]
        assert len(bs.reads) == 1
        assert bs.reads[0].df_index == 0


_OFFSET_CONSTANTS = """
global_constants {
    const int K = 1; const int Z = 0; const int BIG = 9223372036854775807;
    const real R = 1.0; const bool B = true;
    const array[int, 3] EX = {0, 1, -1};
    const array[real, 2] RX = {0.0, 1.0};
    const array[int, {2, 2}] M = {{0, 1}, {-1, 0}};
}
function Step(int a) -> (int r) { const int c = 1; r = a * c; }
"""


def _constant_offset_program(index, local='', write=False):
    source = minimal_gelb_program_2d(dynamic_content=(
        local + (f'f.out[{index}, y | 0] = f.in[x, y | 0];' if write else
                 f'f.out[x, y | 0] = f.in[{index}, y | 0];')))
    constants, functions = _OFFSET_CONSTANTS.split('function Step', 1)
    source = source.replace('const int N = 32;', 'const int N = 32;' + constants.split('{', 1)[1].rsplit('}', 1)[0])
    return source.replace('{false, false}', '{true, true}').replace('lattice f(2, 9,', 'lattice f(2, 1,') + 'function Step' + functions


@pytest.mark.parametrize('profile', ['CODEGEN', 'DIAGNOSTICS', 'PROGRAM_ANALYSIS'])
@pytest.mark.parametrize('index,offset,local', [
    ('x - K', -1, ''), ('x + (K + 1)', 2, ''), ('x + 2 * K', 2, ''),
    ('x + (K - K)', 0, ''), ('x - (-K)', 1, ''), ('(x + K) - K', 0, ''),
    ('K + x', 1, ''), ('1 * x - K', -1, ''), ('(K - K) * y + x', 0, ''),
    ('x + 3 / (K + 1)', 1, ''), ('x + K^2', 1, ''), ('x + abs(-K)', 1, ''),
    ('x + min(K, 2)', 1, ''), ('x + max(K, 0)', 1, ''), ('x + mod(3, 2)', 1, ''),
    ('x + int(1.0)', 1, ''), ('x + int(R)', 1, ''), ('x + int(RX[1])', 1, ''),
    ('x + int(B)', 1, ''), ('x + int8(K)', 1, ''), ('x + int16(K)', 1, ''),
    ('x + int32(K)', 1, ''), ('x + int64(K)', 1, ''), ('x + EX[K]', 1, ''),
    ('x + M[0, K]', 1, ''), ('x + Step(Step(K))', 1, ''),
    ('x + step', 1, 'const int step = Step(1);'),
    ('x + local[1]', 1, 'const array[int, 2] local = {0, 1};'),
    ('x + (Nx - Nx + 1)', 1, ''), ('x - step', -1, 'const int step = Nx - Nx + 1;'),
])
@pytest.mark.parametrize('write', [False, True])
def test_constant_spatial_offsets(index, offset, local, profile, write):
    from gelb.compiler_pipeline import compile_source, PipelineProfile, PipelineOptions
    from gelb.frontend.ASTInvariantValidator import check_stage2
    result = compile_source(_constant_offset_program(index, local, write),
                            getattr(PipelineProfile, profile),
                            PipelineOptions(require_stencils=True))
    check_stage2(result.ast)
    block = result.stencils.blocks['Dyn']
    assert (block.write_offsets if write else block.read_offsets) == {(offset, 0)}


@pytest.mark.parametrize('profile', ['CODEGEN', 'DIAGNOSTICS', 'PROGRAM_ANALYSIS'])
@pytest.mark.parametrize('index,local', [
    ('x + 1.0', ''), ('x + R', ''), ('x + RX[1]', ''), ('x + B', ''),
    ('0', ''), ('K', ''), ('Nx - 1', ''), ('2 * x', ''), ('-x', ''),
    ('x * x', ''), ('x + y', ''), ('y', ''), ('x:x + K', ''),
    ('x + t', ''), ('x + mod(t, 2)', ''), ('x + mod(x, 2)', ''),
    ('x + k', 'int k = 1;'), ('x + Step(k)', 'int k = 1;'),
    ('x + int(random())', ''),
])
def test_noninteger_or_runtime_spatial_offsets_are_refused(index, local, profile):
    from gelb.compiler_pipeline import compile_source, PipelineProfile, PipelineOptions
    with pytest.raises(GeLBExStencilError, match='compile-time integer'):
        compile_source(_constant_offset_program(index, local), getattr(PipelineProfile, profile),
                       PipelineOptions(require_stencils=True))


@pytest.mark.parametrize('profile', ['CODEGEN', 'DIAGNOSTICS', 'PROGRAM_ANALYSIS'])
@pytest.mark.parametrize('index,message', [
    ('x + 1 / Z', 'Division by zero'), ('x + mod(K, Z)', 'mod by zero'),
    ('x + (BIG + 1)', 'integer overflow'), ('x + int(1.0e30)', 'conversion'),
    ('x + EX[99]', 'outside'),
])
@pytest.mark.parametrize('write', [False, True])
def test_spatial_offset_arithmetic_errors_are_located(index, message, profile, write):
    from gelb.compiler_pipeline import compile_source, PipelineProfile, PipelineOptions
    from gelb.utils.exceptions import GeLBExTypeError
    with pytest.raises(GeLBExTypeError, match=message):
        compile_source(_constant_offset_program(index, write=write), getattr(PipelineProfile, profile),
                       PipelineOptions(require_stencils=True))


@pytest.mark.parametrize('profile', ['CODEGEN', 'DIAGNOSTICS', 'PROGRAM_ANALYSIS'])
@pytest.mark.parametrize('width', ['int', 'int64', 'int32', 'int16', 'int8'])
@pytest.mark.parametrize('value', [-1, 0, 2])
def test_spatial_offset_uses_overridden_integer_width(profile, width, value):
    from gelb.compiler_pipeline import compile_source, PipelineProfile, PipelineOptions
    from gelb.frontend.ASTInvariantValidator import check_stage2
    source = _constant_offset_program('x - K').replace('const int K = 1;', f'const {width} K = 1;')
    result = compile_source(source, getattr(PipelineProfile, profile),
                            PipelineOptions(defines=(f'K={value}',), require_stencils=True))
    check_stage2(result.ast)
    assert result.stencils.blocks['Dyn'].read_offsets == {(-value, 0)}


@pytest.mark.parametrize('profile', ['CODEGEN', 'DIAGNOSTICS', 'PROGRAM_ANALYSIS'])
def test_recursive_spatial_offset_is_a_located_error(profile):
    from gelb.compiler_pipeline import compile_source, PipelineProfile, PipelineOptions
    from gelb.utils.exceptions import GeLBException
    source = _constant_offset_program('x + Step(1)').replace('r = a * c;', 'r = Step(a);')
    with pytest.raises(GeLBException, match='recurs'):
        compile_source(source, getattr(PipelineProfile, profile), PipelineOptions(require_stencils=True))


@pytest.mark.parametrize('index,offset', [('x + K', 1), ('x - K', -1), ('x + (K - K)', 0)])
def test_normalized_spatial_bound_keeps_sharing_and_coordinate_metadata(index, offset):
    from gelb.frontend.ASTInvariantValidator import _walk
    from gelb.gelb_ast.ASTNodes import RectSelOfLatticeInDFs_N, Identifier_N, Add_N, Sub_N
    ast = get_typed_ast(_constant_offset_program(index))
    selection = next(node for node, _, _, _ in _walk(ast.dynamics)
                     if isinstance(node, RectSelOfLatticeInDFs_N))
    bounds = selection.element_ranges[0]
    code_range = bounds.code_range
    fold_constants(ast)
    assert bounds.low is bounds.high
    assert bounds.code_range is code_range
    coord = bounds.low if offset == 0 else bounds.low.left
    assert isinstance(coord, Identifier_N) and coord.name == 'x'
    assert coord.symbol_tag == 'implicit lattice coordinate'
    assert coord.inferred_type is None and coord.canonical_type is None
    if offset:
        assert isinstance(bounds.low, Add_N if offset > 0 else Sub_N)
        assert bounds.low.right.value == abs(offset)
        assert bounds.low.right.inferred_type is None
        assert bounds.low.inferred_type is None


@pytest.mark.parametrize('index', ['x', 'x - 1', 'x + 2', 'x + 2 - 1', 'x - (-1)', '2 + x'])
def test_literal_spatial_bound_is_left_untouched(index):
    from gelb.frontend.ASTInvariantValidator import _walk
    from gelb.gelb_ast.ASTNodes import RectSelOfLatticeInDFs_N
    ast = get_typed_ast(_constant_offset_program(index))
    selection = next(node for node, _, _, _ in _walk(ast.dynamics)
                     if isinstance(node, RectSelOfLatticeInDFs_N))
    bounds = selection.element_ranges[0]
    original = bounds.low
    fold_constants(ast)
    assert bounds.low is original and bounds.high is original


@pytest.mark.parametrize('profile', ['CODEGEN', 'DIAGNOSTICS', 'PROGRAM_ANALYSIS'])
@pytest.mark.parametrize('call,definition', [
    ('Missing(1)', ''),
    ('Pair(1)', 'function Pair(int a) -> (int r, int s) { r = a; s = a; }'),
    ('Draw(1)', 'function Draw(int a) -> (int r) { r = int(random()); }'),
    ('Read(1)', 'function Read(int a) -> (int r) { r = f.in[x, y | 0]; }'),
])
def test_invalid_spatial_offset_calls_are_located(profile, call, definition):
    from gelb.compiler_pipeline import compile_source, PipelineProfile, PipelineOptions
    from gelb.utils.exceptions import GeLBException
    with pytest.raises(GeLBException):
        compile_source(_constant_offset_program('x + ' + call) + definition,
                       getattr(PipelineProfile, profile), PipelineOptions(require_stencils=True))


@pytest.mark.parametrize('profile', ['CODEGEN', 'DIAGNOSTICS', 'PROGRAM_ANALYSIS'])
@pytest.mark.parametrize('dims', [1, 2, 3])
@pytest.mark.parametrize('phase', ['Init', 'Dyn', 'Gauge'])
def test_constant_offsets_in_all_block_contexts_and_dimensions(profile, dims, phase):
    from gelb.compiler_pipeline import compile_source, PipelineProfile, PipelineOptions
    from gelb.frontend.ASTInvariantValidator import check_stage2
    axes = 'xyz'[:dims]
    here = ', '.join(axes)
    shifted = ', '.join(axis + ' + step' for axis in axes)
    shape = '8, true' if dims == 1 else '{' + ', '.join(['8'] * dims) + '}, {' + ', '.join(['true'] * dims) + '}'
    local = 'const int step = ' + ('Nx', 'Ny', 'Nz')[dims - 1] + ' - 7;'
    init = f'f.out[{here} | :] = 0;'
    dynamic = f'f.out[{here} | :] = f.in[{here} | :];'
    gauge = f'value = sum(f.in[{here} | :]);'
    if phase == 'Init':
        init = local + f'f.out[{shifted} | :] = 0;'
    elif phase == 'Dyn':
        dynamic = local + f'f.out[{here} | :] = f.in[{shifted} | :];'
    else:
        gauge = local + f'value = sum(f.in[{shifted} | :]);'
    source = f'''simulation_description("constant spatial ranges");
    lattices {{ lattice f({dims}, 2, int, {shape}); }}
    initializer Init {{ {init} }}
    dynamic Dyn {{ {dynamic} }}
    gauge Gauge -> (int value) {{ {gauge} }}
    node_classes {{ node_class B(Init, Dyn, Gauge); }}
    geometry {{ nodes[{', '.join([':'] * dims)}] = B; }}'''
    result = compile_source(source, getattr(PipelineProfile, profile), PipelineOptions(require_stencils=True))
    check_stage2(result.ast)
    block = result.stencils.blocks[phase]
    assert (block.write_offsets if phase == 'Init' else block.read_offsets) == {(1,) * dims}


@pytest.mark.parametrize('profile', ['CODEGEN', 'DIAGNOSTICS', 'PROGRAM_ANALYSIS'])
@pytest.mark.parametrize('write', [False, True])
@pytest.mark.parametrize('expression,local,offset', [
    ('int(A + Small) - 16777216', 'const real32 A = 16777216.0; const real32 Small = 1.0;', 0),
    ('int(real32(16777216.0) + real32(1.0)) - 16777216', '', 0),
    ('int8(200)', '', -56),
])
def test_spatial_constants_preserve_evaluation_width(profile, write, expression, local, offset):
    from gelb.compiler_pipeline import compile_source, PipelineProfile, PipelineOptions
    result = compile_source(_constant_offset_program('x + (' + expression + ')', local, write),
                            getattr(PipelineProfile, profile), PipelineOptions(require_stencils=True))
    block = result.stencils.blocks['Dyn']
    assert (block.write_offsets if write else block.read_offsets) == {(offset, 0)}


@pytest.mark.parametrize('profile', ['CODEGEN', 'DIAGNOSTICS', 'PROGRAM_ANALYSIS'])
@pytest.mark.parametrize('write', [False, True])
@pytest.mark.parametrize('width,value,expression', [
    ('int8', '100', 'A + A'), ('int16', '30000', 'A + A'),
    ('int32', '2000000000', 'A + A'), ('int8', '-128', '-A'),
    ('int8', '-128', 'abs(A)'), ('int8', '100', 'A * A'),
    ('int8', '100', '-A - A'), ('int8', '100', 'int8(A + 27) + int8(1)'),
])
def test_narrow_spatial_arithmetic_overflow_is_located(profile, write, width, value, expression):
    from gelb.compiler_pipeline import compile_source, PipelineProfile, PipelineOptions
    from gelb.utils.exceptions import GeLBExTypeError
    with pytest.raises(GeLBExTypeError, match='integer overflow'):
        compile_source(_constant_offset_program('x + (' + expression + ')',
                       f'const {width} A = {value};', write), getattr(PipelineProfile, profile),
                       PipelineOptions(require_stencils=True))


@pytest.mark.parametrize('profile', ['CODEGEN', 'DIAGNOSTICS', 'PROGRAM_ANALYSIS'])
@pytest.mark.parametrize('write', [False, True])
@pytest.mark.parametrize('expression,accepted', [
    ('-BIG - 1', True), ('-BIG - 2', False),
    ('BIG - 16', True), ('BIG - 15', False), ('BIG', False), ('BIG + 1', False),
    ('(-9223372036854775807 - 1)', True), ('9223372036854775807', False),
])
def test_spatial_offset_coordinate_sum_fits_int64(profile, write, expression, accepted):
    from gelb.compiler_pipeline import compile_source, PipelineProfile, PipelineOptions
    from gelb.utils.exceptions import GeLBExTypeError
    source = _constant_offset_program('x + ' + expression, write=write).replace(
        'const int N = 32;', 'const int N = 17;')
    if accepted:
        result = compile_source(source, getattr(PipelineProfile, profile), PipelineOptions(require_stencils=True))
        expected = -(1 << 63) if expression.startswith('-') or expression.startswith('(') else (1 << 63) - 17
        block = result.stencils.blocks['Dyn']
        assert (block.write_offsets if write else block.read_offsets) == {(expected, 0)}
    else:
        with pytest.raises(GeLBExTypeError, match='integer overflow'):
            compile_source(source, getattr(PipelineProfile, profile), PipelineOptions(require_stencils=True))


@pytest.mark.parametrize('profile', ['CODEGEN', 'DIAGNOSTICS', 'PROGRAM_ANALYSIS'])
@pytest.mark.parametrize('write', [False, True])
@pytest.mark.parametrize('index', ['K2 * x', 'Nx - 1 - x', 'y + K'])
def test_named_spatial_coordinate_must_be_matching_unit_axis(profile, write, index):
    from gelb.compiler_pipeline import compile_source, PipelineProfile, PipelineOptions
    with pytest.raises(GeLBExStencilError, match='compile-time integer'):
        compile_source(_constant_offset_program(index, 'const int K2 = 2;', write),
                       getattr(PipelineProfile, profile), PipelineOptions(require_stencils=True))


@pytest.mark.parametrize('profile', ['CODEGEN', 'DIAGNOSTICS', 'PROGRAM_ANALYSIS'])
@pytest.mark.parametrize('write', [False, True])
@pytest.mark.parametrize('expression,local,message', [
    ('C16[0] + C16[1]', 'const array[int16, 2] C16 = {30000, 30000};', 'integer overflow'),
    ('int(H32 * H32 * 1.0e-39)', 'const real32 H32 = 1.0e20;', 'conversion'),
])
def test_spatial_array_and_real32_arithmetic_keep_declared_width(profile, write, expression, local, message):
    from gelb.compiler_pipeline import compile_source, PipelineProfile, PipelineOptions
    from gelb.utils.exceptions import GeLBExTypeError
    with pytest.raises(GeLBExTypeError, match=message):
        compile_source(_constant_offset_program('x + (' + expression + ')', local, write),
                       getattr(PipelineProfile, profile), PipelineOptions(require_stencils=True))


@pytest.mark.parametrize('profile', ['CODEGEN', 'DIAGNOSTICS', 'PROGRAM_ANALYSIS'])
def test_nested_recursive_spatial_call_is_checked_before_evaluation(profile):
    from gelb.compiler_pipeline import compile_source, PipelineProfile, PipelineOptions
    from gelb.utils.exceptions import GeLBException
    source = _constant_offset_program('x + Step(Rec(1))') + '''
    function Rec(int argument) -> (int answer) { answer = Rec(argument); }
    '''
    with pytest.raises(GeLBException, match='recurs'):
        compile_source(source, getattr(PipelineProfile, profile), PipelineOptions(require_stencils=True))


@pytest.mark.parametrize('axis,extent', [('x', 17), ('y', 23)])
def test_spatial_offset_limit_uses_selected_axis_extent(axis, extent):
    from gelb.compiler_pipeline import compile_source, PipelineProfile, PipelineOptions
    from gelb.utils.exceptions import GeLBExTypeError
    for delta, accepted in [(extent - 1, True), (extent - 2, False)]:
        source = _constant_offset_program('x').replace('{N, N}', '{17, 23}')
        source = source.replace('f.in[x, y | 0]',
                                f'f.in[{"x + BIG - " + str(delta) if axis == "x" else "x"}, '
                                f'{"y + BIG - " + str(delta) if axis == "y" else "y"} | 0]')
        if accepted:
            compile_source(source, PipelineProfile.CODEGEN, PipelineOptions(require_stencils=True))
        else:
            with pytest.raises(GeLBExTypeError, match='integer overflow'):
                compile_source(source, PipelineProfile.CODEGEN, PipelineOptions(require_stencils=True))
