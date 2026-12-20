"""Host discovery and compiler probe contracts."""

import os
from pathlib import Path
import struct
import subprocess
import sys
from unittest.mock import Mock

import pytest

from gelb.backends.highway import common
from gelb.utils import toolchain


def _cache(level, mib, *groups):
    masks = b''.join(struct.pack('@PH6x', mask, group) for group, mask in groups)
    return struct.pack('<IIBBHII18xH', 2, 40 + len(masks), level, 8, 64,
                       mib << 20, 0, len(groups)) + masks


def test_windows_cpu_zero_cache(monkeypatch):
    assert common._cpu0_l3(_cache(3, 64, (1, 1))) is None
    records = (_cache(2, 1, (0, 1)) + _cache(3, 32, (0, 0xff00))
               + _cache(3, 48, (1, 1), (0, 0xff)))
    assert common._cpu0_l3(records) == 48 << 20
    assert common._cpu0_l3(records[:-1]) is None
    assert common._cpu0_l3(bytes(40)) is None
    monkeypatch.setattr(sys, 'platform', 'win32')
    monkeypatch.setattr(subprocess, 'check_output', Mock(side_effect=AssertionError))
    query = Mock(side_effect=[common._cpu0_l3(records), None, OSError()])
    monkeypatch.setattr(common, '_windows_l3_size_bytes', query)
    monkeypatch.setenv('GELB_L3_SIZE_BYTES', '12345')
    assert common._detect_l3_size_bytes() == 12345
    query.assert_not_called()
    monkeypatch.delenv('GELB_L3_SIZE_BYTES')
    assert common._detect_l3_size_bytes() == 48 << 20
    assert common._detect_l3_size_bytes() == 32 << 20
    assert common._detect_l3_size_bytes() == 32 << 20


@pytest.fixture
def fresh_probe(monkeypatch):
    probe = common._detect_avx512_available
    monkeypatch.setattr(probe, '_cached', None, raising=False)
    for name in ('GELB_CXX', 'GELB_CXXFLAGS', 'GELB_HAS_AVX512'):
        monkeypatch.delenv(name, raising=False)
    return probe


@pytest.mark.parametrize('system', ['linux', 'darwin'])
def test_posix_probe(monkeypatch, fresh_probe, system):
    monkeypatch.setattr(sys, 'platform', system)
    assert toolchain.default_cxx() == 'g++'
    monkeypatch.setenv('GELB_CXX', '')
    monkeypatch.setenv('GELB_CXXFLAGS', '-O2 -march=x86-64-v4')
    run = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(subprocess, 'run', run)
    assert fresh_probe() is True
    args = run.call_args.args[0]
    assert args[:3] == ['g++', '-O2', '-march=x86-64-v4']
    assert args[-4:] == ['-x', 'c++', '-E', '-']
    assert '-o' not in args
    assert run.call_args.kwargs['stdout'] == subprocess.DEVNULL
    assert run.call_args.kwargs['env'] is None
    monkeypatch.setenv('GELB_CXX', 'custom')
    assert toolchain.default_cxx() == 'custom'


@pytest.mark.parametrize('override', ['', 'g++'])
def test_msys2_compiler(monkeypatch, tmp_path, fresh_probe, override):
    monkeypatch.setattr(sys, 'platform', 'win32')
    monkeypatch.setenv('GELB_MSYS2_ROOT', str(tmp_path))
    monkeypatch.setenv('GELB_CXX', override)
    monkeypatch.setattr(toolchain.shutil, 'which', lambda _: None)
    compiler = tmp_path / 'ucrt64' / 'bin' / ((override or 'clang++') + '.exe')
    assert toolchain.default_cxx() == (override or 'clang++')
    compiler.parent.mkdir(parents=True)
    compiler.touch()
    original = os.environ['PATH']
    run = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(subprocess, 'run', run)
    assert fresh_probe() is True
    args = run.call_args.args[0]
    assert args[0] == str(compiler)
    assert '-o' not in args
    assert run.call_args.kwargs['env']['PATH'] == str(compiler.parent) + os.pathsep + original
    assert os.environ['PATH'] == original


def test_windows_compiler_on_path_takes_priority(monkeypatch, tmp_path, fresh_probe):
    monkeypatch.setattr(sys, 'platform', 'win32')
    monkeypatch.setenv('GELB_MSYS2_ROOT', str(tmp_path))
    fallback = tmp_path / 'ucrt64' / 'bin' / 'clang++.exe'
    fallback.parent.mkdir(parents=True)
    fallback.touch()
    preferred = tmp_path / 'clang++.exe'
    preferred.touch()
    monkeypatch.setattr(toolchain.shutil, 'which', lambda name: str(preferred))
    assert toolchain.default_cxx() == str(preferred)


def test_native_host(monkeypatch, fresh_probe):
    monkeypatch.delenv('GELB_L3_SIZE_BYTES', raising=False)
    size = common._detect_l3_size_bytes()
    assert size > 0
    if sys.platform == 'win32':
        assert size == (common._windows_l3_size_bytes() or 32 << 20)
        compiler = toolchain.ucrt64_root() / 'bin' / 'clang++.exe'
        if compiler.is_file():
            monkeypatch.setenv('PATH', os.environ['SystemRoot'])
            assert Path(toolchain.default_cxx()) == compiler
    assert isinstance(fresh_probe(), bool)
