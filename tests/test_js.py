"""The JavaScript tests in tests/js, run with node if it is installed."""

import os
import pathlib
import re
import shutil
import subprocess

import pytest


JS_TESTS = sorted((pathlib.Path(__file__).parent / "js").glob("*.test.js"))

# Skipped without node, except in CI (which sets CI=true), where a missing
# node would hide these tests.
no_node = pytest.mark.skipif(
    shutil.which("node") is None and not os.environ.get("CI"),
    reason="node is not installed",
)


@no_node
@pytest.mark.parametrize("script", JS_TESTS, ids=lambda p: p.name)
def test_js(script):
    r = subprocess.run(["node", str(script)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


@no_node
@pytest.mark.parametrize("url, runner, function", [
    ("/sync", "sync_page.js", "function save_batch_size()"),
    ("/search", "search_page.js", "function display_tracks(data)"),
    ("/activity?id=1001", "activity_page.js", "function photos_note(count, lost)"),
])
def test_page_script(logged_in, strava, tmp_path, url, runner, function):
    strava.add_activity(id=1001)
    html = logged_in.get(url).data.decode()
    # the page's own script: the first inline one
    script = re.search(r"<script>\n(.*?)</script>", html, re.S).group(1)
    assert function in script
    (tmp_path / "page.js").write_text(script)
    runner = pathlib.Path(__file__).parent / "js" / runner
    r = subprocess.run(["node", str(runner), str(tmp_path / "page.js")], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
