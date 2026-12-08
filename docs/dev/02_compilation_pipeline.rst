========================
The compilation pipeline
========================

``compile_source`` in :source:`gelb/compiler_pipeline.py` orders the
shared frontend and midware passes.  ``gelbc`` calls it (through
``compile_file``) with the ``CODEGEN`` profile, ``gelbc
--diagnostics-json`` with ``DIAGNOSTICS``, and the ``gelb-view``
analysis modes (through :source:`gelb/midware/program_analysis.py`)
with ``PROGRAM_ANALYSIS``; the three are the ``PipelineProfile``
enum. The ordered ``PIPELINE_PASS_SPECS`` catalog describes the profiles,
option conditions and named AST captures. Each ``record(name)`` validates
the executed pass against that catalog and requests its capture, if any.
``CompilationResult.pass_names`` lists the passes executed inside
``compile_source``. Use ``pipeline_pass_specs_for(profile, options)`` to
query that sequence, or pass ``include_deferred=True`` to include the
geometry and invariant checks that normal CLI codegen runs after validating
output mode and storage layout. ``STAGE25_PASS_SPECS`` catalogs the separate
C-family preparation sequence.

The frontend passes are wrapped by the functions of
:source:`gelb/frontend/stage1_frontend.py` and the midware checks by
those of :source:`gelb/midware/stage2_midware.py`;
``apply_constant_overrides``, ``sequence_draws``, ``inline_functions``,
``hoist_intrinsic_args``, ``check_stage1``, ``check_stage2``, the three rewrites and ``resolve_geometry``
are imported straight from their own modules (the two runs after
inlining are ``fold_constants`` and ``validate_division_by_zero``
again).  The module behind each
pass is named below, under the names ``record`` uses.  Two sanity
checks: ``validate_ast_root`` confirms that the root is a
``Program_N``, and ``validate_midware_input`` confirms that again and
that the root carries the seven block attributes
(``global_constants`` through ``geometry``).

Not every pass runs in every profile: ``detect_function_recursion``
and the midware passes from ``validate_streaming_intrinsic_args`` to
``slice_df_expansion`` run under ``CODEGEN`` and ``DIAGNOSTICS`` only;
``extract_stencils`` and the checks after it run only with
``PipelineOptions.require_stencils``, the map-based checks only with
``require_geometry``, and ``geometry_lint`` not under
``--no-geometry-lint``; ``PROGRAM_ANALYSIS`` runs ``resolve_geometry``
(with ``require_geometry``) and then ``extract_stencils`` (with
``require_stencils``) and none of the coverage, wall,
write-destination or lint checks
(:source:`gelb/tests/unit/test_compiler_pipeline.py`).

Pipeline flowchart
==================

.. figure:: ../figs/compilation_pipeline.*
   :align: center
   :width: 92%
   :alt: The compiler stages, profile branches, invariant checks and backend handoffs.

   Pass order for the three compiler profiles and the two code-generation paths.

Regenerate both figure formats with
``uv run python scripts/gen_pipeline_flowchart.py``.
Add ``--check`` to verify the committed figures or use ``--out-dir`` to
generate them in a separate directory.

Frontend
========

``parse``
   ``get_ast``: the lexer and parser from
   :source:`gelb/antlr_part/generated_code/` build the parse tree,
   :source:`gelb/frontend/ParsingError.py` turns a syntax error into
   ``GeLBExSyntaxError``, and
   :source:`gelb/frontend/ASTBuilderVisitor.py` builds the AST.
``validate_lattice_access_context``
   :source:`gelb/frontend/LatticeAccessContextValidator.py`: ``f.out``
   only in initializers and dynamics, ``f.in`` only in dynamics and
   gauges, neither in ``global_constants``.
``validate_block_signatures``
   :source:`gelb/frontend/GaugeValidationVisitor.py`: functions and
   gauges declare named results; a gauge output is a scalar, and a gauge
   assigns all of its outputs; gauges that declare an output of the same
   name give it one type (``int64`` is ``int``, ``real64`` is ``real``);
   no gauge output is named ``time``, the output file's time-step
   variable.
