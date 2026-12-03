#!/usr/bin/env python3

from antlr4.Token import Token


class CodeRange:
    def __init__(self, start_line, start_col, stop_line, stop_col):
        self.start_line = start_line
        self.start_col = start_col
        self.stop_line = stop_line
        self.stop_col = stop_col

    def __gt__(self, other):
        return (self.start_line > other.start_line) or (
                (self.start_line == other.start_line) and
                (self.start_col > other.start_col)
        )

    def __str__(self):
        return (
            f"(CodeRange"
            f" {self.start_line} {self.start_col}"
            f" {self.stop_line} {self.stop_col}"
            f")"
        )


def code_range_from_ctx(ctx_or_list_of_ctx):
    if isinstance(ctx_or_list_of_ctx, list):
        first, last = ctx_or_list_of_ctx[0], ctx_or_list_of_ctx[-1]
    else:
        first = last = ctx_or_list_of_ctx

    start = first.start
    stop = last.stop if last.stop is not None else last.start
    line, column = stop.line, stop.column
    if stop.type != Token.EOF:
        text = stop.text or ''
        if '\n' in text:
            line += text.count('\n')
            column = max(len(text.rsplit('\n', 1)[1]) - 1, 0)
        else:
            start_index = getattr(stop, 'start', None)
            stop_index = getattr(stop, 'stop', None)
            length = (stop_index - start_index if start_index is not None and stop_index is not None
                      else len(text) - 1)
            column += max(length, 0)

    return CodeRange(start.line, start.column, line, column)
