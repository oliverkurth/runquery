"""The JavaScript tests in tests/js, run with node if it is installed."""

import pathlib
import re
import shutil
import subprocess

import pytest


JS_TESTS = sorted((pathlib.Path(__file__).parent / "js").glob("*.test.js"))


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize("script", JS_TESTS, ids=lambda p: p.name)
def test_js(script):
    r = subprocess.run(["node", str(script)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize("url, runner, function", [
    ("/settings", "settings_page.js", "function save_batch_size()"),
    ("/search", "search_page.js", "function display_tracks(data)"),
])
def test_page_script(logged_in, tmp_path, url, runner, function):
    html = logged_in.get(url).data.decode()
    # the page's own script: the first inline one
    script = re.search(r"<script>\n(.*?)</script>", html, re.S).group(1)
    assert function in script
    (tmp_path / "page.js").write_text(script)
    runner = pathlib.Path(__file__).parent / "js" / runner
    r = subprocess.run(["node", str(runner), str(tmp_path / "page.js")], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
