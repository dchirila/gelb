#!/usr/bin/env python3
"""Tests for canonical compiler pipeline profiles."""

import pytest

from gelb.compiler_pipeline import (
    PipelineOptions, PipelineProfile, build_backend_context, compile_file)
from gelb.tests.test_utils import minimal_gelb_program_1d


_FRONTEND_PREFIX = (
    "parse",
    "validate_ast_root",
    "validate_lattice_access_context",
    "validate_block_signatures",
    "prevent_symbol_ref_implicit_clashes",
    "build_symbols_tables",
    "prevent_symbol_def_implicit_clashes",
)

_FRONTEND_TYPED_SUFFIX = (
    "add_implicit_symbols",
    "validate_fixed_geometry",
    "validate_global_constant_initializers",
    "resolve_all_constants",
    "resolve_ranges",
    "resolve_declared_shapes",
    "infer_types",
    "promote_types",
    "validate_types",
    "canonicalize_types",
    "validate_static_selectors",
    "validate_constant_assignments",
    "validate_lattice_consistency",
    "validate_node_classes",
    "initial_validation_geometry",
    "check_stage1",
    "validate_midware_input",
    "fold_constants",
    "validate_division_by_zero",
    "lower_local_constants",
)

_CODEGEN_MIDWARE_SUFFIX = (
    "validate_streaming_intrinsic_args",
    "sequence_draws",
    "inline_functions",
    # what inlining exposed is folded and checked as the rest was
    "fold_constants_after_inlining",
    "validate_division_by_zero_after_inlining",
    "eliminate_dead_stores",
    "hoist_intrinsic_args",
    "extract_stencils",
    "validate_initializer_coverage",
    "warn_writeonly_dynamics",
    "warn_unused_lattices",
    # on the resolved map, the one path every compilation takes
    "resolve_geometry",
    "validate_boundary_access",
    "validate_write_destinations",
    "validate_df_coverage",
    "check_stage2",
)

_OPTIMIZATION_PASSES = (
    "collinearity_rewrite",
    "scalar_block_cse",
    "slice_df_expansion",
)


def _write_program(tmp_path):
    path = tmp_path / "minimal.gelb"
    path.write_text(minimal_gelb_program_1d(), encoding="utf-8")
    return path


def test_codegen_profile_pass_sequence_without_optimizations(tmp_path):
    result = compile_file(
        _write_program(tmp_path),
        PipelineProfile.CODEGEN,
        PipelineOptions(
            enable_collinearity_rewrite=False,
            enable_scalar_cse=False,
            enable_slice_simplify=False,
            require_stencils=True,
            require_geometry=True,
            geometry_lint=False,
        ),
    )

    assert result.pass_names == (
        *_FRONTEND_PREFIX,
        "detect_function_recursion",
        *_FRONTEND_TYPED_SUFFIX,
        *_CODEGEN_MIDWARE_SUFFIX,
    )
    assert result.stencils is not None
    assert result.geometry is not None


def test_diagnostics_profile_runs_optimization_passes_by_default(tmp_path):
    result = compile_file(
        _write_program(tmp_path),
        PipelineProfile.DIAGNOSTICS,
        PipelineOptions(
            require_stencils=True,
            require_geometry=True,
            geometry_lint=False,
        ),
    )

    assert result.pass_names == (
        *_FRONTEND_PREFIX,
        "detect_function_recursion",
        *_FRONTEND_TYPED_SUFFIX,
        "validate_streaming_intrinsic_args",
        "sequence_draws",
        "inline_functions",
        "fold_constants_after_inlining",
        "validate_division_by_zero_after_inlining",
        "eliminate_dead_stores",
        "hoist_intrinsic_args",
        # The collinearity rewrite is off by default (user manual,
        # Numerical semantics: What the optimizer promises): it
        # re-associates and has no general error bound.
        *_OPTIMIZATION_PASSES[1:],
        *_CODEGEN_MIDWARE_SUFFIX[7:],
    )


def test_the_collinearity_rewrite_runs_only_when_enabled(tmp_path):
    def passes(**options):
        return compile_file(
            _write_program(tmp_path),
            PipelineProfile.DIAGNOSTICS,
            PipelineOptions(require_stencils=True, require_geometry=True,
                            geometry_lint=False, **options),
        ).pass_names

    assert "collinearity_rewrite" not in passes()
    assert "collinearity_rewrite" not in passes(enable_collinearity_rewrite=False)
    enabled = passes(enable_collinearity_rewrite=True)
    assert "collinearity_rewrite" in enabled
    assert enabled.index("collinearity_rewrite") < enabled.index("scalar_block_cse")


