"""Rewrite rank-2 local arrays as rank-1 arrays before C-family code generation.

Runs first in Stage 2.5, on the C-family copy of the tree.  Afterwards a block holds no rank-2 local, no
two-index selection of a local, no rank-2 literal, no run-time ``transpose`` and no ``matmul`` other than
``matmul(<global constant matrix>, <vector>)``; an element or slice store is a list of single-element stores.
Storage is row-major: element (r, c) of an R x C local is element r * C + c.
"""
import copy
import itertools

from gelb.gelb_ast import ASTNodes as A
from gelb.frontend.ASTInvariantValidator import canonicalize_types, c_value_edges
from gelb.gelb_ast.CanonicalType import canonical_from_ast
from gelb.midware.BlockMutationHelper import declare_temp, fresh_name


def _atype(cr, dtype, dims):
    if not dims:
        return A.ArrayDataType_N(cr, dtype, A.List_N(cr))
    if len(dims) == 1:
        return A.ArrayDataType_N(cr, dtype, A.IntLiteral_N(cr, dims[0]))
    extents = A.List_N(cr)
    extents.elements = [A.IntLiteral_N(cr, d) for d in dims]
    return A.ArrayDataType_N(cr, dtype, A.Array1DLiteral_N(cr, extents))


def _ct(node):
    inferred = getattr(node, 'inferred_type', None)
    if isinstance(inferred, A.ArrayDataType_N):
        return canonical_from_ast(inferred)
    return getattr(node, 'canonical_type', None)


def _sel(array, indices, dtype):
    cr = array.code_range
    name = A.Identifier_N(cr, array.name)
    node = A.RectSelOfArrayElems_N(cr, name, [A.Range_N(cr, A.IntLiteral_N(cr, i), A.IntLiteral_N(cr, i)) for i in indices])
    node.inferred_type = _atype(cr, dtype, ())
    return node


def _literal(cr, elements, dtype, dims):
    values = A.List_N(cr)
    values.elements = elements
    node = A.Array1DLiteral_N(cr, values)
    node.inferred_type = _atype(cr, dtype, dims)
    return node


def _as(node, dtype):
    """``node`` converted to the scalar ``dtype`` if it has another one."""
    if _ct(node).dtype == dtype:
        return node
    return A.TypePromotionNode_N(node.code_range, node, _atype(node.code_range, dtype, ()))


def _replace(parent, key, value):
    if isinstance(parent, list):
        parent[key] = value
    else:
        setattr(parent, key, value)


def _bounds(rng, extent):
    lo = rng.low.value if isinstance(rng.low, A.IntLiteral_N) else 0
    hi = rng.high.value if isinstance(rng.high, A.IntLiteral_N) else extent - 1
    return lo, hi


