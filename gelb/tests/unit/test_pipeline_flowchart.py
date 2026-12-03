"""The developer-manual figures must match the compiler pass registry."""

import os
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

from gelb.compiler_pipeline import PIPELINE_PASS_SPECS, STAGE25_PASS_SPECS


ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / 'scripts/gen_pipeline_flowchart.py'


def run_generator(*args, **env):
    result = subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], cwd=ROOT,
                            env=dict(os.environ, **env), capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_committed_flowchart_matches_registry():
    run_generator('--check')


def test_flowchart_generation_is_deterministic(tmp_path):
    a, b = tmp_path / 'first', tmp_path / 'second'
    run_generator('--out-dir', a, PYTHONHASHSEED='1')
    run_generator('--out-dir', b, PYTHONHASHSEED='2')
    for extension in ('svg', 'pdf'):
        name = f'compilation_pipeline.{extension}'
        assert (a / name).read_bytes() == (b / name).read_bytes()


def test_flowchart_contains_every_pass_as_svg_text():
    svg = ET.parse(ROOT / 'docs/figs/compilation_pipeline.svg')
    names = {node.text.removesuffix(' †').removesuffix(' *') for node in svg.iter('{http://www.w3.org/2000/svg}text')
             if node.text}
    assert {spec.name for spec in (*PIPELINE_PASS_SPECS, *STAGE25_PASS_SPECS)} <= names