``prevent_symbol_ref_implicit_clashes``
   :source:`gelb/frontend/ImplicitsRefsClashPreventerVisitor.py`: the
   implicit symbols (``x``, ``y``, ``z``, ``t``, ``Nx``, ``Ny``,
   ``Nz``) are not referenced in blocks where they do not apply, and
   the coordinates are not assigned to.
``build_symbols_tables``, ``prevent_symbol_def_implicit_clashes``
   :source:`gelb/frontend/SymbolsTablesBuilderVisitor.py` attaches a
   ``SymbolsTable`` (:source:`gelb/frontend/SymbolsTable.py`) to the
   program and to each block, after the wrapper has checked every
   lattice's grid-size rank against its ``d``; then
   :source:`gelb/frontend/ImplicitsDefsClashPreventerVisitor.py`: no
   user symbol is named like an implicit one that applies in its block
   (``reserved_definition_names_for_block`` in
   :source:`gelb/frontend/implicit_symbols.py`; a function may name a
   local ``x`` or ``t``, but not ``Nx``).
``detect_function_recursion``
   in ``stage1_frontend.py`` itself: a depth-first search over the
   user-function call graph.
``add_implicit_symbols``
   :source:`gelb/frontend/ImplicitSymbolsAdderVisitor.py` adds the
   dimension constants (``Nx``, and ``Ny``, ``Nz`` as the dimensionality
   allows) to the program's table and the coordinates and ``t`` to each
   initializer, dynamic and gauge; the geometry block gets the
   coordinates but not ``t``.
``validate_fixed_geometry``, ``apply_constant_overrides``
   :source:`gelb/frontend/GeometryDependencyValidator.py`: paints
   depend only on coordinates and constants; then
   :source:`gelb/frontend/constant_overrides.py`, only with ``-D
   NAME=VALUE``.
``validate_global_constant_initializers``
   :source:`gelb/frontend/GlobalConstantsInitializerValidator.py`: no
   ``random()`` or user function in a global constant's initializer.
``resolve_all_constants``, ``resolve_ranges``
   :source:`gelb/frontend/ConstantsResolverVisitor.py` substitutes
   explicit and implicit constants into their uses;
   :source:`gelb/frontend/RangeResolverVisitor.py` fills omitted
   range bounds with ``0`` and ``Nx-1`` (``Ny-1``, ``Nz-1``), including
   in ``global_constants``. Type inference resolves synthetic open array
   bounds against the declared array extents.
``resolve_declared_shapes``
   :source:`gelb/frontend/declared_shapes.py` resolves all declared array
   extents before type inference, including function signatures regardless
   of declaration order. It uses the declaration block's typed constants
   and, in initializers, dynamics and gauges, active grid dimensions.
   Extents must be positive integers; shapes become literal dimensions.
   Declarations and function signatures with more than two dimensions are
   rejected here in every profile, before type inference.
``infer_types``, ``promote_types``, ``validate_types``
   :source:`gelb/frontend/TypeInferenceVisitor.py` sets
   ``inferred_type`` on every expression,
   :source:`gelb/frontend/TypePromotionVisitor.py` inserts
   ``TypePromotionNode_N`` where a conversion is implicit,
   :source:`gelb/frontend/TypeValidationVisitor.py` rejects what is
   left; the first two ask :source:`gelb/frontend/type_rules.py`.
   A store (``_converted_for_store``, ``_store_mismatch``) is converted
   and checked by one rule, whether it is a declaration's initializer,
   a call's argument stored in its parameter, or a destructuring call's
   output stored in its target (recorded as ``output_stores`` for the
   inliner). Array destructuring requires distinct scalar targets and checks
   each element against its target. The same distinct-name rule applies to calls.
   For one- and two-dimensional literals, inference coerces length-one vector
   leaves to scalars, rejects mixed boolean and numeric leaves, and computes
   the common numeric type across all rows. Promotion converts each leaf.
