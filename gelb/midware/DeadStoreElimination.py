"""Remove dead inliner bindings without dropping observable evaluation."""

from gelb.frontend.type_rules import INTEGER_TYPES
from gelb.gelb_ast import ASTNodes as A
from gelb.midware.BlockMutationHelper import remove_decl


def _walk(root):
    stack = [root]
    while stack:
        node = stack.pop()
        if isinstance(node, A.Node_N):
            yield node
            stack.extend(node.get_children())
        elif isinstance(node, (list, tuple)):
            stack.extend(node)


def _reads(root):
    return {node.name for node in _walk(root) if isinstance(node, A.Identifier_N)}


def _is_pure_expr(expr):
    for node in _walk(expr):
        if isinstance(node, (A.UserFunctionCall_N, A.RectSelOfLatticeInDFs_N)):
            return False
        if isinstance(node, A.IntrinsicFunctionCall_N) and node.function_name in (
                'random', 'upstream_dfs', 'bounce_back_dfs', 'mod'):
            return False
        if isinstance(node, A.Div_N):
            dtype = node.canonical_type
            if dtype is None or dtype.dtype in INTEGER_TYPES:
                return False
    return True


def _eliminate_in_block(block):
    candidates = {stmt.name.name for stmt in block.stmts or ()
                  if isinstance(stmt, A.VariableDeclarationStmt_N)
                  and getattr(stmt, 'inline_binding', None) is not None}
    if not candidates:
        return

    live = {output.name.name for output in block.outputs} if isinstance(block, A.GaugeBlock_N) else set()
    written_after: set[str] = set()
    kept = []
    for stmt in reversed(block.stmts):
        if isinstance(stmt, A.VariableAssignmentStmt_N) and isinstance(stmt.lhs, A.Identifier_N):
            name = stmt.lhs.name
            if name in candidates and name not in live and _is_pure_expr(stmt.rhs):
                continue
            live.discard(name)
            written_after.add(name)
            live.update(_reads(stmt.rhs))
        elif (isinstance(stmt, A.ArraySelectionAssignmentStmt_N)
              and isinstance(stmt.lhs, A.RectSelOfArrayElems_N)
              and isinstance(stmt.lhs.array_name, A.Identifier_N)):
            name = stmt.lhs.array_name.name
            if name in candidates and name not in live and _is_pure_expr(stmt.rhs):
                continue
            # A partial store leaves other elements of the previous value live.
            written_after.add(name)
            live.update(_reads(stmt.rhs), _reads(stmt.lhs.element_ranges))
        elif isinstance(stmt, A.VariableDeclarationStmt_N):
            name = stmt.name.name
            if (name in candidates and name not in live and name not in written_after
                    and _is_pure_expr(stmt.initial_value)):
                remove_decl(block, name)
                continue
            live.discard(name)
            written_after.discard(name)
            live.update(_reads(stmt.initial_value))
        else:
            live.update(_reads(stmt))
            written_after.update(_reads(getattr(stmt, 'lhs', None)),
                                 _reads(getattr(stmt, 'targets', None)))
        kept.append(stmt)
    block.stmts.elements = kept[::-1]


def eliminate_dead_stores(ast):
    """Prune dead declarations and stores of inlined locals in executable blocks."""
    for group in (ast.initializers, ast.dynamics, ast.gauges):
        for block in group or ():
            _eliminate_in_block(block)
