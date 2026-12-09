"""The JavaScript tests in tests/js, run with node if it is installed."""

import pathlib
import shutil
import subprocess

import pytest


JS_TESTS = sorted((pathlib.Path(__file__).parent / "js").glob("*.test.js"))


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize("script", JS_TESTS, ids=lambda p: p.name)
def test_js(script):
    r = subprocess.run(["node", str(script)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