``canonicalize_types``
   :source:`gelb/frontend/ASTInvariantValidator.py` attaches immutable
   :source:`gelb/gelb_ast/CanonicalType.py` metadata after type validation.
   Scalars have dimensions ``()``, singleton arrays ``(1,)``; aliases
   ``int64`` and ``real64`` map to ``int`` and ``real`` without rewriting
   declared element-type spelling. Assigning ``inferred_type`` synchronizes
   concrete expression metadata. This pass reads the already resolved
   shapes directly; unresolved shapes fail ``check_stage1``.
``validate_static_selectors``
   :source:`gelb/frontend/static_selectors.py` checks block and function
   ``const`` initializers, DF read/write selectors, and array indices after
   ``canonicalize_types`` and before ``validate_constant_assignments`` in
   every profile. Expression and call-graph walks use explicit stacks;
   recursive calls cannot qualify as constant selectors. DF bounds must
   evaluate to integers in the lattice's DF range. Spatial indices retain
   the stencil pass's coordinate-plus-constant check.
``validate_constant_assignments``, ``validate_lattice_consistency``
   :source:`gelb/frontend/ConstantAssignmentValidationVisitor.py`: no
   assignment to a constant. Store targets resolve in their enclosing block
   (including functions), then its program/global constants, never in sibling
   blocks;
   :source:`gelb/frontend/LatticeConsistencyValidator.py`: all
   lattices share one grid size and periodicity.
``validate_node_classes``, ``initial_validation_geometry``
   :source:`gelb/frontend/NodeClassesValidationVisitor.py` and
   :source:`gelb/frontend/GeometryInitialValidationVisitor.py`: the
   blocks a node class names, and the node classes a paint names, exist.

``check_stage1``
   :source:`gelb/frontend/ASTInvariantValidator.py`. Immediately after
   geometry's initial validation and before
   ``validate_midware_input``, check live types, symbol metadata, computational
   expressions, and deterministic structural children. Both type attachment
   and this check use explicit stacks. Syntactic names, shape/selection bounds,
   inner array row wrappers, and the specified non-value expressions retain
   their existing inference behavior; typed paint bounds and literal leaves
   are still checked. Live inferred types are cross-checked to catch in-place
   edits that bypass assignment synchronization.

   ``PipelineOptions.strict_invariants`` defaults to true in every profile:
   internal violations raise ``GeLBInternalInvariantError``. Editor diagnostics
   and program-analysis entry points explicitly disable strictness and report
   structured ``(internal)`` warnings. User errors remain errors.

Midware
=======

The seven statement mutators below use
:source:`gelb/midware/BlockMutationHelper.py` to register new declarations,
replace existing entries in place and remove dead entries. Each local symbol
points to its live declaration and carries its canonical type; parameters,
outputs, implicit symbols and parent tables stay intact. Temporary names skip
names already in the local or parent table. Each block restarts its temporary
counters at zero; successive straight-line CSE runs within a block share its
counter.
Slice expansion keeps an array whole when any of its scalar names is taken.
The inliner finishes each program block against the original function bodies,
using flat prefixes from a counter local to that block. Its ``inline_call_args``
IDs remain unique across the program, independently of these prefix counters.
It then processes retained functions callees first, breaking call-graph ties
alphabetically and restarting the prefix counter for each function. These
synchronized definitions remain available for geometry evaluation. Both block
and function declaration order therefore leave emitted temporary names unchanged.


``fold_constants``, ``validate_division_by_zero``, ``lower_local_constants``
   :source:`gelb/midware/ConstantFoldingVisitor.py` folds, evaluating
   with :source:`gelb/midware/ast_eval.py`;
   :source:`gelb/midware/DivisionByZeroValidator.py` runs after it so
   that a folded zero is caught;
   :source:`gelb/midware/LocalConstantLowering.py` rewrites a
   block-local ``const`` as a typed declaration.
``validate_streaming_intrinsic_args``, ``sequence_draws``
   :source:`gelb/midware/StencilArgValidator.py` checks the velocity
   sets passed to ``upstream_dfs`` and ``bounce_back_dfs``;
   :source:`gelb/midware/DrawSequencing.py` moves each ``random()``
   call into its own temporary, in source order.
