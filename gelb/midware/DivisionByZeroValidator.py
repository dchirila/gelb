#!/usr/bin/env python3

from gelb.frontend.ASTBaseVisitor import ASTBaseVisitor
from gelb.frontend.visitor_mixins import ProgramTraversalMixin
from gelb.gelb_ast.ASTNodes import *
from gelb.utils.exceptions import GeLBExTypeError
from gelb.type_table import UnifiedTypeTable as Types
from gelb.midware.inline_functions import (
    call_chain_text, value_of_call_text)


class DivisionByZeroValidator(ASTBaseVisitor, ProgramTraversalMixin):
    """
    Validates that there are no division by zero operations in the AST.
    
    This validator must run AFTER constant folding and propagation to catch:
    - Direct literal zeros: 1 / 0
    - Constants propagated to zeros: const int ZERO = 0; ... 1 / ZERO
    - Expressions folded to zeros: const int ZERO = 1 - 1; ... 1 / ZERO
    
    Running after constant folding ensures we catch all compile-time
    detectable division by zero errors.
    """
    
    def __init__(self):
        super().__init__()
        # the calls the statement being checked was inlined from
        self._chain = ()
    
    # Program traversal
    
    def visitProgram_N(self, node: Program_N, ast_root_node: Program_N):
        """Visit all blocks in the program to check for division by zero."""
        self.traverse_program_blocks(node, ast_root_node)
        return node
    
    def _store_global_constants(self, node):
        """Hook for storing global constants block."""
        self.global_constants_block = node.global_constants
    
    def _before_block_visit(self, block_node, block_type):
        """Set current block context before visiting."""
        self.current_block = block_node

    def _visit_block_stmts(self, node, ast_root_node: Program_N):
        """Check each statement, knowing the calls it was inlined from
        (``inline_calls``), which an error names."""
        for stmt in node.stmts:
            self._chain = getattr(stmt, 'inline_calls', ())
            self.visit(stmt, ast_root_node)
        self._chain = ()
        return node

    def _where(self, divisor):
        """The calls the zero comes from: the call whose value it is,
        when the folder carried it out of an inlined call, and the calls
        the statement was inlined from."""
        return value_of_call_text(divisor) + call_chain_text(self._chain)
    
    # Division operation
    
    def visitDiv_N(self, node: Div_N, ast_root_node: Program_N):
        """Check division for zero divisor."""
        # Visit children first
        self.visit(node.left, ast_root_node)
        self.visit(node.right, ast_root_node)

        # Check if divisor is effectively zero (including through promotions)
        is_zero, description = self._is_effectively_zero(node.right)
        if is_zero:
            raise GeLBExTypeError(
                node.right,
                f"Division by zero: divisor is {description}"
                f"{self._where(self._unwrapped(node.right))}",
                "Remove the division by zero or use a non-zero divisor"
            )

        return node

    def visitIntrinsicFunctionCall_N(self, node, ast_root_node: Program_N):
        """``mod`` by a zero the compiler can see is a compile-time error,
        for integers and reals, like a division (user manual, Numerical
        semantics: Types and promotion)."""
        for arg in node.arguments.elements:
            self.visit(arg, ast_root_node)
        if node.function_name == 'mod' and len(node.arguments.elements) == 2:
            divisor = node.arguments.elements[1]
            is_zero, description = self._is_effectively_zero(divisor)
            if is_zero:
                raise GeLBExTypeError(
                    divisor,
                    f"mod by zero: the divisor is {description}"
                    f"{self._where(self._unwrapped(divisor))}",
                    "Remove the mod by zero or use a non-zero divisor"
                )
        return node

    def visitPow_N(self, node: Pow_N, ast_root_node: Program_N):
        """An integer zero raised to a negative integer power is a
        division by zero (``x^-n`` is ``1 / x^n`` in integer
        division)."""
        self.visit(node.left, ast_root_node)
        self.visit(node.right, ast_root_node)
        # Inspect the promoted result before looking through conversions at the leaves.
        if node.canonical_type is not None and node.canonical_type.dtype in Types.real_types:
            return node
        for base, exponent in self._power_elements(node.left, node.right):
            if not isinstance(base, IntLiteral_N) or base.value != 0:
                continue
            if isinstance(exponent, UnaryMinusExpr_N):
                operand = self._unwrapped(exponent.value)
                negative = isinstance(operand, IntLiteral_N) and operand.value > 0
            else:
                negative = isinstance(exponent, IntLiteral_N) and exponent.value < 0
            if not negative:
                continue
            raise GeLBExTypeError(
                node,
                "Division by zero: 0 raised to a negative integer power"
                f"{self._where(base)}",
                "An integer power with a negative exponent is 1 / x^n in"
                " integer division; use a non-zero base"
            )
        return node

    @staticmethod
    def _unwrapped(node):
        while isinstance(node, (TypePromotionNode_N, BroadcastNode_N)):
            node = node.expr if isinstance(node, TypePromotionNode_N) else node.scalar_expr
        return node

    @classmethod
    def _power_elements(cls, base, exponent):
        base, exponent = cls._unwrapped(base), cls._unwrapped(exponent)
        arrays = (Array1DLiteral_N, Array2DLiteral_N)
        if isinstance(base, arrays) and isinstance(exponent, arrays):
            for left, right in zip(base.value.elements, exponent.value.elements):
                yield from cls._power_elements(left, right)
        elif isinstance(base, arrays):
            for left in base.value.elements:
                yield from cls._power_elements(left, exponent)
        elif isinstance(exponent, arrays):
            for right in exponent.value.elements:
                yield from cls._power_elements(base, right)
        else:
            yield base, exponent

    @staticmethod
    def _is_effectively_zero(node):
        """Check if a node represents a zero value, including through promotions.

        Returns (is_zero: bool, description: str).
        """
        node = DivisionByZeroValidator._unwrapped(node)
        if isinstance(node, IntLiteral_N) and node.value == 0:
            return True, "integer literal 0"
        if isinstance(node, RealLiteral_N) and node.value == 0.0:
            return True, "real literal 0.0"
        if isinstance(node, BoolLiteral_N) and node.value == "false":
            return True, "boolean 'false' (promoted to 0)"
        if isinstance(node, (Array1DLiteral_N, Array2DLiteral_N)):
            for leaf in node.value.elements:
                zero, description = DivisionByZeroValidator._is_effectively_zero(leaf)
                if zero:
                    return True, "an array element: " + description
        return False, ""
    
    # Standard block traversal methods
    
    def visitGlobalConstantsBlock_N(self, node: GlobalConstantsBlock_N, ast_root_node: Program_N):
        """Process statements in global constants block."""
        return self._visit_block_stmts(node, ast_root_node)
    
    def visitInitializerBlock_N(self, node: InitializerBlock_N, ast_root_node: Program_N):
        """Process statements in initializer block."""
        return self._visit_block_stmts(node, ast_root_node)
    
    def visitDynamicBlock_N(self, node: DynamicBlock_N, ast_root_node: Program_N):
        """Process statements in dynamic block."""
        return self._visit_block_stmts(node, ast_root_node)
    
    def visitGaugeBlock_N(self, node: GaugeBlock_N, ast_root_node: Program_N):
        """Process statements in gauge block."""
        return self._visit_block_stmts(node, ast_root_node)
    
    # Statement traversal
    
    def visitConstantDefinitionStmt_N(self, node: ConstantDefinitionStmt_N, ast_root_node: Program_N):
        """Check constant definition value."""
        self.visit(node.value, ast_root_node)
        return node
    
    def visitVariableAssignmentStmt_N(self, node: VariableAssignmentStmt_N, ast_root_node: Program_N):
        """Check both sides of assignment."""
        self.visit(node.lhs, ast_root_node)
        self.visit(node.rhs, ast_root_node)
        return node
    
    def visitLatticeOutSelectionAssignmentStmt_N(self, node: LatticeOutSelectionAssignmentStmt_N, ast_root_node: Program_N):
        """Check spatial indices as well as the stored value."""
        self.visit(node.lhs, ast_root_node)
        self.visit(node.rhs, ast_root_node)
        return node
    
    def visitArraySelectionAssignmentStmt_N(self, node: ArraySelectionAssignmentStmt_N, ast_root_node: Program_N):
        """Check right side of array assignment."""
        self.visit(node.rhs, ast_root_node)
        return node
    
    def visitVariableDeclarationStmt_N(self, node: VariableDeclarationStmt_N, ast_root_node: Program_N):
        """Check initial value if present."""
        if node.initial_value:
            self.visit(node.initial_value, ast_root_node)
        return node
    
    # Promotion and broadcast nodes (added by type promotion)

    def visitTypePromotionNode_N(self, node: TypePromotionNode_N, ast_root_node: Program_N):
        """Check type promotion node's inner expression."""
        self.visit(node.expr, ast_root_node)
        return node

    def visitBroadcastNode_N(self, node: BroadcastNode_N, ast_root_node: Program_N):
        """Check broadcast node's scalar expression."""
        self.visit(node.scalar_expr, ast_root_node)
        return node
    
    # Binary operations (visit children)
    
    def visitAdd_N(self, node: Add_N, ast_root_node: Program_N):
        """Visit children of addition."""
        self.visit(node.left, ast_root_node)
        self.visit(node.right, ast_root_node)
        return node
    
    def visitSub_N(self, node: Sub_N, ast_root_node: Program_N):
        """Visit children of subtraction."""
        self.visit(node.left, ast_root_node)
        self.visit(node.right, ast_root_node)
        return node
    
    def visitMul_N(self, node: Mul_N, ast_root_node: Program_N):
        """Visit children of multiplication."""
        self.visit(node.left, ast_root_node)
        self.visit(node.right, ast_root_node)
        return node
    
    # Comparison operations
    
    def visitLess_N(self, node: Less_N, ast_root_node: Program_N):
        """Visit children of less-than."""
        self.visit(node.left, ast_root_node)
        self.visit(node.right, ast_root_node)
        return node
    
    def visitGreater_N(self, node: Greater_N, ast_root_node: Program_N):
        """Visit children of greater-than."""
        self.visit(node.left, ast_root_node)
        self.visit(node.right, ast_root_node)
        return node
    
    def visitLessEqual_N(self, node: LessEqual_N, ast_root_node: Program_N):
        """Visit children of less-equal."""
        self.visit(node.left, ast_root_node)
        self.visit(node.right, ast_root_node)
        return node
    
    def visitGreaterEqual_N(self, node: GreaterEqual_N, ast_root_node: Program_N):
        """Visit children of greater-equal."""
        self.visit(node.left, ast_root_node)
        self.visit(node.right, ast_root_node)
        return node
    
    def visitEqual_N(self, node: Equal_N, ast_root_node: Program_N):
        """Visit children of equality."""
        self.visit(node.left, ast_root_node)
        self.visit(node.right, ast_root_node)
        return node
    
    def visitNotEqual_N(self, node: NotEqual_N, ast_root_node: Program_N):
        """Visit children of not-equal."""
        self.visit(node.left, ast_root_node)
        self.visit(node.right, ast_root_node)
        return node
    
    # Logical operations
    
    def visitAnd_N(self, node: And_N, ast_root_node: Program_N):
        """Visit children of logical AND."""
        self.visit(node.left, ast_root_node)
        self.visit(node.right, ast_root_node)
        return node
    
    def visitOr_N(self, node: Or_N, ast_root_node: Program_N):
        """Visit children of logical OR."""
        self.visit(node.left, ast_root_node)
        self.visit(node.right, ast_root_node)
        return node
    
    # Unary operations
    
    def visitUnaryMinusExpr_N(self, node: UnaryMinusExpr_N, ast_root_node: Program_N):
        """Visit child of unary minus."""
        self.visit(node.value, ast_root_node)
        return node
    
    def visitNotExpr_N(self, node: NotExpr_N, ast_root_node: Program_N):
        """Visit child of logical NOT."""
        self.visit(node.value, ast_root_node)
        return node
    
    # Array literals
    
    def visitArray1DLiteral_N(self, node: Array1DLiteral_N, ast_root_node: Program_N):
        """Visit elements of 1D array literal."""
        for elem in node.value.elements:
            self.visit(elem, ast_root_node)
        return node
    
    def visitArray2DLiteral_N(self, node: Array2DLiteral_N, ast_root_node: Program_N):
        """Visit elements of 2D array literal."""
        for row in node.value.elements:
            self.visit(row, ast_root_node)
        return node
    
    def visitArray3DLiteral_N(self, node: Array3DLiteral_N, ast_root_node: Program_N):
        """Visit elements of 3D array literal."""
        for plane in node.value.elements:
            self.visit(plane, ast_root_node)
        return node
    
    def visitArray4DLiteral_N(self, node: Array4DLiteral_N, ast_root_node: Program_N):
        """Visit elements of 4D array literal."""
        for cube in node.value.elements:
            self.visit(cube, ast_root_node)
        return node

    # Intrinsic function calls

    def visitUserFunctionCall_N(self, node, ast_root_node: Program_N):
        """Check user function call arguments for division by zero."""
        for arg in node.arguments.elements:
            self.visit(arg, ast_root_node)
        return node

    def visitDestructuringAssignmentStmt_N(self, node, ast_root_node: Program_N):
        """Check destructuring assignment for division by zero."""
        self.visit(node.rhs, ast_root_node)
        return node

    def visitFunctionBlock_N(self, node, ast_root_node: Program_N):
        """Check function body for division by zero."""
        return self._visit_block_stmts(node, ast_root_node)

    # Terminal nodes (no division possible)
    
    def visitIntLiteral_N(self, node: IntLiteral_N, ast_root_node: Program_N):
        """Integer literals don't contain division."""
        return node
    
    def visitRealLiteral_N(self, node: RealLiteral_N, ast_root_node: Program_N):
        """Real literals don't contain division."""
        return node
    
    def visitBoolLiteral_N(self, node: BoolLiteral_N, ast_root_node: Program_N):
        """Boolean literals don't contain division."""
        return node
    
    def visitIdentifier_N(self, node: Identifier_N, ast_root_node: Program_N):
        """Identifiers don't contain division."""
        return node
    
    # Lattice and array selection nodes (no division possible)
    
    def visitRectSelOfLatticeInDFs_N(self, node, ast_root_node: Program_N):
        """Validate constant divisors in spatial indices."""
        for bounds in node.element_ranges.elements[:-1]:
            for bound in (bounds.low, bounds.high):
                if bound is not None:
                    self.visit(bound, ast_root_node)
        return node
    
    def visitRectSelOfLatticeOutDFs_N(self, node, ast_root_node: Program_N):
        return self.visitRectSelOfLatticeInDFs_N(node, ast_root_node)
    
    def visitRectSelOfArrayElems_N(self, node, ast_root_node: Program_N):
        """Array selections don't contain division."""
        return node
