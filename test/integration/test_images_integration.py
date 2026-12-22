# test/integration/test_images_integration.py
#
# Integration tests of POST /images/colors against the local stack.
#
# Tested:
# - A new image is pending, and ready with its color on the next request
# - An image whose download failed is unavailable on the next request
#
# What is covered:
# - The read, the claim and the write of the route against the real table and
#   functions (migrations 042 to 044). The download is replaced; no image
#   ever leaves for the CDN.
#
# Run with: pytest -m integration test/integration/test_images_integration.py -v
#
# SEE: routes/images.py, services/image_color_service.py

from io import BytesIO
from uuid import uuid4

import pytest
from PIL import Image

from core.config import settings
from services import image_color_service

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _neutral_image_host(monkeypatch):
    monkeypatch.setattr(settings, "image_color_allowed_hosts", ["images.example"])


def _url():
    return f"https://images.example/it-{uuid4().hex}=w192-h192-p-l90-rj"


def _post(client, user, urls):
    response = client.post(
        "/images/colors", json={"images": urls}, headers=user.headers
    )
    assert response.status_code == 200, response.text
    return [(c["status"], c["color"]) for c in response.json()["data"]["colors"]]


def test_colors_are_pending_and_then_ready(client, make_user, monkeypatch):
    def fetch(url):
        buffer = BytesIO()
        Image.new("RGB", (8, 8), (255, 0, 0)).save(buffer, format="PNG")
        return buffer.getvalue()

    monkeypatch.setattr(image_color_service, "_fetch_image", fetch)
    user = make_user()
    url = _url()

    # TestClient runs the background task before returning, and it waits for
    # its jobs: the row is written when the call returns.
    assert _post(client, user, [url]) == [("pending", None)]
    assert _post(client, user, [url]) == [("ready", "#ee0000")]


def test_a_failed_download_is_unavailable_afterwards(client, make_user):
    # The stub of conftest.py always fails.
    user = make_user()
    url = _url()

    assert _post(client, user, [url]) == [("pending", None)]
    assert _post(client, user, [url]) == [("unavailable", None)]