def test_program_analysis_profile_preserves_viewer_pass_sequence(tmp_path):
    result = compile_file(
        _write_program(tmp_path),
        PipelineProfile.PROGRAM_ANALYSIS,
        PipelineOptions(require_geometry=True, require_stencils=True),
    )

    assert result.pass_names == (
        *_FRONTEND_PREFIX,
        *_FRONTEND_TYPED_SUFFIX,
        "resolve_geometry",
        "extract_stencils",
        "check_stage2",
    )
    assert result.geometry is not None
    assert result.stencils is not None


def test_pipeline_ast_capture_callback_receives_named_stages(tmp_path):
    captured = []

    def capture(_ast, stage):
        captured.append(stage)

    compile_file(
        _write_program(tmp_path),
        PipelineProfile.CODEGEN,
        PipelineOptions(
            capture_ast=capture,
            enable_collinearity_rewrite=False,
            enable_scalar_cse=False,
            enable_slice_simplify=False,
            require_stencils=True,
        ),
    )

    assert captured == [
        "parsing",
        "symbols",
        "constants",
        "ranges",
        "types",
        "promotions",
        "constant_folding",
        "function_inlining",
        "constant_folding_after_inlining",
        "intrinsic_arg_hoisting",
        "midware",
    ]


def test_build_backend_context_reuses_pipeline_results(tmp_path):
    result = compile_file(
        _write_program(tmp_path),
        PipelineProfile.CODEGEN,
        PipelineOptions(
            require_stencils=True,
            require_geometry=True,
            geometry_lint=False,
        ),
    )

    context = build_backend_context(result)

    assert context.ast is result.ast
    assert context.stencils is result.stencils
    assert context.geometry is result.geometry
    assert context.lattice_info["f"]["d"] == 1
    assert context.lattice_info["f"]["q"] == 1


def test_deferred_cli_checks_stage2_after_geometry(tmp_path, monkeypatch):
    from click.testing import CliRunner
    import gelb.compiler_pipeline as pipeline
    import gelb.frontend.ASTInvariantValidator as validator
    import gelb.gelbc as driver
    from gelb.gelbc import cli
    program = _write_program(tmp_path)
    result = compile_file(program, PipelineProfile.CODEGEN,
                          PipelineOptions(require_stencils=True, require_geometry=False))
    assert "check_stage2" not in result.pass_names
    events = []
    original = pipeline.resolve_geometry_for_compile
    def geometry(*args, **kwargs):
        result = original(*args, **kwargs)
        events.append("geometry")
        return result
    def check(ast):
        events.append("invariant")
        assert events == ["geometry", "invariant"]
        raise RuntimeError("boundary reached")
    monkeypatch.setattr(driver, "resolve_geometry_for_compile", geometry)
    monkeypatch.setattr(validator, "check_stage2", check)
    run = CliRunner().invoke(cli, [str(program), "-b", "cpu_fortran_serial",
                                   "-o", str(tmp_path / "out.f90")])
    assert isinstance(run.exception, RuntimeError)
    assert str(run.exception) == "boundary reached"
    assert events == ["geometry", "invariant"]


@pytest.mark.parametrize('profile', list(PipelineProfile))
@pytest.mark.parametrize('require_stencils,require_geometry', [
    (True, True), (True, False), (False, True), (False, False),
])
@pytest.mark.parametrize('flags', [
    {},
    {'enable_scalar_cse': False, 'enable_slice_simplify': False, 'geometry_lint': False},
    {'defines': ('N=33',), 'enable_collinearity_rewrite': True, 'geometry_lint': True},
])
def test_registry_matches_pipeline_trace(profile, require_stencils, require_geometry, flags):
    from gelb.compiler_pipeline import compile_source, pipeline_pass_specs_for

    stages = []
    options = PipelineOptions(
        capture_ast=lambda _, stage: stages.append(stage),
        require_stencils=require_stencils, require_geometry=require_geometry, **flags)
    source = minimal_gelb_program_1d(global_constants_content='const int N = 32;')
    specs = pipeline_pass_specs_for(profile, options)
    result = compile_source(source, profile, options)
    assert result.pass_names == tuple(spec.name for spec in specs)
    captures = [spec.capture_stage for spec in specs if spec.capture_stage is not None]
    if profile is not PipelineProfile.PROGRAM_ANALYSIS:
        captures.append('midware')
    assert stages == captures


