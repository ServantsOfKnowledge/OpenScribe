import hashlib
import json
import zipfile
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient

from openscribe.app import create_app
from openscribe.config import Settings

ITEM = {"identifier": "rkas.1265.testbook0000abc", "title": "A Test Book", "creator": "A. Author",
        "collection_set": "ServantsOfKnowledge-Print", "operator": "tester"}


@pytest.fixture
def client(tmp_path):
    settings = Settings(data_dir=tmp_path, sim_size=(300, 200), jp2_ratio=10.0)
    return TestClient(create_app(settings))


def capture_book(client, spreads=3):
    assert client.post("/api/items", json=ITEM).status_code == 201
    base = f"/api/items/{ITEM['identifier']}"
    for _ in range(spreads):
        assert client.post(f"{base}/shoot").status_code == 200
    return base


def test_first_spread_is_color_card_and_cover(client):
    base = capture_book(client, spreads=1)
    leaves = client.get(base).json()["leaves"]
    assert [l["page_type"] for l in leaves] == ["Color Card", "Cover"]
    assert [l["rotate_degree"] for l in leaves] == [-90, 90]
    assert [l["side"] for l in leaves] == ["left", "right"]


def test_full_flow_builds_preimage_package(client, tmp_path):
    base = capture_book(client, spreads=3)
    insert = client.post(f"{base}/shoot-insert").json()
    assert insert["leaf_number"] == 6 and insert["side"] == "insert" and insert["rotate_degree"] == 90
    assert client.post(f"{base}/shoot").status_code == 200  # leaves 7 and 8 after the insert

    assert client.patch(f"{base}/leaves/2", json={"page_type": "Title"}).json()["page_type"] == "Title"
    assert client.patch(f"{base}/leaves/6", json={"rotate_degree": 180}).json()["rotate_degree"] == 180
    retaken = client.post(f"{base}/leaves/3/retake").json()
    assert retaken["retakes"] == 1
    assert (tmp_path / "items" / ITEM["identifier"] / "retakes" / "0003_r1.jpg").exists()

    report = client.post(f"{base}/finish").json()
    assert report["errors"] == []
    leaves = client.get(base).json()["leaves"]
    assert [l["leaf_number"] for l in leaves] == list(range(9))
    assert leaves[-2]["page_type"] == "Cover" and leaves[-1]["page_type"] == "Color Card"
    assert leaves[4]["page_type"] == "Normal"  # unselected leaves stay Normal

    summary = client.post(f"{base}/package").json()
    assert summary["zip_files"] == 10  # 9 images plus scandata.json

    with zipfile.ZipFile(summary["zip"]) as zf:
        names = zf.namelist()
        assert names == [f"{n:04d}.jp2" for n in range(9)] + ["scandata.json"]
        assert zf.read("0000.jp2")[:12].endswith(b"jP  \r\n\x87\n")  # JP2 signature box
        scandata = json.loads(zf.read("scandata.json"))
    assert scandata["bookData"] == {"ppi": 360}
    page = scandata["pageData"]
    assert list(page) == [str(n) for n in range(9)]
    assert "origFileName" not in page["0"] and page["1"]["origFileName"] == "0001.jpg"
    assert list(page["1"]) == ["pageType", "ppi", "rotateDegree", "origFileName", "cameraTime"]
    assert (page["0"]["pageType"], page["1"]["pageType"], page["2"]["pageType"]) == ("Color Card", "Cover", "Title")
    assert page["6"]["rotateDegree"] == 180 and page["7"]["rotateDegree"] == -90
    assert page["8"]["pageType"] == "Color Card" and page["8"]["ppi"] == 360

    checks = json.loads(open(summary["checksums"]).read())
    zip_sha = hashlib.sha256(open(summary["zip"], "rb").read()).hexdigest()
    assert checks["files"][f"{ITEM['identifier']}_preimage.zip"]["sha256"] == zip_sha
    assert set(checks["zip_members"]) == set(names)
    assert {"md5", "sha1", "crc32", "sha256", "size"} <= set(checks["zip_members"]["0001.jp2"])

    meta = ET.parse(summary["meta"]).getroot()
    assert meta.findtext("identifier") == ITEM["identifier"]
    assert [c.text for c in meta.findall("collection")] == ["printdisabled", "ServantsOfKnowledge-Print", "JaiGyan"]
    assert meta.findtext("noindex") == "true" and meta.findtext("imagecount") == "9"
    assert meta.find("sponsor") is None  # "No Sponsor" is left out

    events = [e["event"] for e in client.get(f"{base}/history").json()]
    assert events == ["uuid_assigned", "identifier_assigned", "scribing", "ready_for_packaging",
                      "packaging_started", "create_image_stack", "image_stack_created",
                      "create_preimage_zip", "preimage_zip_created", "clean_imagestack",
                      "imagestack_cleaned", "packaging_completed"]
    assert not (tmp_path / "items" / ITEM["identifier"] / "imagestack").exists()

    pushed = client.post(f"{base}/push").json()
    assert pushed["submitted"] is False  # Repub client is not connected yet
    assert (tmp_path / "outbox" / ITEM["identifier"] / f"{ITEM['identifier']}_preimage.zip").exists()
    assert client.get(base).json()["state"] == "upload_queued"
    log = (tmp_path / "items" / ITEM["identifier"] / "status_history.log").read_text().splitlines()
    assert log[-1].endswith(",upload_queued")


