"""The pages load their libraries from static/vendor, never from a CDN."""

import json
import pathlib
import re
import struct
from urllib.parse import urljoin

import pytest

from conftest import log_in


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


def fetch(client, url):
    """ status, mimetype and body of a static file """
    r = client.get(url)
    result = r.status_code, r.mimetype, r.data
    r.close()
    return result


def png_size(data):
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


def test_installable_as_app(app):
    """ the manifest and the icons are served without a login: browsers
        fetch the manifest without cookies """
    client = app.test_client()
    html = client.get("/").data.decode()
    links = dict(re.findall(r'<link rel="(manifest|apple-touch-icon)" href="([^"]+)"', html))
    status, mimetype, data = fetch(client, links['manifest'])
    assert (status, mimetype) == (200, "application/manifest+json")
    manifest = json.loads(data)
    assert urljoin(links['manifest'], manifest['start_url']) == "/"
    assert urljoin(links['manifest'], manifest['scope']) == "/"

    pngs = set()
    for icon in manifest['icons']:
        status, mimetype, data = fetch(client, urljoin(links['manifest'], icon['src']))
        assert (status, mimetype) == (200, icon['type'])
        if mimetype == "image/png":
            width, height = png_size(data)
            assert f"{width}x{height}" == icon['sizes']
            pngs.add((icon['sizes'], icon.get('purpose', "any")))
    assert pngs == {("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")}

    assert png_size(fetch(client, links['apple-touch-icon'])[2]) == (180, 180)


def test_pages_link_the_source(app):
    link = 'href="https://github.com/oliverkurth/runquery"'
    client = app.test_client()
    assert client.get("/").data.decode().count(link) == 1
    log_in(client)
    for page in ("/search", "/sync"):
        assert client.get(page).data.decode().count(link) == 1
