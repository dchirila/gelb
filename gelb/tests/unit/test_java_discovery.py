"""Launcher and JDK selection for parser regeneration."""

import os
import sys
from unittest.mock import Mock

import pytest

from gelb import conftest
from gelb.utils import misc


@pytest.mark.parametrize('name', ['antlr4.exe', 'antlr4'])
def test_local_antlr_first(monkeypatch, tmp_path, name):
    monkeypatch.setattr(sys, 'executable', str(tmp_path / 'python'))
    monkeypatch.setattr(misc.shutil, 'which', lambda _: None)
    assert misc._antlr4_executable() == 'antlr4'
    monkeypatch.setattr(misc.shutil, 'which', lambda _: 'external')
    assert misc._antlr4_executable() == 'external'
    (tmp_path / name).touch()
    assert misc._antlr4_executable() == str(tmp_path / name)


@pytest.mark.parametrize('location', ['Programs/Eclipse Adoptium', 'Microsoft'])
def test_windows_java(monkeypatch, tmp_path, location):
    monkeypatch.setattr(conftest.subprocess, 'run', Mock(side_effect=FileNotFoundError))
    monkeypatch.setattr(conftest.platform, 'system', lambda: 'Windows')
    monkeypatch.delenv('JAVA_HOME', raising=False)
    monkeypatch.setenv('ProgramFiles', str(tmp_path))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    monkeypatch.setenv('PATH', 'original')
    selected = tmp_path / location / 'jdk-21'
    for home in (tmp_path / 'Microsoft' / 'jdk-17', selected):
        (home / 'bin').mkdir(parents=True)
        (home / 'bin' / 'java.exe').touch()
    (tmp_path / 'Java' / 'jdk-22').mkdir(parents=True)
    conftest._ensure_java_on_path()
    assert os.environ['JAVA_HOME'] == str(selected)
    assert os.environ['PATH'] == str(selected / 'bin') + os.pathsep + 'original'


def test_windows_java_home_off_path(monkeypatch, tmp_path):
    monkeypatch.setattr(conftest.platform, 'system', lambda: 'Windows')
    monkeypatch.setattr(conftest.subprocess, 'run', Mock(side_effect=FileNotFoundError))
    monkeypatch.setenv('JAVA_HOME', str(tmp_path))
    monkeypatch.setenv('PATH', 'original')
    (tmp_path / 'bin').mkdir()
    (tmp_path / 'bin' / 'java.exe').touch()
    conftest._ensure_java_on_path()
    assert os.environ['JAVA_HOME'] == str(tmp_path)
    assert os.environ['PATH'] == str(tmp_path / 'bin') + os.pathsep + 'original'


def test_windows_java_already_available(monkeypatch, tmp_path):
    monkeypatch.setattr(conftest.platform, 'system', lambda: 'Windows')
    monkeypatch.delenv('JAVA_HOME', raising=False)
    monkeypatch.setenv('ProgramFiles', str(tmp_path))
    monkeypatch.setenv('PATH', 'original')
    java = tmp_path / 'Microsoft' / 'jdk-21' / 'bin' / 'java.exe'
    java.parent.mkdir(parents=True)
    java.touch()
    run = Mock()
    monkeypatch.setattr(conftest.subprocess, 'run', run)
    conftest._ensure_java_on_path()
    run.assert_called_once()
    assert run.call_args.args[0] == ['java', '-version']
    assert 'JAVA_HOME' not in os.environ
    assert os.environ['PATH'] == 'original'