``inline_functions``, ``fold_constants_after_inlining``, ``validate_division_by_zero_after_inlining``, ``hoist_intrinsic_args``
   :source:`gelb/midware/inline_functions.py` replaces every user
   function call by the function body, copying every statement with
   the caller's values and identifier ``symbol_tag`` bindings. Implicit timestep,
   dimension and coordinate arguments retain their tags; output-temporary reads
   carry the declared output type and its canonical type, while declaration
   names remain untyped. A parameter the body stores into is bound to a
   copy of the argument, and an output to a variable of its own where
   an argument reads its target, another output goes to the same
   target, it has another type, the body reads it, or the target is
   not a variable of the caller's block (a name of a function body or of
   the inliner); whether a call is a call of constants, only the
   folder decides.  It inlines again until a pass inlines no call; a
   call left in the DF selector or a spatial index of a lattice store
   is reported by the stencil check.  It records, on each statement it
   emits, the calls it comes from (``inline_calls``), on each
   declaration of a name only inlined code holds its binding
   (``inline_binding``: argument, parameter copy, local or output, and
   the call), and on the program each call's argument sources
   (``inline_call_args``).  The folder and the zero-divisor check (the
   modules of ``fold_constants`` and
   ``validate_division_by_zero``) then run again.  Following each block
   in order, the folder decides at a call's first statement whether its
   arguments hold constants there (a constant array among them: any
   global constant, an array literal of constants, an array a name of
   the inliner holds; constant arrays are carried into constant-index
   element and slice selections as well as reductions); such a call is a constant
   expression, folded and checked like the rest, with the constants
   its names hold carried into their uses (an argument's always, its
   locals' and outputs' only in a call of constants, a block-local
   constant's (``lowered_const``) always, a user variable's never) and
   its names dropped where nothing reads them; an error found in
   inlined code names the calls. Constant selections retain the array
   element width and selected shape; 2-D ``sum`` folds row by row, left
   to right. Constant arrays support element-wise arithmetic and negation,
   retaining their element width. Division checks every denominator, and
   integer powers check zero bases against their corresponding exponents.
   Folded indices on array reads and stores are checked against
   declared extents after inlining. Unread inliner array copies are pruned;
   block-local constant declarations stay. Overflowing narrow-real
   conversions fold to signed infinities, while finite standalone
   promotions remain explicit.

``eliminate_dead_stores``
   :source:`gelb/midware/DeadStoreElimination.py` walks each block backwards
   after the post-inlining zero-divisor check. It removes dead declarations
   and stores only for inliner-bound locals (``inline_binding``). It keeps
   calls to ``random()`` and user functions, lattice reads (including
   streaming intrinsics), integer or untyped division, and ``mod()``.
   A declaration remains if any kept store still needs its target.

``hoist_intrinsic_args``
   :source:`gelb/midware/IntrinsicArgHoisting.py` gives ``dot_prod``
   bare identifiers as arguments.
``collinearity_rewrite``, ``scalar_block_cse``, ``slice_df_expansion``
   :source:`gelb/midware/CollinearityRewriteVisitor.py` (off unless
   ``PipelineOptions.enable_collinearity_rewrite`` is set, which
   ``gelbc`` never does), :source:`gelb/midware/ScalarBlockCSEVisitor.py`
   (``--no-scalar-cse`` turns it off) and
   :source:`gelb/midware/SliceDFExpansionVisitor.py`
   (``--no-slice-simplify`` turns it off), the last two simplifying
   through :source:`gelb/midware/ast_simplify.py`
   (:doc:`07_design_decisions`). Slice expansion decomposes elementwise
   casts, scalar intrinsics on array elements, nested one-dimensional
   array literals, and array selections per direction. Reductions retain
   whole-array operands; streaming and matrix intrinsics remain opaque.
   Scalarized expressions and array reads receive rank-zero canonical
   types before exact simplification and common-subexpression elimination.
   ``hoist_common_subtrees`` shares only typed rank-zero algebraic subtrees,
   preserving their element widths; untyped and array-valued trees stay put.
``extract_stencils``, ``validate_initializer_coverage``, ``warn_writeonly_dynamics``, ``warn_unused_lattices``
   :source:`gelb/midware/StencilExtractionVisitor.py` collects the
   lattice reads and writes of every block into a ``ProgramStencils``
   (:source:`gelb/midware/stencil.py`); ``stage2_midware.py`` then
   checks that an initializer that writes a lattice writes all of its
   DFs, and emits two warnings.
