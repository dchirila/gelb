#!/usr/bin/env python3
"""Canonical frontend + midware pipeline profiles.

The compiler has several intentional pipeline modes: code generation,
diagnostics JSON, and program-analysis viewers.  This module keeps their pass
orders explicit and gives callers one place to run them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable
from types import MappingProxyType
import math

import gelb.utils.config
from gelb.utils.misc import load_file
from gelb.midware.c_family_lowering import prepare_c_family_ast


__all__ = [
    "PipelineProfile", "PipelineOptions", "CompilationResult", "BackendContext",
    "build_backend_context", "compile_file", "compile_source",
    "resolve_geometry_for_compile", "prepare_c_family_ast",
    "PipelinePassSpec", "PIPELINE_PASS_SPECS", "STAGE25_PASS_SPECS",
    "pipeline_pass_specs_for",
]


class PipelineProfile(Enum):
    """Named compiler pipeline profiles."""

    CODEGEN = "codegen"
    DIAGNOSTICS = "diagnostics"
    PROGRAM_ANALYSIS = "program_analysis"


@dataclass(frozen=True)
class PipelineOptions:
    """Options that affect pipeline execution."""

    defines: tuple[str, ...] = ()
    capture_ast: Callable[[object, str], None] | None = None
    # Off by default: the collinearity rewrite re-associates and has no
    # general error bound (user manual, Numerical semantics: What the
    # optimizer promises).  It returns under ``--associative-math`` in a
    # later release.
    enable_collinearity_rewrite: bool = False
    enable_scalar_cse: bool = True
    enable_slice_simplify: bool = True
    require_stencils: bool = False
    require_geometry: bool = False
    emit_warnings: bool = False
    geometry_lint: bool = True
    # Strict build (user manual, Numerical semantics: Build modes): no
    # fused multiply-add in GeLB-visible arithmetic or in the runtime
    # helpers.  The passes do not change; the backends emit the switch
    # the runtime headers read, and ``gelb-run`` adds the matching
    # native flags.
    strict_fp: bool = False
    strict_invariants: bool = True


@dataclass(frozen=True)
class PipelinePassSpec:
    """One named step in the order used by a compiler profile."""

    name: str
    stage: str
    summary: str
    profiles: tuple[PipelineProfile, ...] = tuple(PipelineProfile)
    condition: str | None = None
    capture_stage: str | None = None

    @property
    def optional(self) -> bool:
        return self.condition is not None


_CODEGEN = (PipelineProfile.CODEGEN,)
_LOWERING = (*_CODEGEN, PipelineProfile.DIAGNOSTICS)
_ANALYSIS = (PipelineProfile.PROGRAM_ANALYSIS,)

PIPELINE_PASS_SPECS: tuple[PipelinePassSpec, ...] = (
    PipelinePassSpec("parse", "1a", "Parse a GeLB program", capture_stage="parsing"),
    PipelinePassSpec("validate_ast_root", "1a", "Check the program structure"),
    PipelinePassSpec("validate_lattice_access_context", "1a", "Check access sites"),
    PipelinePassSpec("validate_block_signatures", "1a", "Check block signatures"),
    PipelinePassSpec("prevent_symbol_ref_implicit_clashes", "1a", "Check reserved references"),
    PipelinePassSpec("build_symbols_tables", "1a", "Build symbol tables", capture_stage="symbols"),
    PipelinePassSpec("prevent_symbol_def_implicit_clashes", "1a", "Check reserved definitions"),
    PipelinePassSpec("detect_function_recursion", "1a", "Reject recursive calls", _LOWERING),
    PipelinePassSpec("add_implicit_symbols", "1b", "Define implicit symbols"),
    PipelinePassSpec("validate_fixed_geometry", "1b", "Check fixed geometry"),
    PipelinePassSpec("apply_constant_overrides", "1b", "Apply -D overrides", condition="defines"),
    PipelinePassSpec("validate_global_constant_initializers", "1b", "Check global initializers"),
    PipelinePassSpec("resolve_all_constants", "1b", "Resolve constants", capture_stage="constants"),
    PipelinePassSpec("resolve_ranges", "1b", "Resolve ranges", capture_stage="ranges"),
    PipelinePassSpec("resolve_declared_shapes", "1b", "Resolve declared extents"),
    PipelinePassSpec("infer_types", "1b", "Infer expression types", capture_stage="types"),
    PipelinePassSpec("promote_types", "1b", "Insert promotions", capture_stage="promotions"),
    PipelinePassSpec("validate_types", "1b", "Check types and shapes"),
    PipelinePassSpec("canonicalize_types", "1b", "Attach canonical types"),
    PipelinePassSpec("validate_static_selectors", "1b", "Check constant selectors"),
    PipelinePassSpec("validate_constant_assignments", "1b", "Check constant assignments"),
    PipelinePassSpec("validate_lattice_consistency", "1b", "Check lattice declarations"),
    PipelinePassSpec("validate_node_classes", "1b", "Check node-class declarations"),
    PipelinePassSpec("initial_validation_geometry", "1b", "Check geometry declarations"),
    PipelinePassSpec("check_stage1", "G1", "Check frontend invariants"),
    PipelinePassSpec("validate_midware_input", "2a", "Check lowering inputs"),
    PipelinePassSpec("fold_constants", "2a", "Fold constants", capture_stage="constant_folding"),
    PipelinePassSpec("validate_division_by_zero", "2a", "Check constant divisors"),
    PipelinePassSpec("lower_local_constants", "2a", "Lower local constants"),
    PipelinePassSpec("resolve_geometry", "2c", "Resolve the viewer map", _ANALYSIS, "require_geometry"),
    PipelinePassSpec("extract_stencils", "2c", "Extract viewer stencils", _ANALYSIS, "require_stencils"),
    PipelinePassSpec("validate_streaming_intrinsic_args", "2b", "Check streaming arguments", _LOWERING),
    PipelinePassSpec("sequence_draws", "2b", "Sequence random draws", _LOWERING),
    PipelinePassSpec("inline_functions", "2b", "Inline user functions", _LOWERING,
                     capture_stage="function_inlining"),
    PipelinePassSpec("fold_constants_after_inlining", "2b", "Fold newly exposed constants", _LOWERING,
                     capture_stage="constant_folding_after_inlining"),
    PipelinePassSpec("validate_division_by_zero_after_inlining", "2b", "Check exposed divisors", _LOWERING),
    PipelinePassSpec("eliminate_dead_stores", "2b", "Remove dead inlined temporaries", _LOWERING),
    PipelinePassSpec("hoist_intrinsic_args", "2b", "Bind intrinsic arguments", _LOWERING,
                     capture_stage="intrinsic_arg_hoisting"),
    PipelinePassSpec("collinearity_rewrite", "2b", "Rewrite collinear lattice operations", _LOWERING,
                     "enable_collinearity_rewrite", "collinearity_rewrite"),
    PipelinePassSpec("scalar_block_cse", "2b", "Reuse scalar subexpressions", _LOWERING,
                     "enable_scalar_cse", "scalar_block_cse"),
    PipelinePassSpec("slice_df_expansion", "2b", "Expand eligible DF stores", _LOWERING,
                     "enable_slice_simplify", "slice_df_expansion"),
    PipelinePassSpec("extract_stencils", "2c", "Extract stencil accesses", _LOWERING, "require_stencils"),
    PipelinePassSpec("validate_initializer_coverage", "2c", "Check initializer coverage", _LOWERING,
                     "require_stencils"),
    PipelinePassSpec("warn_writeonly_dynamics", "2c", "Report write-only dynamics", _LOWERING,
                     "require_stencils"),
    PipelinePassSpec("warn_unused_lattices", "2c", "Report unused lattices", _LOWERING, "require_stencils"),
    PipelinePassSpec("resolve_geometry", "2c", "Resolve the class map", _LOWERING, "resolved_geometry"),
    PipelinePassSpec("validate_boundary_access", "2c", "Check wall access", _LOWERING, "resolved_geometry"),
    PipelinePassSpec("validate_write_destinations", "2c", "Check write destinations", _LOWERING,
                     "resolved_geometry"),
    PipelinePassSpec("validate_df_coverage", "2c", "Check DF coverage", _LOWERING, "resolved_geometry"),
    PipelinePassSpec("geometry_lint", "2c", "Report geometry warnings", _LOWERING, "resolved_geometry_lint"),
    PipelinePassSpec("check_stage2", "G2", "Check midware invariants", condition="stage2_gate"),
)

STAGE25_PASS_SPECS: tuple[PipelinePassSpec, ...] = (
    PipelinePassSpec("flatten_rank2_locals", "2.5", "Flatten rank-2 locals and stores", _CODEGEN),
    PipelinePassSpec("lower_array_destructuring", "2.5", "Lower 1-D array destructuring", _CODEGEN),
    PipelinePassSpec("desugar_local_array_slices", "2.5", "Desugar local array reads", _CODEGEN),
    PipelinePassSpec("lift_matmul_args", "2.5", "Bind matrix-vector arguments", _CODEGEN),
    PipelinePassSpec("lift_sum_args", "2.5", "Bind inline sum arguments", _CODEGEN),
    PipelinePassSpec("lift_upstream_dfs", "2.5", "Bind non-declaration upstream_dfs calls", _CODEGEN),
    PipelinePassSpec("expand_literal_slice_stores", "2.5", "Expand literal slice stores", _CODEGEN),
    PipelinePassSpec("isolate_self_aliased_array_assignments", "2.5",
                     "Isolate self-aliased array assignments", _CODEGEN),
    PipelinePassSpec("canonicalize_types", "2.5", "Refresh canonical types", _CODEGEN,
                     capture_stage="c_lowering"),
    PipelinePassSpec("check_c_lowering", "G2.5", "Check C-family lowering", _CODEGEN),
    PipelinePassSpec("check_stage2", "G2.5", "Recheck the prepared AST", _CODEGEN),
)

# Unlike the per-pass captures, this snapshot is taken at a stage boundary.
MIDWARE_CAPTURE_STAGE = "midware"


def pipeline_pass_specs_for(
        profile: PipelineProfile,
        options: PipelineOptions | None = None,
        *,
        include_deferred: bool = False) -> tuple[PipelinePassSpec, ...]:
    """Return compile_source's trace, or include the CLI's deferred suffix.

    For normal CLI codegen with stencils and deferred geometry, the
    suffix runs after the output-mode and storage-layout checks. It is
    not part of CompilationResult.pass_names.
    """
    if options is None:
        options = PipelineOptions()
    deferred = (profile is PipelineProfile.CODEGEN and options.require_stencils
                and not options.require_geometry)
    resolved_geometry = options.require_stencils and (
        options.require_geometry or (include_deferred and deferred))
    enabled = {
        "defines": bool(options.defines),
        "enable_collinearity_rewrite": options.enable_collinearity_rewrite,
        "enable_scalar_cse": options.enable_scalar_cse,
        "enable_slice_simplify": options.enable_slice_simplify,
        "require_stencils": options.require_stencils,
        "require_geometry": options.require_geometry,
        "resolved_geometry": resolved_geometry,
        "resolved_geometry_lint": resolved_geometry and options.geometry_lint,
        "stage2_gate": not deferred or include_deferred,
    }
    return tuple(spec for spec in PIPELINE_PASS_SPECS
                 if profile in spec.profiles and (spec.condition is None or enabled[spec.condition]))


@dataclass
class CompilationResult:
    """Result of running a compiler pipeline profile."""

    ast: object
    pass_names: tuple[str, ...]
    stencils: object | None = None
    geometry: object | None = None
    # (message, hint, source_line): the 1-based line a warning is about,
    # or None when it concerns no single place in the source.
    warnings: tuple[tuple[str, str, int | None], ...] = field(
        default_factory=tuple)


@dataclass(frozen=True)
class ConstantElement:
    """A written element and its exact numeric and IEEE conversion results."""

    node: object
    raw_value: int | float | bool | None
    converted_value: int | float | bool | None
    special_value: float | None
    conversion_overflow: bool = False


@dataclass(frozen=True)
class GlobalConstant:
    """Declared constant metadata; folded tables retain exact integer values."""

    dtype: str
    dims: tuple[int, ...]
    elements: tuple[ConstantElement, ...] = ()
    rows: tuple[tuple[ConstantElement, ...], ...] = ()
    folded: tuple[int | float, ...] | None = None
    matrix: tuple[tuple[int | float, ...], ...] | None = None


def _walk_nodes(roots):
    """Walk syntax with an explicit stack, excluding symbol-table back-links."""
    from gelb.gelb_ast.ASTNodes import Node_N
    stack, seen = list(roots), set()
    while stack:
        node = stack.pop()
        if not isinstance(node, Node_N) or id(node) in seen:
            continue
        seen.add(id(node))
        yield node
        stack.extend(reversed(node.get_children()))


@dataclass(frozen=True)
class ProgramFacts:
    active_uses_random: bool
    active_uses_real_minmax: bool
    uses_random: bool
    uses_implicit_t: bool
    uses_nonfinite: bool = False

    @classmethod
    def collect(cls, ast, active_blocks):
        from gelb.gelb_ast.ASTNodes import IntrinsicFunctionCall_N, Identifier_N, RealLiteral_N
        from gelb.type_table import UnifiedTypeTable
        active_random = active_minmax = random = timestep = nonfinite = False
        for node in _walk_nodes(active_blocks):
            if isinstance(node, IntrinsicFunctionCall_N):
                active_random |= node.function_name == 'random'
                kind = getattr(getattr(node, 'inferred_type', None), 'element_dtype', None)
                active_minmax |= (node.function_name in ('min', 'max')
                                  and kind in UnifiedTypeTable.real_types)
        for node in _walk_nodes((ast,)):
            nonfinite |= (isinstance(node, RealLiteral_N)
                          and not math.isfinite(float(node.value)))
            random |= (isinstance(node, IntrinsicFunctionCall_N)
                       and node.function_name.lower() == 'random')
            timestep |= (isinstance(node, Identifier_N)
                         and getattr(node, 'symbol_tag', None) == 'implicit timestep variable')
        return cls(active_random, active_minmax, random, timestep, nonfinite)


def _global_constant_metadata(ast, lattice_info):
    from gelb.gelb_ast.ASTNodes import (
        Array1DLiteral_N, Array2DLiteral_N, TypePromotionNode_N,
    )
    from gelb.midware.ast_eval import eval_const_expr, convert_plain, ieee_special_values, plain
    from gelb.type_table import UnifiedTypeTable

    def element(node, dtype):
        raw = converted = special = None
        overflow = False
        try:
            raw = plain(eval_const_expr(node, ast=ast, lattice_info=lattice_info))
        except (ValueError, ArithmeticError):
            pass
        if raw is not None:
            try:
                converted = convert_plain(raw, dtype)
                if isinstance(converted, float) and not math.isfinite(converted):
                    special = converted
            except OverflowError:
                overflow = True
            except (ValueError, ArithmeticError):
                pass
        if converted is None and dtype in UnifiedTypeTable.real_types:
            try:
                with ieee_special_values():
                    value = raw if raw is not None else eval_const_expr(
                        node, ast=ast, lattice_info=lattice_info)
                    ieee = float(convert_plain(value, dtype))
                if not math.isfinite(ieee):
                    special = ieee
            except (ValueError, ArithmeticError):
                pass
        return ConstantElement(node, raw, converted, special, overflow)

    def folded(elements, dtype):
        values = []
        for item in elements:
            value = (item.converted_value
                     if dtype in UnifiedTypeTable.narrow_array_types
                     and item.converted_value is not None else item.raw_value)
            if value is None:
                return None
            values.append(int(value) if dtype in UnifiedTypeTable.integer_types else float(value))
        return tuple(values)

    constants = {}
    for stmt in ast.global_constants.stmts if ast.global_constants is not None else ():
        dtype, dims = stmt.data_type.element_dtype, stmt.data_type.canonical_type.dims
        node = stmt.value
        while isinstance(node, TypePromotionNode_N):
            node = node.expr
        elements, rows, vector, matrix = (), (), None, None
        if isinstance(node, Array1DLiteral_N):
            elements = tuple(element(e, dtype) for e in node.value.elements)
            vector = folded(elements, dtype)
        elif isinstance(node, Array2DLiteral_N):
            rows = tuple(tuple(element(e, dtype) for e in row.value.elements)
                         for row in node.value.elements)
            matrix = tuple(folded(row, dtype) for row in rows)
            if any(row is None for row in matrix):
                matrix = None
        elif not dims:
            elements = (element(node, dtype),)
        constants[stmt.name.name] = GlobalConstant(dtype, dims, elements, rows, vector, matrix)
    return MappingProxyType(constants)


@dataclass(frozen=True)
class BackendContext:
    """Shared analysis facts consumed by code-generation backends."""

    ast: object
    lattice_info: dict
    stencils: object
    geometry: object
    global_constants: object
    opp_tables: object
    gauge_outputs: object
    program_facts: ProgramFacts


def build_backend_context(
        result: CompilationResult, *, geometry=None) -> BackendContext:
    """Build the backend-facing context from a pipeline result.

    ``geometry`` is explicit so callers can preserve their desired error
    timing.  In the CLI, output-mode validation intentionally happens before
    geometry resolution for normal codegen.
    """
    if result.stencils is None:
        raise ValueError(
            "BackendContext requires stencils; run the pipeline with "
            "require_stencils=True.")

    resolved_geometry = geometry if geometry is not None else result.geometry
    if resolved_geometry is None:
        raise ValueError(
            "BackendContext requires resolved geometry; pass geometry= or "
            "run the pipeline with require_geometry=True.")

    from gelb.midware.ast_eval import collect_lattice_info
    from gelb.midware.stencil import compute_opposite_mapping, velocity_names
    from gelb.gelb_ast.ASTNodes import IntrinsicFunctionCall_N, Array1DLiteral_N
    from gelb.backends.gauge_outputs import collect_gauge_outputs
    ast = result.ast
    lattice_info = collect_lattice_info(ast)
    constants = _global_constant_metadata(ast, lattice_info)
    opposite = {}
    for node in _walk_nodes((ast,)):
        if isinstance(node, IntrinsicFunctionCall_N) and node.function_name == 'bounce_back_dfs':
            velocities = node.arguments[-1]
            names = velocity_names(velocities)
            if names not in opposite:
                arrays = [constants[name].folded for name in names]
                opposite[names] = tuple(compute_opposite_mapping(arrays, len(arrays[0])))
    blocks = {block.name.name: block for group in (ast.initializers, ast.dynamics, ast.gauges)
              for block in group or ()}
    active = [blocks[name] for info in resolved_geometry.nc_info.values()
              for name in (info.initializer, info.dynamic, info.gauge) if name is not None]
    return BackendContext(
        ast=ast,
        lattice_info=lattice_info,
        stencils=result.stencils,
        geometry=resolved_geometry,
        global_constants=constants,
        opp_tables=MappingProxyType(opposite),
        gauge_outputs=collect_gauge_outputs(
            blocks[info.gauge] if info.gauge is not None else None
            for info in resolved_geometry.nc_info.values()),
        program_facts=ProgramFacts.collect(ast, active),
    )


def compile_file(
        input_file: str | Path,
        profile: PipelineProfile,
        options: PipelineOptions | None = None) -> CompilationResult:
    """Run a named compiler pipeline profile for ``input_file``."""
    if options is None:
        options = PipelineOptions()

    gelb.utils.config.GELB_FILE_NAME = str(input_file)
    src_raw = load_file(str(input_file))
    return compile_source(src_raw, profile, options)


def compile_source(
        src_raw: str,
        profile: PipelineProfile,
        options: PipelineOptions | None = None) -> CompilationResult:
    """Run a named compiler pipeline profile for already-loaded source."""
    if options is None:
        options = PipelineOptions()

    gelb.utils.config.GELB_SRC_RAW = src_raw
    pass_names: list[str] = []
    specs = pipeline_pass_specs_for(profile, options)
    warnings: list[tuple[str, str, int | None]] = []

    from gelb.frontend.stage1_frontend import (
        get_ast,
        validate_ast_root_is_program,
        build_symbols_tables,
        validate_lattice_access_context,
        validate_block_signatures,
        validate_node_classes,
        initial_validation_geometry,
        validate_global_constant_initializers,
        resolve_all_constants,
        resolve_ranges,
        resolve_declared_shapes,
        prevent_clashes_of_symbol_refs_with_implicits,
        prevent_clashes_of_symbol_defs_with_implicits,
        detect_function_recursion,
        add_implicit_symbols,
        validate_fixed_geometry,
        infer_types,
        promote_types,
        validate_types,
        canonicalize_types,
        validate_static_selectors,
        validate_constant_assignments,
        validate_lattice_consistency,
    )
    from gelb.midware.stage2_midware import (
        validate_midware_input,
        fold_constants,
        lower_local_constants,
        validate_division_by_zero,
        validate_streaming_intrinsic_args,
        extract_stencils,
        validate_initializer_coverage,
        warn_writeonly_dynamics,
        warn_unused_lattices,
    )
    from gelb.midware.inline_functions import inline_functions

    def record(name: str) -> None:
        index = len(pass_names)
        spec = specs[index] if index < len(specs) else None
        if spec is None or spec.name != name:
            expected = spec.name if spec is not None else "end of pipeline"
            raise RuntimeError(f"Pipeline registry expected {expected}, recorded {name}")
        pass_names.append(name)
        if spec.capture_stage is not None and options.capture_ast is not None:
            options.capture_ast(ast, spec.capture_stage)

    def emit_warning(msg: str, hint: str, source_line: int | None) -> None:
        warnings.append((msg, hint, source_line))
        if options.emit_warnings:
            from gelb.utils.output_to_terminal import warning_with_hint_to_term
            warning_with_hint_to_term(msg, hint, source_line)

    def invariant(pass_fn, ast):
        from gelb.utils.exceptions import GeLBInternalInvariantError
        try:
            pass_fn(ast)
        except GeLBInternalInvariantError as error:
            if options.strict_invariants:
                raise
            message, hint = f"(internal) {error}", "Please report this compiler invariant violation."
            emit_warning(message, hint, None)
            if not options.emit_warnings:
                from gelb.utils.output_to_terminal import warning_with_hint_to_term
                warning_with_hint_to_term(message, hint, None)

    ast = get_ast("gelb_program", src_raw)
    record("parse")

    validate_ast_root_is_program(ast)
    record("validate_ast_root")

    validate_lattice_access_context(ast)
    record("validate_lattice_access_context")

    validate_block_signatures(ast)
    record("validate_block_signatures")

    prevent_clashes_of_symbol_refs_with_implicits(ast)
    record("prevent_symbol_ref_implicit_clashes")

    ast = build_symbols_tables(ast)
    record("build_symbols_tables")

    prevent_clashes_of_symbol_defs_with_implicits(ast)
    record("prevent_symbol_def_implicit_clashes")

    if profile in (PipelineProfile.CODEGEN, PipelineProfile.DIAGNOSTICS):
        detect_function_recursion(ast)
        record("detect_function_recursion")

    ast = add_implicit_symbols(ast)
    record("add_implicit_symbols")

    validate_fixed_geometry(ast)
    record("validate_fixed_geometry")

    if options.defines:
        from gelb.frontend.constant_overrides import (
            parse_overrides, apply_constant_overrides)
        duplicate_names = []
        overrides = parse_overrides(options.defines, on_duplicate=duplicate_names.append)
        if duplicate_names:
            from gelb.gelb_ast.ASTNodes import ConstantDefinitionStmt_N

            statements = ast.global_constants.stmts if ast.global_constants is not None else ()
            declared_lines = {stmt.name.name: stmt.code_range.start_line
                              for stmt in statements if isinstance(stmt, ConstantDefinitionStmt_N)}
            for name in dict.fromkeys(duplicate_names):
                emit_warning(f"Constant '{name}' is overridden more than once with -D.",
                             "The last override takes precedence.", declared_lines.get(name))
        ast = apply_constant_overrides(ast, overrides)
        record("apply_constant_overrides")

    validate_global_constant_initializers(ast)
    record("validate_global_constant_initializers")

    ast = resolve_all_constants(ast)
    record("resolve_all_constants")

    ast = resolve_ranges(ast)
    record("resolve_ranges")

    ast = resolve_declared_shapes(ast)
    record("resolve_declared_shapes")

    ast = infer_types(ast)
    record("infer_types")

    ast = promote_types(ast)
    record("promote_types")

    ast = validate_types(ast)
    record("validate_types")

    invariant(canonicalize_types, ast)
    record("canonicalize_types")

    ast = validate_static_selectors(ast)
    record("validate_static_selectors")

    ast = validate_constant_assignments(ast)
    record("validate_constant_assignments")

    validate_lattice_consistency(ast)
    record("validate_lattice_consistency")

    validate_node_classes(ast)
    record("validate_node_classes")

    initial_validation_geometry(ast)
    record("initial_validation_geometry")

    from gelb.frontend.ASTInvariantValidator import check_stage1, check_stage2
    invariant(check_stage1, ast)
    record("check_stage1")

    validate_midware_input(ast)
    record("validate_midware_input")

    ast = fold_constants(ast)
    record("fold_constants")

    ast = validate_division_by_zero(ast)
    record("validate_division_by_zero")

    ast = lower_local_constants(ast)
    record("lower_local_constants")

    if profile in (PipelineProfile.CODEGEN, PipelineProfile.DIAGNOSTICS):
        validate_streaming_intrinsic_args(ast)
        record("validate_streaming_intrinsic_args")

        # random() draws once per element and left to right, in every
        # build (user manual, Numerical semantics: Random numbers):
        # sequenced here, before any pass that could move an expression.
        # The inliner is one: it hoists a call's arguments ahead of the
        # statement, so it runs after the draws of the arguments and of
        # the function bodies have their temporaries.
        from gelb.midware.DrawSequencing import sequence_draws
        sequence_draws(ast)
        record("sequence_draws")

        ast = inline_functions(ast)
        record("inline_functions")

        # A call whose arguments are constants is a constant expression,
        # like an intrinsic of constants (user manual, Numerical
        # semantics: Constant folding): what inlining exposed is folded
        # and checked as the rest was, before any pass that could move it.
        ast = fold_constants(ast, after_inlining=True)
        record("fold_constants_after_inlining")

        ast = validate_division_by_zero(ast)
        record("validate_division_by_zero_after_inlining")

        from gelb.midware.DeadStoreElimination import eliminate_dead_stores
        eliminate_dead_stores(ast)
        record("eliminate_dead_stores")

        from gelb.midware.IntrinsicArgHoisting import hoist_intrinsic_args
        hoist_intrinsic_args(ast)
        record("hoist_intrinsic_args")

        if options.enable_collinearity_rewrite:
            from gelb.midware.CollinearityRewriteVisitor import (
                collinearity_rewrite)
            ast = collinearity_rewrite(ast)
            record("collinearity_rewrite")

        if options.enable_scalar_cse:
            from gelb.midware.ScalarBlockCSEVisitor import cse_scalar_blocks
            ast = cse_scalar_blocks(ast)
            record("scalar_block_cse")

        if options.enable_slice_simplify:
            from gelb.midware.SliceDFExpansionVisitor import expand_slice_dfs
            ast = expand_slice_dfs(ast)
            record("slice_df_expansion")

        # The tree as the backends receive it (gelbc --ast-stage midware).
        if options.capture_ast is not None:
            options.capture_ast(ast, MIDWARE_CAPTURE_STAGE)

    stencil_result = None
    geometry = None

    if profile is PipelineProfile.PROGRAM_ANALYSIS:
        if options.require_geometry:
            geometry = _resolve_geometry(ast)
            record("resolve_geometry")
        if options.require_stencils:
            stencil_result = extract_stencils(ast)
            record("extract_stencils")
    elif options.require_stencils:
        stencil_result = extract_stencils(ast)
        record("extract_stencils")

        validate_initializer_coverage(stencil_result)
        record("validate_initializer_coverage")

        for msg, hint, line in warn_writeonly_dynamics(stencil_result):
            emit_warning(msg, hint, line)
        record("warn_writeonly_dynamics")

        for msg, hint, line in warn_unused_lattices(stencil_result):
            emit_warning(msg, hint, line)
        record("warn_unused_lattices")

        # Every check that needs the class map runs on the resolved
        # geometry, the one map the backends use: the wall check
        # included, since only the map shows the classes a `where`
        # predicate paints.  A caller that does not
        # resolve the geometry here (gelbc's normal codegen validates the
        # output mode first) gets the same checks, in the same order,
        # from resolve_geometry_for_compile.
        if options.require_geometry:
            geometry = _resolve_geometry(ast)
            record("resolve_geometry")
            _validate_and_lint_geometry(
                geometry,
                stencil_result,
                geometry_lint=options.geometry_lint,
                warning_sink=emit_warning,
            )
            record("validate_boundary_access")
            record("validate_write_destinations")
            record("validate_df_coverage")
            if options.geometry_lint:
                record("geometry_lint")

    if not (profile is PipelineProfile.CODEGEN and options.require_stencils
            and not options.require_geometry):
        invariant(check_stage2, ast)
        record("check_stage2")

    if len(pass_names) != len(specs):
        raise RuntimeError(f"Pipeline ended before {specs[len(pass_names)].name}")

    return CompilationResult(
        ast=ast,
        pass_names=tuple(pass_names),
        stencils=stencil_result,
        geometry=geometry,
        warnings=tuple(warnings),
    )


def _resolve_geometry(ast):
    from gelb.midware.geometry import resolve_geometry
    return resolve_geometry(ast)


def _geometry_lint_warnings(geometry, stencil_result):
    from gelb.midware.geometry_lint import all_geometry_warnings
    return all_geometry_warnings(geometry, stencil_result)


def _validate_and_lint_geometry(
        geometry, stencil_result, *, geometry_lint, warning_sink):
    """The checks that need the resolved class map, in order: writes off
    a wall, destinations of writes at an offset, DF coverage per cell and
    phase (all hard errors), then the geometry lint (warnings).  This is
    the one path every compilation takes, whether the pipeline resolved
    the geometry itself or ``resolve_geometry_for_compile`` did."""
    from gelb.midware.stage2_midware import (
        validate_boundary_access, validate_cross_nc_df_coverage,
        validate_write_destinations)
    validate_boundary_access(stencil_result, geometry)
    validate_write_destinations(stencil_result, geometry)
    validate_cross_nc_df_coverage(stencil_result, geometry)
    if geometry_lint:
        for msg, hint, line in _geometry_lint_warnings(geometry, stencil_result):
            warning_sink(msg, hint, line)


def _resolve_geometry_with_lint(
        ast, stencil_result, *, geometry_lint, warning_sink):
    geometry = _resolve_geometry(ast)
    _validate_and_lint_geometry(
        geometry, stencil_result,
        geometry_lint=geometry_lint, warning_sink=warning_sink)
    return geometry


def resolve_geometry_for_compile(
        ast, stencil_result, *, emit_warnings=False, geometry_lint=True):
    """Resolve geometry and optionally emit geometry-lint warnings."""
    warnings: list[tuple[str, str, int | None]] = []

    def warning_sink(msg: str, hint: str, source_line: int | None) -> None:
        warnings.append((msg, hint, source_line))
        if emit_warnings:
            from gelb.utils.output_to_terminal import warning_with_hint_to_term
            warning_with_hint_to_term(msg, hint, source_line)

    geometry = _resolve_geometry_with_lint(
        ast,
        stencil_result,
        geometry_lint=geometry_lint,
        warning_sink=warning_sink,
    )
    return geometry, tuple(warnings)
