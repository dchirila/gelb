"""UTF-8 files, legacy pipes and Windows output names."""

import io
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

from click.testing import CliRunner
import pytest

from gelb.backends.string_literals import cpp_string, fortran_string
from gelb.gelbc import _CompilerCommand, cli
from gelb.utils import ast_visualization

_DESCRIPTION = "Rayleigh–Bénard τ → ∞"


@pytest.fixture
def program(tmp_path):
    source = Path(__file__).resolve().parents[3] / 'examples/basic/1d/ex0_int_vec_setto_one.gelb'
    path = tmp_path / 'case.gelb'
    path.write_text(source.read_text(encoding='utf-8').replace(
        'Pretty much the hello world of GeLB', _DESCRIPTION), encoding='utf-8')
    return path


@pytest.mark.parametrize('platform', ['linux', 'darwin'])
def test_posix_streams_unchanged(monkeypatch, platform):
    monkeypatch.setattr(sys, 'platform', platform)
    stdout = Mock(encoding='cp1250')
    stderr = Mock(encoding='cp1252')
    for name, stream in [('stdout', stdout), ('stderr', stderr)]:
        monkeypatch.setattr(sys, name, stream)
        monkeypatch.setattr(sys, f'__{name}__', stream)
    _CompilerCommand('test', callback=lambda: None).main(args=[], prog_name='test',
                                                        standalone_mode=False)
    stdout.reconfigure.assert_not_called()
    stderr.reconfigure.assert_not_called()


def test_windows_keeps_replaced_stdout(monkeypatch):
    monkeypatch.setattr(sys, 'platform', 'win32')
    stdout = Mock()
    monkeypatch.setattr(sys, 'stdout', stdout)
    _CompilerCommand('test', callback=lambda: None).main(args=[], prog_name='test',
                                                        standalone_mode=False)
    stdout.reconfigure.assert_not_called()


def test_storage_layout_compiler_help(program, monkeypatch):
    from gelb.backends.highway import common

    monkeypatch.setattr(common, '_detect_avx512_available', lambda: False)
    runner = CliRunner()
    help_result = runner.invoke(cli, ['--help'])
    assert help_result.exit_code == 0
    error = runner.invoke(cli, [str(program), '-b', 'cpu_highway', '--storage-layout', 'cbt',
                                '-o', str(program.with_suffix('.cpp'))])
    assert error.exit_code == 1
    assert '--storage-layout cbt needs AVX-512' in error.output
    for result in (help_result, error):
        assert 'GELB_CXX (default clang++ on Windows, g++ elsewhere)' in ' '.join(result.output.split())


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows pipe encoding')
@pytest.mark.parametrize('encoding', ['cp1250', 'cp1252', 'cp852'])
def test_legacy_pipes(program, encoding):
    def invoke(*args):
        return subprocess.run(
            [sys.executable, '-m', 'gelb.gelbc', *args], cwd=program.parent,
            capture_output=True, check=True,
            env=dict(os.environ, PYTHONUTF8='0', PYTHONIOENCODING=encoding))

    assert b'Usage' in invoke('--help').stdout
    payload = json.loads(invoke(program, '--diagnostics-json').stdout.decode('ascii'))
    assert payload['diagnostics'][0]['severity'] == 'warning'
    assert 'SetDFsToOne' in payload['diagnostics'][0]['message']
    result = invoke(program, '-b', 'cpu_fortran_serial', '-o', 'case.f90')
    assert _DESCRIPTION.encode() in result.stderr
    assert _DESCRIPTION in (program.parent / 'case.f90').read_bytes().decode('utf-8')


@pytest.mark.parametrize('path,cpp,fortran', [
    (r'C:\runs\out.nc', r'"C:\134runs\134out.nc"',
     "'C:' // achar(92) // 'runs' // achar(92) // 'out.nc'"),
    (r'\\server\run data\a.nc', r'"\134\134server\134run data\134a.nc"',
     "achar(92) // achar(92) // 'server' // achar(92) // 'run data' // achar(92) // 'a.nc'"),
])
@pytest.mark.parametrize('backend', ['cpu_highway', 'cpu_fortran_serial', 'gpu_cuda_cpp'])
def test_output_bytes_and_paths(program, monkeypatch, path, cpp, fortran, backend):
    assert cpp_string(path) == cpp
    assert fortran_string(path) == fortran
    # Avoid contacting a network share when checking for input aliases.
    exists = os.path.exists
    monkeypatch.setattr(os.path, 'exists', lambda name: False if name == path else exists(name))
    output = program.with_suffix('.out')
    result = CliRunner().invoke(cli, [str(program), '-b', backend, '--nc-output', path,
                                      '-o', str(output)])
    assert result.exit_code == 0, result.output
    raw = output.read_bytes()
    assert b'\n' in raw and b'\r' not in raw
    source = raw.decode('utf-8')
    quote = fortran_string if backend == 'cpu_fortran_serial' else cpp_string
    assert quote(path) in source
    assert quote(_DESCRIPTION) in source


def test_dot_on_legacy_stream(tmp_path, monkeypatch):
    from gelb.debugging.ASTVisualizationVisitor import ASTVisualizationVisitor

    dot = 'digraph {\nlabel="' + _DESCRIPTION + '"\n}\n'
    monkeypatch.setattr(ASTVisualizationVisitor, 'generate_dot', lambda *args: dot)
    monkeypatch.setattr(ASTVisualizationVisitor, 'get_statistics', lambda self: (1, 0))
    monkeypatch.setattr(subprocess, 'run', lambda *a, **k: subprocess.CompletedProcess([], 0))
    stream = io.TextIOWrapper(io.BytesIO(), encoding='cp1252', write_through=True)
    monkeypatch.setattr(sys, 'stdout', stream)
    ast_visualization.generate_ast_visualization(None, 'case.gelb', tmp_path / 'case.png',
                                                 'png', keep_dot=True)
    assert (tmp_path / 'case.dot').read_bytes() == dot.encode()
    assert b'AST Statistics' in stream.buffer.getvalue()