``resolve_geometry``, ``validate_boundary_access``, ``validate_write_destinations``, ``validate_df_coverage``, ``geometry_lint``
   :source:`gelb/midware/geometry.py` resolves the paints into the
   per-cell node-class map; on that map ``stage2_midware.py`` checks
   reads and writes off a wall, the destinations of writes at an
   offset, and that every DF a block reads is written in time; then
   :source:`gelb/midware/geometry_lint.py` warns.  ``gelbc`` validates
   ``--output-mode`` first and gets the same checks from
   ``resolve_geometry_for_compile``.

``check_stage2``
   :source:`gelb/frontend/ASTInvariantValidator.py` checks the program and
   every block table against live declarations, including retained functions,
   parameters, outputs and implicit symbols. It rejects residual local
   constants, stale or missing entries, duplicate names, dangling references
   and inconsistent canonical types. Its explicit stacks also check retained
   function trees and deterministic children without recursive expression
   walks. Expressions whose inferred type is absent retain that behavior.

   This check runs once at the end of ``compile_source``, after any requested
   geometry and stencil passes. Normal CLI codegen defers it: ``gelbc`` calls
   it immediately after ``resolve_geometry_for_compile`` and before
   ``build_backend_context``. ``--stencils`` and ``--show-mapping`` use the
   non-deferred pipeline check. With ``strict_invariants=True`` it raises
   ``GeLBInternalInvariantError``; diagnostics and program-analysis entry
   points disable strictness and report ``(internal)`` warnings instead.
   Mutation-helper errors are ordinary internal exceptions, never user-error
   constructors that terminate the process.

C-family preparation (Stage 2.5)
================================

After Stage 2 and resolved-map validation, ``gelbc`` prepares a separate
AST for ``cpu_highway`` and ``gpu_cuda_cpp``. ``prepare_c_family_ast`` in
:source:`gelb/midware/c_family_lowering.py` (also exported by
:source:`gelb/compiler_pipeline.py`) deep-copies its input. Fortran uses
its unchanged Stage-2 AST and independent whole-array lowering.
Diagnostics, program analysis, ``--stencils`` and ``--show-mapping`` stop
before this preparation.

``flatten_rank2_locals`` in :source:`gelb/midware/c_family_rank2.py` runs
first. It flattens matrix locals and values in row-major order: element
``m[r, c]`` of an ``R`` by ``C`` matrix becomes element ``r*C+c`` of a
vector. Matrix literals concatenate their rows; global matrix values and
slices become scalar element lists. Global constants keep their declared
two-dimensional storage. ``transpose`` and every ``matmul`` except a global
constant matrix times a vector become element lists of scalar expressions.
Non-identifier operands are bound to typed temporaries first; inner products
add their promoted terms from left to right. The existing constant-matrix
vector path keeps its zero pruning and emission.

The same pass binds a multi-element local store's complete RHS to
``gelb_store_k`` before emitting single-element stores, preserving overlapping
slice assignments. An ``upstream_dfs`` call used directly as the RHS of an
assignment to a local array is also bound to ``gelb_store_k`` here.
Selection index lists live in the pass, not on AST nodes.
Canonical types are refreshed inside the pass before later preparation steps.
The emitters need only a single-element local store and a scalar two-index
read of a global matrix; CUDA inherits both from Highway.

Draw sequencing retains a two-dimensional temporary's shape for Fortran,
which fills it with nested row-major loops. C-family preparation flattens
that temporary and uses the existing per-element vector draw path.

``lower_array_destructuring`` then evaluates each one-dimensional array RHS
once in a registered block-local ``gelb_destr_k`` temporary. It reads each
element into its target with the appropriate scalar conversion. Saving the
RHS first preserves simultaneous assignment when targets also occur in it.

``desugar_local_array_slices`` then replaces constant-bound, one-dimensional
local-array slice reads with typed literals of scalar element selections.
The explicit stack visits value expressions in initializers, dynamics and
gauges, leaving scalar selections and the left side of array writes intact.
This makes slices available to declarations, reassignments, arithmetic,
casts, reductions and matrix-vector arguments before lifting.

