"""Post-processing formatter for Fortran free-form source code.

Ensures every line respects the 132-byte limit by splitting long lines
at token boundaries. Long strings use character-literal continuations.

Usage::

    from gelb.backends.fortran.line_formatter import format_fortran_lines

    formatted = format_fortran_lines(raw_fortran_code)
"""

import re

__all__ = ['format_fortran_lines']

# ---------------------------------------------------------------------------
# Fortran tokenizer (regex-based)
# ---------------------------------------------------------------------------
# Ordered longest-match-first so that e.g. ``1.5d-10`` is consumed as a
# single real-with-exponent token rather than ``1.5d`` + ``-`` + ``10``.

_FORTRAN_TOKEN_RE = re.compile(r"""
    '[^']*(?:''[^']*)*'                   # single-quoted string
  | "[^"]*(?:""[^"]*)*"                   # double-quoted string
  | \.\w+\.                                # dot-operator: .and. .true. etc.
  | \d+\.?\d*[dDeE][+-]?\d+(?:_\w+)?      # real with exponent: 1.5d-10
  | \d+\.\d*(?:_\w+)?                     # real w/o exponent: 1.5, 1.0_dp
  | \.\d+(?:[dDeE][+-]?\d+)?(?:_\w+)?     # real starting with dot: .5d0
  | \d+(?:_\w+)?                           # integer with optional kind: 42_8
  | [a-zA-Z_]\w*                           # identifier / keyword
  | \*\*                                   # power
  | //                                     # concatenation
  | /=|<=|>=|==|=>                         # two-char operators
  | ::                                     # declaration separator
  | \(/                                    # array constructor open
  | /\)                                    # array constructor close
  | \s+                                    # whitespace (preserved)
  | .                                      # any other single character
""", re.VERBOSE)

# Split-point priority -- higher is better.
_SCORE_COMMA = 100
_SCORE_EQUALS = 90
_SCORE_DOUBLE_COLON = 85
_SCORE_CLOSE_PAREN = 80
_SCORE_OPERATOR = 70
_SCORE_OPEN_PAREN = 60
_SCORE_WHITESPACE = 50
_SCORE_FALLBACK = 10

_OPERATORS = frozenset({'+', '-', '*', '/'})
_CLOSE_PARENS = frozenset({')', '/)'})


def _tokenize(line):
    """Return a list of token strings whose concatenation equals *line*."""
    return _FORTRAN_TOKEN_RE.findall(line)


def _score_after(token):
    """Score a split point that occurs *after* the given token."""
    if token == ',':
        return _SCORE_COMMA
    if token == '=' or token == '=>':
        return _SCORE_EQUALS
    if token == '::':
        return _SCORE_DOUBLE_COLON
    if token in _CLOSE_PARENS:
        return _SCORE_CLOSE_PAREN
    if token in _OPERATORS:
        return _SCORE_OPERATOR
    if token.isspace():
        return _SCORE_WHITESPACE
    return _SCORE_FALLBACK


def _score_before(token):
    """Score a split point that occurs *before* the given token."""
    if token == '(' or token == '(/':
        return _SCORE_OPEN_PAREN
    return _SCORE_FALLBACK


# ---------------------------------------------------------------------------
# Continuation joining
# ---------------------------------------------------------------------------

def _join_continuations(lines):
    """Join physical continuation lines back into logical lines.

    A physical line ending with ``&`` (ignoring trailing whitespace) is
    continued on the next physical line.  If the continuation line starts
    with ``&`` (ignoring leading whitespace), text resumes right after
    that ``&``; otherwise it resumes at the first non-blank character.

    OpenMP directives (``!$omp ... &`` / ``!$omp& ...``) use their own
    continuation syntax and are passed through unchanged.
    """
    logical = []
    buf = None          # accumulator for the current logical line
    for raw in lines:
        rstripped = raw.rstrip()

        # Comments (including OpenMP directives) are separate physical lines.
        if raw.lstrip().startswith('!'):
            if buf is not None:
                logical.append(buf)
                buf = None
            logical.append(raw)
            continue

        if buf is not None:
            # We are continuing a previous line.
            lstripped = raw.lstrip()
            if lstripped.startswith('&'):
                buf += lstripped[1:]        # skip the leading &
            else:
                buf += lstripped
        else:
            buf = raw                       # preserve original (incl. spaces)

        if rstripped.endswith('&'):
            buf = buf.rstrip()[:-1]         # strip trailing & (and whitespace)
        else:
            logical.append(buf)
            buf = None
    if buf is not None:
        logical.append(buf)                 # unterminated continuation
    return logical


