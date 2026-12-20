#!/usr/bin/env python3

import os
import pathlib
import platform
import subprocess

from gelb.utils.misc import invoke_antlr4_tool
import gelb.utils.config


def _ensure_java_on_path():
    """Make Java available to the ANTLR launcher through PATH.

    macOS ships ``/usr/bin/java`` as a stub launcher that exits non-zero
    when no real JDK is installed; without an explicit PATH entry,
    ``invoke_antlr4_tool()`` then fails with the misleading "Unable to
    locate a Java Runtime" message.  When a Homebrew OpenJDK install is
    present we wire it up automatically so a fresh ``brew install
    openjdk`` is the only setup the user needs.

    Keep a working java on PATH. Otherwise use JAVA_HOME if set, or
    search common installations on macOS and Windows.
    """
    system = platform.system()
    java_home = os.environ.get('JAVA_HOME')
    if not java_home and system not in ('Darwin', 'Windows'):
        return
    try:
        subprocess.run(['java', '-version'], check=True,
                       stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=5)
        return  # working java already on PATH
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired,
            FileNotFoundError):
        pass
    if java_home:
        bin_dir = pathlib.Path(java_home) / 'bin'
        if (bin_dir / ('java.exe' if system == 'Windows' else 'java')).is_file():
            os.environ['PATH'] = str(bin_dir) + os.pathsep + os.environ.get('PATH', '')
        return
    if system == 'Windows':
        candidates = []
        if root := os.environ.get('ProgramFiles'):
            for pattern in ('Java/*', 'Eclipse Adoptium/*', 'Microsoft/jdk-*', 'Zulu/*'):
                candidates.extend(pathlib.Path(root).glob(pattern))
        if local := os.environ.get('LOCALAPPDATA'):
            candidates.extend(pathlib.Path(local).glob('Programs/Eclipse Adoptium/*'))
        for home in sorted(candidates, key=lambda p: p.name, reverse=True):
            if (home / 'bin' / 'java.exe').is_file():
                os.environ['JAVA_HOME'] = str(home)
                os.environ['PATH'] = str(home / 'bin') + os.pathsep + os.environ.get('PATH', '')
                return
        return

    for candidate in ('/opt/homebrew/opt/openjdk',
                      '/usr/local/opt/openjdk'):
        if pathlib.Path(candidate, 'bin', 'java').is_file():
            os.environ['JAVA_HOME'] = candidate
            os.environ['PATH'] = f'{candidate}/bin:{os.environ.get("PATH", "")}'
            return


def pytest_sessionstart(session):
    """
    Called after the Session object has been created and before performing
    collection and entering the run test loop.
    """
    _ensure_java_on_path()
    invoke_antlr4_tool()