Pass 47, ``lift_matmul_args``, walks statement expressions with an explicit
post-order stack. It lifts every non-identifier one-dimensional vector
argument of ``matmul`` into a preceding local declaration, including nested
calls, declarations, assignments and slice expressions in initializers,
dynamics and gauges. Inner calls are prepared first. The temporary keeps
the argument's exact element width and shape; its name counter starts at
zero in each block and skips occupied local and parent names.
``BlockMutationHelper.declare_temp`` registers each declaration, and
``canonicalize_types`` refreshes the copied tree's metadata after preparation.

Next, ``lift_sum_args`` binds one-dimensional ``sum`` arguments that are
expressions other than bare identifiers or direct lattice DF slices to
typed locals named ``gelb_sum_in_k``. These declarations use the same
dependency order and per-block naming rules as the ``matmul`` lifts.
Matrix values have already been flattened, so this also prepares 2-D
``sum`` expressions.

Next, ``lift_upstream_dfs`` binds each remaining ``upstream_dfs`` call to a
typed ``gelb_upstream_k`` local before the statement that uses it. The
pass numbers locals in source order within each dynamic or gauge block,
skips occupied names, and leaves calls that initialize rank-one arrays in
place, including the ``gelb_store_k`` bindings. Stage 1a's
``validate_lattice_access_context`` rejects both streaming intrinsics in
initializers, functions and global constants because they read the lattice.

On D2Q9, a direct lattice store from ``upstream_dfs`` keeps a DF store loop
in the default build. The bound form's store can be unrolled during
Stage 2. Both forms emit the same reads and give identical values. With
slice simplification and scalar CSE disabled, they emit the same code
after renaming the temporary.

Pass 48, ``expand_literal_slice_stores``, expands a literal-bearing lattice
slice store into independent scalar stores, including partial slices and
single-direction array-typed stores. Stores without a value literal stay
unchanged. Before expansion, an explicit post-order stack hoists
``matmul`` with a global constant matrix and ``bounce_back_dfs`` into typed,
registered local arrays named ``gelb_tmp_k``, numbered per block while
skipping occupied names. A hoisted ``matmul`` uses the declaration emitter's
zero pruning and row-summation order, matching the local-array declaration
form even on inexact inputs.

Scalarization preserves each element's width and store conversion, offsets
lattice reads from their own slice origin, and keeps scalar reductions'
whole-array operands and singleton coercions intact. Streaming velocity
sets and untyped multidimensional literal wrappers are syntax, not value
literals. Residual inline literals and slices in unsupported matrix
arguments, scalar statements or expressions containing unsupported array
intrinsics receive a located ``GeLBExTypeError`` advising a local array
binding.

After literal slice stores are expanded,
``isolate_self_aliased_array_assignments`` binds the right-hand side of a
whole-array self-assignment to a typed ``gelb_self_k`` local if it selects
array elements or uses a reduction that reads the assignment target.
The copy starts after the temporary is evaluated. Strictly index-aligned
updates stay in place, and the C-family invariant checks for any residual
cross-index self-assignment.

``gelbc --visualize-ast --ast-stage c_lowering`` captures this tree as
``2_5_c_lowering``. The stage is also included by ``--ast-stage all`` for
C-family code generation, and omitted for Fortran and report modes.
Requesting ``c_lowering`` explicitly for Fortran or a report mode is an
error before any output is written.

Gate G2.5 runs ``check_c_lowering`` and ``check_stage2`` from
:source:`gelb/frontend/ASTInvariantValidator.py`. The former requires each
one-dimensional ``matmul`` vector to be a bare identifier resolving in the
block or program table. Each one-dimensional ``sum`` argument must be a
resolvable identifier or a direct lattice DF slice. Each ``upstream_dfs``
call must initialize a rank-one array declaration in a dynamic or gauge
block, optionally through a type promotion. The gate also rejects
residual value-position local-array slices, literals in lattice stores, and
literals outside supported
one-dimensional elementwise declarations or assignments, with the same
syntax exemptions. It also rejects rank-2 local declarations and values,
2-D literals, runtime ``transpose``, non-legacy ``matmul``, and two-index
local selections. Only scalar two-index reads of global matrices remain;
the sole rank-2 value exemption is the matrix argument of a global-matrix
call with a named vector. Local stores must select one scalar with one
index. The latter gate checks live symbols and types.
Violations raise ``GeLBInternalInvariantError`` by default;
``strict_invariants=False`` reports internal warnings. The C-family
``BackendContext`` is built afterwards from this prepared AST, so its
``ast`` is the exact tree handed to the generator.

