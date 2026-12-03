"""The prepared PDF sources are scoped to the manual being built."""

import ast
from pathlib import Path
import subprocess
import sys

import pytest

from scripts.build_devman_pdf import CONFIG as DEVMAN_CONFIG
from scripts.build_usrman_pdf import CONFIG as USRMAN_CONFIG
from scripts.manual_pdf_builder import generate_sphinx_config, setup_sphinx_build


DOCS_DIR = Path(__file__).resolve().parents[3] / "docs"


@pytest.mark.parametrize(("config", "excluded", "suppressed"), [
    pytest.param(DEVMAN_CONFIG, ["index.rst", "usrman.rst", "user"], [], id="dev"),
    pytest.param(USRMAN_CONFIG, ["index.rst", "devman.rst", "dev"], ["ref.citation"], id="user"),
])
def test_sphinx_config_scopes_each_manual(config, excluded, suppressed):
    settings = {}
    for statement in ast.parse(generate_sphinx_config(config)).body:
        if isinstance(statement, ast.Assign) and isinstance(statement.targets[0], ast.Name):
            name = statement.targets[0].id
            if name in {"exclude_patterns", "suppress_warnings"}:
                settings[name] = ast.literal_eval(statement.value)
    assert settings == {
        "exclude_patterns": ["_build", "Thumbs.db", ".DS_Store", *excluded],
        "suppress_warnings": suppressed,
    }


@pytest.mark.parametrize("config", [
    pytest.param(DEVMAN_CONFIG, id="dev"),
    pytest.param(USRMAN_CONFIG, id="user"),
])
def test_manual_sphinx_latex_builds_without_warnings(config, tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    setup_sphinx_build(DOCS_DIR, source, config)
    output = tmp_path / "latex"
    result = subprocess.run([
        sys.executable, "-m", "sphinx", "-b", "latex", "-W", "--keep-going", "-q",
        str(source), str(output),
    ], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stderr == ""
    assert (output / config.tex_filename).is_file()
