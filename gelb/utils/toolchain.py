"""Compiler discovery shared by host probes and native builds."""

import os
from pathlib import Path
import shutil
import sys


def ucrt64_root() -> Path:
    """Return the UCRT64 prefix under the configured MSYS2 installation."""
    return Path(os.environ.get('GELB_MSYS2_ROOT') or r'C:\msys64') / 'ucrt64'


def default_cxx() -> str:
    """Resolve a bare Windows compiler name without changing the caller's PATH."""
    compiler = os.environ.get('GELB_CXX')
    if sys.platform != 'win32':
        return compiler or 'g++'
    compiler = compiler or 'clang++'
    if os.path.dirname(compiler):
        return compiler
    found = shutil.which(compiler)
    if found:
        return found
    name = compiler if compiler.lower().endswith('.exe') else compiler + '.exe'
    candidate = ucrt64_root() / 'bin' / name
    return str(candidate) if candidate.is_file() else compiler


def compiler_env(compiler: str) -> dict[str, str] | None:
    """Put the compiler's DLLs on the child search path only."""
    if sys.platform != 'win32' or not os.path.dirname(compiler):
        return None
    directory = str(Path(compiler).absolute().parent)
    return dict(os.environ, PATH=directory + os.pathsep + os.environ.get('PATH', ''))