Backend analysis handoff
========================

``build_backend_context`` accepts a completed Stage-2 result for Fortran or
its Stage-2.5 prepared copy for C-family emission. It requires the result's
stencils and resolved geometry and binds the context to that exact AST.
All generators require this context; omission, ``None`` or a different AST
raises ``ValueError`` before emission.

``global_constants`` stores immutable entries with declared types and shapes,
exact raw element values, finite width conversions, IEEE special values and
folded vector or matrix tables. Integer values retain their precision above
2^53. Folded tables retain non-finite numeric values; an element that cannot
be evaluated leaves its table unavailable. Backends render these facts
without evaluating constant expressions or replacing AST elements.
``opp_tables`` records opposite directions for velocity sets using the shared
``compute_opposite_mapping`` in :source:`gelb/midware/stencil.py`.
``BlockStencil.offset_bounds`` and ``ProgramStencils.offset_bounds`` expose
per-axis negative and positive read or write reach.

``gauge_outputs`` preserves active node-class order and partial-output
information. ``ProgramFacts`` uses explicit stacks: active-block random and
real min/max flags control Fortran helper emission, while whole-tree random,
implicit timestep and non-finite literal flags describe the complete AST.
Highway and CUDA query the active block's local symbol table and
``CanonicalType`` for array dimensions, including lowering temporaries.

:source:`gelb/type_table.py` defines ``UnifiedTypeTable``: the nine supported
type names, seven canonical types, aliases, families, widths, integer bounds,
promotion ranks and C++/Fortran/NetCDF spellings. Syntax types, frontend
validation, constant evaluation and emission share this neutral module.

How a diagnostic is produced
============================

Every error is a subclass of ``GeLBException``
(:source:`gelb/utils/exceptions.py`; one more subclass sits in
:source:`gelb/frontend/LatticeConsistencyValidator.py`), constructed
with an ``error`` and a ``hint``; twelve of the twenty-five subclasses
in ``exceptions.py`` also carry a source location (the offending node
or token, or a source line) that ``_source_location`` returns as a
line and column.  The constructor prints the exception at once:
``__str__`` calls ``show_error_in_src`` from
:source:`gelb/utils/error_utils.py`, which prints the source lines
around the location (``GELB_ERROR_CONTEXT = 2`` in
:source:`gelb/utils/config.py` on either side), a caret under the
column, ``[Problem] <error>`` in red and ``[Hint] <hint>`` in green,
and then ``os._exit(1)``; without a location it prints the two
banners alone (``error_with_hint_to_term`` in
:source:`gelb/utils/output_to_terminal.py`).  ``gelbc`` sets
``sys.tracebacklimit = 0`` unless ``-t`` is given, so no traceback
follows.  Warnings go to stderr with a ``[Warning]`` label.

Under pytest and in diagnostics mode, ``_suppress_print_and_exit``
in ``exceptions.py`` suppresses the printing and the exit.
``_run_diagnostics`` in :source:`gelb/gelbc.py` sets
``config.DIAGNOSTICS_MODE``, runs the ``DIAGNOSTICS`` profile with
stencils and geometry required, locates the one ``GeLBException`` it
catches with ``resolve_error_location`` (``error_utils.py``, 1-based
lines) and turns that into a 0-based range with ``_diag_range`` (any
other exception becomes a file-level ``(internal)`` error), appends
the warnings that
``warning_with_hint_to_term`` collected in
``config.DIAGNOSTICS_WARNINGS``, writes one JSON document
``{"diagnostics": [...]}`` to stdout and exits 1 when an error is
among them.