def test_pipeline_ast_captures_with_all_rewrites_enabled():
    from gelb.compiler_pipeline import compile_source

    stages = []
    compile_source(minimal_gelb_program_1d(), PipelineProfile.CODEGEN, PipelineOptions(
        capture_ast=lambda _, stage: stages.append(stage),
        enable_collinearity_rewrite=True,
        enable_scalar_cse=True,
        enable_slice_simplify=True,
    ))

    assert stages == [
        "parsing",
        "symbols",
        "constants",
        "ranges",
        "types",
        "promotions",
        "constant_folding",
        "function_inlining",
        "constant_folding_after_inlining",
        "intrinsic_arg_hoisting",
        "collinearity_rewrite",
        "scalar_block_cse",
        "slice_df_expansion",
        "midware",
    ]


def test_pipeline_rejects_mismatched_registry_name(monkeypatch):
    from dataclasses import replace
    import gelb.compiler_pipeline as pipeline

    parse, *remaining = pipeline.PIPELINE_PASS_SPECS
    monkeypatch.setattr(pipeline, "PIPELINE_PASS_SPECS",
                        (replace(parse, name="different_parse"), *remaining))

    with pytest.raises(RuntimeError, match=r"^Pipeline registry expected different_parse, recorded parse$"):
        pipeline.compile_source(minimal_gelb_program_1d(), PipelineProfile.CODEGEN)


def test_pipeline_rejects_unconsumed_registry_entry(monkeypatch):
    import gelb.compiler_pipeline as pipeline

    extra_pass = pipeline.PipelinePassSpec("extra_pass", "G2", "An unexecuted check")
    monkeypatch.setattr(pipeline, "PIPELINE_PASS_SPECS", (*pipeline.PIPELINE_PASS_SPECS, extra_pass))

    with pytest.raises(RuntimeError, match=r"^Pipeline ended before extra_pass$"):
        pipeline.compile_source(minimal_gelb_program_1d(), PipelineProfile.CODEGEN)


@pytest.mark.parametrize('geometry_lint', [True, False])
def test_registry_deferred_suffix_matches_cli(tmp_path, monkeypatch, geometry_lint):
    from functools import wraps
    from click.testing import CliRunner
    import gelb.compiler_pipeline as pipeline
    import gelb.frontend.ASTInvariantValidator as validator
    import gelb.midware.stage2_midware as midware
    from gelb.gelbc import cli

    events = []

    def spy(module, attr, pass_name):
        original = getattr(module, attr)

        @wraps(original)
        def run(*args, **kwargs):
            events.append(pass_name)
            return original(*args, **kwargs)

        monkeypatch.setattr(module, attr, run)

    spy(pipeline, '_resolve_geometry', 'resolve_geometry')
    spy(midware, 'validate_boundary_access', 'validate_boundary_access')
    spy(midware, 'validate_write_destinations', 'validate_write_destinations')
    spy(midware, 'validate_cross_nc_df_coverage', 'validate_df_coverage')
    spy(pipeline, '_geometry_lint_warnings', 'geometry_lint')
    spy(validator, 'check_stage2', 'check_stage2')
    options = PipelineOptions(require_stencils=True, geometry_lint=geometry_lint)
    profile = PipelineProfile.CODEGEN
    in_pipeline = pipeline.pipeline_pass_specs_for(profile, options)
    with_cli = pipeline.pipeline_pass_specs_for(profile, options, include_deferred=True)
    assert with_cli[:len(in_pipeline)] == in_pipeline

    args = [str(_write_program(tmp_path)), '-b', 'cpu_fortran_serial',
            '-o', str(tmp_path / 'out.f90')]
    if not geometry_lint:
        args.append('--no-geometry-lint')
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 0, (result.output, result.exception)
    assert events == [spec.name for spec in with_cli[len(in_pipeline):]]


def test_stage25_registry_matches_pass_and_capture_order(monkeypatch):
    from gelb.compiler_pipeline import STAGE25_PASS_SPECS, prepare_c_family_ast
    from gelb.midware import c_family_lowering

    observed = []

    def step(name):
        return lambda _: observed.append(name)

    for name in ('flatten_rank2_locals', 'lower_array_destructuring', 'desugar_local_array_slices', 'lift_matmul_args', 'lift_sum_args',
                 'lift_upstream_dfs', 'expand_literal_slice_stores', 'isolate_self_aliased_array_assignments',
                 'canonicalize_types',
                 'check_c_lowering', 'check_stage2'):
        monkeypatch.setattr(c_family_lowering, name, step(name))

    prepare_c_family_ast(object(), capture_ast=lambda _, stage: observed.append(stage))
    expected = []
    for spec in STAGE25_PASS_SPECS:
        expected.append(spec.name)
        if spec.capture_stage is not None:
            expected.append(spec.capture_stage)
    assert observed == expected
