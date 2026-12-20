"""Check effective checkout rules, including binary exceptions."""

from pathlib import Path
import subprocess


def test_checkout_attributes():
    root = Path(__file__).resolve().parents[3]
    text = ['gelb/gelbc.py', 'scripts/gelb-run', 'example.gelb']
    batch = ['docs/make.bat', 'run.cmd']
    assets = ['asset.' + ext for ext in 'png pdf nc ico vsix jpg jpeg gif webp zip'.split()]
    lines = subprocess.check_output(
        ['git', 'check-attr', 'text', 'eol', 'binary', '--', *text, *batch, *assets],
        cwd=root, text=True).splitlines()
    for path in text:
        assert f'{path}: eol: lf' in lines
        assert f'{path}: text: auto' in lines
    for path in batch:
        assert f'{path}: eol: crlf' in lines
    for path in assets:
        assert f'{path}: binary: set' in lines
        assert f'{path}: text: unset' in lines
