import pytest
from fastapi.testclient import TestClient

from openscribe.app import create_app
from openscribe.config import Settings

ADMIN = {"username": "om@servantsofknowledge.in", "name": "Om", "password": "admin-pass-123"}


def signed_in_client(tmp_path, **settings):
    """A client for a fresh station with its first admin signed in."""
    settings = {"sim_size": (300, 200), "jp2_ratio": 10.0, "jp2_workers": 2,
                "background_process": False, "auto_crop_on_capture": False,
                "auto_deskew_on_capture": False, **settings}
    client = TestClient(create_app(Settings(data_dir=tmp_path, **settings)), headers={"X-OpenScribe": "1"})
    assert client.post("/api/auth/setup", json=ADMIN).status_code == 200
    return client


@pytest.fixture
def client(tmp_path):
    with signed_in_client(tmp_path) as c:
        yield c