class _Block:
    def __init__(self, ast, block, global_dims):
        self.ast, self.block, self.gdims = ast, block, global_dims
        self.counters = {}
        self.flat_lhs = {}                  # selection identity -> row-major store indices
        self.dims = {}                      # every local array: name -> dims
        for stmt in block.stmts.elements:
            self._note(stmt)

    def _note(self, stmt):
        if isinstance(stmt, A.VariableDeclarationStmt_N):
            ct = canonical_from_ast(stmt.data_type)
            if ct is not None and ct.dims:
                self.dims[stmt.name.name] = ct.dims

    def _temp(self, prefix, value, pre):
        """Bind ``value`` to a fresh local declared before the current statement."""
        cr, ct = value.code_range, _ct(value)
        name = fresh_name(self.block, prefix, self.counters.setdefault(prefix, itertools.count(0)))
        dtype = _atype(cr, ct.dtype, ct.dims)
        ref = A.Identifier_N(cr, name)
        ref.inferred_type = copy.deepcopy(dtype)
        ref.symbol_tag = 'variable declaration'
        decl = A.VariableDeclarationStmt_N(cr, dtype, copy.deepcopy(ref), initial_value=value)
        declare_temp(self.block, decl)
        pre.append(decl)
        self.dims[name] = ct.dims
        return ref

    def _dims_of(self, name):
        return self.dims.get(name) or self.gdims[name]

    # ---- transpose and matmul become literals of scalar expressions
    def _expand_calls(self, stmt, pre):
        stack = [(parent, key, node, False) for parent, key, node in c_value_edges(stmt)]
        while stack:
            parent, key, node, visited = stack.pop()
            if not visited:
                stack.append((parent, key, node, True))
                stack.extend((p, k, c, False) for p, k, c in reversed(list(c_value_edges(node))))
                continue
            if not isinstance(node, A.IntrinsicFunctionCall_N):
                continue
            cr = node.code_range
            if node.function_name == 'transpose' and len(node.arguments) == 1:
                arg = node.arguments[0]
                if not isinstance(arg, A.Identifier_N):
                    arg = self._temp('gelb_trans_in_', arg, pre)
                rows, cols = _ct(arg).dims
                dtype = _ct(arg).dtype
                elements = [_sel(arg, (j, i), dtype) for i in range(cols) for j in range(rows)]
                _replace(parent, key, _literal(cr, elements, dtype, (cols, rows)))
            elif node.function_name == 'matmul' and len(node.arguments) == 2:
                left, right = node.arguments
                if (isinstance(left, A.Identifier_N) and left.name in self.gdims
                        and len(self.gdims[left.name]) == 2
                        and len(_ct(right).dims) == 1):
                    continue                 # the existing path: constant matrix times vector
                if not isinstance(left, A.Identifier_N):
                    left = self._temp('gelb_matmul_lhs_', left, pre)
                if not isinstance(right, A.Identifier_N):
                    right = self._temp('gelb_matmul_in_', right, pre)
                rows, inner = _ct(left).dims
                rdims = _ct(right).dims
                dtype = _ct(node).dtype
                outer = range(rdims[1]) if len(rdims) == 2 else (None,)
                elements = []
                for i in range(rows):
                    for j in outer:
                        total = None
                        for k in range(inner):
                            a = _as(_sel(left, (i, k), _ct(left).dtype), dtype)
                            b = _as(_sel(right, (k,) if j is None else (k, j), _ct(right).dtype), dtype)
                            term = A.Mul_N(cr, a, b)
                            term.inferred_type = _atype(cr, dtype, ())
                            if total is None:
                                total = term
                            else:
                                total = A.Add_N(cr, total, term)
                                total.inferred_type = _atype(cr, dtype, ())
                        elements.append(total)
                dims = (rows,) if len(rdims) == 1 else (rows, rdims[1])
                _replace(parent, key, _literal(cr, elements, dtype, dims))

    # ---- two-index selections
    def _selection(self, node, lhs):
        """Rewrite one selection in place; return a replacement literal for a value position, if any."""
        if len(node.element_ranges) != 2:
            return None
        name = node.array_name.name
        dims = self._dims_of(name)
        cr = node.code_range
        (r0, r1), (c0, c1) = (_bounds(rng, n) for rng, n in zip(node.element_ranges, dims))
        cols = dims[1]
        dtype = _ct(node).dtype
        single = r0 == r1 and c0 == c1
        if name not in self.dims:            # a global constant matrix
            if single:
                return None
            elements = [_sel(node.array_name, (r, c), dtype) for r in range(r0, r1 + 1) for c in range(c0, c1 + 1)]
            return _literal(cr, elements, dtype, _ct(node).dims)
        flat = [r * cols + c for r in range(r0, r1 + 1) for c in range(c0, c1 + 1)]
        if single or r0 == r1:               # one element, or a row slice: contiguous
            node.element_ranges = [A.Range_N(cr, A.IntLiteral_N(cr, flat[0]), A.IntLiteral_N(cr, flat[-1]))]
            return None
        if lhs:
            self.flat_lhs[id(node)] = flat
            return None
        elements = [_sel(node.array_name, (i,), dtype) for i in flat]
        return _literal(cr, elements, dtype, _ct(node).dims)

    def _selections(self, stmt):
        if isinstance(stmt, A.ArraySelectionAssignmentStmt_N):
            self._selection(stmt.lhs, True)
        stack = list(c_value_edges(stmt))
        while stack:
            parent, key, node = stack.pop()
            if isinstance(node, A.RectSelOfArrayElems_N):
                new = self._selection(node, False)
                if new is not None:
                    _replace(parent, key, new)
                    node = new
            stack.extend(c_value_edges(node))

    # ---- every rank-2 value becomes a rank-1 value
    def _flatten(self, stmt):
        if isinstance(stmt, A.VariableDeclarationStmt_N):
            ct = canonical_from_ast(stmt.data_type)
            if ct is not None and len(ct.dims) == 2:
                cr = stmt.code_range
                stmt.data_type.shape = A.IntLiteral_N(cr, ct.dims[0] * ct.dims[1])
                if isinstance(getattr(stmt.name, 'inferred_type', None), A.ArrayDataType_N):
                    stmt.name.inferred_type = copy.deepcopy(stmt.data_type)
        stack = list(c_value_edges(stmt))
        while stack:
            parent, key, node = stack.pop()
            ct = _ct(node)
            if ct is not None and len(ct.dims) == 2:
                cr = node.code_range
                size = ct.dims[0] * ct.dims[1]
                legacy = (isinstance(parent, list) and key == 0 and isinstance(node, A.Identifier_N)
                          and node.name in self.gdims)   # matmul(<constant matrix>, v): parent is its argument list
                if isinstance(node, A.Identifier_N) and node.name in self.gdims and node.name not in self.dims:
                    if legacy and self._is_matmul_args(stmt, parent):
                        continue
                    elements = [_sel(node, (r, c), ct.dtype) for r in range(ct.dims[0]) for c in range(ct.dims[1])]
                    node = _literal(cr, elements, ct.dtype, (size,))
                    _replace(parent, key, node)
                elif isinstance(node, A.Array2DLiteral_N):
                    elements = [e for row in node.value.elements for e in row.value.elements]
                    node = _literal(cr, elements, ct.dtype, (size,))
                    _replace(parent, key, node)
                else:
                    flat = _atype(cr, ct.dtype, (size,))
                    node.inferred_type = flat
                    if isinstance(node, A.TypePromotionNode_N):
                        node.target_type = flat
                    if isinstance(node, A.BroadcastNode_N):
                        node.target_array_type = flat
            stack.extend(c_value_edges(node))

    def _is_matmul_args(self, stmt, arguments):
        stack = list(c_value_edges(stmt))
        while stack:
            _, _, node = stack.pop()
            if (isinstance(node, A.IntrinsicFunctionCall_N)
                    and getattr(node.arguments, 'elements', node.arguments) is arguments):
                return node.function_name == 'matmul'
            stack.extend(c_value_edges(node))
        return False

    # ---- stores
    def _store(self, stmt, out):
        cr = stmt.code_range
        if (isinstance(stmt, A.VariableAssignmentStmt_N) and isinstance(stmt.lhs, A.Identifier_N)):
            rhs = stmt.rhs
            while isinstance(rhs, A.TypePromotionNode_N):
                rhs = rhs.expr
            if isinstance(rhs, A.IntrinsicFunctionCall_N) and rhs.function_name == 'upstream_dfs':
                stmt.rhs = self._temp('gelb_store_', stmt.rhs, out)
            out.append(stmt)
            return
        if not isinstance(stmt, A.ArraySelectionAssignmentStmt_N):
            out.append(stmt)
            return
        lhs = stmt.lhs
        name = lhs.array_name.name
        dtype = canonical_from_ast(self._decl_type(name)).dtype
        indices = self.flat_lhs.get(id(lhs))
        if indices is None:
            lo, hi = _bounds(lhs.element_ranges[0], self.dims[name][0])
            indices = list(range(lo, hi + 1))
        rct = _ct(stmt.rhs)
        if len(indices) == 1 and not rct.dims:
            target = _sel(lhs.array_name, (indices[0],), dtype)
            out.append(A.ArraySelectionAssignmentStmt_N(cr, target, stmt.rhs))
            return
        rhs = stmt.rhs
        if not rct.dims:
            rhs = A.BroadcastNode_N(cr, rhs, _atype(cr, rct.dtype, (len(indices),)))
        ref = self._temp('gelb_store_', rhs, out)
        for i, index in enumerate(indices):
            value = _as(_sel(ref, (i,), _ct(ref).dtype), dtype)
            out.append(A.ArraySelectionAssignmentStmt_N(cr, _sel(lhs.array_name, (index,), dtype), value))

    def _decl_type(self, name):
        for stmt in self.block.stmts.elements:
            if isinstance(stmt, A.VariableDeclarationStmt_N) and stmt.name.name == name:
                return stmt.data_type
        raise KeyError(name)

    def run(self):
        statements = []
        for stmt in self.block.stmts.elements:
            pre = []
            self._expand_calls(stmt, pre)
            statements.extend(pre)
            statements.append(stmt)
        self.block.stmts.elements = statements
        for stmt in statements:
            self._selections(stmt)
        for stmt in statements:
            self._flatten(stmt)
        self.dims = {n: (d if len(d) == 1 else (d[0] * d[1],)) for n, d in self.dims.items()}
        out = []
        for stmt in statements:
            self._store(stmt, out)
        self.block.stmts.elements = out


def flatten_rank2_locals(ast):
    constants = getattr(ast.global_constants, 'stmts', ()) or ()
    global_dims = {}
    for stmt in constants:
        if isinstance(stmt, A.ConstantDefinitionStmt_N):
            ct = canonical_from_ast(stmt.data_type)
            if ct is not None and len(ct.dims) in (1, 2):
                global_dims[stmt.name.name] = ct.dims
    for group in (ast.initializers, ast.dynamics, ast.gauges):
        for block in group or ():
            if block.stmts is not None:
                _Block(ast, block, global_dims).run()
    canonicalize_types(ast)
