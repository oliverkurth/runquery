"""The pages load their libraries from static/vendor, never from a CDN."""

import pathlib
import re

import pytest


ROOT = pathlib.Path(__file__).parent.parent / "runquery"
TEMPLATES = sorted((ROOT / "templates").rglob("*.html"))
TAG = re.compile(r"<(script|link)\b[^>]*>", re.I)
URL = re.compile(r"""\b(?:src|href)\s*=\s*["']([^"']*)""", re.I)
STATIC = re.compile(r"""url_for\('static', filename='([^']+)'\)""")


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda p: p.name)
def test_no_external_scripts_or_styles(template):
    for tag in TAG.finditer(template.read_text()):
        for url in URL.findall(tag.group(0)):
            assert "//" not in url, f"{template.name}: {tag.group(0)}"


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda p: p.name)
def test_static_files_exist(template):
    for name in STATIC.findall(template.read_text()):
        assert (ROOT / "static" / name).is_file(), f"{template.name}: {name}"


@pytest.mark.parametrize("name", [
    "vendor/leaflet/leaflet.js",
    "vendor/leaflet/leaflet.css",
    "vendor/leaflet/images/layers.png",
])
def test_vendor_files_served(client, name):
    r = client.get(f"/static/{name}")
    assert r.status_code == 200
    r.close()


def test_search_page_uses_vendored_leaflet(logged_in):
    html = logged_in.get("/search").data.decode()
    assert "/static/vendor/leaflet/leaflet.js" in html
    assert "unpkg.com" not in html and "jsdelivr" not in html