def test_guards(client):
    assert client.post("/api/items", json=ITEM).status_code == 201
    base = f"/api/items/{ITEM['identifier']}"
    assert client.post("/api/items", json=ITEM).status_code == 409  # duplicate identifier
    assert client.post(f"{base}/shoot-insert").status_code == 409  # no first spread yet
    assert client.patch(f"{base}/leaves/0", json={"page_type": "Normal"}).status_code == 404
    bad = {**ITEM, "identifier": "bad id"}
    assert client.post("/api/items", json=bad).status_code == 422
    assert client.post("/api/items", json={**ITEM, "identifier": "another.one", "collection_set": "Nope"}).status_code == 422

    client.post(f"{base}/shoot")
    assert client.post(f"{base}/finish").status_code == 409  # only one spread
    client.post(f"{base}/shoot")
    assert client.patch(f"{base}/leaves/2", json={"page_type": "Poster"}).status_code == 422
    assert client.patch(f"{base}/leaves/2", json={"rotate_degree": 45}).status_code == 422
    assert client.post(f"{base}/package").status_code == 409  # not finished
    assert client.post(f"{base}/finish").status_code == 200
    assert client.post(f"{base}/shoot").status_code == 409  # capture is closed
    assert client.post(f"{base}/push").status_code == 409  # not packaged


def test_last_spread_needs_color_card_when_auto_assert_is_off(tmp_path):
    settings = Settings(data_dir=tmp_path, sim_size=(300, 200), jp2_ratio=10.0, auto_assert_last=False)
    client = TestClient(create_app(settings))
    base = capture_book(client, spreads=2)
    blocked = client.post(f"{base}/finish")
    assert blocked.status_code == 409 and "Color Card" in blocked.json()["detail"]
    client.patch(f"{base}/leaves/3", json={"page_type": "Color Card"})
    assert client.post(f"{base}/finish").status_code == 200


def test_thumbnail_and_config(client):
    base = capture_book(client, spreads=1)
    assert client.get(f"{base}/leaves/0/thumb").headers["content-type"] == "image/jpeg"
    assert client.get(f"{base}/leaves/9/thumb").status_code == 404
    small = client.get(f"{base}/leaves/0/thumb?size=small")
    assert small.headers["content-type"] == "image/jpeg" and len(small.content) < len(client.get(f"{base}/leaves/0/thumb").content)
    full = client.get(f"{base}/leaves/0/image")
    assert full.status_code == 200 and full.content[:2] == b"\xff\xd8"  # full-resolution JPEG, turned upright
    assert client.get(f"{base}/leaves/9/image").status_code == 404
    cfg = client.get("/api/config").json()
    assert "Title" in cfg["page_types"] and {c["role"] for c in cfg["cameras"]} == {"left", "right", "insert"}
    assert client.get("/").status_code == 200
    assert client.get("/assets/sok-logo.png").headers["content-type"] == "image/png"
    assert client.get("/assets/InterVariable.woff2").status_code == 200