# ---------------------------------------------------------------------------
# Line splitter
# ---------------------------------------------------------------------------

def _leading_indent(line):
    """Return the number of leading space characters in *line*."""
    return len(line) - len(line.lstrip(' '))


def _split_line(line, max_len):
    """Split one logical *line* into physical lines of <= *max_len* bytes.

    Returns a list of strings (without trailing newlines).
    """
    if len(line.encode('utf-8')) <= max_len:
        return [line]

    indent = _leading_indent(line)
    # Leave space for a complete UTF-8 character and both continuation
    # markers even when the input is deeply indented.
    prefix = ' ' * min(indent, max(0, max_len - 6))
    cont_prefix = ' ' * min(indent + 4, max(0, max_len - 6)) + '&'
    tokens = _tokenize(line[indent:])
    result = []
    while len((prefix + ''.join(tokens)).encode('utf-8')) > max_len:
        col = len(prefix)
        best = 0
        best_score = -1
        for i, token in enumerate(tokens[:-1]):
            col += len(token.encode('utf-8'))
            if col > max_len - 2:
                break
            following = tokens[i + 1]
            # A normalized continuation leaves a blank at the split. Score
            # the same opening parenthesis on a second formatting pass.
            if following.isspace() and i + 2 < len(tokens):
                following = tokens[i + 2]
            score = max(_score_after(token), _score_before(following))
            if score >= best_score:
                best = i + 1
                best_score = score

        if best:
            result.append(prefix + ''.join(tokens[:best]).rstrip() + ' &')
            tokens = tokens[best:]
            if tokens and tokens[0].isspace():
                tokens.pop(0)
        else:
            # The first token alone fills the line. Continue inside it until
            # its tail and a closing delimiter or continuation marker fit.
            token = tokens[0]
            quote = token[0] if token[0] in ("'", '"') else None
            start = 0
            while True:
                budget = max_len - len(prefix) - 1
                end = start
                while end < len(token) - 1:
                    width = 1
                    if quote and 0 < end < len(token) - 2 and token.startswith(quote * 2, end):
                        width = 2
                    size = len(token[end:end + width].encode('utf-8'))
                    if size > budget:
                        break
                    budget -= size
                    end += width
                if end == start:
                    raise ValueError('Line limit too small for a continued token')
                result.append(prefix + token[start:end] + '&')
                prefix = cont_prefix
                start = end
                tail = token[start:]
                if (len((prefix + tail).encode('utf-8')) <= max_len - 2 or
                        len((prefix + tail + ''.join(tokens[1:])).encode('utf-8')) <= max_len):
                    tokens[0] = tail
                    break
        prefix = cont_prefix

    result.append(prefix + ''.join(tokens))
    return result


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def format_fortran_lines(code, max_len=132):
    """Format Fortran free-form source to respect the line-length limit.

    Long lines are split at token boundaries using ``&`` continuation.
    Existing continuations are re-joined first, then re-split cleanly.
    Comment lines and short lines pass through unchanged.

    Parameters
    ----------
    code : str
        Complete Fortran source code.
    max_len : int, optional
        Maximum allowed line length (default 132 for free-form Fortran).

    Returns
    -------
    str
        Reformatted source code with all lines <= *max_len*.
    """
    physical = code.split('\n')
    logical = _join_continuations(physical)

    result = []
    for line in logical:
        stripped = line.lstrip()
        # Pass through empty / blank lines and comments.
        if stripped == '' or stripped.startswith('!'):
            result.append(line)
            continue
        result.extend(_split_line(line, max_len))

    return '\n'.join(result)
