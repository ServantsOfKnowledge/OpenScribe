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


from conftest import signed_in_client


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


def test_full_flow_builds_preimage_package(tmp_path):
    client = signed_in_client(tmp_path, archive_format="legacy_zip")
    base = capture_book(client, spreads=3)
    insert = client.post(f"{base}/shoot-insert").json()
    assert insert["leaf_number"] == 6 and insert["side"] == "insert" and insert["rotate_degree"] == 90
    assert client.post(f"{base}/shoot").status_code == 200  # leaves 7 and 8 after the insert

    assert client.patch(f"{base}/leaves/2", json={"page_type": "Title"}).json()["page_type"] == "Title"
    assert client.patch(f"{base}/leaves/6", json={"rotate_degree": 180}).json()["rotate_degree"] == 180
    retaken = client.post(f"{base}/leaves/3/retake").json()
    assert retaken["retakes"] == 1
    assert (client.app.state.station.item_dir(ITEM["identifier"]) / "retakes" / "0003_r1.jpg").exists()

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
    assert not (client.app.state.station.item_dir(ITEM["identifier"]) / "imagestack").exists()

    pushed = client.post(f"{base}/push").json()
    assert pushed["submitted"] is False  # Repub client is not connected yet
    assert (tmp_path / "scribe_books" / ITEM["identifier"] / f"{ITEM['identifier']}_preimage.zip").exists()
    assert client.get(base).json()["state"] == "upload_queued"
    log = (client.app.state.station.item_dir(ITEM["identifier"]) / "status_history.log").read_text().splitlines()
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
    client = signed_in_client(tmp_path, auto_assert_last=False)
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
    assert client.get("/guide").status_code == 200
    assert client.get("/handbook").status_code == 200
    assert client.get("/assets/sok-logo.png").headers["content-type"] == "image/png"
    assert client.get("/assets/InterVariable.woff2").status_code == 200


def test_delete_spread_and_insert_renumbers_and_packages(tmp_path):
    client = signed_in_client(tmp_path)
    base = capture_book(client, spreads=3)  # leaves 0,1 | 2,3 | 4,5
    ins = client.post(f"{base}/shoot-insert").json()
    assert ins["leaf_number"] == 6

    # Delete middle spread by targeting right leaf (3 -> removes 2 and 3)
    res = client.delete(f"{base}/leaves/3?spread=true")
    assert res.status_code == 200
    body = res.json()
    assert body["deleted"] == [2, 3]
    leaves = body["item"]["leaves"]
    assert [l["leaf_number"] for l in leaves] == [0, 1, 2, 3, 4]
    assert [l["side"] for l in leaves] == ["left", "right", "left", "right", "insert"]
    assert [l["orig_file_name"] for l in leaves] == ["0000.jpg", "0001.jpg", "0002.jpg", "0003.jpg", "0004.jpg"]

    # Delete standalone insert leaf 4
    res2 = client.delete(f"{base}/leaves/4?spread=false")
    assert res2.status_code == 200
    assert res2.json()["deleted"] == [4]
    assert [l["leaf_number"] for l in res2.json()["item"]["leaves"]] == [0, 1, 2, 3]

    # Finish + package succeeds cleanly after deleting spreads/inserts
    assert client.post(f"{base}/finish").status_code == 200
    pkg = client.post(f"{base}/package")
    assert pkg.status_code == 200
    assert pkg.json()["zip_files"] == 5  # 4 jp2 + scandata.json

    # Reopen, delete spread in ready_for_packaging -> state drops below 4 leaves -> identifier_assigned
    assert client.post(f"{base}/reopen").status_code == 200
    assert client.post(f"{base}/finish").status_code == 200
    assert client.get(base).json()["state"] == "ready_for_packaging"
    res3 = client.delete(f"{base}/leaves/2?spread=true")
    assert res3.status_code == 200
    assert res3.json()["item"]["state"] == "scribing"
    res4 = client.delete(f"{base}/leaves/0?spread=true")
    assert res4.status_code == 200
    assert res4.json()["item"]["state"] == "identifier_assigned"
    assert res4.json()["item"]["leaves"] == []


def test_delete_single_side_insert_and_batch_leaves(tmp_path):
    client = signed_in_client(tmp_path)
    base = capture_book(client, spreads=3)  # 0(L), 1(R) | 2(L), 3(R) | 4(L), 5(R)
    ins = client.post(f"{base}/shoot-insert").json()  # 6(I)
    assert ins["leaf_number"] == 6

    # Delete ONLY the left page (leaf 2) of middle spread -> right page (3) becomes leaf 2
    r_left = client.delete(f"{base}/leaves/2?spread=false")
    assert r_left.status_code == 200
    assert r_left.json()["deleted"] == [2]
    assert [l["side"] for l in r_left.json()["item"]["leaves"]] == [
        "left", "right", "right", "left", "right", "insert",
    ]

    # Delete ONLY the right page (now leaf 4) of the final spread -> leaves left leaf 3 intact
    r_right = client.delete(f"{base}/leaves/4?spread=false")
    assert r_right.status_code == 200
    assert r_right.json()["deleted"] == [4]
    assert [l["side"] for l in r_right.json()["item"]["leaves"]] == [
        "left", "right", "right", "left", "insert",
    ]

    # Validation errors on batch delete
    assert client.post(f"{base}/leaves/delete", json={"leaves": []}).status_code == 422
    assert client.post(f"{base}/leaves/delete", json={"leaves": [99]}).status_code == 404

    # Add another spread (leaves 5,6) and delete a mix of single right + insert in one batch
    assert client.post(f"{base}/shoot").status_code == 200  # 5(L), 6(R)
    r_batch = client.post(f"{base}/leaves/delete", json={"leaves": [2, 4]})
    assert r_batch.status_code == 200
    assert r_batch.json()["deleted"] == [2, 4]
    rem = r_batch.json()["item"]["leaves"]
    assert [l["leaf_number"] for l in rem] == [0, 1, 2, 3, 4]
    assert [l["side"] for l in rem] == ["left", "right", "left", "left", "right"]

    # Finish & package succeed cleanly after single-side and batch deletions
    assert client.post(f"{base}/finish").status_code == 200
    pkg = client.post(f"{base}/package")
    assert pkg.status_code == 200
    assert pkg.json()["zip_files"] == 6  # 5 jp2 + scandata.json


def test_process_leaf_skew_crop_straighten_and_reset(tmp_path):
    import io
    from PIL import Image, ImageDraw
    client = signed_in_client(tmp_path)
    base = capture_book(client, spreads=2)

    # Plant a clearly skewed bright rectangle on dark background into leaf 2 (rotated 90 in storage)
    raw_path = client.app.state.station.item_dir(ITEM["identifier"]) / "capture" / "0002.jpg"
    im = Image.new("RGB", (600, 900), (10, 10, 10))
    d = ImageDraw.Draw(im)
    d.rectangle([100, 120, 500, 780], fill=(240, 240, 240))
    tilted = im.rotate(3.5, fillcolor=(10, 10, 10)).rotate(90, expand=True)  # inverse of rotate_degree=90 -> upright after rotate_degree=90
    buf = io.BytesIO()
    tilted.save(buf, "JPEG", quality=95)
    raw_path.write_bytes(buf.getvalue())

    # 1. Auto straighten (deskew) detects and corrects skew & saves original backup
    res_skew = client.post(f"{base}/leaves/2/process", json={"action": "auto_deskew"})
    assert res_skew.status_code == 200
    body = res_skew.json()
    assert body["changed"] is True
    assert abs(body["angle_applied"]) > 0.5
    assert body["item"]["leaves"][2]["has_original"] is True

    # 2. Manual crop box [0.1, 0.1, 0.9, 0.9] trims upright 600x900 to ~480x720
    orig_upright = Image.open(io.BytesIO(client.get(f"{base}/leaves/2/image").content)).size
    res_crop = client.post(f"{base}/leaves/2/process", json={"action": "crop", "crop_box": [0.1, 0.1, 0.9, 0.9]})
    assert res_crop.status_code == 200 and res_crop.json()["changed"] is True
    new_upright = Image.open(io.BytesIO(client.get(f"{base}/leaves/2/image").content)).size
    assert new_upright[0] < orig_upright[0] and new_upright[1] < orig_upright[1]

    # 3. Manual skew +2.0 deg
    res_man = client.post(f"{base}/leaves/2/process", json={"action": "skew", "angle": 2.0})
    assert res_man.status_code == 200 and res_man.json()["angle_applied"] == 2.0

    # 4. Reset restores exact original dimensions and clears has_original
    res_rst = client.post(f"{base}/leaves/2/process", json={"action": "reset"})
    assert res_rst.status_code == 200 and res_rst.json()["item"]["leaves"][2]["has_original"] is False
    restored_upright = Image.open(io.BytesIO(client.get(f"{base}/leaves/2/image").content)).size
    assert restored_upright == orig_upright


def test_blur_detection_and_laser_crop(tmp_path):
    import io
    from PIL import Image, ImageDraw, ImageFilter
    client = signed_in_client(tmp_path)
    base = capture_book(client, spreads=2)

    # Crisp simulated leaves have high sharpness score and are not blurry
    item_data = client.get(base).json()
    assert all(l["blur_score"] > 60 and not l["blurry"] for l in item_data["leaves"])

    # Replace leaf 2 with a blurry image -> blurry=True + QC warning
    cap_path = client.app.state.station.item_dir(ITEM["identifier"]) / "capture" / "0002.jpg"
    im = Image.new("RGB", (600, 900), (200, 200, 200))
    ImageDraw.Draw(im).rectangle([120, 140, 480, 760], fill=(20, 20, 20))
    im = im.filter(ImageFilter.GaussianBlur(radius=14))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=95)
    cap_path.write_bytes(buf.getvalue())
    # Force recompute via skew=0.1 -> actually skew=0.2 changes pixels and updates blur_score
    client.post(f"{base}/leaves/2/process", json={"action": "skew", "angle": 0.2})
    after = client.get(base).json()
    assert after["leaves"][2]["blurry"] is True
    assert any("Blurry image on leaf 2" in w for w in after["qc"]["warnings"])

    # Laser guide API toggle & coordinates
    las = client.post("/api/station/laser", json={"enabled": True, "color": "red", "left_x": 0.12, "right_x": 0.88})
    assert las.status_code == 200
    lg = las.json()["laser_guide"]
    assert lg["enabled"] is True and lg["left_x"] == 0.12 and lg["right_x"] == 0.88

    # Projected red laser lines on upright leaf 3 -> auto_crop_laser detects and trims outside margins
    cap3 = client.app.state.station.item_dir(ITEM["identifier"]) / "capture" / "0003.jpg"
    laser_im = Image.new("RGB", (600, 900), (245, 245, 240))
    d3 = ImageDraw.Draw(laser_im)
    d3.line([(70, 0), (70, 899)], fill=(255, 0, 0), width=5)
    d3.line([(530, 0), (530, 899)], fill=(255, 0, 0), width=5)
    d3.line([(0, 60), (599, 60)], fill=(255, 0, 0), width=5)
    d3.line([(0, 840), (599, 840)], fill=(255, 0, 0), width=5)
    raw3 = laser_im.rotate(90, expand=True)  # rotate_degree=90 -> upright is 600x900
    b3 = io.BytesIO()
    raw3.save(b3, "JPEG", quality=98)
    cap3.write_bytes(b3.getvalue())

    crop_res = client.post(f"{base}/leaves/3/process", json={"action": "auto_crop_laser"})
    assert crop_res.status_code == 200, crop_res.text
    assert crop_res.json()["changed"] is True
    cropped_sz = Image.open(io.BytesIO(client.get(f"{base}/leaves/3/image").content)).size
    assert 420 <= cropped_sz[0] <= 470 and 740 <= cropped_sz[1] <= 790


def test_archival_scale_optics_exif_and_color_card_calibration(tmp_path):
    import io
    from PIL import Image
    client = signed_in_client(tmp_path)
    base = capture_book(client, spreads=1)

    # Every leaf includes upright pixel dimensions and book defaults to cm scale unit
    item = client.get(base).json()
    assert item["scale_unit"] == "cm"
    assert item["scale_ppi"] == 0
    assert item["leaves"][0]["width"] > 0 and item["leaves"][0]["height"] > 0

    # Write a JPEG with Canon M50m2 + 50mm focal length EXIF tags into leaf 0
    cap0 = client.app.state.station.item_dir(ITEM["identifier"]) / "capture" / "0000.jpg"
    im = Image.new("RGB", (6000, 4000), (240, 240, 235))
    exif = Image.Exif()
    exif[272] = "Canon EOS M50m2"
    exif[37386] = (50, 1)
    exif[41989] = 80
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=90, exif=exif)
    cap0.write_bytes(buf.getvalue())

    opt_res = client.get(f"{base}/leaves/0/optics")
    assert opt_res.status_code == 200, opt_res.text
    opt = opt_res.json()
    assert opt["exif_model"] == "Canon EOS M50m2"
    assert opt["exif_focal_length_mm"] == 50.0
    assert opt["exif_sensor_width_mm"] == 22.3 or abs(opt["exif_sensor_width_mm"] - 22.5) <= 0.3
    assert opt["estimated"]["ppi"] > 400  # 6000px across ~290mm FOV at 700mm distance

    # Measure & calibrate from camera optics, saving optics to left camera & updating book PPI
    cam_cal = client.post(f"{base}/calibrate-scale", json={
        "mode": "camera",
        "role": "left",
        "leaf_number": 0,
        "sensor_width_mm": 22.3,
        "focal_length_mm": 50.0,
        "working_distance_mm": 800.0,
        "save_to_camera": True,
        "apply_to_book_ppi": True,
    })
    assert cam_cal.status_code == 200, cam_cal.text
    cbody = cam_cal.json()
    assert cbody["item"]["scale_source"] == "camera"
    expected_fov = 22.3 * ((800.0 - 50.0) / 50.0)  # 334.5 mm
    expected_ppi = round((6000 / expected_fov) * 25.4, 2)
    assert abs(cbody["item"]["scale_ppi"] - expected_ppi) < 0.2
    assert cbody["item"]["ppi"] == round(expected_ppi)
    assert client.get("/api/station").json()["settings"]["cameras"]["left"]["working_distance_mm"] == 800.0

    # Calibrate from 2-point Color Card reference (e.g. 279.4 mm card spanning 2200 px)
    ref_cal = client.post(f"{base}/calibrate-scale", json={
        "mode": "reference",
        "pixel_distance": 2200,
        "real_mm": 279.4,
    })
    assert ref_cal.status_code == 200
    assert ref_cal.json()["item"]["scale_source"] == "card"
    assert abs(ref_cal.json()["item"]["scale_ppi"] - 200.0) < 0.1

    # Switch unit to inches, manual adjust, then reset
    u_res = client.post(f"{base}/calibrate-scale", json={"mode": "unit", "scale_unit": "in"})
    assert u_res.status_code == 200 and u_res.json()["item"]["scale_unit"] == "in"
    m_res = client.post(f"{base}/calibrate-scale", json={"mode": "manual", "scale_ppi": 355.5})
    assert m_res.status_code == 200 and m_res.json()["item"]["scale_ppi"] == 355.5
    r_res = client.post(f"{base}/calibrate-scale", json={"mode": "reset"})
    assert r_res.status_code == 200 and r_res.json()["item"]["scale_ppi"] == 0.0


def test_auto_crop_trims_unwanted_dark_edges_and_suggest_crop(tmp_path):
    import io
    from PIL import Image, ImageDraw
    client = signed_in_client(tmp_path)
    base = capture_book(client, spreads=2)

    # Plant an asymmetric cream page inside a dark felt cradle border + stray bright speck on border
    cap2 = client.app.state.station.item_dir(ITEM["identifier"]) / "capture" / "0002.jpg"
    im = Image.new("RGB", (600, 900), (35, 28, 30))
    d = ImageDraw.Draw(im)
    d.rectangle([75, 45, 560, 865], fill=(242, 236, 220))  # asymmetric margins: 75 left, 40 right, 45 top, 35 bottom
    d.rectangle([8, 8, 13, 13], fill=(250, 250, 250))  # stray glare speck on dark border
    raw = im.rotate(-90, expand=True)  # rotate_degree=-90 -> upright is 600x900
    buf = io.BytesIO()
    raw.save(buf, "JPEG", quality=95)
    cap2.write_bytes(buf.getvalue())

    sug = client.get(f"{base}/leaves/2/suggest-crop")
    assert sug.status_code == 200
    sbody = sug.json()
    assert sbody["detected"] is True
    x0, y0, x1, y1 = sbody["crop_box"]
    assert 0.11 <= x0 <= 0.15 and 0.04 <= y0 <= 0.08
    assert 0.90 <= x1 <= 0.95 and 0.94 <= y1 <= 0.98

    res = client.post(f"{base}/leaves/2/process", json={"action": "auto_crop"})
    assert res.status_code == 200
    assert res.json()["changed"] is True
    cropped = Image.open(io.BytesIO(client.get(f"{base}/leaves/2/image").content))
    cw, ch = cropped.size
    assert 470 <= cw <= 495 and 800 <= ch <= 830
    # Verify outer edges of cropped page are paper (bright), not dark border felt
    assert cropped.getpixel((5, ch // 2))[0] > 180
    assert cropped.getpixel((cw - 6, ch // 2))[0] > 180


def test_on_the_fly_crop_preserves_raw_and_automated_qa_notes(tmp_path):
    import io
    from PIL import Image
    client = signed_in_client(tmp_path)

    # Enable on-the-fly crop & deskew via operator pipeline toggle
    tog = client.post("/api/station/capture-pipeline", json={
        "auto_crop_on_capture": True,
        "auto_deskew_on_capture": True,
        "auto_qa": True,
    })
    assert tog.status_code == 200
    assert tog.json()["auto_crop_on_capture"] is True

    base = capture_book(client, spreads=2)
    item = client.get(base).json()

    # Leaf 0 (Color Card) is kept uncropped; leaves 1..3 are auto-cropped on the fly while raw/ stays full size
    leaf0, leaf2 = item["leaves"][0], item["leaves"][2]
    assert leaf0["has_raw"] is True
    assert leaf2["has_raw"] is True and leaf2["has_original"] is True
    assert leaf2["raw_width"] > leaf2["width"] and leaf2["raw_height"] > leaf2["height"]
    assert leaf2["raw_bytes"] > 0 and leaf2["cap_bytes"] > 0
    assert client.get("/api/config").json()["jp2_ratio"] > 0
    raw2 = Image.open(io.BytesIO(client.get(f"{base}/leaves/2/raw").content))
    proc2 = Image.open(io.BytesIO(client.get(f"{base}/leaves/2/image").content))
    assert raw2.size[0] > proc2.size[0] and raw2.size[1] > proc2.size[1]
    assert any(n["code"] == "auto_processed" and n["source"] == "system" and "cropped" in n["note"]
               for n in leaf2["qa_notes"])
    # Cropped spread must NOT trigger camera resolution mismatch warnings
    assert not any("camera image sizes differ" in w for w in item["qc"]["warnings"])

    # Add & dismiss operator QA note on leaf 2
    added = client.post(f"{base}/leaves/2/qa-notes", json={"note": "Crease in bottom margin", "severity": "warn"})
    assert added.status_code == 200
    assert any(n["note"] == "Crease in bottom margin" and n["source"] == "operator"
               for n in added.json()["leaves"][2]["qa_notes"])
    assert any("Crease in bottom margin" in w for w in added.json()["qc"]["warnings"])

    cleared = client.delete(f"{base}/leaves/2/qa-notes?code=manual")
    assert cleared.status_code == 200
    assert not any(n["code"] == "manual" for n in cleared.json()["leaves"][2]["qa_notes"])

    # Package + local push preserves BOTH processed preimage.zip AND raw/ folder under scribe_books
    assert client.post(f"{base}/finish").status_code == 200
    assert client.post(f"{base}/package").status_code == 200
    pushed = client.post(f"{base}/push")
    assert pushed.status_code == 200
    staged_dir = tmp_path / "scribe_books" / ITEM["identifier"]
    assert (staged_dir / f"{ITEM['identifier']}_jp2.zip").exists()
    assert (staged_dir / f"{ITEM['identifier']}_orig_jp2.tar").exists()
    assert (staged_dir / "raw" / "0002.jpg").exists()


def test_pwa_manifest_service_worker_and_desktop_launcher(tmp_path):
    from openscribe.__main__ import create_desktop_shortcut
    client = signed_in_client(tmp_path)

    man = client.get("/manifest.webmanifest")
    assert man.status_code == 200
    assert man.json()["display"] == "standalone"
    assert any(ic["sizes"] == "512x512" for ic in man.json()["icons"])

    sw = client.get("/sw.js")
    assert sw.status_code == 200 and sw.headers.get("service-worker-allowed") == "/"
    assert client.get("/assets/sok-logo-192.png").status_code == 200
    assert client.get("/assets/sok-logo-512.png").status_code == 200

    html = client.get("/").text
    assert 'rel="manifest"' in html and "thumbUrl" not in html

    mac_app = create_desktop_shortcut(tmp_path / "mac", platform_name="darwin")
    assert (mac_app / "Contents" / "Info.plist").exists()
    assert (mac_app / "Contents" / "MacOS" / "OpenScribe").exists()
    linux_desktop = create_desktop_shortcut(tmp_path / "linux", platform_name="linux")
    assert linux_desktop.exists() and "openscribe app" in linux_desktop.read_text()


def test_scanning_modes_book_folio_and_combined(tmp_path):
    client = signed_in_client(tmp_path)

    # 1. Book only (2 cameras): shoot spread works, insert is blocked
    assert client.put("/api/station", json={"scan_mode": "book"}).status_code == 200
    assert client.get("/api/config").json()["active_roles"] == ["left", "right"]
    assert client.post("/api/items", json={"identifier": "sok.mode.book", "title": "Book Only"}).status_code == 201
    assert client.post("/api/items/sok.mode.book/shoot").status_code == 200
    assert client.post("/api/items/sok.mode.book/shoot-insert").status_code == 409

    # 2. Folio alone (1 camera): shoot spread is blocked, single-camera folio shots work from leaf 0 + finish/package
    assert client.post("/api/items", json={"identifier": "sok.mode.folio", "title": "Folio Only", "scan_mode": "folio"}).status_code == 201
    fbase = "/api/items/sok.mode.folio"
    assert client.post(f"{fbase}/shoot").status_code == 409
    r0 = client.post(f"{fbase}/shoot-insert")
    assert r0.status_code == 200 and r0.json()["page_type"] == "Color Card" and r0.json()["side"] == "insert"
    r1 = client.post(f"{fbase}/shoot-insert")
    assert r1.status_code == 200 and r1.json()["page_type"] == "Normal"
    r2 = client.post(f"{fbase}/shoot-insert")
    assert r2.status_code == 200
    assert client.post(f"{fbase}/finish").status_code == 200
    assert client.post(f"{fbase}/package").status_code == 200
    assert client.get(fbase).json()["leaves"][-1]["page_type"] == "Color Card"

    # 3. Book + Folio (2 + 1 cameras)
    assert client.post("/api/station/capture-pipeline", json={"scan_mode": "book_folio"}).status_code == 200
    assert client.post("/api/items", json={"identifier": "sok.mode.both", "title": "Both"}).status_code == 201
    assert client.post("/api/items/sok.mode.both/shoot").status_code == 200
    assert client.post("/api/items/sok.mode.both/shoot-insert").status_code == 200

    # Folio mode on station ignores Left vs Right backend difference
    st = client.get("/api/station").json()["settings"]
    st["scan_mode"] = "folio"
    st["cameras"]["right"] = {"backend": "v4l2", "port": "0", "rotation": 90, "ptp_ip": False, "http_auth": None}
    assert client.put("/api/station", json=st).status_code == 200
    assert client.get("/api/config").json()["camera_parity"]["ok"] is True


def test_detect_and_document_book_physical_size(tmp_path):
    import io, json, zipfile
    from xml.etree import ElementTree as ET
    from PIL import Image, ImageDraw

    client = signed_in_client(tmp_path)
    base = capture_book(client, spreads=2)

    # Plant an upright A5-proportioned page (1480 x 2100 px) inside a dark felt cradle on leaves 2 and 3
    # At 254 PPI (10 px/mm), 1480 x 2100 px == exact 148.0 x 210.0 mm (14.8 x 21.0 cm, A5)
    for ln in (2, 3):
        cap = client.app.state.station.item_dir(ITEM["identifier"]) / "capture" / f"{ln:04d}.jpg"
        im = Image.new("RGB", (1800, 2400), (32, 28, 30))
        ImageDraw.Draw(im).rectangle([160, 150, 1640, 2250], fill=(242, 236, 222))
        rot_back = 90 if ln == 2 else -90  # invert -90 / +90 camera orientation -> upright 1800x2400
        raw = im.rotate(rot_back, expand=True)
        buf = io.BytesIO()
        raw.save(buf, "JPEG", quality=92)
        cap.write_bytes(buf.getvalue())

    # Calibrate scale to 254 PPI (10.0 px/mm) -> auto-detects book physical dimensions
    cal = client.post(f"{base}/calibrate-scale", json={"mode": "manual", "scale_ppi": 254.0})
    assert cal.status_code == 200, cal.text
    bsize = cal.json()["item"]["book_size"]
    assert bsize is not None
    assert 144.0 <= bsize["width_mm"] <= 152.0 and 206.0 <= bsize["height_mm"] <= 214.0
    assert bsize["format"] == "A5"

    # Explicit /detect-size also works and manual override persists
    assert client.post(f"{base}/detect-size", json={}).status_code == 200
    assert client.post(f"{base}/finish").status_code == 200
    assert client.post(f"{base}/package").status_code == 200

    pkg = client.app.state.station.item_dir(ITEM["identifier"]) / "package"
    with zipfile.ZipFile(pkg / f"{ITEM['identifier']}_jp2.zip") as zf:
        sc = json.loads(zf.read("scandata.json"))
    assert sc["bookData"]["calibratedPpi"] == 254.0
    assert sc["bookData"]["bookFormat"] == "A5"
    assert "A5" in sc["bookData"]["bookSize"]
    assert 144.0 <= sc["bookData"]["bookWidthMm"] <= 152.0
    assert 206.0 <= sc["bookData"]["bookHeightMm"] <= 214.0

    meta = ET.parse(pkg / f"{ITEM['identifier']}_meta.xml").getroot()
    assert meta.findtext("book_format") == "A5"
    assert "A5" in (meta.findtext("book_size") or "")
    assert meta.findtext("dimensions") is not None and "cm" in meta.findtext("dimensions")
    assert meta.findtext("dimensions_in") is not None and "in" in meta.findtext("dimensions_in")
    assert meta.findtext("dimensions_mm") is not None and "mm" in meta.findtext("dimensions_mm")


def test_calibrate_scale_from_known_inch_book_size(tmp_path):
    client = signed_in_client(tmp_path)
    assert client.post("/api/station/capture-pipeline", json={"auto_crop_on_capture": True}).status_code == 200
    base = capture_book(client, spreads=2)

    # Known 5.5 x 8.5 inch book size calibrates scale PPI & saves exact inches/cm/mm dimensions
    res = client.post(f"{base}/calibrate-scale", json={
        "mode": "book_size",
        "width": 5.5,
        "height": 8.5,
        "size_unit": "in",
        "leaf_number": 2,
    })
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["measurement"]["ppi"] > 0
    bsize = body["item"]["book_size"]
    assert bsize["width_in"] == 5.5 and bsize["height_in"] == 8.5
    assert 139.0 <= bsize["width_mm"] <= 140.0 and 215.0 <= bsize["height_mm"] <= 216.5
    assert "Half-Letter" in bsize["format"]

    # Also test reference calibration in inches
    ref_in = client.post(f"{base}/calibrate-scale", json={
        "mode": "reference",
        "pixel_distance": 1650,
        "real_length": 5.5,
        "length_unit": "in",
    })
    assert ref_in.status_code == 200
    assert ref_in.json()["measurement"]["ppi"] == 300.0


def test_book_camera_and_insert_orientation_calibration(tmp_path):
    client = signed_in_client(tmp_path)
    base = capture_book(client, spreads=1)  # shoots leaf 0 (left) and leaf 1 (right)
    ins0 = client.post(f"{base}/shoot-insert")
    assert ins0.status_code == 200 and ins0.json()["rotate_degree"] == 90

    # Calibrate book camera orientations (including separate insert orientation) & apply to existing leaves
    cal = client.post(f"{base}/calibrate-scale", json={
        "mode": "orientation",
        "rot_left": 180,
        "rot_right": 0,
        "rot_insert": -90,
        "apply_to_existing": True,
    })
    assert cal.status_code == 200, cal.text
    b = cal.json()["item"]
    assert b["effective_rotations"] == {"left": 180, "right": 0, "insert": -90}
    assert [l["rotate_degree"] for l in b["leaves"]] == [180, 0, -90]

    # Newly shot spreads & inserts automatically stick to this book's calibrated orientations
    spread2 = client.post(f"{base}/shoot")
    assert spread2.status_code == 200
    assert [l["rotate_degree"] for l in spread2.json()] == [180, 0]

    ins1 = client.post(f"{base}/shoot-insert")
    assert ins1.status_code == 200 and ins1.json()["rotate_degree"] == -90

    # Station defaults remain untouched unless save_to_camera=True
    st_cams = client.get("/api/station").json()["settings"]["cameras"]
    assert st_cams["left"]["rotation"] == -90 and st_cams["right"]["rotation"] == 90 and st_cams["insert"]["rotation"] == 90


def test_output_inspection_and_downloads(tmp_path):
    client = signed_in_client(tmp_path)
    base = capture_book(client, spreads=2)

    # Before packaging: live preview works for meta.xml and scandata.json
    pre = client.get(f"{base}/output")
    assert pre.status_code == 200
    pb = pre.json()
    assert pb["packaged"] is False and pb["meta_is_preview"] is True and pb["scandata_is_preview"] is True
    assert "<identifier>" in pb["meta_xml"]
    assert len(pb["scandata"]["pageData"]) == 4
    assert client.get(f"{base}/output/download/zip").status_code == 404
    assert client.get(f"{base}/output/download/meta").status_code == 200

    # After packaging: real preimage.zip, meta.xml, scandata.json, and checksums.json are downloadable & inspected
    assert client.post(f"{base}/finish").status_code == 200
    assert client.post(f"{base}/package").status_code == 200
    post = client.get(f"{base}/output").json()
    assert post["packaged"] is True and post["meta_is_preview"] is False and post["scandata_is_preview"] is False
    assert {f["kind"] for f in post["files"]} == {"zip", "orig_jp2_tar", "meta", "checksums"}
    assert len(post["zip_members"]) == 5  # 4 jp2 + scandata.json
    assert client.get(f"{base}/output/download/zip").status_code == 200
    assert client.get(f"{base}/output/download/orig_jp2_tar").status_code == 200
    assert client.get(f"{base}/output/download/checksums").status_code == 200
    assert client.get(f"{base}/output/download/scandata").status_code == 200


def test_station_calibration_startup_and_mode_switch(tmp_path):
    client = signed_in_client(tmp_path)

    # 1. Calibrate Book rig once at startup (before opening any book)
    r_book = client.post("/api/station/calibrate", json={
        "scan_mode": "book",
        "mode": "manual",
        "rot_left": 180,
        "rot_right": 0,
        "rot_insert": -90,
        "scale_ppi": 410,
        "scale_unit": "in",
    })
    assert r_book.status_code == 200, r_book.text
    cal = r_book.json()["calibration"]
    assert cal["book"]["rot_left"] == 180 and cal["book"]["rot_right"] == 0 and cal["book"]["scale_ppi"] == 410

    cfg = client.get("/api/config").json()
    assert cfg["calibration"]["book"]["scale_unit"] == "in"

    # 2. New Book created in book_folio mode inherits the calibrated Book baseline
    b1 = client.post("/api/items", json={
        "identifier": "startup-cal-book",
        "title": "Startup Calibrated Book",
        "scan_mode": "book_folio",
    })
    assert b1.status_code == 201, b1.text
    item1 = b1.json()
    assert item1["rot_left"] == 180 and item1["rot_right"] == 0 and item1["rot_insert"] == -90
    assert client.get("/api/items/startup-cal-book").json()["effective_rotations"] == {"left": 180, "right": 0, "insert": -90}
    assert item1["scale_ppi"] == 410 and item1["scale_unit"] == "in"

    # 3. Switch / calibrate Folio rig independently without disturbing Book calibration
    r_folio = client.post("/api/station/calibrate", json={
        "scan_mode": "folio",
        "mode": "manual",
        "rot_insert": 180,
        "scale_ppi": 300,
        "scale_unit": "cm",
    })
    assert r_folio.status_code == 200, r_folio.text
    cal2 = r_folio.json()["calibration"]
    assert cal2["folio"]["rot_insert"] == 180 and cal2["folio"]["scale_ppi"] == 300
    assert cal2["book"]["rot_left"] == 180 and cal2["book"]["scale_ppi"] == 410

    b2 = client.post("/api/items", json={
        "identifier": "startup-cal-folio",
        "title": "Startup Calibrated Folio",
        "scan_mode": "folio",
    })
    assert b2.status_code == 201, b2.text
    item2 = b2.json()
    assert client.get("/api/items/startup-cal-folio").json()["effective_rotations"]["insert"] == 180
    assert item2["scale_ppi"] == 300 and item2["scale_unit"] == "cm"

    # 4. Book calibration with save_to_station=True persists back into station profile
    r_save = client.post("/api/items/startup-cal-book/calibrate-scale", json={
        "mode": "manual",
        "scale_ppi": 425,
        "scale_unit": "cm",
        "rot_left": 90,
        "rot_right": -90,
        "rot_insert": 0,
        "save_to_station": True,
    })
    assert r_save.status_code == 200, r_save.text
    assert r_save.json()["calibration"]["book"]["scale_ppi"] == 425
    assert r_save.json()["calibration"]["book"]["rot_left"] == 90

    # 5. Resetting Folio calibration removes only folio profile
    r_rst = client.post("/api/station/calibrate", json={"scan_mode": "folio", "mode": "reset"})
    assert r_rst.status_code == 200
    assert "folio" not in r_rst.json()["calibration"]
    assert "book" in r_rst.json()["calibration"]


def test_color_card_left_start_cover_right_and_image_verification(tmp_path):
    import io
    from PIL import Image, ImageDraw
    from openscribe.cameras.base import Camera, Shot
    from openscribe.cameras.simulated import SimulatedCamera

    # 1. Book start always puts Color Card on Left and Cover on Right, even if auto_assert_first=False
    client = signed_in_client(tmp_path, auto_assert_first=False)
    assert client.post("/api/items", json={"identifier": "cc-order-book", "title": "Order Test"}).status_code == 201
    base = "/api/items/cc-order-book"
    sp0 = client.post(f"{base}/shoot").json()
    assert [(l["leaf_number"], l["side"], l["page_type"]) for l in sp0] == [
        (0, "left", "Color Card"),
        (1, "right", "Cover"),
    ]
    assert not any(n.get("code") == "missing_color_card" for n in sp0[0]["qa_notes"])

    # 2. Switching Cover (right leaf 1) to Color Card is flagged as missing_color_card & blocks finish
    patched = client.patch(f"{base}/leaves/1", json={"page_type": "Color Card"}).json()
    assert any(n.get("code") == "missing_color_card" for n in patched["qa_notes"])
    assert client.post(f"{base}/shoot").status_code == 200  # second spread
    bad_finish = client.post(f"{base}/finish")
    assert bad_finish.status_code == 409 and "Cover" in bad_finish.json()["detail"]

    # Restore Leaf 1 back to Cover -> missing_color_card clears and finish passes
    restored = client.patch(f"{base}/leaves/1", json={"page_type": "Cover"}).json()
    assert not any(n.get("code") == "missing_color_card" for n in restored["qa_notes"])
    assert client.post(f"{base}/finish").status_code == 200

    # 3. Single-side deletion of Left Leaf 0 makes Leaf 0 a Right-side leaf -> qc blocks finish
    assert client.post(f"{base}/reopen").status_code == 200
    assert client.delete(f"{base}/leaves/0?spread=false").status_code == 200
    err_side = client.post(f"{base}/finish")
    assert err_side.status_code == 409 and "left side" in err_side.json()["detail"].lower()

    # 4. Real-camera Color Card shot without actual multi-patch Color Card blocks finish until fixed
    class FakeRealCam(Camera):
        def __init__(self, role: str, send_card: bool = False):
            super().__init__(role)
            self.send_card = send_card

        def status(self):
            return {"role": self.role, "model": "Canon EOS", "port": "usb:001", "ok": True, "detail": ""}

        def capture(self, scene=None):
            if self.send_card:
                return SimulatedCamera(self.role).capture("color_card")
            im = Image.new("RGB", (900, 600), (235, 228, 208))
            d = ImageDraw.Draw(im)
            d.rectangle((80, 60, 820, 540), outline=(40, 40, 40), width=4)
            d.text((120, 120), "Printed cover page only", fill=(30, 30, 30))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=92)
            return Shot(self.role, buf.getvalue(), 0.02, "IMG_0001.JPG")

    svc = client.app.state.station
    svc.rig.cameras["left"] = FakeRealCam("left", send_card=False)
    svc.rig.cameras["right"] = SimulatedCamera("right")
    assert client.post("/api/items", json={"identifier": "cc-real-book", "title": "Real Cam Test"}).status_code == 201
    rbase = "/api/items/cc-real-book"
    rsp0 = client.post(f"{rbase}/shoot").json()
    assert any(n.get("code") == "missing_color_card" for n in rsp0[0]["qa_notes"])
    assert client.post(f"{rbase}/shoot").status_code == 200
    blocked = client.post(f"{rbase}/finish")
    assert blocked.status_code == 409 and "Color Card" in blocked.json()["detail"]

    # Place real Color Card and retake Leaf 0 -> clears error and finish succeeds
    svc.rig.cameras["left"] = FakeRealCam("left", send_card=True)
    ret = client.post(f"{rbase}/leaves/0/retake").json()
    assert not any(n.get("code") == "missing_color_card" for n in ret["qa_notes"])
    assert client.post(f"{rbase}/finish").status_code == 200


def test_self_qa_lighting_overexposure_and_lamp_imbalance(tmp_path):
    import io, numpy as np
    from PIL import Image
    from openscribe.cameras.base import Camera, Shot
    from openscribe.cameras.simulated import SimulatedCamera

    class StaticCam(Camera):
        def __init__(self, role: str, img_bytes: bytes):
            super().__init__(role)
            self._bytes = img_bytes

        def status(self):
            return {"role": self.role, "model": "StaticCam", "port": self.role, "ok": True, "detail": ""}

        def capture(self, scene=None):
            return Shot(self.role, self._bytes, 0.01, f"{self.role.upper()}_01.JPG")

    def encode_rgb(arr):
        buf = io.BytesIO()
        Image.fromarray(arr.astype(np.uint8), "RGB").save(buf, "JPEG", quality=92)
        return buf.getvalue()

    client = signed_in_client(tmp_path)
    assert client.post("/api/items", json={"identifier": "lighting-qa-book", "title": "Lighting QA"}).status_code == 201
    base = "/api/items/lighting-qa-book"
    assert client.post(f"{base}/shoot").status_code == 200  # valid Color Card + Cover start

    # Left: unevenly lit + dark blurry gradient (70 on left half, 200 on right half)
    grad = np.full((600, 800, 3), 70, dtype=np.uint8)
    grad[:, 400:, :] = 200
    # Right: heavily overexposed highlights (>35% >= 250) + brighter than Left
    bright = np.full((600, 800, 3), 255, dtype=np.uint8)
    bright[100:400, 100:400, :] = 120

    svc = client.app.state.station
    svc.rig.cameras["left"] = StaticCam("left", encode_rgb(grad))
    svc.rig.cameras["right"] = StaticCam("right", encode_rgb(bright))
    sp1 = client.post(f"{base}/shoot").json()
    l_codes = {n["code"] for n in sp1[0]["qa_notes"]}
    r_codes = {n["code"] for n in sp1[1]["qa_notes"]}
    all_codes = l_codes | r_codes
    assert "blurry" in all_codes
    assert "uneven_lighting" in all_codes
    assert "overexposed" in r_codes
    assert "lamp_imbalance" in all_codes

    # Test specular glare hotspot on a medium-toned page (1 quadrant blown >=252)
    glare = np.full((600, 800, 3), 130, dtype=np.uint8)
    glare[60:280, 60:380, :] = 255
    glare[400:500, 400:650, :] = 90
    svc.rig.cameras["left"] = StaticCam("left", encode_rgb(glare))
    svc.rig.cameras["right"] = SimulatedCamera("right")
    sp2 = client.post(f"{base}/shoot").json()
    assert any(n["code"] == "glare_hotspot" for n in sp2[0]["qa_notes"])


def test_on_station_ocr_and_searchable_pdf_generation(tmp_path):
    import io, shutil, gzip, pymupdf
    from PIL import Image, ImageDraw, ImageFont
    from openscribe.cameras.base import Camera, Shot
    from openscribe.cameras.simulated import SimulatedCamera

    if not shutil.which("tesseract"):
        return

    def text_page_jpeg(text: str) -> bytes:
        im = Image.new("RGB", (1200, 1600), (245, 242, 232))
        d = ImageDraw.Draw(im)
        font = ImageFont.load_default(size=48)
        d.text((120, 300), text, fill=(20, 20, 20), font=font)
        # Rotate CCW so OpenScribe's default +90/-90 displays it upright
        buf = io.BytesIO()
        im.rotate(-90, expand=True).save(buf, "JPEG", quality=92)
        return buf.getvalue()

    class ReaderCam(Camera):
        def __init__(self, role: str, txt: str):
            super().__init__(role)
            self.txt = txt

        def status(self):
            return {"role": self.role, "model": "ReaderCam", "port": self.role, "ok": True, "detail": ""}

        def capture(self, scene=None):
            if scene == "color_card":
                return SimulatedCamera(self.role).capture("color_card")
            return Shot(self.role, text_page_jpeg(self.txt), 0.01, "IMG_TXT.JPG")

    client = signed_in_client(tmp_path, generate_pdf_ocr=True, background_ocr=False, ocr_language="eng")
    assert client.post("/api/items", json={"identifier": "ocr-pdf-book", "title": "Searchable OCR Book"}).status_code == 201
    base = "/api/items/ocr-pdf-book"
    svc = client.app.state.station
    svc.rig.cameras["left"] = ReaderCam("left", "OpenScribe Left")
    svc.rig.cameras["right"] = ReaderCam("right", "Archival Heritage")
    # Force 0 deg rotation so text_page_jpeg doesn't need inverse match; simpler: override rotation cleanly
    assert client.post(f"{base}/shoot").status_code == 200
    # Adjust page text shot with explicit 90 deg right upright rotation
    svc.store.set_book_rotations(svc._item("ocr-pdf-book")["id"], rot_left=0, rot_right=0, rot_insert=0)
    # Re-bake upright unrotated text pages
    im_raw = Image.new("RGB", (1200, 1600), (245, 242, 232))
    d = ImageDraw.Draw(im_raw)
    d.text((120, 300), "ServantsOfKnowledge", fill=(20, 20, 20), font=ImageFont.load_default(size=48))
    b = io.BytesIO()
    im_raw.save(b, "JPEG", quality=92)
    raw_bytes = b.getvalue()
    svc.rig.cameras["left"] = type(svc.rig.cameras["left"])("left", "Servants")
    svc.rig.cameras["left"].capture = lambda scene=None: (
        SimulatedCamera("left").capture("color_card") if scene == "color_card"
        else Shot("left", raw_bytes, 0.01, "IMG_OCR_L.JPG")
    )
    svc.rig.cameras["right"].capture = lambda scene=None: Shot("right", raw_bytes, 0.01, "IMG_OCR_R.JPG")
    assert client.post(f"{base}/shoot").status_code == 200  # Spread 1: leaves 2, 3 (body)
    # Spread 2: closing spread (leaf 4 Back Cover, leaf 5 Color Card auto-asserted on finish)
    svc.rig.cameras["right"].capture = lambda scene=None: (
        SimulatedCamera("right").capture("color_card") if scene == "color_card"
        else Shot("right", raw_bytes, 0.01, "IMG_CLOSE_R.JPG")
    )
    assert client.post(f"{base}/shoot").status_code == 200

    assert client.post(f"{base}/finish").status_code == 200
    pkg = client.post(f"{base}/package")
    assert pkg.status_code == 200, pkg.text
    assert pkg.json()["zip_files"] == 7  # all 6 JP2s (including start & end Color Cards) + scandata.json
    assert pkg.json()["ocr_pdf"]["pages"] == 4  # opening (L0) & closing (L5) Color Cards excluded from PDF
    assert pkg.json()["ocr_pdf"]["excluded_color_cards"] == 2
    assert pkg.json()["ocr_pdf"]["identifier_qr"] == {
        "enabled": True,
        "payload": "ocr-pdf-book",
        "page_number_1based": 2,  # PDF pages = [L1 Cover, L2, L3, L4]; index 1 (PDF page 2 / Leaf 2) is 1st page of Spread 2
        "leaf_number": 2,
    }

    # Check page_count starts at 0 for Color Card only, 1+ starting from Cover
    assert client.get(base).json()["page_count"] == 4
    assert client.post("/api/items", json={"identifier": "page-count-zero-test", "title": "Zero Test"}).status_code == 201
    zbase = "/api/items/page-count-zero-test"
    client.post(f"{zbase}/shoot")
    zitem = client.get(zbase).json()
    assert zitem["leaf_count"] == 2 and zitem["page_count"] == 1  # L0=Color Card (0), L1=Cover (1)
    client.patch(f"{zbase}/leaves/1", json={"page_type": "Color Card"})
    assert client.get(zbase).json()["page_count"] == 0  # only Color Cards -> 0 actual book pages

    out = client.get(f"{base}/output").json()
    kinds = {f["kind"] for f in out["files"]}
    assert {"zip", "meta", "checksums", "pdf", "hocr", "hocr_gz", "txt"} <= kinds
    assert "ServantsOfKnowledge" in out["djvu_txt_preview"]

    pdf_res = client.get(f"{base}/output/download/pdf")
    assert pdf_res.status_code == 200 and pdf_res.headers["content-type"] == "application/pdf"
    doc = pymupdf.open(stream=pdf_res.content, filetype="pdf")
    assert len(doc) == 4
    extracted = "\n".join(pg.get_text() for pg in doc)
    assert "ServantsOfKnowledge" in extracted
    # 1st page of Spread 2 (PDF index 1 -> Leaf 2) contains identifier text + transparent PNG QR (no opaque background box)
    assert "ocr-pdf-book" in doc[1].get_text()
    assert len(doc[1].get_images()) >= 2  # scanned page image + identifier QR PNG
    assert doc[1].get_drawings() == []   # no opaque rectangular background card behind QR
    assert "ocr-pdf-book" not in doc[0].get_text()  # Cover page (PDF page 1) itself stays untouched
    assert "ocr-pdf-book" not in doc[2].get_text()  # 2nd page of Spread 2 (Leaf 3) stays untouched

    # Verify custom QR URL prefix provision and disabled flag cleanly
    assert client.put("/api/station", json={"pdf_qr_url_prefix": "ftp://bad"}).status_code == 422
    assert client.put("/api/station", json={"pdf_qr_url_prefix": "https://archive.org/details/"}).status_code == 200
    qr_pref = client.post(f"{base}/ocr-pdf").json()
    assert qr_pref["identifier_qr"]["payload"] == "https://archive.org/details/ocr-pdf-book"
    assert client.put("/api/station", json={"pdf_identifier_qr": False}).status_code == 200
    qr_off = client.post(f"{base}/ocr-pdf").json()
    assert qr_off["identifier_qr"]["enabled"] is False
    doc_off = pymupdf.open(stream=client.get(f"{base}/output/download/pdf").content, filetype="pdf")
    assert "ocr-pdf-book" not in doc_off[1].get_text()

    hocr_gz = client.get(f"{base}/output/download/hocr_gz")
    assert hocr_gz.status_code == 200
    assert b"ocr_page" in gzip.decompress(hocr_gz.content)


def test_insert_after_spread_and_recapture_spread(tmp_path):
    client = signed_in_client(tmp_path)
    base = capture_book(client, spreads=3)  # 0,1 | 2,3 | 4,5

    before_4_file = client.get(f"{base}").json()["leaves"][4]["camera_file"]

    # 1. Insert a new spread cleanly after Spread 1 (leaf 2/3) -> lands at 4,5 and shifts old 4,5 -> 6,7
    ins_sp = client.post(f"{base}/shoot", json={"after_leaf": 2})
    assert ins_sp.status_code == 200, ins_sp.text
    inserted = ins_sp.json()
    assert [l["leaf_number"] for l in inserted] == [4, 5]
    leaves = client.get(base).json()["leaves"]
    assert [l["leaf_number"] for l in leaves] == list(range(8))
    assert [l["orig_file_name"] for l in leaves] == [f"{n:04d}.jpg" for n in range(8)]
    assert [l["side"] for l in leaves] == ["left", "right"] * 4
    assert leaves[6]["camera_file"] == before_4_file  # old leaf 4 moved cleanly to leaf 6

    # 2. Recapture Spread 2 (leaves 2 & 3) in place without disturbing surrounding leaves
    recap = client.post(f"{base}/leaves/2/retake-spread")
    assert recap.status_code == 200, recap.text
    rec_leaves = recap.json()
    assert [l["leaf_number"] for l in rec_leaves] == [2, 3]
    assert [l["retakes"] for l in rec_leaves] == [1, 1]

    # 3. Insert an insert/folio leaf after Spread 2 (leaf 3) -> lands at 4, shifting old 4..7 -> 5..8
    ins_one = client.post(f"{base}/shoot-insert", json={"after_leaf": 3})
    assert ins_one.status_code == 200, ins_one.text
    assert ins_one.json()["leaf_number"] == 4 and ins_one.json()["side"] == "insert"
    after_ins = client.get(base).json()["leaves"]
    assert [l["leaf_number"] for l in after_ins] == list(range(9))
    assert after_ins[4]["side"] == "insert" and after_ins[5]["side"] == "left" and after_ins[8]["side"] == "right"

    # 4. Finish & package cleanly after mid-book insertions and spread recapture
    assert client.post(f"{base}/finish").status_code == 200
    pkg = client.post(f"{base}/package")
    assert pkg.status_code == 200
    assert pkg.json()["zip_files"] == 10  # 9 jp2 + scandata.json


def test_insert_page_spread_or_color_card(tmp_path):
    client = signed_in_client(tmp_path, scan_mode="book")
    base = capture_book(client, spreads=2)  # 0(L Card), 1(R Cover), 2(L), 3(R)

    # 1. Insert a single Title page on right camera after Leaf 1 -> shifts old 2,3 -> 3,4
    p_res = client.post(f"{base}/insert", json={"kind": "page", "side": "right", "page_type": "Title", "after_leaf": 1})
    assert p_res.status_code == 200, p_res.text
    p_added = p_res.json()
    assert len(p_added) == 1 and p_added[0]["leaf_number"] == 2 and p_added[0]["side"] == "right" and p_added[0]["page_type"] == "Title"
    assert len(client.get(base).json()["leaves"]) == 5

    # 2. Insert a 2-page spread after Leaf 2 -> lands at 3,4 and shifts old 3,4 -> 5,6
    s_res = client.post(f"{base}/insert", json={"kind": "spread", "after_leaf": 2})
    assert s_res.status_code == 200, s_res.text
    s_added = s_res.json()
    assert [l["leaf_number"] for l in s_added] == [3, 4] and [l["side"] for l in s_added] == ["left", "right"]
    assert len(client.get(base).json()["leaves"]) == 7

    # 3. Delete opening Color Card (leaf 0), then insert Color Card back at book start (after_leaf=-1)
    assert client.delete(f"{base}/leaves/0?spread=false").status_code == 200
    c_res = client.post(f"{base}/insert", json={"kind": "color_card", "side": "left", "after_leaf": -1})
    assert c_res.status_code == 200, c_res.text
    c_leaf = c_res.json()[0]
    assert c_leaf["leaf_number"] == 0 and c_leaf["side"] == "left" and c_leaf["page_type"] == "Color Card"
    assert not any(n.get("code") == "missing_color_card" for n in c_leaf["qa_notes"])
    assert client.post(f"{base}/finish").status_code == 200

    # 4. Folio book blocks kind="spread" (409) and allows kind="page" & kind="color_card"
    assert client.post("/api/items", json={"identifier": "ins-folio", "title": "Folio Insert", "scan_mode": "folio"}).status_code == 201
    fbase = "/api/items/ins-folio"
    assert client.post(f"{fbase}/insert", json={"kind": "color_card"}).status_code == 200
    assert client.post(f"{fbase}/insert", json={"kind": "spread"}).status_code == 409
    assert client.post(f"{fbase}/insert", json={"kind": "page", "page_type": "Normal"}).status_code == 200
    assert client.post(f"{fbase}/insert", json={"kind": "color_card"}).status_code == 200
    assert client.post(f"{fbase}/finish").status_code == 200


def test_undo_across_capture_retake_process_delete_and_edit(tmp_path):
    client = signed_in_client(tmp_path)
    base = capture_book(client, spreads=2)  # 4 leaves: 0,1 | 2,3

    assert client.get(base).json()["undo_label"] == "Shoot spread"

    # 1. Edit leaf type -> undo restores previous page_type
    assert client.patch(f"{base}/leaves/2", json={"page_type": "Title"}).status_code == 200
    assert client.get(base).json()["undo_label"] == "Edit leaf 2"
    u1 = client.post(f"{base}/undo")
    assert u1.status_code == 200 and u1.json()["item"]["leaves"][2]["page_type"] == "Normal"

    # 2. Delete spread 2 -> undo restores leaves 2 and 3 cleanly
    orig_2_cam = client.get(base).json()["leaves"][2]["camera_file"]
    assert client.delete(f"{base}/leaves/2?spread=true").status_code == 200
    assert len(client.get(base).json()["leaves"]) == 2
    u2 = client.post(f"{base}/undo")
    assert u2.status_code == 200
    restored = u2.json()["item"]["leaves"]
    assert len(restored) == 4 and restored[2]["camera_file"] == orig_2_cam

    # 3. Retake leaf 3 -> undo restores previous shot & retakes count
    prev_3_cam = restored[3]["camera_file"]
    assert client.post(f"{base}/leaves/3/retake").status_code == 200
    assert client.get(base).json()["leaves"][3]["retakes"] == 1
    u3 = client.post(f"{base}/undo")
    assert u3.status_code == 200
    assert u3.json()["item"]["leaves"][3]["retakes"] == 0 and u3.json()["item"]["leaves"][3]["camera_file"] == prev_3_cam

    # 4. Crop leaf 2 -> undo restores original pixel dimensions & clears has_original
    orig_w = u3.json()["item"]["leaves"][2]["width"]
    assert client.post(f"{base}/leaves/2/process", json={"action": "crop", "crop_box": [0.1, 0.1, 0.9, 0.9]}).status_code == 200
    assert client.get(base).json()["leaves"][2]["width"] < orig_w
    u4 = client.post(f"{base}/undo")
    assert u4.status_code == 200
    assert u4.json()["item"]["leaves"][2]["width"] == orig_w and u4.json()["item"]["leaves"][2]["has_original"] is False

    # 5. Mid-book insert -> undo shifts everything back cleanly
    assert client.post(f"{base}/insert", json={"kind": "page", "side": "right", "after_leaf": 1}).status_code == 200
    assert len(client.get(base).json()["leaves"]) == 5
    u5 = client.post(f"{base}/undo")
    assert u5.status_code == 200 and len(u5.json()["item"]["leaves"]) == 4

    # 6. Book details edit -> undo restores title
    assert client.patch(base, json={"title": "Renamed Title"}).status_code == 200
    u6 = client.post(f"{base}/undo")
    assert u6.status_code == 200 and u6.json()["item"]["title"] == ITEM["title"]

    # 7. Undo the initial 2 shoots -> returns to 0 leaves & identifier_assigned, then undo fails 404
    assert client.post(f"{base}/undo").status_code == 200
    assert client.post(f"{base}/undo").status_code == 200
    empty = client.get(base).json()
    assert empty["leaves"] == [] and empty["state"] == "identifier_assigned" and empty["undo_label"] == ""
    assert client.post(f"{base}/undo").status_code == 404


def test_title_technical_index_metadata_extract_and_confirm(tmp_path):
    client = signed_in_client(tmp_path, sim_size=(900, 600))
    cfg = client.get("/api/config").json()
    assert {"Title", "Technical", "Index"}.issubset(set(cfg["page_types"]))

    # Create book with minimal placeholder details (no author, publisher, date, or ISBN yet)
    assert client.post("/api/items", json={"identifier": "meta-book-01", "title": "Placeholder Book"}).status_code == 201
    base = "/api/items/meta-book-01"

    # Extract before any Title/Technical pages or ISBN fails 422
    assert client.post(f"{base}/extract-metadata", json={}).status_code == 422

    # Shoot opening Color Card + Cover, then insert Title, Technical, Index, and closing spread
    assert client.post(f"{base}/shoot").status_code == 200  # 0 (Color Card), 1 (Cover)
    assert client.post(f"{base}/insert", json={"kind": "page", "side": "left", "page_type": "Title"}).status_code == 200      # 2 Title
    assert client.post(f"{base}/insert", json={"kind": "page", "side": "right", "page_type": "Technical"}).status_code == 200 # 3 Technical
    assert client.post(f"{base}/insert", json={"kind": "page", "side": "left", "page_type": "Index"}).status_code == 200      # 4 Index
    assert client.post(f"{base}/shoot").status_code == 200  # 5, 6 (Normal book spread)

    # Inject a test ISBN lookup fetcher (simulating Open Library + Google Books online)
    station = client.app.state.station
    def fake_isbn_fetch(url, timeout=5.0):
        if "openlibrary.org" in url:
            return {
                "ISBN:9780140328721": {
                    "title": "The Art of Archival Digital Preservation",
                    "subtitle": "Standards Edition",
                    "authors": [{"name": "R. K. Narayan"}],
                    "publishers": [{"name": "Servants of Knowledge Press"}],
                    "publish_date": "2021",
                }
            }
        if "googleapis.com" in url:
            return {
                "items": [{
                    "volumeInfo": {
                        "title": "The Art of Archival Digital Preservation",
                        "authors": ["R. K. Narayan", "SOK Editorial"],
                        "publisher": "SOK Publications",
                        "publishedDate": "2021-06-01",
                        "language": "en",
                    }
                }]
            }
        return {}
    station._isbn_fetcher = fake_isbn_fetch

    # Run explicit OCR + external ISBN metadata extraction
    ext_res = client.post(f"{base}/extract-metadata", json={"lookup_isbn": True})
    assert ext_res.status_code == 200
    body = ext_res.json()
    sug = body["suggestion"]
    item_mid = body["item"]

    assert sug["chosen_isbn"] == "9780140328721"
    assert sug["index_leaves"] == [4]
    assert {x["page_type"] for x in sug["source_leaves"]} == {"Title", "Technical"}
    assert sug["external_sources"]["openlibrary"]["status"] == "found"
    assert sug["external_sources"]["google_books"]["status"] == "found"
    assert sug["proposals"]["isbn"]["proposed"] == "9780140328721"
    assert sug["proposals"]["date"]["proposed"] == "2021"
    assert "R. K. Narayan" in sug["proposals"]["creator"]["proposed"]
    assert "Servants of Knowledge Press" in sug["proposals"]["publisher"]["proposed"]
    assert sug["status"] == "pending"

    # Must NOT overwrite book metadata until staff explicitly confirms
    assert item_mid["title"] == "Placeholder Book"
    assert item_mid["isbn"] == ""
    assert item_mid["creator"] == ""

    # Confirm selected fields as staff
    confirm_fields = {
        "title": sug["proposals"]["title"]["proposed"],
        "creator": sug["proposals"]["creator"]["proposed"],
        "publisher": sug["proposals"]["publisher"]["proposed"],
        "date": sug["proposals"]["date"]["proposed"],
        "isbn": sug["proposals"]["isbn"]["proposed"],
        "volume": sug["proposals"].get("volume", {}).get("proposed", "1"),
    }
    conf_res = client.post(f"{base}/confirm-metadata", json={"fields": confirm_fields})
    assert conf_res.status_code == 200
    confirmed = conf_res.json()
    assert confirmed["creator"] == "R. K. Narayan"
    assert confirmed["publisher"] == "Servants of Knowledge Press"
    assert confirmed["date"] == "2021"
    assert confirmed["isbn"] == "9780140328721"
    assert confirmed["metadata_suggestion"]["status"] == "confirmed"
    assert confirmed["metadata_needs_extract"] is False

    # Finish + package includes Technical / Title / Index in scandata and confirmed fields in meta.xml
    assert client.post(f"{base}/finish").status_code == 200
    assert client.post(f"{base}/package").status_code == 200
    out = client.get(f"{base}/output").json()
    page_types = [p["pageType"] for p in out["scandata"]["pageData"].values()]
    assert "Title" in page_types and "Technical" in page_types and "Index" in page_types
    assert "<creator>R. K. Narayan</creator>" in out["meta_xml"]
    assert "<isbn>9780140328721</isbn>" in out["meta_xml"]
    assert "<publisher>Servants of Knowledge Press</publisher>" in out["meta_xml"]

    # Also test dismiss flow & offline external source resilience on a second book
    assert client.post("/api/items", json={"identifier": "meta-book-02", "title": "Offline Extract Book"}).status_code == 201
    b2 = "/api/items/meta-book-02"
    station._isbn_fetcher = lambda url, timeout=5.0: (_ for _ in ()).throw(OSError("offline"))
    assert client.post(f"{b2}/shoot").status_code == 200
    assert client.post(f"{b2}/insert", json={"kind": "page", "side": "right", "page_type": "Technical"}).status_code == 200
    ext2 = client.post(f"{b2}/extract-metadata", json={"lookup_isbn": True})
    assert ext2.status_code == 200
    s2 = ext2.json()["suggestion"]
    assert s2["chosen_isbn"] == "9780140328721"  # still extracted locally from OCR despite offline ISBN API
    assert s2["external_sources"]["openlibrary"]["status"] == "error"
    dis2 = client.post(f"{b2}/confirm-metadata", json={"dismiss": True})
    assert dis2.status_code == 200 and dis2.json()["metadata_suggestion"]["status"] == "dismissed"
    assert dis2.json()["isbn"] == ""


def test_technical_page_review_and_copyright_rights_decision(tmp_path, monkeypatch):
    import openscribe.metadata_extract as me

    client = signed_in_client(tmp_path, sim_size=(900, 600))
    cfg = client.get("/api/config").json()
    assert {"unsure", "in_copyright", "public_domain", "permission"}.issubset(set(cfg["rights_statuses"]))

    r = client.post(
        "/api/items",
        json={"identifier": "rights-book-1", "title": "Modern Archival Systems", "collection_set": "ServantsOfKnowledge"},
    )
    assert r.status_code == 201
    base = "/api/items/rights-book-1"

    # Capture spread (leaf 0 = Color Card, leaf 1 = Cover), then Title (2) + Technical (3) + spread (4, 5)
    assert client.post(f"{base}/shoot").status_code == 200
    assert client.post(f"{base}/insert", json={"kind": "page", "side": "left", "page_type": "Title"}).status_code == 200
    assert client.post(f"{base}/insert", json={"kind": "page", "side": "right", "page_type": "Technical"}).status_code == 200
    assert client.post(f"{base}/shoot").status_code == 200

    # Mock OCR on Technical/Title pages -> In-copyright cue (Copyright 2021)
    sample_ocr = (
        "Modern Archival Systems\n"
        "Copyright (c) 2021 All Rights Reserved.\n"
        "Published by Modern Press\n"
        "ISBN 978-0-14-032872-1\n"
    )
    monkeypatch.setattr(me, "ocr_leaf_text", lambda *a, **kw: {"text": sample_ocr, "engine": "tesseract"})
    client.app.state.station._isbn_fetcher = lambda url, timeout=5.0: {}

    ext = client.post(f"{base}/extract-metadata", json={"lookup_isbn": False})
    assert ext.status_code == 200
    sug = ext.json()["suggestion"]
    assert sug["rights_hint"]["suggested_status"] == "in_copyright"
    assert 3 in sug["technical_leaves"]

    # Before deciding rights, QC warns about missing publishing rights decision
    qc_pre = client.get(f"{base}/qc")
    assert qc_pre.status_code == 200
    assert any("publishing rights" in w.lower() or "copyright" in w.lower() for w in qc_pre.json()["warnings"])

    # Operator chooses "unsure" -> forces noindex + printdisabled
    c_unsure = client.post(
        f"{base}/confirm-metadata",
        json={
            "fields": {"title": "Modern Archival Systems", "date": "2021"},
            "rights_status": "unsure",
            "rights_note": "Unclear renewal status",
        },
    )
    assert c_unsure.status_code == 200
    item_u = c_unsure.json()
    assert item_u["effective_rights"]["status"] == "unsure"
    assert item_u["effective_rights"]["noindex"] is True
    assert item_u["effective_rights"]["printdisabled"] is True

    assert client.post(f"{base}/finish").status_code == 200
    assert client.post(f"{base}/package").status_code == 200
    meta_u = client.get(f"{base}/output").json()["meta_xml"]
    assert "<noindex>true</noindex>" in meta_u
    assert "<collection>printdisabled</collection>" in meta_u
    assert "<access-restricted-item>true</access-restricted-item>" in meta_u
    assert "<rights_status>unsure</rights_status>" in meta_u

    # Reopen and switch to in_copyright -> keeps noindex + printdisabled + IN_COPYRIGHT
    assert client.post(f"{base}/reopen").status_code == 200
    c_ic = client.post(
        f"{base}/confirm-metadata",
        json={"rights_status": "in_copyright"},
    )
    assert c_ic.status_code == 200
    assert c_ic.json()["effective_rights"]["noindex"] is True
    assert c_ic.json()["effective_rights"]["printdisabled"] is True
    assert client.post(f"{base}/finish").status_code == 200
    assert client.post(f"{base}/package").status_code == 200
    meta_ic = client.get(f"{base}/output").json()["meta_xml"]
    assert "<noindex>true</noindex>" in meta_ic
    assert "<collection>printdisabled</collection>" in meta_ic
    assert "<possible-copyright-status>IN_COPYRIGHT</possible-copyright-status>" in meta_ic

    # Public Domain & Permission on a printdisabled-default collection clear printdisabled & noindex
    r2 = client.post(
        "/api/items",
        json={"identifier": "rights-book-pd", "title": "Vintage Botanical Atlas", "collection_set": "ServantsOfKnowledge-Print"},
    )
    assert r2.status_code == 201
    b2 = "/api/items/rights-book-pd"
    assert client.post(f"{b2}/shoot").status_code == 200
    assert client.post(f"{b2}/insert", json={"kind": "page", "side": "left", "page_type": "Title"}).status_code == 200
    assert client.post(f"{b2}/insert", json={"kind": "page", "side": "right", "page_type": "Technical"}).status_code == 200
    assert client.post(f"{b2}/shoot").status_code == 200
    monkeypatch.setattr(me, "ocr_leaf_text", lambda *a, **kw: {"text": "Published 1898\nPublic Domain", "engine": "tesseract"})
    ext2 = client.post(f"{b2}/extract-metadata", json={"lookup_isbn": False})
    assert ext2.status_code == 200
    assert ext2.json()["suggestion"]["rights_hint"]["suggested_status"] == "public_domain"

    c_pd = client.post(f"{b2}/confirm-metadata", json={"rights_status": "public_domain"})
    assert c_pd.status_code == 200
    assert c_pd.json()["effective_rights"]["noindex"] is False
    assert c_pd.json()["effective_rights"]["printdisabled"] is False
    assert client.post(f"{b2}/finish").status_code == 200
    assert client.post(f"{b2}/package").status_code == 200
    meta_pd = client.get(f"{b2}/output").json()["meta_xml"]
    assert "<noindex>" not in meta_pd
    assert "<collection>printdisabled</collection>" not in meta_pd
    assert "<access-restricted-item>" not in meta_pd
    assert "<possible-copyright-status>NOT_IN_COPYRIGHT</possible-copyright-status>" in meta_pd

    # Verify Internet Archive license presets + invalid URL rejection + meta.xml <licenseurl> & <rights>
    assert any(p["url"] == "https://creativecommons.org/licenses/by/4.0/" for p in cfg["license_presets"])
    assert client.post(f"{b2}/reopen").status_code == 200
    assert client.patch(b2, json={"license_url": "ftp://invalid"}).status_code == 422

    c_perm = client.post(
        f"{b2}/confirm-metadata",
        json={
            "rights_status": "permission",
            "rights_note": "Written permission letter on file",
            "license_url": "https://creativecommons.org/licenses/by/4.0/",
            "rights_statement": "Digitized with publisher CC-BY 4.0 permission",
        },
    )
    assert c_perm.status_code == 200
    assert c_perm.json()["effective_rights"]["noindex"] is False
    assert c_perm.json()["effective_rights"]["printdisabled"] is False
    assert c_perm.json()["effective_rights"]["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "CC BY 4.0" in c_perm.json()["effective_rights"]["license_label"]
    assert client.post(f"{b2}/finish").status_code == 200
    assert client.post(f"{b2}/package").status_code == 200
    meta_perm = client.get(f"{b2}/output").json()["meta_xml"]
    assert "<noindex>" not in meta_perm
    assert "<collection>printdisabled</collection>" not in meta_perm
    assert "<rights_status>permission</rights_status>" in meta_perm
    assert "<licenseurl>https://creativecommons.org/licenses/by/4.0/</licenseurl>" in meta_perm
    assert "<rights>Digitized with publisher CC-BY 4.0 permission</rights>" in meta_perm


def test_alignment_hud_torn_page_scan_log_and_pagination_sequence(tmp_path):
    import io
    from PIL import Image, ImageDraw
    from openscribe.cameras.base import Camera, Shot
    from openscribe.cameras.simulated import SimulatedCamera
    from openscribe.pagination import analyze_page_sequence

    def tilted_text_jpeg(tilt_deg: float, label: str = "Page body text lines") -> bytes:
        im = Image.new("RGB", (900, 1200), (242, 238, 228))
        d = ImageDraw.Draw(im)
        for y in range(180, 980, 48):
            d.rectangle((140, y, 760, y + 14), fill=(35, 35, 35))
        d.text((150, 90), label, fill=(25, 25, 25))
        if abs(tilt_deg) > 0.01:
            im = im.rotate(tilt_deg, expand=False, fillcolor=(242, 238, 228))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=92)
        return buf.getvalue()

    class GuidedCam(Camera):
        def __init__(self, role: str):
            super().__init__(role)
            self.tilt = 0.0
            self.tag = "straight"

        def status(self):
            return {"role": self.role, "model": "GuidedCam", "port": self.role, "ok": True, "detail": ""}

        def capture(self, scene=None):
            if scene == "color_card":
                return SimulatedCamera(self.role).capture("color_card")
            return Shot(self.role, tilted_text_jpeg(self.tilt, self.tag), 0.01, f"{self.role}_{self.tag}.jpg")

    client = signed_in_client(tmp_path)
    svc = client.app.state.station
    svc.rig.cameras["left"] = GuidedCam("left")
    svc.rig.cameras["right"] = GuidedCam("right")

    assert client.post("/api/items", json={"identifier": "assist-book-1", "title": "Assist Test"}).status_code == 201
    base = "/api/items/assist-book-1"
    svc.store.set_book_rotations(svc._item("assist-book-1")["id"], rot_left=0, rot_right=0, rot_insert=0)

    # Spread 0: Color Card + Cover
    assert client.post(f"{base}/shoot").status_code == 200

    # Spread 1 (leaves 2, 3): Book placed tilted (+4.2 deg on left) -> triggers non-blocking tilt summary
    svc.rig.cameras["left"].tilt = 4.2
    svc.rig.cameras["left"].tag = "p12"
    svc.rig.cameras["right"].tilt = 0.0
    svc.rig.cameras["right"].tag = "p13"
    sp1 = client.post(f"{base}/shoot").json()
    assert abs(sp1[0]["skew_angle"]) > 2.0

    item_tilted = client.get(base).json()
    assert item_tilted["alignment"]["status"] == "tilted"
    assert item_tilted["alignment"]["streak"] == 1
    assert any(tl["leaf_number"] == 2 for tl in item_tilted["alignment"]["tilted_leaves"])

    # Spread 2 (leaves 4, 5): Straightened cradle -> streak resets to 0 and status returns to straight
    svc.rig.cameras["left"].tilt = 0.0
    svc.rig.cameras["left"].tag = "p16"
    svc.rig.cameras["right"].tag = "p17"
    assert client.post(f"{base}/shoot").status_code == 200

    # Spread 3 (leaves 6, 7): Simulate noisy OCR on Leaf 6 ("942") bracketed by 17 and 19
    svc.rig.cameras["left"].tag = "p942"
    svc.rig.cameras["right"].tag = "p19"
    assert client.post(f"{base}/shoot").status_code == 200

    item_ok_align = client.get(base).json()
    assert item_ok_align["alignment"]["status"] == "straight"
    assert item_ok_align["alignment"]["streak"] == 0

    # Auto-deskew leaf 2 reduces its skew_angle cleanly
    deskewed = client.post(f"{base}/leaves/2/process", json={"action": "auto_deskew"}).json()
    assert deskewed["changed"] is True
    l2_after = next(l for l in deskewed["item"]["leaves"] if l["leaf_number"] == 2)
    assert abs(l2_after["skew_angle"]) <= 2.0

    # 2. Torn page condition note -> recorded on leaf, logged to Scan Log (/history), and does not block packaging
    note_res = client.post(
        f"{base}/leaves/3/qa-notes",
        json={"code": "torn_page", "severity": "info", "note": "Torn lower margin — taped neatly"},
    )
    assert note_res.status_code == 200
    l3_notes = next(l for l in note_res.json()["leaves"] if l["leaf_number"] == 3)["qa_notes"]
    assert any(n["code"] == "torn_page" and n["severity"] == "info" for n in l3_notes)

    hist = client.get(f"{base}/history").json()
    assert any("scan_note (leaf 3: torn_page" in ev["event"] for ev in hist)

    # 3. Continuous page number observation via custom margin reader stub
    page_labels = {
        2: "12\nBody text",
        3: "Body text\n— 13 —",
        4: "Chapter II\np. 16",
        5: "17\nContinuing lines",
        6: "Year 942\nNoisy margin",
        7: "19\nEnd of chapter",
    }
    svc._page_num_reader = lambda path, rot: page_labels.get(int(path.stem), "")
    chk = client.post(f"{base}/check-pagination", json={"leaves": [2, 3, 4, 5, 6, 7]}).json()
    seq = chk["pagination_check"]
    assert seq["status"] == "gap"
    assert [o["printed_page"] for o in seq["observed"]] == [12, 13, 16, 17, 19]
    assert [o["printed_page"] for o in seq["outliers"]] == [942]
    assert len(seq["gaps"]) == 1
    assert seq["gaps"][0]["kind"] == "missing_pages"
    assert seq["gaps"][0]["after_leaf"] == 3
    assert seq["gaps"][0]["before_leaf"] == 4
    assert seq["gaps"][0]["missing_hint"] == "14–15"
    assert any("Missing ~2 in-between pages (p. 14–15)" in w for w in chk["item"]["qc"]["warnings"])

    # Manual printed_page correction on leaf 6 and inserting missed spread (14, 15) after leaf 3 clears gap!
    assert client.patch(f"{base}/leaves/6", json={"printed_page": 18}).status_code == 200
    ins = client.post(f"{base}/insert", json={"kind": "spread", "after_leaf": 3}).json()
    assert [l["leaf_number"] for l in ins] == [4, 5]
    assert client.patch(f"{base}/leaves/4", json={"printed_page": 14}).status_code == 200
    assert client.patch(f"{base}/leaves/5", json={"printed_page": 15}).status_code == 200

    chk2 = client.post(f"{base}/check-pagination").json()
    assert chk2["pagination_check"]["status"] == "ok"
    assert chk2["pagination_check"]["gaps"] == []

    # Final spread for Cover + Color Card, then finish + package -> verify scandata.json has pageNumber + conditionNotes
    assert client.post(f"{base}/shoot").status_code == 200
    fin = client.post(f"{base}/finish")
    assert fin.status_code == 200, fin.text
    pkg = client.post(f"{base}/package")
    assert pkg.status_code == 200, pkg.text

    with zipfile.ZipFile(pkg.json()["zip"]) as zf:
        sc = json.loads(zf.read("scandata.json"))
    assert sc["pageData"]["2"]["pageNumber"] == "12"
    assert sc["pageData"]["4"]["pageNumber"] == "14"
    assert any(cn["code"] == "torn_page" and cn["leaf"] == 3 for cn in sc["bookData"]["conditionNotes"])
    assert any(n["code"] == "torn_page" for n in sc["pageData"]["3"]["qaNotes"])

    # Verify duplicate & out-of-order page detection directly
    bad_seq = analyze_page_sequence([
        {"leaf_number": 2, "side": "left", "page_type": "Normal", "printed_page": 10},
        {"leaf_number": 3, "side": "right", "page_type": "Normal", "printed_page": 10},
        {"leaf_number": 4, "side": "left", "page_type": "Normal", "printed_page": 8},
    ])
    assert [g["kind"] for g in bad_seq["gaps"]] == ["duplicate_page", "out_of_order"]


def test_default_capture_pipeline_background_and_laser_crop_workflow(tmp_path):
    """Production defaults enable background crop/deskew/laser, guiding Prep -> Spread 1 Laser Lock -> Auto Spread 2+."""
    import io, time
    from PIL import Image, ImageDraw
    from openscribe.cameras.base import Camera, Shot
    from openscribe.cameras.simulated import SimulatedCamera

    # 1. Production Settings() has auto-crop, auto-deskew, background processing & laser ON by default
    prod = Settings(data_dir=tmp_path / "prod_cfg")
    assert prod.auto_crop_on_capture is True
    assert prod.auto_deskew_on_capture is True
    assert prod.background_process is True
    assert prod.laser_guide["enabled"] is True and prod.laser_guide["auto_crop"] is True

    # Build simulated bordered pages (900x1200 upright with dark platen border around 620x940 page)
    def framed_page(tilt_deg=0.0):
        im = Image.new("RGB", (900, 1200), (22, 22, 26))
        d = ImageDraw.Draw(im)
        d.rectangle([140, 130, 760, 1070], fill=(242, 238, 228))
        for y in range(220, 960, 60):
            d.rectangle([200, y, 700, y + 14], fill=(40, 40, 40))
        if abs(tilt_deg) > 0.01:
            im = im.rotate(tilt_deg, expand=False, fillcolor=(22, 22, 26))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=92)
        return buf.getvalue()

    class PlatenCam(Camera):
        def __init__(self, role):
            super().__init__(role)
            self.tilt = 0.0

        def status(self):
            return {"role": self.role, "model": "PlatenCam", "port": self.role, "ok": True, "detail": ""}

        def capture(self, scene=None):
            if scene == "color_card":
                return SimulatedCamera(self.role).capture("color_card")
            return Shot(self.role, framed_page(self.tilt), 0.01, f"{self.role}_01.jpg")

    client = signed_in_client(
        tmp_path,
        background_process=True,
        auto_crop_on_capture=True,
        auto_deskew_on_capture=True,
    )
    svc = client.app.state.station
    svc.rig.cameras["left"] = PlatenCam("left")
    svc.rig.cameras["right"] = PlatenCam("right")

    def wait_proc(base_url, timeout=15.0):
        end = time.time() + timeout
        while time.time() < end:
            st = client.get(base_url).json()
            if st["proc"]["pending"] == 0 and all(not l.get("processing") for l in st["leaves"]):
                return st
            time.sleep(0.05)
        raise AssertionError("Background crop/deskew did not finish")

    assert client.post("/api/items", json={"identifier": "laser-bg-book", "title": "Laser Bg"}).status_code == 201
    base = "/api/items/laser-bg-book"
    svc.store.set_book_rotations(svc._item("laser-bg-book")["id"], rot_left=0, rot_right=0, rot_insert=0)

    # Before shots: Stage is Book Prep
    assert client.get(base).json()["laser_workflow"]["stage"] == "prep"

    # Spread 0: Color Card + Cover
    assert client.post(f"{base}/shoot").status_code == 200
    after_s0 = wait_proc(base)
    assert after_s0["laser_workflow"]["stage"] == "awaiting_spread1"
    assert after_s0["leaves"][0]["has_original"] is False  # Color Card untouched
    assert after_s0["leaves"][1]["has_original"] is True   # Cover cropped in background

    # Spread 1: Slightly tilted book -> background deskews, crops & seeds Spread 1 laser outline draft
    svc.rig.cameras["left"].tilt = 3.0
    assert client.post(f"{base}/shoot").status_code == 200
    after_s1 = wait_proc(base)
    assert after_s1["laser_workflow"]["stage"] == "setup_spread1"
    assert after_s1["laser_workflow"]["setup_leaves"] == [2, 3]
    lc = after_s1["laser_crops"]
    assert lc.get("locked") is not True
    assert len(lc.get("left", [])) == 4 and len(lc.get("right", [])) == 4
    assert abs(after_s1["leaves"][2]["skew_angle"]) <= 1.2  # background deskew ran

    # Operator confirms / fixes asymmetric laser outline for Left [0.12, 0.10, 0.88, 0.90] & Right [0.15, 0.12, 0.85, 0.88]
    lock_res = client.post(f"{base}/laser-crop", json={
        "boxes": {
            "left": [0.12, 0.10, 0.88, 0.90],
            "right": [0.15, 0.12, 0.85, 0.88],
        },
        "locked": True,
        "apply": True,
    })
    assert lock_res.status_code == 200, lock_res.text
    after_lock = wait_proc(base)
    assert after_lock["laser_workflow"]["stage"] == "locked"
    assert after_lock["leaves"][2]["width"] == round(900 * 0.76)
    assert after_lock["leaves"][2]["height"] == round(1200 * 0.80)
    assert after_lock["leaves"][3]["width"] == round(900 * 0.70)
    assert after_lock["leaves"][3]["height"] == round(1200 * 0.76)

    # Spread 2: Captured -> automatically deskews & crops in background to exact locked L/R boxes
    assert client.post(f"{base}/shoot").status_code == 200
    after_s2 = wait_proc(base)
    assert after_s2["leaves"][4]["width"] == round(900 * 0.76)
    assert after_s2["leaves"][4]["height"] == round(1200 * 0.80)
    assert after_s2["leaves"][5]["width"] == round(900 * 0.70)
    assert after_s2["leaves"][5]["height"] == round(1200 * 0.76)
    assert any("laser-cropped" in n["note"] for n in after_s2["leaves"][4]["qa_notes"])

    # Finish & package wait cleanly on background work and produce complete archive
    assert client.post(f"{base}/finish").status_code == 200
    pkg = client.post(f"{base}/package")
    assert pkg.status_code == 200, pkg.text
    assert (client.app.state.station.item_dir("laser-bg-book") / "raw" / "0004.jpg").exists()


def test_persistent_gphoto2_shell_and_o1_undo_and_cached_raw_info(tmp_path, monkeypatch):
    """Persistent gphoto2 shell reuses one process per camera port; O(1) append undo and DB raw cache avoid O(N) disk I/O."""
    import subprocess, sys, time
    from pathlib import Path
    from PIL import Image
    from openscribe.cameras.gphoto2_driver import _GphotoShellSession

    # 1. Persistent gphoto2 shell reuses one subprocess across multiple shots
    fake_shell = tmp_path / "fake_gphoto2_shell.py"
    fake_shell.write_text(
        "import pathlib, sys\n"
        "counter = 0\n"
        "for raw in sys.stdin:\n"
        "    cmd = raw.strip()\n"
        "    if cmd == 'quit': break\n"
        "    if cmd.startswith('lcd '):\n"
        "        arg = cmd[4:].strip()\n"
        "        print(f\"Local directory now '{arg}'.\", flush=True)\n"
        "    elif cmd == 'capture-image-and-download':\n"
        "        counter += 1\n"
        "        out = pathlib.Path(f'shot_{counter}.jpg')\n"
        "        out.write_bytes(b'FAKEJPEG-' + str(counter).encode())\n"
        "        print(f'Saving file as {out.name}', flush=True)\n"
    )
    spawns = []

    def fake_popen(cmd, **kwargs):
        spawns.append(cmd)
        return subprocess.Popen([sys.executable, str(fake_shell)], **kwargs)

    sess = _GphotoShellSession("usb:001,009", popen_fn=fake_popen)
    try:
        s1 = sess.capture("left", timeout=5.0)
        s2 = sess.capture("left", timeout=5.0)
        assert len(spawns) == 1  # single persistent subprocess across multiple captures
        assert s1.jpeg == b"FAKEJPEG-1"
        assert s2.jpeg == b"FAKEJPEG-2"
    finally:
        sess.close()

    # 2. O(1) append undo skips .jpg snapshots on forward shoot_spread & undoes cleanly
    client = signed_in_client(tmp_path)
    assert client.post("/api/items", json={"identifier": "o1-undo-book", "title": "Fast Book"}).status_code == 201
    base = "/api/items/o1-undo-book"
    assert client.post(f"{base}/shoot").status_code == 200  # Spread 0: leaves 0, 1
    assert client.post(f"{base}/shoot").status_code == 200  # Spread 1: leaves 2, 3

    undo_dir = client.app.state.station.item_dir("o1-undo-book") / ".undo"
    steps = sorted(undo_dir.iterdir())
    assert len(steps) == 2
    assert json.loads((steps[-1] / "meta.json").read_text())["kind"] == "append"
    assert list(steps[-1].rglob("*.jpg")) == []  # zero JPEG copies/links on append shoot!

    u = client.post(f"{base}/undo")
    assert u.status_code == 200
    assert [l["leaf_number"] for l in u.json()["item"]["leaves"]] == [0, 1]
    assert not (client.app.state.station.item_dir("o1-undo-book") / "raw" / "0002.jpg").exists()

    # 3. get_item reads cached raw dimensions/bytes without calling Image.open() for every leaf
    svc = client.app.state.station
    monkeypatch.setattr(Image, "open", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Image.open should not run on cached get_item")))
    cached_item = svc.get_item("o1-undo-book")
    assert cached_item["leaves"][0]["has_raw"] is True
    assert cached_item["leaves"][0]["raw_width"] == 200 and cached_item["leaves"][0]["raw_height"] == 300
    assert cached_item["leaves"][0]["raw_bytes"] > 0


def test_surgical_undo_only_backs_up_affected_leaf_and_clears_on_finalize(tmp_path):
    from openscribe.config import Settings
    from openscribe.service import Station

    client = signed_in_client(tmp_path, sim_size=(600, 400))
    assert client.post("/api/items", json={"identifier": "surgical-undo-book", "title": "Surgical Undo"}).status_code == 201
    base = "/api/items/surgical-undo-book"
    for _ in range(3):  # 6 leaves: 0..5
        assert client.post(f"{base}/shoot").status_code == 200

    undo_dir = client.app.state.station.item_dir("surgical-undo-book") / ".undo"

    # 1. Book details & leaf type edits -> meta checkpoint with ZERO .jpg files
    assert client.patch(base, json={"title": "Edited Title"}).status_code == 200
    step_meta = sorted(undo_dir.iterdir())[-1]
    assert json.loads((step_meta / "meta.json").read_text())["kind"] == "meta"
    assert list(step_meta.rglob("*.jpg")) == []

    # 2. Cropping leaf 2 -> partial checkpoint containing ONLY 0002.jpg (never 0000/0001/0003/0004/0005)
    assert client.post(f"{base}/leaves/2/process", json={"action": "crop", "crop_box": [0.1, 0.1, 0.9, 0.9]}).status_code == 200
    step_crop = sorted(undo_dir.iterdir())[-1]
    assert json.loads((step_crop / "meta.json").read_text())["kind"] == "partial"
    assert {p.name for p in step_crop.rglob("*.jpg")} == {"0002.jpg"}

    # 3. Retaking leaf 3 -> partial checkpoint containing ONLY 0003.jpg
    assert client.post(f"{base}/leaves/3/retake").status_code == 200
    step_retake = sorted(undo_dir.iterdir())[-1]
    assert json.loads((step_retake / "meta.json").read_text())["kind"] == "partial"
    assert {p.name for p in step_retake.rglob("*.jpg")} == {"0003.jpg"}

    # 4. Mid-book insert -> insert checkpoint with ZERO .jpg files
    assert client.post(f"{base}/insert", json={"kind": "page", "side": "right", "after_leaf": 1}).status_code == 200
    step_ins = sorted(undo_dir.iterdir())[-1]
    assert json.loads((step_ins / "meta.json").read_text())["kind"] == "insert"
    assert list(step_ins.rglob("*.jpg")) == []
    assert client.post(f"{base}/undo").status_code == 200
    assert len(client.get(base).json()["leaves"]) == 6

    # 5. Finish capture clears capture-phase .undo immediately
    assert client.post(f"{base}/finish").status_code == 200
    assert not undo_dir.exists()

    # 6. Review-stage edit still supports undo, and Package clears .undo completely
    assert client.post(f"{base}/leaves/2/retake").status_code == 200
    assert undo_dir.exists()
    assert client.post(f"{base}/package").status_code == 200
    assert not undo_dir.exists()

    # 7. Leftover legacy .undo on already-finalized books is cleared on Station startup
    stale = undo_dir / "9999_legacy"
    stale.mkdir(parents=True, exist_ok=True)
    (stale / "meta.json").write_text('{"kind": "snapshot"}')
    Station(Settings(data_dir=client.app.state.station.root, portal_sync_seconds=0))
    assert not undo_dir.exists()


def test_station_auto_updater_and_portal_fleet_sync(tmp_path, monkeypatch):
    from openscribe import updater

    client = signed_in_client(tmp_path)
    svc = client.app.state.station

    # 1. GET /api/station/updates exposes build metadata & auto_update toggle
    st = client.get("/api/station/updates")
    assert st.status_code == 200
    body = st.json()
    assert "build" in body and "update_state" in body
    assert body["auto_update"] is False

    # 2. Check remote release endpoint
    monkeypatch.setattr(
        updater,
        "check_remote_release",
        lambda repo_dir, build, data_dir=None, token="": {
            "state": "update_available",
            "latest_commit": "beef999",
            "update_available": True,
            "message": "Update available: beef999",
        },
    )
    chk = client.post("/api/station/updates/check")
    assert chk.status_code == 200
    assert chk.json()["update_state"]["update_available"] is True

    # 3. Docker/no-git apply_update queues update-request.json for host watcher
    fake_pkg_repo = tmp_path / "no_git_repo"
    fake_pkg_repo.mkdir()
    monkeypatch.setattr(updater, "_deploy_mode", lambda repo_dir: "docker")
    res = updater.apply_update(fake_pkg_repo, svc.root, trigger="portal", target_commit="beef999")
    assert res["ok"] is True
    assert res["queued_for_host"] is True
    req_file = svc.root / "update-request.json"
    assert req_file.exists()
    assert json.loads(req_file.read_text())["target_commit"] == "beef999"

    # 4. PortalLink.sync_now executes explicit "self_update" command & auto_update target_release
    req_file.unlink(missing_ok=True)
    updater.save_update_state(svc.root, {})
    applied = []
    monkeypatch.setattr(
        updater,
        "apply_update",
        lambda repo_dir, data_dir, **kw: applied.append(kw) or {"ok": True, "mode": "git", "update_state": {"message": "Updated"}},
    )
    svc.portal.state = {"url": "http://portal.test", "token": "tok", "station_id": 1, "station_name": "s1"}

    def_set = svc.s.book_defaults["collection_set"]
    csets = [{"name": def_set, "collections": [def_set], "contributor": "SoK", "sponsor": "No Sponsor"}]

    # Case A: auto_update=False -> target_release alone does not trigger, explicit self_update command does
    def fake_post_cmd(path, body, token=None):
        return {
            "station": {"id": 1, "name": "s1", "center": "sok", "center_name": "SoK"},
            "settings": {"auto_update": False},
            "collection_sets": csets,
            "agents": [],
            "acks": {"events_through": 0, "books_through": 0},
            "commands": [{"command": "self_update", "target_commit": "feed111"}],
            "target_release": {"commit": "feed111", "full_commit": "feed111"},
        }

    monkeypatch.setattr(svc.portal, "_post", fake_post_cmd)
    out = svc.portal.sync_now()
    assert out["enrolled"] is True
    assert any(c.get("trigger") == "portal" and c.get("target_commit") == "feed111" for c in applied)

    # Case B: auto_update=True -> differing target_release triggers automatic update even without command
    applied.clear()
    monkeypatch.setattr(
        updater,
        "current_build_info",
        lambda repo_dir, data_dir, **kw: {"commit": "old0000", "full_commit": "old0000", "deploy_mode": "git"},
    )
    monkeypatch.setattr(
        svc.portal,
        "_post",
        lambda path, body, token=None: {
            "station": {"id": 1, "name": "s1", "center": "sok", "center_name": "SoK"},
            "settings": {"auto_update": True},
            "collection_sets": csets,
            "agents": [],
            "acks": {"events_through": 0, "books_through": 0},
            "commands": [],
            "target_release": {"commit": "new9999", "full_commit": "new9999"},
        },
    )
    svc.portal.sync_now()
    assert svc.s.auto_update is True
    assert any(c.get("trigger") == "auto" and c.get("requested_by") == "portal-auto" and c.get("target_commit") == "new9999" for c in applied)


def test_performance_pipeline_prewarm_progress_and_async_package(tmp_path):
    import hashlib, io, os, subprocess, sys, time
    from PIL import Image, ImageDraw
    from openscribe.cameras.gphoto2_driver import _GphotoShellSession

    # 1. Persistent shell prewarm() spawns shell once and reuses it on capture()
    fake_shell = tmp_path / "fake_prewarm_shell.py"
    fake_shell.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "wdir = Path('.')\n"
        "idx = 0\n"
        "for raw in sys.stdin:\n"
        "    cmd = raw.strip()\n"
        "    if cmd == 'quit': break\n"
        "    if cmd.startswith('lcd '):\n"
        "        target = cmd[4:].strip()\n"
        "        if target != '.': wdir = Path(target)\n"
        "        print(f'Local directory now {wdir}', flush=True)\n"
        "    elif cmd == 'capture-image-and-download':\n"
        "        idx += 1\n"
        "        out = wdir / f'shot_{idx}.jpg'\n"
        "        out.write_bytes(b'PREWARMED-' + str(idx).encode())\n"
        "        print(f'Saving file as {out.name}', flush=True)\n",
        encoding="utf-8",
    )
    spawns = []
    sess = _GphotoShellSession("usb:001,010", popen_fn=lambda cmd, **kw: spawns.append(cmd) or subprocess.Popen([sys.executable, str(fake_shell)], **kw))
    try:
        assert sess.prewarm() is True
        s1 = sess.capture("left", timeout=5.0)
        assert len(spawns) == 1
        assert s1.jpeg == b"PREWARMED-1"
    finally:
        sess.close()

    # 2. Fast DCT thumbnail path (>= 2400px), hardlink originals/, delta /progress, laser preset reuse & package-async
    client = signed_in_client(tmp_path, background_process=True, auto_crop_on_capture=True, auto_deskew_on_capture=True)
    svc = client.app.state.station

    # Verify /api/cameras/prewarm succeeds
    assert client.post("/api/cameras/prewarm", json={"roles": ["left", "right"]}).status_code == 200

    # Generate large 2400x3200 bordered JPEG to exercise DCT 1/4 thumbnail path + hardlink originals
    big = Image.new("RGB", (2400, 3200), (20, 20, 24))
    ImageDraw.Draw(big).rectangle([320, 320, 2080, 2880], fill=(242, 238, 228))
    buf = io.BytesIO()
    big.save(buf, "JPEG", quality=90)
    big_bytes = buf.getvalue()
    svc._write_thumbs_from_source(big_bytes, "fast-book-1" if False else "dct-test", 0, 0)
    with Image.open(svc.item_dir("dct-test") / "thumbs" / "0000.jpg") as t1:
        assert max(t1.size) <= 900
    with Image.open(svc.item_dir("dct-test") / "thumbs" / "small" / "0000.jpg") as t2:
        assert max(t2.size) <= 240

    # Capture Book 1, lock laser preset, test /progress + package-async
    assert client.post("/api/items", json={"identifier": "perf-book-1", "title": "Perf 1"}).status_code == 201
    assert client.post("/api/items/perf-book-1/shoot").status_code == 200
    assert client.post("/api/items/perf-book-1/shoot").status_code == 200
    svc._wait_processing("perf-book-1")

    # Lock laser outline on Book 1 -> saves last_laser_crops.json preset
    lk = client.post("/api/items/perf-book-1/laser-crop", json={
        "boxes": {"left": [0.1, 0.1, 0.9, 0.9], "right": [0.1, 0.1, 0.9, 0.9]},
        "locked": True,
        "apply": True,
    })
    assert lk.status_code == 200
    svc._wait_processing("perf-book-1")

    # Lightweight /progress endpoint
    prog = client.get("/api/items/perf-book-1/progress")
    assert prog.status_code == 200
    pj = prog.json()
    assert pj["identifier"] == "perf-book-1"
    assert len(pj["leaves"]) == 4

    assert client.post("/api/items/perf-book-1/finish").status_code == 200

    # Queue packaging + Repub staging in background
    apkg = client.post("/api/items/perf-book-1/package-async", json={"send_to_repub": True})
    assert apkg.status_code == 200
    assert apkg.json()["queued"] is True

    deadline = time.time() + 15.0
    final_st = None
    while time.time() < deadline:
        cur = client.get("/api/items/perf-book-1/progress").json()
        if (cur.get("package_job") or {}).get("state") in ("done", "error"):
            final_st = cur
            break
        time.sleep(0.05)
    assert final_st is not None and final_st["package_job"]["state"] == "done"
    assert final_st["state"] == "upload_queued"

    # Verify parallel checksums manifest matches actual zip file SHA-256
    pkg_dir = svc.item_dir("perf-book-1") / "package"
    chk = json.loads((pkg_dir / "perf-book-1_checksums.json").read_text())
    actual_sha = hashlib.sha256((pkg_dir / "perf-book-1_jp2.zip").read_bytes()).hexdigest()
    assert chk["files"]["perf-book-1_jp2.zip"]["sha256"] == actual_sha
    assert "perf-book-1_jp2/0000.jp2" in chk["zip_members"] and "scandata.json" in chk["zip_members"]

    # Book 2 sees Book 1's laser preset and can apply it in 1 click (use_preset=True)
    assert client.post("/api/items", json={"identifier": "perf-book-2", "title": "Perf 2"}).status_code == 201
    b2 = client.get("/api/items/perf-book-2").json()
    assert b2["laser_workflow"]["preset"]["saved_from"] == "perf-book-1"
    reused = client.post("/api/items/perf-book-2/laser-crop", json={"use_preset": True})
    assert reused.status_code == 200
    assert reused.json()["laser_crops"]["locked"] is True

    # Verify /api/package-jobs and /api/config expose recent/running background packaging jobs
    pjobs = client.get("/api/package-jobs")
    assert pjobs.status_code == 200
    assert any(j["identifier"] == "perf-book-1" and j["state"] == "done" for j in pjobs.json()["recent"])
    cfg_res = client.get("/api/config")
    assert cfg_res.status_code == 200
    assert "package_jobs" in cfg_res.json()

    # Check hardlink on same filesystem when _hardlink_or_copy runs
    src_f = tmp_path / "hl_src.bin"
    dst_f = tmp_path / "hl_dst.bin"
    src_f.write_bytes(b"hello")
    svc._hardlink_or_copy(src_f, dst_f)
    assert os.stat(src_f).st_ino == os.stat(dst_f).st_ino


def test_packaging_queue_sequential_and_recovers_interrupted(tmp_path):
    import time
    from openscribe.config import Settings
    from openscribe.service import Station
    from openscribe.store import Store

    settings = Settings(data_dir=tmp_path, background_process=False, background_jp2=True, portal_sync_seconds=0)
    actor = {"username": "op1"}
    st = Station(settings)
    try:
        it1 = st.create_item(identifier="q-book-1", title="Queue Book 1", actor=actor)
        st.shoot_spread(it1["id"], actor=actor)
        st.shoot_spread(it1["id"], actor=actor)
        st.finish(it1["id"], actor=actor)

        # Simulate interrupted 'packaging' left in SQLite after crash/restart
        st.store.set_state(it1["id"], "packaging")
        assert st.list_items()[0]["state"] == "ready_for_packaging"

        # Startup recovery also resets any orphaned 'packaging' rows cleanly
        st.store.set_state(it1["id"], "packaging")
    finally:
        st.close()

    st2 = Station(settings)
    try:
        assert st2.get_item(it1["id"])["state"] == "ready_for_packaging"

        # Enqueue 2 books -> sequential worker runs 1 at a time in FIFO order
        it2 = st2.create_item(identifier="q-book-2", title="Queue Book 2", actor=actor)
        st2.shoot_spread(it2["id"], actor=actor)
        st2.shoot_spread(it2["id"], actor=actor)
        st2.finish(it2["id"], actor=actor)

        r1 = st2.package_async(it1["id"], actor=actor)
        r2 = st2.package_async(it2["id"], actor=actor)
        assert r1["queued"] is True and r2["queued"] is True

        deadline = time.time() + 15.0
        while time.time() < deadline:
            b1 = st2.get_item(it1["id"])
            b2 = st2.get_item(it2["id"])
            if b1["state"] == "packaging_completed" and b2["state"] == "packaging_completed":
                break
            time.sleep(0.05)
        assert st2.get_item(it1["id"])["state"] == "packaging_completed"
        assert st2.get_item(it2["id"])["state"] == "packaging_completed"
    finally:
        st2.close()


def test_cover_page_1_and_two_page_auto_numbering_never_blocks_packaging(tmp_path):
    from tests.test_flow import signed_in_client
    import json, zipfile

    c = signed_in_client(tmp_path)
    b = c.post("/api/items", json={"identifier": "cover-p1-book", "title": "Cover P1 Book"}).json()["identifier"]
    for _ in range(3):
        assert c.post(f"/api/items/{b}/shoot").status_code == 200
    # Leaves: 0=Color Card, 1=Cover, 2=Normal, 3=Normal, 4=Cover(back), 5=Color Card
    # Finish & package even with NO printed_page numbers detected/tagged -> never blocked
    assert c.post(f"/api/items/{b}/finish").status_code == 200
    assert c.post(f"/api/items/{b}/reopen").status_code == 200

    # Mark Leaf 1 (Cover) = p.1, then Leaf 2 = p.2 -> Leaves 3 auto-numbers p.3 cleanly; back Cover & Color Card stay blank
    r1 = c.patch(f"/api/items/{b}/leaves/1", json={"printed_page": 1})
    assert r1.status_code == 200 and r1.json()["printed_page"] == 1
    r2 = c.patch(f"/api/items/{b}/leaves/2", json={"printed_page": 2})
    assert r2.status_code == 200
    assert r2.json()["printed_page"] == 2
    assert r2.json()["auto_numbered_count"] >= 1

    item = c.get(f"/api/items/{b}").json()
    by_n = {l["leaf_number"]: l for l in item["leaves"]}
    assert by_n[0]["printed_page"] is None
    assert by_n[1]["printed_page"] == 1 and by_n[1]["page_type"] == "Cover"
    assert by_n[2]["printed_page"] == 2
    assert by_n[3]["printed_page"] == 3
    assert item["pagination_check"]["gaps"] == []

    # Finish & package cleanly with Cover = p.1 in scandata.json
    assert c.post(f"/api/items/{b}/finish").status_code == 200
    pkg = c.post(f"/api/items/{b}/package")
    assert pkg.status_code == 200
    assert c.get(f"/api/items/{b}").json()["state"] == "packaging_completed"
    pre_zip = tmp_path / "items" / item["id"] / "package" / "cover-p1-book_jp2.zip"
    with zipfile.ZipFile(pre_zip, "r") as zf:
        sc = json.loads(zf.read("scandata.json"))
    assert sc["pageData"]["1"]["pageNumber"] == "1"
    assert sc["pageData"]["2"]["pageNumber"] == "2"
    assert sc["pageData"]["3"]["pageNumber"] == "3"


def test_resolve_existing_scanned_books_page_numbers_on_boot_and_api(tmp_path):
    from openscribe.config import Settings
    from openscribe.service import Station
    from tests.test_flow import signed_in_client

    c = signed_in_client(tmp_path)
    # Book 1: ready_for_packaging with OCR consensus + noise spikes + unnumbered tail
    b1 = c.post("/api/items", json={"identifier": "existing-noisy-book", "title": "Existing Noisy Book"}).json()["identifier"]
    for _ in range(6):
        assert c.post(f"/api/items/{b1}/shoot").status_code == 200
    assert c.post(f"/api/items/{b1}/finish").status_code == 200
    item1 = c.get(f"/api/items/{b1}").json()
    assert item1["state"] == "ready_for_packaging"
    # Simulate legacy OCR results directly in SQLite (no auto-propagation yet)
    # Leaves 0..11: 0=CC, 1=Cover, 2..9=Normal, 10=Cover(back), 11=CC
    st = c.app.state.station
    st.store.bulk_update_printed_pages(item1["id"], [
        (2, 2), (3, 3), (4, 4), (5, 5), (6, 942), (7, 1), (8, 8), (9, None),
    ])
    gapped = c.get(f"/api/items/{b1}").json()
    assert len(gapped["pagination_check"]["gaps"]) >= 1

    # Book 2: zero consensus (only pre-anchor noise on L1) -> manual anchor resolve
    b2 = c.post("/api/items", json={"identifier": "existing-unnumbered-book", "title": "Existing Unnumbered Book"}).json()["identifier"]
    for _ in range(4):
        assert c.post(f"/api/items/{b2}/shoot").status_code == 200
    assert c.post(f"/api/items/{b2}/finish").status_code == 200
    item2 = c.get(f"/api/items/{b2}").json()
    st.store.bulk_update_printed_pages(item2["id"], [(1, 1993)])

    # Station-wide endpoint fixes Book 1 consensus without guessing Book 2
    bulk = c.post("/api/items/resolve-page-numbers", json={"fallback_start_first": False, "include_packaged": True})
    assert bulk.status_code == 200
    bd = bulk.json()
    assert bd["repaired_books"] == 1
    assert bd["details"][0]["identifier"] == b1
    assert bd["details"][0]["gaps_after"] == 0

    fixed1 = c.get(f"/api/items/{b1}").json()
    by1 = {l["leaf_number"]: l["printed_page"] for l in fixed1["leaves"]}
    assert [by1[i] for i in range(1, 10)] == [1, 2, 3, 4, 5, 6, 7, 8, 9]
    assert by1[10] is None and by1[11] is None
    assert fixed1["pagination_check"]["gaps"] == []

    # Manual anchor resolution on Book 2 clears noisy L1=1993 and numbers Normal body leaves 1..N
    no_auto = c.post(f"/api/items/{b2}/resolve-page-numbers", json={}).json()
    assert no_auto["repaired"] is False
    man = c.post(f"/api/items/{b2}/resolve-page-numbers", json={"anchor_leaf": 2, "start_page": 1})
    assert man.status_code == 200
    md = man.json()
    assert md["repaired"] is True and md["gaps_after"] == 0
    by2 = {l["leaf_number"]: l["printed_page"] for l in md["item"]["leaves"]}
    assert by2[1] is None
    assert [by2[i] for i in range(2, 6)] == [1, 2, 3, 4]

    # Simulate legacy noisy existing book already packaged + verify Station.__init__ repairs it automatically on startup
    b3 = c.post("/api/items", json={"identifier": "boot-sweep-book", "title": "Boot Sweep Book"}).json()["identifier"]
    for _ in range(5):
        assert c.post(f"/api/items/{b3}/shoot").status_code == 200
    assert c.post(f"/api/items/{b3}/finish").status_code == 200
    assert c.post(f"/api/items/{b3}/package").status_code == 200
    item3 = c.get(f"/api/items/{b3}").json()
    st.store.bulk_update_printed_pages(item3["id"], [
        (2, 2), (3, 3), (4, 4), (5, 1), (6, 6), (7, 7),
    ])
    c.app.state.station.close()

    reloaded = Station(Settings(data_dir=tmp_path))
    try:
        fixed3 = reloaded.get_item(b3)
        by3 = {l["leaf_number"]: l["printed_page"] for l in fixed3["leaves"]}
        assert [by3[i] for i in range(1, 8)] == [1, 2, 3, 4, 5, 6, 7]
        assert fixed3["pagination_check"]["gaps"] == []
    finally:
        reloaded.close()
        # Prevent outer TestClient shutdown from double-closing cleanly if needed
        c.app.state.station = Station(Settings(data_dir=tmp_path))




def test_camera_keepalive_if_idle_and_jp2_encoders(tmp_path, monkeypatch):
    import subprocess, sys
    from PIL import Image
    from openscribe.cameras.gphoto2_driver import _GphotoShellSession
    from openscribe.packager import convert_to_jp2

    fake_ka = tmp_path / "fake_ka_shell.py"
    fake_ka.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "wdir = Path('.')\n"
        "pings = 0\n"
        "for raw in sys.stdin:\n"
        "    cmd = raw.strip()\n"
        "    if cmd == 'quit': break\n"
        "    if cmd == 'get-config /main/status/cameramodel':\n"
        "        pings += 1\n"
        "        print('Label: Camera Model\\nType: TEXT\\nCurrent: Canon EOS M50m2', flush=True)\n"
        "    elif cmd.startswith('lcd '):\n"
        "        t = cmd[4:].strip()\n"
        "        if t != '.': wdir = Path(t)\n"
        "        print(f'Local directory now {wdir}', flush=True)\n",
        encoding="utf-8",
    )
    sess = _GphotoShellSession(
        "usb:001,002",
        popen_fn=lambda cmd, **kw: subprocess.Popen([sys.executable, str(fake_ka)], **{k: v for k, v in kw.items() if k != "cwd"}, cwd=kw.get("cwd")),
    )
    try:
        assert sess.prewarm(claim_usb=False) is True
        # Not idle yet
        assert sess.keepalive_if_idle(idle_s=60.0) is False
        # Simulate idle past threshold -> issues get-config ping
        sess._last_used = 0.0
        assert sess.keepalive_if_idle(idle_s=10.0) is True
        assert sess._last_used > 0.0
        # Non-blocking when lock is held by another thread (active capture)
        import threading
        held = threading.Event()
        release = threading.Event()
        def hold_lock():
            with sess._lock:
                held.set()
                release.wait(timeout=2.0)
        t = threading.Thread(target=hold_lock, daemon=True)
        t.start()
        assert held.wait(timeout=2.0)
        sess._last_used = 0.0
        assert sess.keepalive_if_idle(idle_s=10.0) is False
        release.set()
        t.join(timeout=2.0)
        assert sess.keepalive_if_idle(idle_s=10.0) is True
    finally:
        sess.close()

    # Verify both auto (opj_compress if available) and forced Pillow JPEG2000 paths produce valid JP2
    src_jpg = tmp_path / "sample.jpg"
    Image.new("RGB", (240, 320), (225, 215, 195)).save(src_jpg, "JPEG", quality=92)
    for enc in ("auto", "pillow"):
        monkeypatch.setenv("OPENSCRIBE_JP2_ENCODER", enc)
        out_jp2 = tmp_path / f"out_{enc}.jp2"
        convert_to_jp2(src_jpg, out_jp2, 15.0)
        assert out_jp2.exists() and out_jp2.stat().st_size > 0
        with Image.open(out_jp2) as im:
            assert im.format == "JPEG2000" and im.size == (240, 320)


def test_build_info_git_head_and_fallbacks(tmp_path, monkeypatch):
    import json
    from openscribe import updater

    for var in ("OPENSCRIBE_BUILD_SHA", "OPENSCRIBE_BUILD_FULL_SHA", "OPENSCRIBE_BUILD_DATE", "OPENSCRIBE_BUILD_TAG", "OPENSCRIBE_BUILD_BRANCH"):
        monkeypatch.delenv(var, raising=False)

    # 1. Pure-Python .git/HEAD + refs fallback (simulating git CLI ownership/missing error)
    repo1 = tmp_path / "repo_git"
    data1 = tmp_path / "data_git"
    (repo1 / ".git" / "refs" / "heads").mkdir(parents=True)
    (repo1 / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (repo1 / ".git" / "refs" / "heads" / "main").write_text("abc1234deadbeef9876543210000111122223333\n", encoding="utf-8")
    monkeypatch.setattr(updater, "_run_git", lambda *a, **kw: None)
    b1 = updater.current_build_info(repo1, data1)
    assert b1["commit"] == "abc1234"
    assert b1["full_commit"] == "abc1234deadbeef9876543210000111122223333"
    assert b1["branch"] == "main"

    # 2. Docker/non-git checkout falling back cleanly to BUILD_INFO.json / data/build_info.json / .env
    repo2 = tmp_path / "repo_pkg"
    data2 = tmp_path / "data_pkg"
    repo2.mkdir()
    data2.mkdir()
    (data2 / "build_info.json").write_text(json.dumps({"commit": "7654fed", "full_commit": "7654fedcba9876543210"}), encoding="utf-8")
    b2 = updater.current_build_info(repo2, data2)
    assert b2["commit"] == "7654fed"
    assert b2["full_commit"] == "7654fedcba9876543210"

    # 3. Legacy host .env fallback when neither .git nor JSON metadata exists
    repo3 = tmp_path / "repo_env"
    data3 = tmp_path / "data_env"
    repo3.mkdir()
    data3.mkdir()
    (repo3 / ".env").write_text("OPENSCRIBE_BUILD_SHA=99aa88b\nOPENSCRIBE_BUILD_DATE=2026-12-20T00:00:00Z\n", encoding="utf-8")
    b3 = updater.current_build_info(repo3, data3)
    assert b3["commit"] == "99aa88b"
    assert b3["committed_at"] == "2026-12-20T00:00:00Z"


def test_usb_camera_serial_auto_rebind_and_reconnect_api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from openscribe.app import create_app
    from openscribe.cameras import gphoto2_driver
    from openscribe.cameras.base import CameraError, Shot
    from openscribe.config import Settings

    s = Settings(
        data_dir=str(tmp_path / "data"),
        cameras={
            **Settings().cameras,
            "left": Settings().cameras["left"].__class__(backend="gphoto2", port="usb:003,010", rotation=-90, serial="SN_LEFT_001", model="Canon EOS M50m2"),
            "right": Settings().cameras["right"].__class__(backend="gphoto2", port="usb:003,011", rotation=90, serial="SN_RIGHT_002", model="Canon EOS M50m2"),
        },
        scan_mode="book",
    )
    app = create_app(s)
    svc = app.state.station
    client = TestClient(app)

    # Bootstrapped admin & signed-in agent
    r = client.post("/api/auth/setup", json={"name": "Admin", "username": "admin", "password": "password123"}, headers={"X-OpenScribe": "1"})
    assert r.status_code == 200

    # Simulate USB device number shift AND port order swap on reconnect: SN_LEFT_001 moved to usb:003,081, SN_RIGHT_002 to usb:003,080
    moved = [
        {"model": "Canon EOS M50m2", "port": "usb:003,080", "serial": "SN_RIGHT_002"},
        {"model": "Canon EOS M50m2", "port": "usb:003,081", "serial": "SN_LEFT_001"},
    ]
    monkeypatch.setattr(gphoto2_driver, "detect_cameras_info", lambda fresh=False, include_serial=True: list(moved))
    monkeypatch.setattr(gphoto2_driver, "detect_cameras", lambda fresh=False: [(d["model"], d["port"]) for d in moved])
    monkeypatch.setattr(gphoto2_driver, "release_host_usb", lambda: None)
    monkeypatch.setattr(gphoto2_driver, "release_shell_sessions", lambda port_arg=None: None)

    def fake_capture(port: str, role: str, *, ptp_ip: bool = False, timeout: int = 30) -> Shot:
        if port in ("usb:003,010", "usb:003,011"):
            raise CameraError(f"{role} camera on {port} failed: Could not find the requested device on the USB port")
        return Shot(role, b"\xff\xd8\xff\xe0" + b"0" * 100, 0.1, f"{role}.jpg")

    monkeypatch.setattr(gphoto2_driver, "capture_via_gphoto2", fake_capture)

    # Capturing right when old ports vanished auto-rebinds BOTH roles strictly by serial and completes the shot
    shot_l = svc.rig.cameras["left"].capture()
    assert shot_l.role == "left"
    assert svc.s.cameras["left"].port == "usb:003,081"
    assert svc.s.cameras["right"].port == "usb:003,080"

    # Simulate another USB number shift tested via operator /api/cameras/reconnect
    moved2 = [
        {"model": "Canon EOS M50m2", "port": "usb:003,091", "serial": "SN_LEFT_001"},
        {"model": "Canon EOS M50m2", "port": "usb:003,092", "serial": "SN_RIGHT_002"},
    ]
    monkeypatch.setattr(gphoto2_driver, "detect_cameras_info", lambda fresh=False, include_serial=True: list(moved2))
    monkeypatch.setattr(gphoto2_driver, "detect_cameras", lambda fresh=False: [(d["model"], d["port"]) for d in moved2])

    rec = client.post("/api/cameras/reconnect", headers={"X-OpenScribe": "1"})
    assert rec.status_code == 200
    body = rec.json()
    assert body["rebound"]["left"]["old"] == "usb:003,081"
    assert body["rebound"]["left"]["new"] == "usb:003,091"
    assert body["rebound"]["right"]["new"] == "usb:003,092"
    assert all(c["ok"] for c in body["cameras"] if c["role"] in ("left", "right"))


def test_desktop_autostart_shortcut_creation(tmp_path, monkeypatch):
    import types
    import pwd
    from openscribe.__main__ import create_desktop_shortcut

    monkeypatch.setenv("HOME", str(tmp_path))
    lin = create_desktop_shortcut(platform_name="linux", url="http://127.0.0.1:8001", tray=True, autostart=True)
    assert lin.exists()
    autostart_lin = tmp_path / ".config" / "autostart" / lin.name
    assert autostart_lin.exists() and "tray --url" in autostart_lin.read_text()

    # Targeted --user install writes into that user's home directory even when run as another user (e.g. root)
    scribe_home = tmp_path / "home_scribe"
    scribe_home.mkdir()
    monkeypatch.setattr(pwd, "getpwnam", lambda u: types.SimpleNamespace(pw_dir=str(scribe_home), pw_uid=1000, pw_gid=1000))
    lin_u = create_desktop_shortcut(platform_name="linux", url="http://127.0.0.1:8001", tray=True, autostart=True, user="scribe")
    assert str(scribe_home) in str(lin_u)
    assert (scribe_home / ".config" / "autostart" / lin_u.name).exists()

    mac = create_desktop_shortcut(platform_name="darwin", url="http://127.0.0.1:8001", autostart=True)
    assert mac.exists()
    plist = tmp_path / "Library" / "LaunchAgents" / "org.servantsofknowledge.sok-openscribe.plist"
    assert plist.exists() and "<key>RunAtLoad</key><true/>" in plist.read_text()


def test_auto_preset_default_and_canny_page_edge_detection(tmp_path):
    import numpy as np
    from fastapi.testclient import TestClient
    from PIL import Image, ImageDraw
    from openscribe.app import create_app
    from openscribe.config import Settings

    s = Settings(data_dir=str(tmp_path / "data"), scan_mode="book")
    app = create_app(s)
    svc = app.state.station
    client = TestClient(app, headers={"X-OpenScribe": "1"})
    assert client.post("/api/auth/setup", json={"name": "Admin", "username": "admin", "password": "password123"}).status_code == 200

    # 1. Cue 2 Canny/gradient fallback detects a cream page over mid-grey platen (low brightness gap)
    arr = np.full((800, 600, 3), 178, dtype=np.uint8)
    arr[90:710, 75:525] = [194, 198, 200]  # only ~18 luma diff, crisp page edge border + text lines
    for y in range(150, 650, 28):
        arr[y : y + 4, 130:470] = 60
    box = svc._detect_crop(arr)
    assert box is not None
    x0, y0, x1, y1 = box
    assert 60 <= x0 <= 95 and 75 <= y0 <= 110 and 505 <= x1 <= 540 and 690 <= y1 <= 725

    # 2. Seed Book 1, lock laser preset, then create Book 2 -> preset is auto-applied & locked by default
    assert client.post("/api/items", json={"identifier": "edge-book-1", "title": "Edge 1"}).status_code == 201
    # Prepare Spread 0 + Spread 1 page shots on edge-book-1
    page_im = Image.new("RGB", (600, 800), (25, 25, 25))
    ImageDraw.Draw(page_im).rectangle([70, 80, 530, 720], fill=(242, 238, 228))
    import io
    buf = io.BytesIO()
    page_im.save(buf, "JPEG")
    b_bytes = buf.getvalue()
    svc.rig.cameras["left"]._next = [b_bytes] * 6
    svc.rig.cameras["right"]._next = [b_bytes] * 6
    assert client.post("/api/items/edge-book-1/shoot").status_code == 200  # Spread 0
    assert client.post("/api/items/edge-book-1/shoot").status_code == 200  # Spread 1
    svc._wait_processing("edge-book-1")

    # Auto-detect page edges & lock on Book 1 -> saves last_laser_crops.json preset
    ad = client.post("/api/items/edge-book-1/laser-crop", json={"auto_detect": True})
    assert ad.status_code == 200
    assert set(ad.json()["detected_sides"]) >= {"left", "right"}
    assert ad.json()["item"]["laser_crops"]["locked"] is True

    # Chunked parallel apply with skip_undo=True across multiple leaves preserves originals & crops cleanly
    ad2 = client.post("/api/items/edge-book-1/laser-crop", json={"apply": True, "apply_leaves": [1, 2, 3], "skip_undo": True})
    assert ad2.status_code == 200
    for lf in ad2.json()["item"]["leaves"]:
        if lf["leaf_number"] in (1, 2, 3):
            assert lf["has_original"] is True

    # Verify _detect_crop trims dark velvet background borders tightly even with faint edge specks
    import numpy as np
    canvas = np.full((500, 400, 3), 18, dtype=np.uint8)
    canvas[60:440, 50:350] = 235
    canvas[10:25, 10:25] = 200  # small stray reflection on dark cradle corner
    box = svc._detect_crop(canvas)
    assert box is not None and box[0] >= 40 and box[1] >= 45 and box[2] <= 360 and box[3] <= 450

    # Creating Book 2 automatically seeds and locks Book 1's laser preset by default
    b2_res = client.post("/api/items", json={"identifier": "edge-book-2", "title": "Edge 2"})
    assert b2_res.status_code == 201
    b2 = b2_res.json()
    assert b2["laser_crops"]["locked"] is True
    assert b2["laser_crops"]["auto_preset"] is True
    assert b2["laser_crops"]["preset_from"] == "edge-book-1"
    assert b2["laser_workflow"]["stage"] == "locked"


def test_edit_book_identifier(tmp_path):
    from fastapi.testclient import TestClient
    from openscribe.app import create_app
    from openscribe.config import Settings

    s = Settings(data_dir=str(tmp_path / "data"), scan_mode="book")
    app = create_app(s)
    svc = app.state.station
    client = TestClient(app, headers={"X-OpenScribe": "1"})
    assert client.post("/api/auth/setup", json={"name": "Admin", "username": "admin", "password": "password123"}).status_code == 200

    assert client.post("/api/items", json={"identifier": "old.book.id", "title": "Rename Test"}).status_code == 201
    assert client.post("/api/items", json={"identifier": "other.book.id", "title": "Existing Book"}).status_code == 201
    assert client.post("/api/items/old.book.id/shoot").status_code == 200
    assert client.post("/api/items/old.book.id/shoot").status_code == 200
    assert client.post("/api/items/old.book.id/shoot").status_code == 200
    assert client.patch("/api/items/old.book.id/leaves/5", json={"page_type": "Color Card"}).status_code == 200

    # Reject invalid / out-of-range / duplicate identifiers before modifying anything
    assert client.patch("/api/items/old.book.id", json={"identifier": "bad id!"}).status_code == 422
    assert client.patch("/api/items/old.book.id", json={"identifier": "abcd"}).status_code == 422      # < 5 chars (IA min)
    assert client.patch("/api/items/old.book.id", json={"identifier": "a" * 81}).status_code == 422   # > 80 chars (recommended IA max)
    assert client.patch("/api/items/old.book.id", json={"identifier": ".starts.dot"}).status_code == 422
    assert client.post("/api/items", json={"identifier": "ab12", "title": "Too Short"}).status_code == 422
    assert client.post("/api/items", json={"identifier": "b" * 81, "title": "Too Long"}).status_code == 422
    assert client.post("/api/items", json={"identifier": "a1234", "title": "Min Valid"}).status_code == 201
    assert client.post("/api/items", json={"identifier": "a" * 80, "title": "Max Valid"}).status_code == 201
    assert client.patch("/api/items/old.book.id", json={"identifier": "other.book.id"}).status_code == 409

    # Rename via Details PATCH (workspace stays anchored at the permanent UUID directory)
    uuid_dir = svc.item_dir("old.book.id")
    r = client.patch("/api/items/old.book.id", json={"identifier": "new.book.id", "title": "Renamed Title"})
    assert r.status_code == 200
    body = r.json()
    assert body["identifier"] == "new.book.id"
    assert body["title"] == "Renamed Title"
    assert len(body["leaves"]) == 6
    assert client.get("/api/items/old.book.id").status_code == 404
    assert not svc.item_dir("old.book.id").exists()
    assert svc.item_dir("new.book.id") == uuid_dir
    assert (svc.item_dir("new.book.id") / "capture" / "0000.jpg").exists()
    assert client.get("/api/items/new.book.id/leaves/0/image").status_code == 200

    # Rename via confirm-metadata shortcut
    r2 = client.post("/api/items/new.book.id/confirm-metadata", json={"fields": {"identifier": "final.book.id"}})
    assert r2.status_code == 200
    assert r2.json()["identifier"] == "final.book.id"
    assert not svc.item_dir("new.book.id").exists()
    assert svc.item_dir("final.book.id") == uuid_dir

    # Finish & package uses the new identifier for output files, and locks further renames
    assert client.post("/api/items/final.book.id/finish").status_code == 200
    pkg = client.post("/api/items/final.book.id/package")
    assert pkg.status_code == 200
    out = client.get("/api/items/final.book.id/output").json()
    assert any(f["name"] == "final.book.id_jp2.zip" and f["size"] > 0 for f in out["files"])
    assert client.patch("/api/items/final.book.id", json={"identifier": "too.late.id"}).status_code == 409


def test_operator_remove_book_from_queue(tmp_path):
    from fastapi.testclient import TestClient
    from openscribe.app import create_app
    from openscribe.config import Settings

    s = Settings(data_dir=str(tmp_path / "data"), scan_mode="book")
    app = create_app(s)
    svc = app.state.station
    admin_client = TestClient(app, headers={"X-OpenScribe": "1"})
    assert admin_client.post("/api/auth/setup", json={"name": "Admin", "username": "admin", "password": "password123"}).status_code == 200
    assert admin_client.post("/api/agents", json={"name": "Operator", "username": "op1", "password": "op-password-123", "role": "agent"}).status_code == 201

    op_client = TestClient(app, headers={"X-OpenScribe": "1"})
    assert op_client.post("/api/auth/login", json={"username": "op1", "password": "op-password-123"}).status_code == 200

    assert op_client.post("/api/items", json={"identifier": "test.queue.item", "title": "Test Item"}).status_code == 201
    assert op_client.post("/api/items/test.queue.item/shoot").status_code == 200
    # Simulate a staged copy in scribe_books as well
    staged = svc.local_books_dir() / "test.queue.item"
    staged.mkdir(parents=True, exist_ok=True)
    (staged / "test.txt").write_text("temp")

    # Refuse deletion if actively packaging
    with svc._jobs_lock:
        svc._pkg_jobs["test.queue.item"] = {"state": "running", "detail": "Packaging…"}
    assert op_client.delete("/api/items/test.queue.item").status_code == 409
    with svc._jobs_lock:
        svc._pkg_jobs.pop("test.queue.item", None)

    # Non-admin operator removes test item cleanly
    del_res = op_client.delete("/api/items/test.queue.item")
    assert del_res.status_code == 200
    assert del_res.json()["deleted"] == "test.queue.item"
    assert not svc.item_dir("test.queue.item").exists()
    assert not staged.exists()
    assert op_client.get("/api/items/test.queue.item").status_code == 404
    assert all(x["identifier"] != "test.queue.item" for x in op_client.get("/api/items").json())


def test_book_size_detected_from_laser_border(tmp_path):
    import io
    from fastapi.testclient import TestClient
    from PIL import Image, ImageDraw
    from openscribe.app import create_app
    from openscribe.config import Settings

    # Disable auto_crop_on_capture so leaves start uncropped, then lock laser borders
    s = Settings(data_dir=str(tmp_path / "data"), scan_mode="book", sim_size=(2400, 1800), auto_crop_on_capture=False)
    app = create_app(s)
    svc = app.state.station
    client = TestClient(app, headers={"X-OpenScribe": "1"})
    assert client.post("/api/auth/setup", json={"name": "Admin", "username": "admin", "password": "password123"}).status_code == 200
    assert client.post("/api/items", json={"identifier": "laser.size.book", "title": "Laser Size Test", "ppi": 254}).status_code == 201

    assert client.post("/api/items/laser.size.book/shoot").status_code == 200  # Spread 0 (Color Card + Cover)
    assert client.post("/api/items/laser.size.book/shoot").status_code == 200  # Spread 1 (Normal pages)
    svc._wait_processing("laser.size.book")

    # Auto-detect laser borders even with apply=False -> computes ~144 x 216 mm book size immediately from laser crop
    ad = client.post("/api/items/laser.size.book/laser-crop", json={"auto_detect": True, "apply": False})
    assert ad.status_code == 200
    bsize = ad.json()["item"]["book_size"]
    assert bsize is not None
    assert 138.0 <= bsize["width_mm"] <= 152.0 and 206.0 <= bsize["height_mm"] <= 220.0
    assert bsize["format"] in ("A5", "Demi Octavo", "Digest (Half-Letter)")

    # Updating laser outline box manually (e.g. 1397 x 2159 px at 254 PPI -> 5.50 x 8.50 in Digest) updates book size
    # 1397/1800 = 0.7761 width, 2159/2400 = 0.8996 height -> exact Digest (5.5 x 8.5 in)
    upd = client.post("/api/items/laser.size.book/laser-crop", json={
        "boxes": {"left": [0.112, 0.0502, 0.8881, 0.9498], "right": [0.112, 0.0502, 0.8881, 0.9498]},
        "locked": True,
        "apply": False,
    })
    assert upd.status_code == 200
    bsize2 = upd.json()["item"]["book_size"]
    assert bsize2 is not None
    assert abs(bsize2["width_in"] - 5.5) <= 0.05 and abs(bsize2["height_in"] - 8.5) <= 0.05


def test_locked_laser_skips_re_detect_and_uses_dedicated_pools(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from openscribe.app import create_app
    from openscribe.config import Settings

    s = Settings(data_dir=str(tmp_path / "data"), scan_mode="book")
    app = create_app(s)
    svc = app.state.station
    client = TestClient(app, headers={"X-OpenScribe": "1"})
    assert client.post("/api/auth/setup", json={"name": "Admin", "username": "admin", "password": "password123"}).status_code == 200
    assert svc._capture_pool is not svc._pool
    assert svc._proc_pool is not svc._pool

    assert client.post("/api/items", json={"identifier": "fast.scan.book", "title": "Fast Scan"}).status_code == 201
    assert client.post("/api/items/fast.scan.book/shoot").status_code == 200  # Spread 0
    assert client.post("/api/items/fast.scan.book/shoot").status_code == 200  # Spread 1
    svc._wait_processing("fast.scan.book")

    # Lock laser outline
    assert client.post("/api/items/fast.scan.book/laser-crop", json={
        "boxes": {"left": [0.1, 0.1, 0.9, 0.9], "right": [0.1, 0.1, 0.9, 0.9]},
        "locked": True,
        "apply": False,
    }).status_code == 200

    calls = {"detect_crop": 0, "detect_laser": 0}
    orig_dc = svc._detect_crop
    orig_dl = svc._detect_laser_box
    monkeypatch.setattr(svc, "_detect_crop", lambda *a, **kw: (calls.__setitem__("detect_crop", calls["detect_crop"] + 1) or orig_dc(*a, **kw)))
    monkeypatch.setattr(svc, "_detect_laser_box", lambda *a, **kw: (calls.__setitem__("detect_laser", calls["detect_laser"] + 1) or orig_dl(*a, **kw)))

    # Spread 2 & Spread 3 with locked laser -> should never re-run _detect_crop or _detect_laser_box
    r2 = client.post("/api/items/fast.scan.book/shoot")
    assert r2.status_code == 200
    assert all(l["processing"] is True for l in r2.json())
    r3 = client.post("/api/items/fast.scan.book/shoot")
    assert r3.status_code == 200
    svc._wait_processing("fast.scan.book")
    assert calls["detect_crop"] == 0
    assert calls["detect_laser"] == 0


def test_batch_spread_process_single_click(tmp_path):
    from fastapi.testclient import TestClient
    from openscribe.app import create_app
    from openscribe.config import Settings

    s = Settings(data_dir=str(tmp_path / "data"), scan_mode="book", sim_size=(1800, 1400), auto_crop_on_capture=False, background_process=False)
    app = create_app(s)
    client = TestClient(app, headers={"X-OpenScribe": "1"})
    assert client.post("/api/auth/setup", json={"name": "Admin", "username": "admin", "password": "password123"}).status_code == 200
    assert client.post("/api/items", json={"identifier": "spread.batch.book", "title": "Spread Batch"}).status_code == 201
    assert client.post("/api/items/spread.batch.book/shoot").status_code == 200  # Spread 0 (Color Card + Cover)
    assert client.post("/api/items/spread.batch.book/shoot").status_code == 200  # Spread 1 (Leaves 2 & 3)

    # Single-click auto-crop across both leaves [2, 3] together
    res_crop = client.post("/api/items/spread.batch.book/leaves/process", json={"leaves": [2, 3], "action": "auto_crop"})
    assert res_crop.status_code == 200
    leaves_by_n = {l["leaf_number"]: l for l in res_crop.json()["item"]["leaves"]}
    assert leaves_by_n[2]["has_original"] is True and leaves_by_n[3]["has_original"] is True

    # Single-click restore raw across both leaves [2, 3] together
    res_reset = client.post("/api/items/spread.batch.book/leaves/process", json={"leaves": [2, 3], "action": "reset"})
    assert res_reset.status_code == 200
    leaves_by_n = {l["leaf_number"]: l for l in res_reset.json()["item"]["leaves"]}
    assert leaves_by_n[2]["has_original"] is False and leaves_by_n[3]["has_original"] is False

    # Individual leaf auto-crop affects only the chosen leaf
    res_one = client.post("/api/items/spread.batch.book/leaves/2/process", json={"action": "auto_crop"})
    assert res_one.status_code == 200
    leaves_by_n = {l["leaf_number"]: l for l in res_one.json()["item"]["leaves"]}
    assert leaves_by_n[2]["has_original"] is True and leaves_by_n[3]["has_original"] is False


def test_multilingual_identifier_generation_and_prefix_limits(tmp_path):
    from fastapi.testclient import TestClient
    from openscribe.app import create_app
    from openscribe.config import Settings
    from openscribe.identifier_gen import IDENTIFIER_RE, compose_identifier

    s = Settings(data_dir=str(tmp_path / "data"), scan_mode="book")
    app = create_app(s)
    client = TestClient(app, headers={"X-OpenScribe": "1"})
    assert client.post("/api/auth/setup", json={"name": "Admin", "username": "admin", "password": "password123"}).status_code == 200

    # 1. Kannada + Devanagari + Tamil + accented Unicode transliteration with prefix
    kn = client.get("/api/items/suggest-identifier", params={"title": "ಕನ್ನಡ ಸಾಹಿತ್ಯ ಚರಿತ್ರೆ", "prefix": "rkas.1265."})
    assert kn.status_code == 200
    kn_id = kn.json()["identifier"]
    assert kn_id.startswith("rkas.1265.kannada-sahitya-charitre-")
    assert IDENTIFIER_RE.match(kn_id) and 5 <= len(kn_id) <= 80
    assert kn.json()["non_ascii_input"] is True

    hi = client.get("/api/items/suggest-identifier", params={"title": "श्रीमद्भगवद्गीता", "prefix": "sok"})
    assert hi.status_code == 200
    hi_id = hi.json()["identifier"]
    assert hi_id.startswith("sok.shrimadbhagavadgita-") and IDENTIFIER_RE.match(hi_id)

    # 2. Extreme title + long prefix stays strictly within Internet Archive recommended 5..80 limit
    long_res = client.get("/api/items/suggest-identifier", params={"title": "ವಾಯು " * 40, "prefix": "rkas.very.long.prefix." * 3})
    assert long_res.status_code == 200
    lid = long_res.json()["identifier"]
    assert IDENTIFIER_RE.match(lid) and len(lid) <= 80

    # 3. Creating books without explicit identifier auto-generates unique transliterated IDs even for identical titles
    b1 = client.post("/api/items", json={"title": "ವಾಯು", "identifier_prefix": "sok."})
    b2 = client.post("/api/items", json={"title": "ವಾಯು", "identifier_prefix": "sok."})
    assert b1.status_code == 201 and b2.status_code == 201
    id1, id2 = b1.json()["identifier"], b2.json()["identifier"]
    assert id1 != id2
    assert id1.startswith("sok.vayu-") and id2.startswith("sok.vayu-")
    assert IDENTIFIER_RE.match(id1) and IDENTIFIER_RE.match(id2)


def test_books_page_exposes_created_and_modified_timestamps_and_ui_controls(tmp_path):
    from fastapi.testclient import TestClient
    from openscribe.app import create_app
    from openscribe.config import Settings

    s = Settings(data_dir=tmp_path / "data", sim_size=(300, 200))
    client = TestClient(create_app(s), headers={"X-OpenScribe": "1"})
    assert client.post("/api/auth/setup", json={"username": "admin", "name": "Admin", "password": "secret-pass"}).status_code == 200

    b1 = client.post("/api/items", json={"identifier": "sok.first.book", "title": "First"}).json()
    b2 = client.post("/api/items", json={"identifier": "sok.second.book", "title": "Second"}).json()
    assert b1["created_at"] and b1["updated_at"]

    items = client.get("/api/items").json()
    by_id = {x["identifier"]: x for x in items}
    assert set(by_id) == {"sok.first.book", "sok.second.book"}
    assert by_id["sok.first.book"]["created_at"] <= by_id["sok.second.book"]["created_at"]
    assert by_id["sok.first.book"]["operator"] == "admin"

    html = client.get("/").text
    for marker in (
        "Date created", "Last modified", 'id="booksSort"', 'id="booksDateField"', 'id="booksDateFrom"',
        'id="editNewIdentBtn"', 'id="detailEditIdentBtn"', 'id="metaEditIdentBtn"', 'id="portalPendingAlert"',
        'data-copy-id=', 'id="copyHeaderIdentBtn"', 'id="detailCopyIdentBtn"', 'id="metaCopyIdentBtn"',
        'async function copyText(', '⇧R', '<kbd>U</kbd>', "key === 'Delete' || key === 'Backspace') && reviewing()",
        'function syncStripScroll()', 'syncStripScroll();', '.tile.showing',
    ):
        assert marker in html
    assert '<th>Operator</th>' not in html


def test_uuid_workspace_rename_with_stray_folder_and_migration(tmp_path):
    from fastapi.testclient import TestClient
    from openscribe.app import create_app
    from openscribe.config import Settings
    from openscribe.service import Station
    from openscribe.store import Store

    # 1. Stray folder named after target identifier must never block renaming or Portal UUID sync
    live_dir = tmp_path / "live"
    s1 = Settings(data_dir=str(live_dir), local_books_dir=str(tmp_path / "live_books"), scan_mode="book", background_process=False)
    app = create_app(s1)
    svc = app.state.station
    c = TestClient(app, headers={"X-OpenScribe": "1"})
    assert c.post("/api/auth/setup", json={"name": "Admin", "username": "admin", "password": "password123"}).status_code == 200

    made = c.post("/api/items", json={"identifier": "sok.air.initial", "title": "All India Reporter"}).json()
    uid = made["id"]
    assert svc._UUID_RE.match(uid)
    assert svc.item_dir("sok.air.initial") == live_dir / "items" / uid
    assert json.loads((live_dir / "items" / uid / "item.json").read_text())["identifier"] == "sok.air.initial"

    # Simulate an unlinked leftover directory on disk with the desired identifier name
    stray = live_dir / "items" / "alf.the-all-india-reporter-vol-79-1992"
    stray.mkdir(parents=True, exist_ok=True)
    (stray / "leftover.txt").write_text("old", encoding="utf-8")

    r_ren = c.patch("/api/items/sok.air.initial", json={"identifier": "alf.the-all-india-reporter-vol-79-1992"})
    assert r_ren.status_code == 200, r_ren.text
    assert r_ren.json()["identifier"] == "alf.the-all-india-reporter-vol-79-1992"
    assert svc.item_dir("alf.the-all-india-reporter-vol-79-1992") == live_dir / "items" / uid
    assert json.loads((live_dir / "items" / uid / "item.json").read_text())["identifier"] == "alf.the-all-india-reporter-vol-79-1992"
    serialized = svc.portal._serialize_book(svc.store.get_item_by_id(uid))
    assert serialized["item_uuid"] == uid and serialized["identifier"] == "alf.the-all-india-reporter-vol-79-1992"

    # Collision dir sharing renamed identifier merges missing files cleanly; unlinked dir is quarantined
    unlinked = live_dir / "items" / "unlinked.stray.scan"
    unlinked.mkdir(parents=True, exist_ok=True)
    (unlinked / "junk.txt").write_text("stray", encoding="utf-8")
    dry = svc.migrate_uuid_storage(dry_run=True)
    assert [m["identifier"] for m in dry["merged"]] == ["alf.the-all-india-reporter-vol-79-1992"]
    assert [o["folder"] for o in dry["orphaned"]] == ["unlinked.stray.scan"]
    assert stray.exists() and unlinked.exists()
    live_mig = svc.migrate_uuid_storage(dry_run=False)
    assert [m["identifier"] for m in live_mig["merged"]] == ["alf.the-all-india-reporter-vol-79-1992"]
    assert [o["folder"] for o in live_mig["orphaned"]] == ["unlinked.stray.scan"]
    assert not stray.exists() and not unlinked.exists()
    assert (live_dir / "items" / uid / "leftover.txt").exists()
    quarantined = list((live_dir / "orphan_items").glob("unlinked.stray.scan_*/junk.txt"))
    assert len(quarantined) == 1

    # 2. Legacy Station startup migration: non-UUID DB id, legacy item/<ident>/, collision merge, empty stray & orphan
    leg_root = tmp_path / "legacy"
    leg_root.mkdir(parents=True)
    store = Store(leg_root / "station.db")
    legacy_book = store.create_item(
        id="legacyhex123", identifier="sok.legacy.book1", title="Legacy Scan",
        collection_set="ServantsOfKnowledge-Print", operator="op1", state="scribing",
    )
    store.add_event("legacyhex123", "identifier_assigned", operator="op1")
    coll_uid = "11111111-2222-4333-8444-555555555555"
    store.create_item(
        id=coll_uid, identifier="sok.collision.book2", title="Collision Book",
        collection_set="ServantsOfKnowledge-Print", operator="op1", state="scribing",
    )
    with store.conn() as db:
        db.execute("UPDATE items SET updated_at = 100.0")

    (leg_root / "items" / "sok.legacy.book1" / "capture").mkdir(parents=True)
    (leg_root / "items" / "sok.legacy.book1" / "capture" / "0000.jpg").write_bytes(b"LEGACY-JPG")
    (leg_root / "items" / coll_uid / "capture").mkdir(parents=True)
    (leg_root / "items" / coll_uid / "capture" / "0000.jpg").write_bytes(b"NEW-CAP")
    (leg_root / "items" / "sok.collision.book2" / "capture").mkdir(parents=True)
    (leg_root / "items" / "sok.collision.book2" / "capture" / "0000.jpg").write_bytes(b"OLD-CAP")
    (leg_root / "items" / "sok.collision.book2" / "raw").mkdir(parents=True)
    (leg_root / "items" / "sok.collision.book2" / "raw" / "0000.jpg").write_bytes(b"OLD-RAW")
    (leg_root / "items" / "empty.leftover.dir").mkdir(parents=True)
    (leg_root / "items" / "stray.nonempty.dir").mkdir(parents=True)
    (leg_root / "items" / "stray.nonempty.dir" / "notes.txt").write_text("orphan", encoding="utf-8")

    # Dry-run inspection first without Station.__init__ auto-migration
    raw_st = Station.__new__(Station)
    raw_st.s = Settings(data_dir=str(leg_root))
    raw_st.root = leg_root
    raw_st.store = store
    dry_res = raw_st.migrate_uuid_storage(dry_run=True)
    assert dry_res["uuids_backfilled"] == 1
    assert [m["identifier"] for m in dry_res["migrated"]] == ["sok.legacy.book1"]
    assert [m["identifier"] for m in dry_res["merged"]] == ["sok.collision.book2"]
    assert dry_res["cleaned_empty"] == ["empty.leftover.dir"]
    assert [o["folder"] for o in dry_res["orphaned"]] == ["stray.nonempty.dir"]
    assert (leg_root / "items" / "sok.legacy.book1" / "capture" / "0000.jpg").exists()

    # Boot real Station: runs migration automatically & idempotently
    leg_station = Station(Settings(data_dir=str(leg_root), scan_mode="book"))
    migrated_book = leg_station.store.get_item("sok.legacy.book1")
    assert migrated_book and leg_station._UUID_RE.match(migrated_book["id"])
    assert migrated_book["updated_at"] > 100.0
    assert (leg_root / "items" / migrated_book["id"] / "capture" / "0000.jpg").read_bytes() == b"LEGACY-JPG"
    assert json.loads((leg_root / "items" / migrated_book["id"] / "item.json").read_text())["uuid"] == migrated_book["id"]
    assert not (leg_root / "items" / "sok.legacy.book1").exists()
    assert not (leg_root / "items" / "sok.collision.book2").exists()
    assert (leg_root / "items" / coll_uid / "capture" / "0000.jpg").read_bytes() == b"NEW-CAP"
    assert (leg_root / "items" / coll_uid / "raw" / "0000.jpg").read_bytes() == b"OLD-RAW"
    assert not (leg_root / "items" / "empty.leftover.dir").exists()
    assert not (leg_root / "items" / "stray.nonempty.dir").exists()
    assert len(list((leg_root / "orphan_items").glob("stray.nonempty.dir_*/notes.txt"))) == 1

    # Second run is a complete no-op
    noop = leg_station.migrate_uuid_storage(dry_run=False)
    assert noop["uuids_backfilled"] == 0 and noop["migrated"] == [] and noop["merged"] == [] and noop["orphaned"] == []


def test_scan_duration_tracking_and_ui(tmp_path):
    client = signed_in_client(tmp_path)
    svc = client.app.state.station
    client.post("/api/items", json={"identifier": "sok.time.empty", "title": "Not Scanned"})
    client.post("/api/items", json={"identifier": "sok.time.book1", "title": "Timed Book"})
    for _ in range(3):
        assert client.post("/api/items/sok.time.book1/shoot").status_code == 200  # 6 leaves (0..5)

    # Set known leaf timestamps: 0..3 captured 30s apart over 90s, then a 30m break (>600s), then 4..5 60s later -> active 150s, span 1950s
    item = svc.store.get_item("sok.time.book1")
    ts_values = [1000.0, 1030.0, 1060.0, 1090.0, 2890.0, 2950.0]
    with svc.store.conn() as db:
        for idx, tval in enumerate(ts_values):
            db.execute("UPDATE leaves SET captured_at = ? WHERE item_id = ? AND leaf_number = ?", (tval, item["id"], idx))

    detail = client.get("/api/items/sok.time.book1").json()
    assert detail["scan_seconds"] == 150.0
    assert detail["scan_span_seconds"] == 1950.0
    assert detail["scan_timing"]["breaks"] == 1
    assert detail["scan_timing"]["pages_per_min"] == 2.0  # 5 non-Color-Card pages / 2.5 min

    listed = {b["identifier"]: b for b in client.get("/api/items").json()}
    assert listed["sok.time.book1"]["scan_seconds"] == 150.0
    assert listed["sok.time.empty"]["scan_seconds"] is None

    serialized = svc.portal._serialize_book(svc.store.get_item("sok.time.book1"))
    assert serialized["scan_seconds"] == 150.0 and serialized["scan_span_seconds"] == 1950.0

    html = client.get("/").text
    for marker in ('>Scan time</th>', '<h3>Capture timing</h3>', 'fmtScanDur(', 'scanTimeTitle('):
        assert marker in html


def test_missed_pages_highlighting_and_zero_retake_crop_shift(tmp_path, monkeypatch):
    import io
    from PIL import Image, ImageDraw
    from openscribe.cameras.base import Shot
    client = signed_in_client(tmp_path, auto_crop_on_capture=True, auto_deskew_on_capture=False, background_process=False)
    svc = client.app.state.station
    client.post("/api/items", json={"identifier": "sok.shift.missed", "title": "Shift & Missed"})
    base = "/api/items/sok.shift.missed"

    def make_page(px0, py0, px1, py1, role="left"):
        im = Image.new("RGB", (600, 900), (22, 22, 22))
        d = ImageDraw.Draw(im)
        d.rectangle([px0, py0, px1, py1], fill=(242, 238, 228))
        raw = im.transpose(Image.Transpose.ROTATE_270 if role == "left" else Image.Transpose.ROTATE_90)
        buf = io.BytesIO()
        raw.save(buf, "JPEG", quality=95)
        return buf.getvalue()

    queues = {
        "left": [make_page(90, 90, 510, 810, "left"), make_page(90, 90, 510, 810, "left"), make_page(114, 117, 534, 837, "left")],
        "right": [make_page(90, 90, 510, 810, "right"), make_page(90, 90, 510, 810, "right"), make_page(114, 117, 534, 837, "right")],
    }
    for role in ("left", "right"):
        cam = svc.rig.cameras[role]
        monkeypatch.setattr(cam, "capture", lambda scene=None, r=role: Shot(r, queues[r].pop(0), 0.01, f"{r}.jpg"))

    # Shoot Spread 0 (Color Card + Cover), Spread 1 (centered page [90, 90, 510, 810])
    assert client.post(f"{base}/shoot").status_code == 200  # leaves 0, 1
    assert client.post(f"{base}/shoot").status_code == 200  # leaves 2, 3

    # Lock equal laser box [0.15, 0.10, 0.85, 0.90] (width=420, height=720)
    lk = client.post(f"{base}/laser-crop", json={
        "boxes": {"left": [0.15, 0.10, 0.85, 0.90], "right": [0.15, 0.10, 0.85, 0.90]},
        "locked": True, "equalize": True, "apply": True,
    })
    assert lk.status_code == 200

    # Spread 2 shifts slightly right & down (+24px,+27px -> [114, 117, 534, 837]): locked window tracks shift while keeping exact 420x720 size!
    assert client.post(f"{base}/shoot").status_code == 200  # leaves 4, 5
    after_s2 = client.get(base).json()
    l4 = after_s2["leaves"][4]
    assert l4["width"] == 420 and l4["height"] == 720
    # Verify outer edges of shifted crop stay bright paper (not dark border from rigid unshifted box)
    cap4 = Image.open(io.BytesIO(client.get(f"{base}/leaves/4/image").content))
    assert cap4.getpixel((cap4.width - 8, cap4.height // 2))[0] > 180
    assert cap4.getpixel((8, cap4.height // 2))[0] > 180

    # Manual re-crop via action="crop" + suggest-crop operates against untouched raw/originals (no retake required!)
    sug = client.get(f"{base}/leaves/4/suggest-crop").json()
    assert sug["using_raw"] is True
    # Expand crop wider around full raw frame (460x760 -> [80/600, 80/900, 540/600, 840/900])
    rc = client.post(f"{base}/leaves/4/process", json={"action": "crop", "crop_box": [80/600, 80/900, 540/600, 840/900]})
    assert rc.status_code == 200 and rc.json()["changed"] is True
    l4_recrop = rc.json()["item"]["leaves"][4]
    assert l4_recrop["width"] == 460 and l4_recrop["height"] == 760

    # Missed / mismatched page numbers surface in item_progress pagination_check & UI Missed pages filter
    client.patch(f"{base}/leaves/2", json={"printed_page": 10})
    client.patch(f"{base}/leaves/3", json={"printed_page": 13})  # missing p. 11-12
    prog = client.get(f"{base}/progress").json()
    assert prog["pagination_check"]["status"] == "gap"
    assert prog["pagination_check"]["gaps"][0]["after_leaf"] == 2
    assert prog["pagination_check"]["gaps"][0]["before_leaf"] == 3

    html = client.get("/").text
    for marker in ('leafPaginationIssues(', "pageFilter === 'missed'", 'Missed pages', 'cropShowsRawFor', 'Apply to book &amp; Lock'):
        assert marker in html




    # Metadata field grouping: Identifier stays at top; Title/Creator/Publisher/Date/Language/ISBN together before Volume/Collection set
    new_form = html.split('<form class="grid" id="new">', 1)[1].split('</form>', 1)[0]
    for prev_label, next_label in [
        ('name="identifier"', 'name="title"'),
        ('name="title"', 'name="creator"'),
        ('name="creator"', 'name="publisher"'),
        ('name="publisher"', 'name="date"'),
        ('name="date"', 'name="language"'),
        ('name="language"', 'name="isbn"'),
        ('name="isbn"', 'name="collection_set"'),
    ]:
        assert new_form.index(prev_label) < new_form.index(next_label)

    details_form = html.split("function detailsTab()", 1)[1].split("/* output tab */", 1)[0]
    for prev_f, next_f in [
        ('name="identifier"', "'title'"),
        ("'title'", "'creator'"),
        ("'creator'", "'publisher'"),
        ("'publisher'", "'date'"),
        ("'date'", "'language'"),
        ("'language'", 'name="isbn"'),
        ('name="isbn"', "'volume'"),
    ]:
        assert details_form.index(prev_f) < details_form.index(next_f)


def test_auto_detect_locks_equal_spread_crops_and_persists_to_subsequent_spreads(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from openscribe.app import create_app
    from openscribe.config import Settings

    s = Settings(data_dir=str(tmp_path / "data"), scan_mode="book", sim_size=(1800, 1400), auto_crop_on_capture=False, background_process=False)
    app = create_app(s)
    svc = app.state.station
    client = TestClient(app, headers={"X-OpenScribe": "1"})
    assert client.post("/api/auth/setup", json={"name": "Admin", "username": "admin", "password": "password123"}).status_code == 200
    assert client.post("/api/items", json={"identifier": "equal.laser.book", "title": "Equal Laser"}).status_code == 201
    assert client.post("/api/items/equal.laser.book/shoot").status_code == 200  # Spread 0: Color Card + Cover
    assert client.post("/api/items/equal.laser.book/shoot").status_code == 200  # Spread 1: Leaves 2 & 3

    detect_calls = []
    boxes_seq = [[0.10, 0.10, 0.70, 0.80], [0.20, 0.15, 0.70, 0.90]]

    def fake_detect(img, mode=None):
        h, w = img.shape[:2]
        detect_calls.append((w, h))
        b = boxes_seq[min(len(detect_calls) - 1, 1)]
        return [round(b[0] * w), round(b[1] * h), round(b[2] * w), round(b[3] * h)]

    monkeypatch.setattr(svc, "_detect_crop", fake_detect)

    # Auto-detect edges directly from Spread 1 -> must lock equal-sized Left & Right outlines
    res = client.post("/api/items/equal.laser.book/laser-crop", json={
        "auto_detect": True,
        "locked": True,
        "apply": True,
        "equalize": True,
        "detect_leaves": [2, 3],
        "apply_leaves": [2, 3],
    })
    assert res.status_code == 200
    item = res.json()["item"]
    lc = item["laser_crops"]
    assert lc["locked"] is True
    lw = lc["left"][2] - lc["left"][0]
    lh = lc["left"][3] - lc["left"][1]
    rw = lc["right"][2] - lc["right"][0]
    rh = lc["right"][3] - lc["right"][1]
    assert abs(lw - rw) < 1e-4 and abs(lh - rh) < 1e-4
    assert abs(lw - 0.60) < 1e-2 and abs(lh - 0.75) < 1e-2

    leaves_by_n = {l["leaf_number"]: l for l in item["leaves"]}
    assert abs(leaves_by_n[2]["width"] - leaves_by_n[3]["width"]) <= 2
    assert abs(leaves_by_n[2]["height"] - leaves_by_n[3]["height"]) <= 2

    # Turn auto-crop on capture ON and shoot Spread 2 (Leaves 4 & 5): must NOT re-detect edges and must keep equal sizes!
    assert client.post("/api/station/capture-pipeline", json={"auto_crop_on_capture": True}).status_code == 200
    detect_calls.clear()
    assert client.post("/api/items/equal.laser.book/shoot").status_code == 200
    assert detect_calls == []
    book2 = client.get("/api/items/equal.laser.book").json()
    b2_by_n = {l["leaf_number"]: l for l in book2["leaves"]}
    assert b2_by_n[4]["width"] == b2_by_n[5]["width"] == leaves_by_n[2]["width"]
    assert b2_by_n[4]["height"] == b2_by_n[5]["height"] == leaves_by_n[2]["height"]


def test_batch_auto_crop_spread_locks_equal_outline_for_next_spread(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from openscribe.app import create_app
    from openscribe.config import Settings

    s = Settings(data_dir=str(tmp_path / "data"), scan_mode="book", sim_size=(1800, 1400), auto_crop_on_capture=False, background_process=False)
    app = create_app(s)
    svc = app.state.station
    client = TestClient(app, headers={"X-OpenScribe": "1"})
    assert client.post("/api/auth/setup", json={"name": "Admin", "username": "admin", "password": "password123"}).status_code == 200
    assert client.post("/api/items", json={"identifier": "batch.lock.book", "title": "Batch Lock"}).status_code == 201
    assert client.post("/api/items/batch.lock.book/shoot").status_code == 200
    assert client.post("/api/items/batch.lock.book/shoot").status_code == 200  # Leaves 2 & 3

    calls = []
    boxes_seq = [[0.12, 0.08, 0.72, 0.88], [0.18, 0.14, 0.68, 0.86]]

    def fake_detect(img, mode=None):
        h, w = img.shape[:2]
        calls.append((w, h))
        b = boxes_seq[min(len(calls) - 1, 1)]
        return [round(b[0] * w), round(b[1] * h), round(b[2] * w), round(b[3] * h)]

    monkeypatch.setattr(svc, "_detect_crop", fake_detect)

    res = client.post("/api/items/batch.lock.book/leaves/process", json={"leaves": [2, 3], "action": "auto_crop"})
    assert res.status_code == 200
    item = res.json()["item"]
    assert item["laser_crops"]["locked"] is True
    by_n = {l["leaf_number"]: l for l in item["leaves"]}
    assert abs(by_n[2]["width"] - by_n[3]["width"]) <= 2
    assert abs(by_n[2]["height"] - by_n[3]["height"]) <= 2

    # Next spread inherits locked equal crop when auto_crop_on_capture is enabled
    assert client.post("/api/station/capture-pipeline", json={"auto_crop_on_capture": True}).status_code == 200
    calls.clear()
    assert client.post("/api/items/batch.lock.book/shoot").status_code == 200
    assert calls == []
    book2 = client.get("/api/items/batch.lock.book").json()
    b2_by_n = {l["leaf_number"]: l for l in book2["leaves"]}
    assert b2_by_n[4]["width"] == by_n[2]["width"] == b2_by_n[5]["width"]
    assert b2_by_n[4]["height"] == by_n[2]["height"] == b2_by_n[5]["height"]


def test_assemble_book_ocr_pdf_normalizes_facing_page_sizes(tmp_path, monkeypatch):
    import importlib.util
    if importlib.util.find_spec("fitz") is None:
        return
    import fitz
    from openscribe import ocr_pdf

    item_dir = tmp_path / "book"
    cap_dir = item_dir / "capture"
    cap_dir.mkdir(parents=True)
    for n in (1, 2, 3):
        (cap_dir / f"{n:04d}.jpg").write_bytes(b"fake")

    sizes = {1: (400.0, 600.0), 2: (420.0, 618.0), 3: (395.0, 592.0)}

    def fake_leaf_ocr(src, rot_deg, work_dir, leaf_num, lang="eng", dpi=300):
        work_dir.mkdir(parents=True, exist_ok=True)
        stem = work_dir / f"leaf_{leaf_num:04d}"
        w, h = sizes[leaf_num]
        doc = fitz.open()
        doc.new_page(width=w, height=h)
        doc.save(str(stem) + ".pdf")
        doc.close()
        Path_h = stem.with_suffix(".hocr")
        Path_t = stem.with_suffix(".txt")
        Path_h.write_text("<html><body><div class='ocr_page'>ok</div></body></html>", encoding="utf-8")
        Path_t.write_text(f"page {leaf_num}\n", encoding="utf-8")
        return {"pdf": stem.with_suffix(".pdf"), "hocr": Path_h, "txt": Path_t, "cached": False}

    monkeypatch.setattr(ocr_pdf, "ocr_capabilities", lambda: {"ready": True, "tesseract_available": True, "pymupdf_available": True})
    monkeypatch.setattr(ocr_pdf, "build_leaf_ocr", fake_leaf_ocr)
    out_dir = tmp_path / "dest"
    out_dir.mkdir()
    out = ocr_pdf.assemble_book_ocr_pdf(
        identifier="norm.pdf.test",
        item={"title": "Norm PDF", "creator": "Tester", "collection_set": "Test", "ppi": 300},
        leaves=[
            {"leaf_number": 1, "side": "right", "page_type": "Cover"},
            {"leaf_number": 2, "side": "left", "page_type": "Normal"},
            {"leaf_number": 3, "side": "right", "page_type": "Normal"},
        ],
        item_dir=item_dir,
        dest_dirs=[out_dir],
        qr_enabled=False,
    )
    with fitz.open(out_dir / "norm.pdf.test.pdf") as doc:
        assert len(doc) == 3
        rects = [(round(p.rect.width, 1), round(p.rect.height, 1)) for p in doc]
        assert len(set(rects)) == 1
        assert rects[0] == (400.0, 600.0)


def test_stage2_review_rerun_qa_autocrop_deskew_skew_and_batch(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from openscribe.app import create_app
    from openscribe.config import Settings

    s = Settings(data_dir=str(tmp_path / "data"), scan_mode="book", sim_size=(1800, 1400), auto_crop_on_capture=False, background_process=False)
    app = create_app(s)
    svc = app.state.station
    client = TestClient(app, headers={"X-OpenScribe": "1"})
    assert client.post("/api/auth/setup", json={"name": "Admin", "username": "admin", "password": "password123"}).status_code == 200
    assert client.post("/api/items", json={"identifier": "review.qa.book", "title": "Review QA"}).status_code == 201
    assert client.post("/api/items/review.qa.book/shoot").status_code == 200  # Spread 0: Color Card + Cover
    assert client.post("/api/items/review.qa.book/shoot").status_code == 200  # Spread 1: Leaves 2 & 3
    assert client.post("/api/items/review.qa.book/shoot").status_code == 200  # Spread 2: Leaves 4 & 5
    assert client.post("/api/items/review.qa.book/shoot").status_code == 200  # Spread 3: Cover + Color Card
    assert client.patch("/api/items/review.qa.book/leaves/6", json={"page_type": "Cover"}).status_code == 200
    assert client.patch("/api/items/review.qa.book/leaves/7", json={"page_type": "Color Card"}).status_code == 200

    # Transition cleanly into Stage 2 Review (ready_for_packaging)
    fin = client.post("/api/items/review.qa.book/finish")
    assert fin.status_code == 200
    assert client.get("/api/items/review.qa.book").json()["state"] == "ready_for_packaging"

    # Simulate an initial over-tight crop on Leaf 2
    assert client.post("/api/items/review.qa.book/leaves/2/process", json={"action": "crop", "crop_box": [0.25, 0.25, 0.75, 0.75]}).status_code == 200
    narrow = client.get("/api/items/review.qa.book").json()["leaves"][2]
    assert narrow["width"] < 1200

    # Re-running auto_crop in Stage 2 Review must re-detect from full raw/original (recovering edges, not double-cropping!)
    seen_shapes = []

    def wider_detect(img, mode=None):
        h, w = img.shape[:2]
        seen_shapes.append((w, h))
        return [round(0.1 * w), round(0.1 * h), round(0.9 * w), round(0.9 * h)]

    monkeypatch.setattr(svc, "_detect_crop", wider_detect)
    rerun_one = client.post("/api/items/review.qa.book/leaves/2/process", json={"action": "auto_crop"})
    assert rerun_one.status_code == 200
    recovered = {l["leaf_number"]: l for l in rerun_one.json()["item"]["leaves"]}[2]
    # Note simulated camera 1800x1400 rotated upright -> 1400x1800; 0.8 * 1400 = 1120 wide, seen raw width == 1400
    assert seen_shapes[0] == (1400, 1800)
    assert recovered["width"] > narrow["width"]

    # Multi-spread batch auto_all & skew & auto_deskew across Leaves [2, 3, 4, 5] in Stage 2 Review
    batch_all = client.post("/api/items/review.qa.book/leaves/process", json={"leaves": [2, 3, 4, 5], "action": "auto_all"})
    assert batch_all.status_code == 200
    by_n = {l["leaf_number"]: l for l in batch_all.json()["item"]["leaves"]}
    assert by_n[2]["width"] == by_n[3]["width"]
    assert by_n[4]["width"] == by_n[5]["width"]

    assert client.post("/api/items/review.qa.book/leaves/process", json={"leaves": [2, 3], "action": "skew", "angle": 1.25}).status_code == 200
    assert client.post("/api/items/review.qa.book/leaves/process", json={"leaves": [2, 3], "action": "auto_deskew"}).status_code == 200

    # UI markers for Stage 2 Review batch QA & inline QA re-run actions
    html = client.get("/").text
    for marker in (
        'id="selFlagged"', 'data-batch-proc="auto_crop"', 'data-batch-proc="auto_deskew"',
        'data-batch-proc="auto_all"', 'data-batch-proc="auto_crop_laser"', 'data-qa-spread-proc="auto_crop"',
        'async function runBatchProcess(', 'Re-run QA tools:',
    ):
        assert marker in html


def test_uuid_workspace_rename_with_stray_folder_and_migration(tmp_path):
    from fastapi.testclient import TestClient
    from openscribe.app import create_app
    from openscribe.config import Settings
    from openscribe.service import Station
    from openscribe.store import Store

    # 1. Stray folder named after target identifier must never block renaming or Portal UUID sync
    live_dir = tmp_path / "live"
    s1 = Settings(data_dir=str(live_dir), local_books_dir=str(tmp_path / "live_books"), scan_mode="book", background_process=False)
    app = create_app(s1)
    svc = app.state.station
    c = TestClient(app, headers={"X-OpenScribe": "1"})
    assert c.post("/api/auth/setup", json={"name": "Admin", "username": "admin", "password": "password123"}).status_code == 200

    made = c.post("/api/items", json={"identifier": "sok.air.initial", "title": "All India Reporter"}).json()
    uid = made["id"]
    assert svc._UUID_RE.match(uid)
    assert svc.item_dir("sok.air.initial") == live_dir / "items" / uid
    assert json.loads((live_dir / "items" / uid / "item.json").read_text())["identifier"] == "sok.air.initial"

    # Simulate an unlinked leftover directory on disk with the desired identifier name
    stray = live_dir / "items" / "alf.the-all-india-reporter-vol-79-1992"
    stray.mkdir(parents=True, exist_ok=True)
    (stray / "leftover.txt").write_text("old", encoding="utf-8")

    r_ren = c.patch("/api/items/sok.air.initial", json={"identifier": "alf.the-all-india-reporter-vol-79-1992"})
    assert r_ren.status_code == 200, r_ren.text
    assert r_ren.json()["identifier"] == "alf.the-all-india-reporter-vol-79-1992"
    assert svc.item_dir("alf.the-all-india-reporter-vol-79-1992") == live_dir / "items" / uid
    assert json.loads((live_dir / "items" / uid / "item.json").read_text())["identifier"] == "alf.the-all-india-reporter-vol-79-1992"
    serialized = svc.portal._serialize_book(svc.store.get_item_by_id(uid))
    assert serialized["item_uuid"] == uid and serialized["identifier"] == "alf.the-all-india-reporter-vol-79-1992"

    # Collision dir sharing renamed identifier merges missing files cleanly; unlinked dir is quarantined
    unlinked = live_dir / "items" / "unlinked.stray.scan"
    unlinked.mkdir(parents=True, exist_ok=True)
    (unlinked / "junk.txt").write_text("stray", encoding="utf-8")
    dry = svc.migrate_uuid_storage(dry_run=True)
    assert [m["identifier"] for m in dry["merged"]] == ["alf.the-all-india-reporter-vol-79-1992"]
    assert [o["folder"] for o in dry["orphaned"]] == ["unlinked.stray.scan"]
    assert stray.exists() and unlinked.exists()
    live_mig = svc.migrate_uuid_storage(dry_run=False)
    assert [m["identifier"] for m in live_mig["merged"]] == ["alf.the-all-india-reporter-vol-79-1992"]
    assert [o["folder"] for o in live_mig["orphaned"]] == ["unlinked.stray.scan"]
    assert not stray.exists() and not unlinked.exists()
    assert (live_dir / "items" / uid / "leftover.txt").exists()
    quarantined = list((live_dir / "orphan_items").glob("unlinked.stray.scan_*/junk.txt"))
    assert len(quarantined) == 1

    # 2. Legacy Station startup migration: non-UUID DB id, legacy item/<ident>/, collision merge, empty stray & orphan
    leg_root = tmp_path / "legacy"
    leg_root.mkdir(parents=True)
    store = Store(leg_root / "station.db")
    legacy_book = store.create_item(
        id="legacyhex123", identifier="sok.legacy.book1", title="Legacy Scan",
        collection_set="ServantsOfKnowledge-Print", operator="op1", state="scribing",
    )
    store.add_event("legacyhex123", "identifier_assigned", operator="op1")
    coll_uid = "11111111-2222-4333-8444-555555555555"
    store.create_item(
        id=coll_uid, identifier="sok.collision.book2", title="Collision Book",
        collection_set="ServantsOfKnowledge-Print", operator="op1", state="scribing",
    )
    with store.conn() as db:
        db.execute("UPDATE items SET updated_at = 100.0")

    (leg_root / "items" / "sok.legacy.book1" / "capture").mkdir(parents=True)
    (leg_root / "items" / "sok.legacy.book1" / "capture" / "0000.jpg").write_bytes(b"LEGACY-JPG")
    (leg_root / "items" / coll_uid / "capture").mkdir(parents=True)
    (leg_root / "items" / coll_uid / "capture" / "0000.jpg").write_bytes(b"NEW-CAP")
    (leg_root / "items" / "sok.collision.book2" / "capture").mkdir(parents=True)
    (leg_root / "items" / "sok.collision.book2" / "capture" / "0000.jpg").write_bytes(b"OLD-CAP")
    (leg_root / "items" / "sok.collision.book2" / "raw").mkdir(parents=True)
    (leg_root / "items" / "sok.collision.book2" / "raw" / "0000.jpg").write_bytes(b"OLD-RAW")
    (leg_root / "items" / "empty.leftover.dir").mkdir(parents=True)
    (leg_root / "items" / "stray.nonempty.dir").mkdir(parents=True)
    (leg_root / "items" / "stray.nonempty.dir" / "notes.txt").write_text("orphan", encoding="utf-8")

    # Dry-run inspection first without Station.__init__ auto-migration
    raw_st = Station.__new__(Station)
    raw_st.s = Settings(data_dir=str(leg_root))
    raw_st.root = leg_root
    raw_st.store = store
    dry_res = raw_st.migrate_uuid_storage(dry_run=True)
    assert dry_res["uuids_backfilled"] == 1
    assert [m["identifier"] for m in dry_res["migrated"]] == ["sok.legacy.book1"]
    assert [m["identifier"] for m in dry_res["merged"]] == ["sok.collision.book2"]
    assert dry_res["cleaned_empty"] == ["empty.leftover.dir"]
    assert [o["folder"] for o in dry_res["orphaned"]] == ["stray.nonempty.dir"]
    assert (leg_root / "items" / "sok.legacy.book1" / "capture" / "0000.jpg").exists()

    # Boot real Station: runs migration automatically & idempotently
    leg_station = Station(Settings(data_dir=str(leg_root), scan_mode="book"))
    migrated_book = leg_station.store.get_item("sok.legacy.book1")
    assert migrated_book and leg_station._UUID_RE.match(migrated_book["id"])
    assert migrated_book["updated_at"] > 100.0
    assert (leg_root / "items" / migrated_book["id"] / "capture" / "0000.jpg").read_bytes() == b"LEGACY-JPG"
    assert json.loads((leg_root / "items" / migrated_book["id"] / "item.json").read_text())["uuid"] == migrated_book["id"]
    assert not (leg_root / "items" / "sok.legacy.book1").exists()
    assert not (leg_root / "items" / "sok.collision.book2").exists()
    assert (leg_root / "items" / coll_uid / "capture" / "0000.jpg").read_bytes() == b"NEW-CAP"
    assert (leg_root / "items" / coll_uid / "raw" / "0000.jpg").read_bytes() == b"OLD-RAW"
    assert not (leg_root / "items" / "empty.leftover.dir").exists()
    assert not (leg_root / "items" / "stray.nonempty.dir").exists()
    assert len(list((leg_root / "orphan_items").glob("stray.nonempty.dir_*/notes.txt"))) == 1

    # Second run is a complete no-op
    noop = leg_station.migrate_uuid_storage(dry_run=False)
    assert noop["uuids_backfilled"] == 0 and noop["migrated"] == [] and noop["merged"] == [] and noop["orphaned"] == []


def test_scan_duration_tracking_and_ui(tmp_path):
    client = signed_in_client(tmp_path)
    svc = client.app.state.station
    client.post("/api/items", json={"identifier": "sok.time.empty", "title": "Not Scanned"})
    client.post("/api/items", json={"identifier": "sok.time.book1", "title": "Timed Book"})
    for _ in range(3):
        assert client.post("/api/items/sok.time.book1/shoot").status_code == 200  # 6 leaves (0..5)

    # Set known leaf timestamps: 0..3 captured 30s apart over 90s, then a 30m break (>600s), then 4..5 60s later -> active 150s, span 1950s
    item = svc.store.get_item("sok.time.book1")
    ts_values = [1000.0, 1030.0, 1060.0, 1090.0, 2890.0, 2950.0]
    with svc.store.conn() as db:
        for idx, tval in enumerate(ts_values):
            db.execute("UPDATE leaves SET captured_at = ? WHERE item_id = ? AND leaf_number = ?", (tval, item["id"], idx))

    detail = client.get("/api/items/sok.time.book1").json()
    assert detail["scan_seconds"] == 150.0
    assert detail["scan_span_seconds"] == 1950.0
    assert detail["scan_timing"]["breaks"] == 1
    assert detail["scan_timing"]["pages_per_min"] == 2.0  # 5 non-Color-Card pages / 2.5 min

    listed = {b["identifier"]: b for b in client.get("/api/items").json()}
    assert listed["sok.time.book1"]["scan_seconds"] == 150.0
    assert listed["sok.time.empty"]["scan_seconds"] is None

    serialized = svc.portal._serialize_book(svc.store.get_item("sok.time.book1"))
    assert serialized["scan_seconds"] == 150.0 and serialized["scan_span_seconds"] == 1950.0

    html = client.get("/").text
    for marker in ('>Scan time</th>', '<h3>Capture timing</h3>', 'fmtScanDur(', 'scanTimeTitle('):
        assert marker in html


def test_missed_pages_highlighting_and_zero_retake_crop_shift(tmp_path, monkeypatch):
    import io
    from PIL import Image, ImageDraw
    from openscribe.cameras.base import Shot
    client = signed_in_client(tmp_path, auto_crop_on_capture=True, auto_deskew_on_capture=False, background_process=False)
    svc = client.app.state.station
    client.post("/api/items", json={"identifier": "sok.shift.missed", "title": "Shift & Missed"})
    base = "/api/items/sok.shift.missed"

    def make_page(px0, py0, px1, py1, role="left"):
        im = Image.new("RGB", (600, 900), (22, 22, 22))
        d = ImageDraw.Draw(im)
        d.rectangle([px0, py0, px1, py1], fill=(242, 238, 228))
        raw = im.transpose(Image.Transpose.ROTATE_270 if role == "left" else Image.Transpose.ROTATE_90)
        buf = io.BytesIO()
        raw.save(buf, "JPEG", quality=95)
        return buf.getvalue()

    queues = {
        "left": [make_page(90, 90, 510, 810, "left"), make_page(90, 90, 510, 810, "left"), make_page(114, 117, 534, 837, "left")],
        "right": [make_page(90, 90, 510, 810, "right"), make_page(90, 90, 510, 810, "right"), make_page(114, 117, 534, 837, "right")],
    }
    for role in ("left", "right"):
        cam = svc.rig.cameras[role]
        monkeypatch.setattr(cam, "capture", lambda scene=None, r=role: Shot(r, queues[r].pop(0), 0.01, f"{r}.jpg"))

    # Shoot Spread 0 (Color Card + Cover), Spread 1 (centered page [90, 90, 510, 810])
    assert client.post(f"{base}/shoot").status_code == 200  # leaves 0, 1
    assert client.post(f"{base}/shoot").status_code == 200  # leaves 2, 3

    # Lock equal laser box [0.15, 0.10, 0.85, 0.90] (width=420, height=720)
    lk = client.post(f"{base}/laser-crop", json={
        "boxes": {"left": [0.15, 0.10, 0.85, 0.90], "right": [0.15, 0.10, 0.85, 0.90]},
        "locked": True, "equalize": True, "apply": True,
    })
    assert lk.status_code == 200

    # Spread 2 shifts slightly right & down (+24px,+27px -> [114, 117, 534, 837]): locked window tracks shift while keeping exact 420x720 size!
    assert client.post(f"{base}/shoot").status_code == 200  # leaves 4, 5
    after_s2 = client.get(base).json()
    l4 = after_s2["leaves"][4]
    assert l4["width"] == 420 and l4["height"] == 720
    # Verify outer edges of shifted crop stay bright paper (not dark border from rigid unshifted box)
    cap4 = Image.open(io.BytesIO(client.get(f"{base}/leaves/4/image").content))
    assert cap4.getpixel((cap4.width - 8, cap4.height // 2))[0] > 180
    assert cap4.getpixel((8, cap4.height // 2))[0] > 180

    # Manual re-crop via action="crop" + suggest-crop operates against untouched raw/originals (no retake required!)
    sug = client.get(f"{base}/leaves/4/suggest-crop").json()
    assert sug["using_raw"] is True
    # Expand crop wider around full raw frame (460x760 -> [80/600, 80/900, 540/600, 840/900])
    rc = client.post(f"{base}/leaves/4/process", json={"action": "crop", "crop_box": [80/600, 80/900, 540/600, 840/900]})
    assert rc.status_code == 200 and rc.json()["changed"] is True
    l4_recrop = rc.json()["item"]["leaves"][4]
    assert l4_recrop["width"] == 460 and l4_recrop["height"] == 760

    # Missed / mismatched page numbers surface in item_progress pagination_check & UI Missed pages filter
    client.patch(f"{base}/leaves/2", json={"printed_page": 10})
    client.patch(f"{base}/leaves/3", json={"printed_page": 13})  # missing p. 11-12
    prog = client.get(f"{base}/progress").json()
    assert prog["pagination_check"]["status"] == "gap"
    assert prog["pagination_check"]["gaps"][0]["after_leaf"] == 2
    assert prog["pagination_check"]["gaps"][0]["before_leaf"] == 3

    html = client.get("/").text
    for marker in ('leafPaginationIssues(', "pageFilter === 'missed'", 'Missed pages', 'cropShowsRawFor', 'Apply to book &amp; Lock'):
        assert marker in html





def test_release_version_and_fullscreen_brand_ui(tmp_path):
    from fastapi.testclient import TestClient
    from openscribe.app import create_app
    from openscribe.config import APP_VERSION, RELEASE_CODENAME, RELEASE_LABEL, Settings

    s = Settings(data_dir=str(tmp_path / "data"), scan_mode="book")
    assert s.software == f"openscribe-{APP_VERSION}"
    app = create_app(s)
    client = TestClient(app, headers={"X-OpenScribe": "1"})

    auth_st = client.get("/api/auth/status").json()["station"]
    from openscribe import updater as st_updater
    assert auth_st["release"] == RELEASE_LABEL
    assert auth_st["codename"] == RELEASE_CODENAME
    assert "Takshashila" in RELEASE_LABEL
    assert st_updater.parse_release_label('APP_VERSION = "0.5.0"\nRELEASE_CODENAME = "Vikramashila"\n') == "v0.5.0 · Vikramashila"

    assert client.post("/api/auth/setup", json={"name": "Admin", "username": "admin", "password": "password123"}).status_code == 200
    cfg_st = client.get("/api/config").json()["station"]
    assert cfg_st["release"] == RELEASE_LABEL
    assert cfg_st["codename"] == RELEASE_CODENAME
    assert cfg_st["software"] == f"openscribe-{APP_VERSION}"

    html = client.get("/").text
    for marker in (
        'id="releasePill"',
        'class="fs-brand"',
        'class="fs-brand-name">OpenScribe<',
        'body.scribe-fs .fs-brand{display:inline-flex}',
        '/assets/sok-logo.png',
        'function renderReleasePill()',
    ):
        assert marker in html


def test_uuid_workspace_rename_with_stray_folder_and_migration(tmp_path):
    from fastapi.testclient import TestClient
    from openscribe.app import create_app
    from openscribe.config import Settings
    from openscribe.service import Station
    from openscribe.store import Store

    # 1. Stray folder named after target identifier must never block renaming or Portal UUID sync
    live_dir = tmp_path / "live"
    s1 = Settings(data_dir=str(live_dir), local_books_dir=str(tmp_path / "live_books"), scan_mode="book", background_process=False)
    app = create_app(s1)
    svc = app.state.station
    c = TestClient(app, headers={"X-OpenScribe": "1"})
    assert c.post("/api/auth/setup", json={"name": "Admin", "username": "admin", "password": "password123"}).status_code == 200

    made = c.post("/api/items", json={"identifier": "sok.air.initial", "title": "All India Reporter"}).json()
    uid = made["id"]
    assert svc._UUID_RE.match(uid)
    assert svc.item_dir("sok.air.initial") == live_dir / "items" / uid
    assert json.loads((live_dir / "items" / uid / "item.json").read_text())["identifier"] == "sok.air.initial"

    # Simulate an unlinked leftover directory on disk with the desired identifier name
    stray = live_dir / "items" / "alf.the-all-india-reporter-vol-79-1992"
    stray.mkdir(parents=True, exist_ok=True)
    (stray / "leftover.txt").write_text("old", encoding="utf-8")

    r_ren = c.patch("/api/items/sok.air.initial", json={"identifier": "alf.the-all-india-reporter-vol-79-1992"})
    assert r_ren.status_code == 200, r_ren.text
    assert r_ren.json()["identifier"] == "alf.the-all-india-reporter-vol-79-1992"
    assert svc.item_dir("alf.the-all-india-reporter-vol-79-1992") == live_dir / "items" / uid
    assert json.loads((live_dir / "items" / uid / "item.json").read_text())["identifier"] == "alf.the-all-india-reporter-vol-79-1992"
    serialized = svc.portal._serialize_book(svc.store.get_item_by_id(uid))
    assert serialized["item_uuid"] == uid and serialized["identifier"] == "alf.the-all-india-reporter-vol-79-1992"

    # Collision dir sharing renamed identifier merges missing files cleanly; unlinked dir is quarantined
    unlinked = live_dir / "items" / "unlinked.stray.scan"
    unlinked.mkdir(parents=True, exist_ok=True)
    (unlinked / "junk.txt").write_text("stray", encoding="utf-8")
    dry = svc.migrate_uuid_storage(dry_run=True)
    assert [m["identifier"] for m in dry["merged"]] == ["alf.the-all-india-reporter-vol-79-1992"]
    assert [o["folder"] for o in dry["orphaned"]] == ["unlinked.stray.scan"]
    assert stray.exists() and unlinked.exists()
    live_mig = svc.migrate_uuid_storage(dry_run=False)
    assert [m["identifier"] for m in live_mig["merged"]] == ["alf.the-all-india-reporter-vol-79-1992"]
    assert [o["folder"] for o in live_mig["orphaned"]] == ["unlinked.stray.scan"]
    assert not stray.exists() and not unlinked.exists()
    assert (live_dir / "items" / uid / "leftover.txt").exists()
    quarantined = list((live_dir / "orphan_items").glob("unlinked.stray.scan_*/junk.txt"))
    assert len(quarantined) == 1

    # 2. Legacy Station startup migration: non-UUID DB id, legacy item/<ident>/, collision merge, empty stray & orphan
    leg_root = tmp_path / "legacy"
    leg_root.mkdir(parents=True)
    store = Store(leg_root / "station.db")
    legacy_book = store.create_item(
        id="legacyhex123", identifier="sok.legacy.book1", title="Legacy Scan",
        collection_set="ServantsOfKnowledge-Print", operator="op1", state="scribing",
    )
    store.add_event("legacyhex123", "identifier_assigned", operator="op1")
    coll_uid = "11111111-2222-4333-8444-555555555555"
    store.create_item(
        id=coll_uid, identifier="sok.collision.book2", title="Collision Book",
        collection_set="ServantsOfKnowledge-Print", operator="op1", state="scribing",
    )
    with store.conn() as db:
        db.execute("UPDATE items SET updated_at = 100.0")

    (leg_root / "items" / "sok.legacy.book1" / "capture").mkdir(parents=True)
    (leg_root / "items" / "sok.legacy.book1" / "capture" / "0000.jpg").write_bytes(b"LEGACY-JPG")
    (leg_root / "items" / coll_uid / "capture").mkdir(parents=True)
    (leg_root / "items" / coll_uid / "capture" / "0000.jpg").write_bytes(b"NEW-CAP")
    (leg_root / "items" / "sok.collision.book2" / "capture").mkdir(parents=True)
    (leg_root / "items" / "sok.collision.book2" / "capture" / "0000.jpg").write_bytes(b"OLD-CAP")
    (leg_root / "items" / "sok.collision.book2" / "raw").mkdir(parents=True)
    (leg_root / "items" / "sok.collision.book2" / "raw" / "0000.jpg").write_bytes(b"OLD-RAW")
    (leg_root / "items" / "empty.leftover.dir").mkdir(parents=True)
    (leg_root / "items" / "stray.nonempty.dir").mkdir(parents=True)
    (leg_root / "items" / "stray.nonempty.dir" / "notes.txt").write_text("orphan", encoding="utf-8")

    # Dry-run inspection first without Station.__init__ auto-migration
    raw_st = Station.__new__(Station)
    raw_st.s = Settings(data_dir=str(leg_root))
    raw_st.root = leg_root
    raw_st.store = store
    dry_res = raw_st.migrate_uuid_storage(dry_run=True)
    assert dry_res["uuids_backfilled"] == 1
    assert [m["identifier"] for m in dry_res["migrated"]] == ["sok.legacy.book1"]
    assert [m["identifier"] for m in dry_res["merged"]] == ["sok.collision.book2"]
    assert dry_res["cleaned_empty"] == ["empty.leftover.dir"]
    assert [o["folder"] for o in dry_res["orphaned"]] == ["stray.nonempty.dir"]
    assert (leg_root / "items" / "sok.legacy.book1" / "capture" / "0000.jpg").exists()

    # Boot real Station: runs migration automatically & idempotently
    leg_station = Station(Settings(data_dir=str(leg_root), scan_mode="book"))
    migrated_book = leg_station.store.get_item("sok.legacy.book1")
    assert migrated_book and leg_station._UUID_RE.match(migrated_book["id"])
    assert migrated_book["updated_at"] > 100.0
    assert (leg_root / "items" / migrated_book["id"] / "capture" / "0000.jpg").read_bytes() == b"LEGACY-JPG"
    assert json.loads((leg_root / "items" / migrated_book["id"] / "item.json").read_text())["uuid"] == migrated_book["id"]
    assert not (leg_root / "items" / "sok.legacy.book1").exists()
    assert not (leg_root / "items" / "sok.collision.book2").exists()
    assert (leg_root / "items" / coll_uid / "capture" / "0000.jpg").read_bytes() == b"NEW-CAP"
    assert (leg_root / "items" / coll_uid / "raw" / "0000.jpg").read_bytes() == b"OLD-RAW"
    assert not (leg_root / "items" / "empty.leftover.dir").exists()
    assert not (leg_root / "items" / "stray.nonempty.dir").exists()
    assert len(list((leg_root / "orphan_items").glob("stray.nonempty.dir_*/notes.txt"))) == 1

    # Second run is a complete no-op
    noop = leg_station.migrate_uuid_storage(dry_run=False)
    assert noop["uuids_backfilled"] == 0 and noop["migrated"] == [] and noop["merged"] == [] and noop["orphaned"] == []


def test_scan_duration_tracking_and_ui(tmp_path):
    client = signed_in_client(tmp_path)
    svc = client.app.state.station
    client.post("/api/items", json={"identifier": "sok.time.empty", "title": "Not Scanned"})
    client.post("/api/items", json={"identifier": "sok.time.book1", "title": "Timed Book"})
    for _ in range(3):
        assert client.post("/api/items/sok.time.book1/shoot").status_code == 200  # 6 leaves (0..5)

    # Set known leaf timestamps: 0..3 captured 30s apart over 90s, then a 30m break (>600s), then 4..5 60s later -> active 150s, span 1950s
    item = svc.store.get_item("sok.time.book1")
    ts_values = [1000.0, 1030.0, 1060.0, 1090.0, 2890.0, 2950.0]
    with svc.store.conn() as db:
        for idx, tval in enumerate(ts_values):
            db.execute("UPDATE leaves SET captured_at = ? WHERE item_id = ? AND leaf_number = ?", (tval, item["id"], idx))

    detail = client.get("/api/items/sok.time.book1").json()
    assert detail["scan_seconds"] == 150.0
    assert detail["scan_span_seconds"] == 1950.0
    assert detail["scan_timing"]["breaks"] == 1
    assert detail["scan_timing"]["pages_per_min"] == 2.0  # 5 non-Color-Card pages / 2.5 min

    listed = {b["identifier"]: b for b in client.get("/api/items").json()}
    assert listed["sok.time.book1"]["scan_seconds"] == 150.0
    assert listed["sok.time.empty"]["scan_seconds"] is None

    serialized = svc.portal._serialize_book(svc.store.get_item("sok.time.book1"))
    assert serialized["scan_seconds"] == 150.0 and serialized["scan_span_seconds"] == 1950.0

    html = client.get("/").text
    for marker in ('>Scan time</th>', '<h3>Capture timing</h3>', 'fmtScanDur(', 'scanTimeTitle('):
        assert marker in html


def test_missed_pages_highlighting_and_zero_retake_crop_shift(tmp_path, monkeypatch):
    import io
    from PIL import Image, ImageDraw
    from openscribe.cameras.base import Shot
    client = signed_in_client(tmp_path, auto_crop_on_capture=True, auto_deskew_on_capture=False, background_process=False)
    svc = client.app.state.station
    client.post("/api/items", json={"identifier": "sok.shift.missed", "title": "Shift & Missed"})
    base = "/api/items/sok.shift.missed"

    def make_page(px0, py0, px1, py1, role="left"):
        im = Image.new("RGB", (600, 900), (22, 22, 22))
        d = ImageDraw.Draw(im)
        d.rectangle([px0, py0, px1, py1], fill=(242, 238, 228))
        raw = im.transpose(Image.Transpose.ROTATE_270 if role == "left" else Image.Transpose.ROTATE_90)
        buf = io.BytesIO()
        raw.save(buf, "JPEG", quality=95)
        return buf.getvalue()

    queues = {
        "left": [make_page(90, 90, 510, 810, "left"), make_page(90, 90, 510, 810, "left"), make_page(114, 117, 534, 837, "left")],
        "right": [make_page(90, 90, 510, 810, "right"), make_page(90, 90, 510, 810, "right"), make_page(114, 117, 534, 837, "right")],
    }
    for role in ("left", "right"):
        cam = svc.rig.cameras[role]
        monkeypatch.setattr(cam, "capture", lambda scene=None, r=role: Shot(r, queues[r].pop(0), 0.01, f"{r}.jpg"))

    # Shoot Spread 0 (Color Card + Cover), Spread 1 (centered page [90, 90, 510, 810])
    assert client.post(f"{base}/shoot").status_code == 200  # leaves 0, 1
    assert client.post(f"{base}/shoot").status_code == 200  # leaves 2, 3

    # Lock equal laser box [0.15, 0.10, 0.85, 0.90] (width=420, height=720)
    lk = client.post(f"{base}/laser-crop", json={
        "boxes": {"left": [0.15, 0.10, 0.85, 0.90], "right": [0.15, 0.10, 0.85, 0.90]},
        "locked": True, "equalize": True, "apply": True,
    })
    assert lk.status_code == 200

    # Spread 2 shifts slightly right & down (+24px,+27px -> [114, 117, 534, 837]): locked window tracks shift while keeping exact 420x720 size!
    assert client.post(f"{base}/shoot").status_code == 200  # leaves 4, 5
    after_s2 = client.get(base).json()
    l4 = after_s2["leaves"][4]
    assert l4["width"] == 420 and l4["height"] == 720
    # Verify outer edges of shifted crop stay bright paper (not dark border from rigid unshifted box)
    cap4 = Image.open(io.BytesIO(client.get(f"{base}/leaves/4/image").content))
    assert cap4.getpixel((cap4.width - 8, cap4.height // 2))[0] > 180
    assert cap4.getpixel((8, cap4.height // 2))[0] > 180

    # Manual re-crop via action="crop" + suggest-crop operates against untouched raw/originals (no retake required!)
    sug = client.get(f"{base}/leaves/4/suggest-crop").json()
    assert sug["using_raw"] is True
    # Expand crop wider around full raw frame (460x760 -> [80/600, 80/900, 540/600, 840/900])
    rc = client.post(f"{base}/leaves/4/process", json={"action": "crop", "crop_box": [80/600, 80/900, 540/600, 840/900]})
    assert rc.status_code == 200 and rc.json()["changed"] is True
    l4_recrop = rc.json()["item"]["leaves"][4]
    assert l4_recrop["width"] == 460 and l4_recrop["height"] == 760

    # Missed / mismatched page numbers surface in item_progress pagination_check & UI Missed pages filter
    client.patch(f"{base}/leaves/2", json={"printed_page": 10})
    client.patch(f"{base}/leaves/3", json={"printed_page": 13})  # missing p. 11-12
    prog = client.get(f"{base}/progress").json()
    assert prog["pagination_check"]["status"] == "gap"
    assert prog["pagination_check"]["gaps"][0]["after_leaf"] == 2
    assert prog["pagination_check"]["gaps"][0]["before_leaf"] == 3

    html = client.get("/").text
    for marker in ('leafPaginationIssues(', "pageFilter === 'missed'", 'Missed pages', 'cropShowsRawFor', 'Apply to book &amp; Lock'):
        assert marker in html





def test_update_indication_and_portal_target_notice(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from openscribe.app import create_app
    from openscribe.config import Settings
    from openscribe import updater

    s = Settings(data_dir=str(tmp_path / "data"), scan_mode="book", auto_update=False)
    app = create_app(s)
    svc = app.state.station
    client = TestClient(app, headers={"X-OpenScribe": "1"})

    assert client.post("/api/auth/setup", json={"name": "Admin", "username": "admin", "password": "password123"}).status_code == 200
    assert client.get("/api/auth/status").json()["station"]["update"]["update_available"] is False

    # Enroll fake portal and return target_release ahead of local HEAD (auto_update=False still flags update_available)
    svc.portal.state = {"url": "http://portal.test", "token": "tok", "station_id": 1, "station_name": "s1"}
    def_set = svc.s.book_defaults["collection_set"]
    csets = [{"name": def_set, "collections": [def_set], "contributor": "SoK", "sponsor": "No Sponsor"}]
    monkeypatch.setattr(svc.portal, "_post", lambda *a, **kw: {
        "station": {"id": 1, "name": "s1", "center": "sok", "center_name": "SoK"},
        "collection_sets": csets,
        "settings": {"auto_update": False},
        "agents": [],
        "acks": {"events_through": 0, "books_through": 0},
        "commands": [],
        "target_release": {"version": "v0.3.1 · Nalanda", "commit": "feedbee", "full_commit": "feedbee1234567890"},
    })
    monkeypatch.setattr(updater, "current_build_info", lambda *a, **kw: {"commit": "1234567", "full_commit": "1234567000000000", "version": "v0.3.0"})
    svc.portal.sync_now()

    st_upd = client.get("/api/auth/status").json()["station"]["update"]
    assert st_upd["update_available"] is True
    assert st_upd["latest_version"] == "v0.3.1 · Nalanda"
    assert st_upd["latest_commit"] == "feedbee"
    cfg_upd = client.get("/api/config").json()["station"]["update"]
    assert cfg_upd["update_available"] is True

    # Restart required state also surfaces cleanly
    cur_state = updater.load_update_state(svc.root)
    updater.save_update_state(svc.root, {**cur_state, "state": "updated_restart_required", "update_available": False})
    rst_upd = client.get("/api/config").json()["station"]["update"]
    assert rst_upd["restart_required"] is True

    html = client.get("/").text
    for marker in ('id="updateBanner"', 'function renderUpdateBanner()', 'b.hidden = true'):
        assert marker in html
    assert '· New update' not in html


def test_uuid_workspace_rename_with_stray_folder_and_migration(tmp_path):
    from fastapi.testclient import TestClient
    from openscribe.app import create_app
    from openscribe.config import Settings
    from openscribe.service import Station
    from openscribe.store import Store

    # 1. Stray folder named after target identifier must never block renaming or Portal UUID sync
    live_dir = tmp_path / "live"
    s1 = Settings(data_dir=str(live_dir), local_books_dir=str(tmp_path / "live_books"), scan_mode="book", background_process=False)
    app = create_app(s1)
    svc = app.state.station
    c = TestClient(app, headers={"X-OpenScribe": "1"})
    assert c.post("/api/auth/setup", json={"name": "Admin", "username": "admin", "password": "password123"}).status_code == 200

    made = c.post("/api/items", json={"identifier": "sok.air.initial", "title": "All India Reporter"}).json()
    uid = made["id"]
    assert svc._UUID_RE.match(uid)
    assert svc.item_dir("sok.air.initial") == live_dir / "items" / uid
    assert json.loads((live_dir / "items" / uid / "item.json").read_text())["identifier"] == "sok.air.initial"

    # Simulate an unlinked leftover directory on disk with the desired identifier name
    stray = live_dir / "items" / "alf.the-all-india-reporter-vol-79-1992"
    stray.mkdir(parents=True, exist_ok=True)
    (stray / "leftover.txt").write_text("old", encoding="utf-8")

    r_ren = c.patch("/api/items/sok.air.initial", json={"identifier": "alf.the-all-india-reporter-vol-79-1992"})
    assert r_ren.status_code == 200, r_ren.text
    assert r_ren.json()["identifier"] == "alf.the-all-india-reporter-vol-79-1992"
    assert svc.item_dir("alf.the-all-india-reporter-vol-79-1992") == live_dir / "items" / uid
    assert json.loads((live_dir / "items" / uid / "item.json").read_text())["identifier"] == "alf.the-all-india-reporter-vol-79-1992"
    serialized = svc.portal._serialize_book(svc.store.get_item_by_id(uid))
    assert serialized["item_uuid"] == uid and serialized["identifier"] == "alf.the-all-india-reporter-vol-79-1992"

    # Collision dir sharing renamed identifier merges missing files cleanly; unlinked dir is quarantined
    unlinked = live_dir / "items" / "unlinked.stray.scan"
    unlinked.mkdir(parents=True, exist_ok=True)
    (unlinked / "junk.txt").write_text("stray", encoding="utf-8")
    dry = svc.migrate_uuid_storage(dry_run=True)
    assert [m["identifier"] for m in dry["merged"]] == ["alf.the-all-india-reporter-vol-79-1992"]
    assert [o["folder"] for o in dry["orphaned"]] == ["unlinked.stray.scan"]
    assert stray.exists() and unlinked.exists()
    live_mig = svc.migrate_uuid_storage(dry_run=False)
    assert [m["identifier"] for m in live_mig["merged"]] == ["alf.the-all-india-reporter-vol-79-1992"]
    assert [o["folder"] for o in live_mig["orphaned"]] == ["unlinked.stray.scan"]
    assert not stray.exists() and not unlinked.exists()
    assert (live_dir / "items" / uid / "leftover.txt").exists()
    quarantined = list((live_dir / "orphan_items").glob("unlinked.stray.scan_*/junk.txt"))
    assert len(quarantined) == 1

    # 2. Legacy Station startup migration: non-UUID DB id, legacy item/<ident>/, collision merge, empty stray & orphan
    leg_root = tmp_path / "legacy"
    leg_root.mkdir(parents=True)
    store = Store(leg_root / "station.db")
    legacy_book = store.create_item(
        id="legacyhex123", identifier="sok.legacy.book1", title="Legacy Scan",
        collection_set="ServantsOfKnowledge-Print", operator="op1", state="scribing",
    )
    store.add_event("legacyhex123", "identifier_assigned", operator="op1")
    coll_uid = "11111111-2222-4333-8444-555555555555"
    store.create_item(
        id=coll_uid, identifier="sok.collision.book2", title="Collision Book",
        collection_set="ServantsOfKnowledge-Print", operator="op1", state="scribing",
    )
    with store.conn() as db:
        db.execute("UPDATE items SET updated_at = 100.0")

    (leg_root / "items" / "sok.legacy.book1" / "capture").mkdir(parents=True)
    (leg_root / "items" / "sok.legacy.book1" / "capture" / "0000.jpg").write_bytes(b"LEGACY-JPG")
    (leg_root / "items" / coll_uid / "capture").mkdir(parents=True)
    (leg_root / "items" / coll_uid / "capture" / "0000.jpg").write_bytes(b"NEW-CAP")
    (leg_root / "items" / "sok.collision.book2" / "capture").mkdir(parents=True)
    (leg_root / "items" / "sok.collision.book2" / "capture" / "0000.jpg").write_bytes(b"OLD-CAP")
    (leg_root / "items" / "sok.collision.book2" / "raw").mkdir(parents=True)
    (leg_root / "items" / "sok.collision.book2" / "raw" / "0000.jpg").write_bytes(b"OLD-RAW")
    (leg_root / "items" / "empty.leftover.dir").mkdir(parents=True)
    (leg_root / "items" / "stray.nonempty.dir").mkdir(parents=True)
    (leg_root / "items" / "stray.nonempty.dir" / "notes.txt").write_text("orphan", encoding="utf-8")

    # Dry-run inspection first without Station.__init__ auto-migration
    raw_st = Station.__new__(Station)
    raw_st.s = Settings(data_dir=str(leg_root))
    raw_st.root = leg_root
    raw_st.store = store
    dry_res = raw_st.migrate_uuid_storage(dry_run=True)
    assert dry_res["uuids_backfilled"] == 1
    assert [m["identifier"] for m in dry_res["migrated"]] == ["sok.legacy.book1"]
    assert [m["identifier"] for m in dry_res["merged"]] == ["sok.collision.book2"]
    assert dry_res["cleaned_empty"] == ["empty.leftover.dir"]
    assert [o["folder"] for o in dry_res["orphaned"]] == ["stray.nonempty.dir"]
    assert (leg_root / "items" / "sok.legacy.book1" / "capture" / "0000.jpg").exists()

    # Boot real Station: runs migration automatically & idempotently
    leg_station = Station(Settings(data_dir=str(leg_root), scan_mode="book"))
    migrated_book = leg_station.store.get_item("sok.legacy.book1")
    assert migrated_book and leg_station._UUID_RE.match(migrated_book["id"])
    assert migrated_book["updated_at"] > 100.0
    assert (leg_root / "items" / migrated_book["id"] / "capture" / "0000.jpg").read_bytes() == b"LEGACY-JPG"
    assert json.loads((leg_root / "items" / migrated_book["id"] / "item.json").read_text())["uuid"] == migrated_book["id"]
    assert not (leg_root / "items" / "sok.legacy.book1").exists()
    assert not (leg_root / "items" / "sok.collision.book2").exists()
    assert (leg_root / "items" / coll_uid / "capture" / "0000.jpg").read_bytes() == b"NEW-CAP"
    assert (leg_root / "items" / coll_uid / "raw" / "0000.jpg").read_bytes() == b"OLD-RAW"
    assert not (leg_root / "items" / "empty.leftover.dir").exists()
    assert not (leg_root / "items" / "stray.nonempty.dir").exists()
    assert len(list((leg_root / "orphan_items").glob("stray.nonempty.dir_*/notes.txt"))) == 1

    # Second run is a complete no-op
    noop = leg_station.migrate_uuid_storage(dry_run=False)
    assert noop["uuids_backfilled"] == 0 and noop["migrated"] == [] and noop["merged"] == [] and noop["orphaned"] == []


def test_scan_duration_tracking_and_ui(tmp_path):
    client = signed_in_client(tmp_path)
    svc = client.app.state.station
    client.post("/api/items", json={"identifier": "sok.time.empty", "title": "Not Scanned"})
    client.post("/api/items", json={"identifier": "sok.time.book1", "title": "Timed Book"})
    for _ in range(3):
        assert client.post("/api/items/sok.time.book1/shoot").status_code == 200  # 6 leaves (0..5)

    # Set known leaf timestamps: 0..3 captured 30s apart over 90s, then a 30m break (>600s), then 4..5 60s later -> active 150s, span 1950s
    item = svc.store.get_item("sok.time.book1")
    ts_values = [1000.0, 1030.0, 1060.0, 1090.0, 2890.0, 2950.0]
    with svc.store.conn() as db:
        for idx, tval in enumerate(ts_values):
            db.execute("UPDATE leaves SET captured_at = ? WHERE item_id = ? AND leaf_number = ?", (tval, item["id"], idx))

    detail = client.get("/api/items/sok.time.book1").json()
    assert detail["scan_seconds"] == 150.0
    assert detail["scan_span_seconds"] == 1950.0
    assert detail["scan_timing"]["breaks"] == 1
    assert detail["scan_timing"]["pages_per_min"] == 2.0  # 5 non-Color-Card pages / 2.5 min

    listed = {b["identifier"]: b for b in client.get("/api/items").json()}
    assert listed["sok.time.book1"]["scan_seconds"] == 150.0
    assert listed["sok.time.empty"]["scan_seconds"] is None

    serialized = svc.portal._serialize_book(svc.store.get_item("sok.time.book1"))
    assert serialized["scan_seconds"] == 150.0 and serialized["scan_span_seconds"] == 1950.0

    html = client.get("/").text
    for marker in ('>Scan time</th>', '<h3>Capture timing</h3>', 'fmtScanDur(', 'scanTimeTitle('):
        assert marker in html


def test_missed_pages_highlighting_and_zero_retake_crop_shift(tmp_path, monkeypatch):
    import io
    from PIL import Image, ImageDraw
    from openscribe.cameras.base import Shot
    client = signed_in_client(tmp_path, auto_crop_on_capture=True, auto_deskew_on_capture=False, background_process=False)
    svc = client.app.state.station
    client.post("/api/items", json={"identifier": "sok.shift.missed", "title": "Shift & Missed"})
    base = "/api/items/sok.shift.missed"

    def make_page(px0, py0, px1, py1, role="left"):
        im = Image.new("RGB", (600, 900), (22, 22, 22))
        d = ImageDraw.Draw(im)
        d.rectangle([px0, py0, px1, py1], fill=(242, 238, 228))
        raw = im.transpose(Image.Transpose.ROTATE_270 if role == "left" else Image.Transpose.ROTATE_90)
        buf = io.BytesIO()
        raw.save(buf, "JPEG", quality=95)
        return buf.getvalue()

    queues = {
        "left": [make_page(90, 90, 510, 810, "left"), make_page(90, 90, 510, 810, "left"), make_page(114, 117, 534, 837, "left")],
        "right": [make_page(90, 90, 510, 810, "right"), make_page(90, 90, 510, 810, "right"), make_page(114, 117, 534, 837, "right")],
    }
    for role in ("left", "right"):
        cam = svc.rig.cameras[role]
        monkeypatch.setattr(cam, "capture", lambda scene=None, r=role: Shot(r, queues[r].pop(0), 0.01, f"{r}.jpg"))

    # Shoot Spread 0 (Color Card + Cover), Spread 1 (centered page [90, 90, 510, 810])
    assert client.post(f"{base}/shoot").status_code == 200  # leaves 0, 1
    assert client.post(f"{base}/shoot").status_code == 200  # leaves 2, 3

    # Lock equal laser box [0.15, 0.10, 0.85, 0.90] (width=420, height=720)
    lk = client.post(f"{base}/laser-crop", json={
        "boxes": {"left": [0.15, 0.10, 0.85, 0.90], "right": [0.15, 0.10, 0.85, 0.90]},
        "locked": True, "equalize": True, "apply": True,
    })
    assert lk.status_code == 200

    # Spread 2 shifts slightly right & down (+24px,+27px -> [114, 117, 534, 837]): locked window tracks shift while keeping exact 420x720 size!
    assert client.post(f"{base}/shoot").status_code == 200  # leaves 4, 5
    after_s2 = client.get(base).json()
    l4 = after_s2["leaves"][4]
    assert l4["width"] == 420 and l4["height"] == 720
    # Verify outer edges of shifted crop stay bright paper (not dark border from rigid unshifted box)
    cap4 = Image.open(io.BytesIO(client.get(f"{base}/leaves/4/image").content))
    assert cap4.getpixel((cap4.width - 8, cap4.height // 2))[0] > 180
    assert cap4.getpixel((8, cap4.height // 2))[0] > 180

    # Manual re-crop via action="crop" + suggest-crop operates against untouched raw/originals (no retake required!)
    sug = client.get(f"{base}/leaves/4/suggest-crop").json()
    assert sug["using_raw"] is True
    # Expand crop wider around full raw frame (460x760 -> [80/600, 80/900, 540/600, 840/900])
    rc = client.post(f"{base}/leaves/4/process", json={"action": "crop", "crop_box": [80/600, 80/900, 540/600, 840/900]})
    assert rc.status_code == 200 and rc.json()["changed"] is True
    l4_recrop = rc.json()["item"]["leaves"][4]
    assert l4_recrop["width"] == 460 and l4_recrop["height"] == 760

    # Missed / mismatched page numbers surface in item_progress pagination_check & UI Missed pages filter
    client.patch(f"{base}/leaves/2", json={"printed_page": 10})
    client.patch(f"{base}/leaves/3", json={"printed_page": 13})  # missing p. 11-12
    prog = client.get(f"{base}/progress").json()
    assert prog["pagination_check"]["status"] == "gap"
    assert prog["pagination_check"]["gaps"][0]["after_leaf"] == 2
    assert prog["pagination_check"]["gaps"][0]["before_leaf"] == 3

    html = client.get("/").text
    for marker in ('leafPaginationIssues(', "pageFilter === 'missed'", 'Missed pages', 'cropShowsRawFor', 'Apply to book &amp; Lock'):
        assert marker in html





def test_identifier_rename_across_book_details_metadata_and_filesystem(tmp_path):
    from fastapi.testclient import TestClient
    from openscribe.app import create_app
    from openscribe.config import Settings

    s = Settings(data_dir=str(tmp_path / "data"), local_books_dir=str(tmp_path / "scribe_books"), scan_mode="book", background_process=False)
    app = create_app(s)
    svc = app.state.station
    client = TestClient(app, headers={"X-OpenScribe": "1"})

    assert client.post("/api/auth/setup", json={"name": "Admin", "username": "admin", "password": "password123"}).status_code == 200
    made = client.post("/api/items", json={"identifier": "sok.orig.book1", "title": "Original Book"}).json()
    assert made["identifier"] == "sok.orig.book1"
    assert client.post("/api/items/sok.orig.book1/shoot").status_code == 200
    svc._wait_jp2("sok.orig.book1")

    # Seed staged local folder & local outbox copy under old_id to verify filesystem migration on rename
    (svc.local_books_dir() / "sok.orig.book1").mkdir(parents=True, exist_ok=True)
    (svc.local_books_dir() / "sok.orig.book1" / "marker.txt").write_text("x", encoding="utf-8")
    (svc.repub.outbox / "sok.orig.book1").mkdir(parents=True, exist_ok=True)
    (svc.repub.outbox / "sok.orig.book1" / "marker.txt").write_text("x", encoding="utf-8")

    # 1. Rename via Book/Details PATCH endpoint (keeps permanent UUID workspace intact)
    orig_uuid_dir = svc.item_dir("sok.orig.book1")
    r1 = client.patch("/api/items/sok.orig.book1", json={"identifier": "sok.details.book2"})
    assert r1.status_code == 200
    assert r1.json()["identifier"] == "sok.details.book2"
    assert client.get("/api/items/sok.orig.book1").status_code == 404
    assert [b["identifier"] for b in client.get("/api/items").json()] == ["sok.details.book2"]
    assert not svc.item_dir("sok.orig.book1").exists() and svc.item_dir("sok.details.book2") == orig_uuid_dir
    assert json.loads((orig_uuid_dir / "item.json").read_text())["identifier"] == "sok.details.book2"
    assert not (svc.local_books_dir() / "sok.orig.book1").exists() and (svc.local_books_dir() / "sok.details.book2" / "marker.txt").exists()
    assert not (svc.repub.outbox / "sok.orig.book1").exists() and (svc.repub.outbox / "sok.details.book2" / "marker.txt").exists()

    # 2. Rename via Metadata modal confirm endpoint
    r2 = client.post("/api/items/sok.details.book2/confirm-metadata", json={"fields": {"identifier": "sok.meta.book3"}})
    assert r2.status_code == 200
    assert r2.json()["identifier"] == "sok.meta.book3"
    assert svc.item_dir("sok.meta.book3") == orig_uuid_dir
    assert json.loads((orig_uuid_dir / "item.json").read_text())["identifier"] == "sok.meta.book3"
    assert client.get("/api/items/sok.details.book2").status_code == 404
    assert [b["identifier"] for b in client.get("/api/items").json()] == ["sok.meta.book3"]

    out = client.get("/api/items/sok.meta.book3/output").json()
    assert out["identifier"] == "sok.meta.book3"
    assert "<identifier>sok.meta.book3</identifier>" in out["meta_xml"]

    # 3. UI: identifier inputs on New Book, Details, Metadata, and Book header are directly editable & wired to rename helpers
    html = client.get("/").text
    for marker in (
        'async function saveBookIdentifier(',
        'function openRenameIdentifierModal()',
        'id="detailSaveIdentBtn"',
        'id="metaGenIdentBtn"',
        '<input name="identifier" required minlength="5" maxlength="80"',
        '<input name="identifier" value="${esc(item.identifier)}" required minlength="5" maxlength="80"',
        '<input type="text" data-mdirect="identifier" data-orig="${esc(item.identifier || \'\')}" value="${esc(item.identifier || \'\')}" minlength="5" maxlength="80"',
    ):
        assert marker in html


def test_uuid_workspace_rename_with_stray_folder_and_migration(tmp_path):
    from fastapi.testclient import TestClient
    from openscribe.app import create_app
    from openscribe.config import Settings
    from openscribe.service import Station
    from openscribe.store import Store

    # 1. Stray folder named after target identifier must never block renaming or Portal UUID sync
    live_dir = tmp_path / "live"
    s1 = Settings(data_dir=str(live_dir), local_books_dir=str(tmp_path / "live_books"), scan_mode="book", background_process=False)
    app = create_app(s1)
    svc = app.state.station
    c = TestClient(app, headers={"X-OpenScribe": "1"})
    assert c.post("/api/auth/setup", json={"name": "Admin", "username": "admin", "password": "password123"}).status_code == 200

    made = c.post("/api/items", json={"identifier": "sok.air.initial", "title": "All India Reporter"}).json()
    uid = made["id"]
    assert svc._UUID_RE.match(uid)
    assert svc.item_dir("sok.air.initial") == live_dir / "items" / uid
    assert json.loads((live_dir / "items" / uid / "item.json").read_text())["identifier"] == "sok.air.initial"

    # Simulate an unlinked leftover directory on disk with the desired identifier name
    stray = live_dir / "items" / "alf.the-all-india-reporter-vol-79-1992"
    stray.mkdir(parents=True, exist_ok=True)
    (stray / "leftover.txt").write_text("old", encoding="utf-8")

    r_ren = c.patch("/api/items/sok.air.initial", json={"identifier": "alf.the-all-india-reporter-vol-79-1992"})
    assert r_ren.status_code == 200, r_ren.text
    assert r_ren.json()["identifier"] == "alf.the-all-india-reporter-vol-79-1992"
    assert svc.item_dir("alf.the-all-india-reporter-vol-79-1992") == live_dir / "items" / uid
    assert json.loads((live_dir / "items" / uid / "item.json").read_text())["identifier"] == "alf.the-all-india-reporter-vol-79-1992"
    serialized = svc.portal._serialize_book(svc.store.get_item_by_id(uid))
    assert serialized["item_uuid"] == uid and serialized["identifier"] == "alf.the-all-india-reporter-vol-79-1992"

    # Collision dir sharing renamed identifier merges missing files cleanly; unlinked dir is quarantined
    unlinked = live_dir / "items" / "unlinked.stray.scan"
    unlinked.mkdir(parents=True, exist_ok=True)
    (unlinked / "junk.txt").write_text("stray", encoding="utf-8")
    dry = svc.migrate_uuid_storage(dry_run=True)
    assert [m["identifier"] for m in dry["merged"]] == ["alf.the-all-india-reporter-vol-79-1992"]
    assert [o["folder"] for o in dry["orphaned"]] == ["unlinked.stray.scan"]
    assert stray.exists() and unlinked.exists()
    live_mig = svc.migrate_uuid_storage(dry_run=False)
    assert [m["identifier"] for m in live_mig["merged"]] == ["alf.the-all-india-reporter-vol-79-1992"]
    assert [o["folder"] for o in live_mig["orphaned"]] == ["unlinked.stray.scan"]
    assert not stray.exists() and not unlinked.exists()
    assert (live_dir / "items" / uid / "leftover.txt").exists()
    quarantined = list((live_dir / "orphan_items").glob("unlinked.stray.scan_*/junk.txt"))
    assert len(quarantined) == 1

    # 2. Legacy Station startup migration: non-UUID DB id, legacy item/<ident>/, collision merge, empty stray & orphan
    leg_root = tmp_path / "legacy"
    leg_root.mkdir(parents=True)
    store = Store(leg_root / "station.db")
    legacy_book = store.create_item(
        id="legacyhex123", identifier="sok.legacy.book1", title="Legacy Scan",
        collection_set="ServantsOfKnowledge-Print", operator="op1", state="scribing",
    )
    store.add_event("legacyhex123", "identifier_assigned", operator="op1")
    coll_uid = "11111111-2222-4333-8444-555555555555"
    store.create_item(
        id=coll_uid, identifier="sok.collision.book2", title="Collision Book",
        collection_set="ServantsOfKnowledge-Print", operator="op1", state="scribing",
    )
    with store.conn() as db:
        db.execute("UPDATE items SET updated_at = 100.0")

    (leg_root / "items" / "sok.legacy.book1" / "capture").mkdir(parents=True)
    (leg_root / "items" / "sok.legacy.book1" / "capture" / "0000.jpg").write_bytes(b"LEGACY-JPG")
    (leg_root / "items" / coll_uid / "capture").mkdir(parents=True)
    (leg_root / "items" / coll_uid / "capture" / "0000.jpg").write_bytes(b"NEW-CAP")
    (leg_root / "items" / "sok.collision.book2" / "capture").mkdir(parents=True)
    (leg_root / "items" / "sok.collision.book2" / "capture" / "0000.jpg").write_bytes(b"OLD-CAP")
    (leg_root / "items" / "sok.collision.book2" / "raw").mkdir(parents=True)
    (leg_root / "items" / "sok.collision.book2" / "raw" / "0000.jpg").write_bytes(b"OLD-RAW")
    (leg_root / "items" / "empty.leftover.dir").mkdir(parents=True)
    (leg_root / "items" / "stray.nonempty.dir").mkdir(parents=True)
    (leg_root / "items" / "stray.nonempty.dir" / "notes.txt").write_text("orphan", encoding="utf-8")

    # Dry-run inspection first without Station.__init__ auto-migration
    raw_st = Station.__new__(Station)
    raw_st.s = Settings(data_dir=str(leg_root))
    raw_st.root = leg_root
    raw_st.store = store
    dry_res = raw_st.migrate_uuid_storage(dry_run=True)
    assert dry_res["uuids_backfilled"] == 1
    assert [m["identifier"] for m in dry_res["migrated"]] == ["sok.legacy.book1"]
    assert [m["identifier"] for m in dry_res["merged"]] == ["sok.collision.book2"]
    assert dry_res["cleaned_empty"] == ["empty.leftover.dir"]
    assert [o["folder"] for o in dry_res["orphaned"]] == ["stray.nonempty.dir"]
    assert (leg_root / "items" / "sok.legacy.book1" / "capture" / "0000.jpg").exists()

    # Boot real Station: runs migration automatically & idempotently
    leg_station = Station(Settings(data_dir=str(leg_root), scan_mode="book"))
    migrated_book = leg_station.store.get_item("sok.legacy.book1")
    assert migrated_book and leg_station._UUID_RE.match(migrated_book["id"])
    assert migrated_book["updated_at"] > 100.0
    assert (leg_root / "items" / migrated_book["id"] / "capture" / "0000.jpg").read_bytes() == b"LEGACY-JPG"
    assert json.loads((leg_root / "items" / migrated_book["id"] / "item.json").read_text())["uuid"] == migrated_book["id"]
    assert not (leg_root / "items" / "sok.legacy.book1").exists()
    assert not (leg_root / "items" / "sok.collision.book2").exists()
    assert (leg_root / "items" / coll_uid / "capture" / "0000.jpg").read_bytes() == b"NEW-CAP"
    assert (leg_root / "items" / coll_uid / "raw" / "0000.jpg").read_bytes() == b"OLD-RAW"
    assert not (leg_root / "items" / "empty.leftover.dir").exists()
    assert not (leg_root / "items" / "stray.nonempty.dir").exists()
    assert len(list((leg_root / "orphan_items").glob("stray.nonempty.dir_*/notes.txt"))) == 1

    # Second run is a complete no-op
    noop = leg_station.migrate_uuid_storage(dry_run=False)
    assert noop["uuids_backfilled"] == 0 and noop["migrated"] == [] and noop["merged"] == [] and noop["orphaned"] == []


def test_scan_duration_tracking_and_ui(tmp_path):
    client = signed_in_client(tmp_path)
    svc = client.app.state.station
    client.post("/api/items", json={"identifier": "sok.time.empty", "title": "Not Scanned"})
    client.post("/api/items", json={"identifier": "sok.time.book1", "title": "Timed Book"})
    for _ in range(3):
        assert client.post("/api/items/sok.time.book1/shoot").status_code == 200  # 6 leaves (0..5)

    # Set known leaf timestamps: 0..3 captured 30s apart over 90s, then a 30m break (>600s), then 4..5 60s later -> active 150s, span 1950s
    item = svc.store.get_item("sok.time.book1")
    ts_values = [1000.0, 1030.0, 1060.0, 1090.0, 2890.0, 2950.0]
    with svc.store.conn() as db:
        for idx, tval in enumerate(ts_values):
            db.execute("UPDATE leaves SET captured_at = ? WHERE item_id = ? AND leaf_number = ?", (tval, item["id"], idx))

    detail = client.get("/api/items/sok.time.book1").json()
    assert detail["scan_seconds"] == 150.0
    assert detail["scan_span_seconds"] == 1950.0
    assert detail["scan_timing"]["breaks"] == 1
    assert detail["scan_timing"]["pages_per_min"] == 2.0  # 5 non-Color-Card pages / 2.5 min

    listed = {b["identifier"]: b for b in client.get("/api/items").json()}
    assert listed["sok.time.book1"]["scan_seconds"] == 150.0
    assert listed["sok.time.empty"]["scan_seconds"] is None

    serialized = svc.portal._serialize_book(svc.store.get_item("sok.time.book1"))
    assert serialized["scan_seconds"] == 150.0 and serialized["scan_span_seconds"] == 1950.0

    html = client.get("/").text
    for marker in ('>Scan time</th>', '<h3>Capture timing</h3>', 'fmtScanDur(', 'scanTimeTitle('):
        assert marker in html


def test_missed_pages_highlighting_and_zero_retake_crop_shift(tmp_path, monkeypatch):
    import io
    from PIL import Image, ImageDraw
    from openscribe.cameras.base import Shot
    client = signed_in_client(tmp_path, auto_crop_on_capture=True, auto_deskew_on_capture=False, background_process=False)
    svc = client.app.state.station
    client.post("/api/items", json={"identifier": "sok.shift.missed", "title": "Shift & Missed"})
    base = "/api/items/sok.shift.missed"

    def make_page(px0, py0, px1, py1, role="left"):
        im = Image.new("RGB", (600, 900), (22, 22, 22))
        d = ImageDraw.Draw(im)
        d.rectangle([px0, py0, px1, py1], fill=(242, 238, 228))
        raw = im.transpose(Image.Transpose.ROTATE_270 if role == "left" else Image.Transpose.ROTATE_90)
        buf = io.BytesIO()
        raw.save(buf, "JPEG", quality=95)
        return buf.getvalue()

    queues = {
        "left": [make_page(90, 90, 510, 810, "left"), make_page(90, 90, 510, 810, "left"), make_page(114, 117, 534, 837, "left")],
        "right": [make_page(90, 90, 510, 810, "right"), make_page(90, 90, 510, 810, "right"), make_page(114, 117, 534, 837, "right")],
    }
    for role in ("left", "right"):
        cam = svc.rig.cameras[role]
        monkeypatch.setattr(cam, "capture", lambda scene=None, r=role: Shot(r, queues[r].pop(0), 0.01, f"{r}.jpg"))

    # Shoot Spread 0 (Color Card + Cover), Spread 1 (centered page [90, 90, 510, 810])
    assert client.post(f"{base}/shoot").status_code == 200  # leaves 0, 1
    assert client.post(f"{base}/shoot").status_code == 200  # leaves 2, 3

    # Lock equal laser box [0.15, 0.10, 0.85, 0.90] (width=420, height=720)
    lk = client.post(f"{base}/laser-crop", json={
        "boxes": {"left": [0.15, 0.10, 0.85, 0.90], "right": [0.15, 0.10, 0.85, 0.90]},
        "locked": True, "equalize": True, "apply": True,
    })
    assert lk.status_code == 200

    # Spread 2 shifts slightly right & down (+24px,+27px -> [114, 117, 534, 837]): locked window tracks shift while keeping exact 420x720 size!
    assert client.post(f"{base}/shoot").status_code == 200  # leaves 4, 5
    after_s2 = client.get(base).json()
    l4 = after_s2["leaves"][4]
    assert l4["width"] == 420 and l4["height"] == 720
    # Verify outer edges of shifted crop stay bright paper (not dark border from rigid unshifted box)
    cap4 = Image.open(io.BytesIO(client.get(f"{base}/leaves/4/image").content))
    assert cap4.getpixel((cap4.width - 8, cap4.height // 2))[0] > 180
    assert cap4.getpixel((8, cap4.height // 2))[0] > 180

    # Manual re-crop via action="crop" + suggest-crop operates against untouched raw/originals (no retake required!)
    sug = client.get(f"{base}/leaves/4/suggest-crop").json()
    assert sug["using_raw"] is True
    # Expand crop wider around full raw frame (460x760 -> [80/600, 80/900, 540/600, 840/900])
    rc = client.post(f"{base}/leaves/4/process", json={"action": "crop", "crop_box": [80/600, 80/900, 540/600, 840/900]})
    assert rc.status_code == 200 and rc.json()["changed"] is True
    l4_recrop = rc.json()["item"]["leaves"][4]
    assert l4_recrop["width"] == 460 and l4_recrop["height"] == 760

    # Missed / mismatched page numbers surface in item_progress pagination_check & UI Missed pages filter
    client.patch(f"{base}/leaves/2", json={"printed_page": 10})
    client.patch(f"{base}/leaves/3", json={"printed_page": 13})  # missing p. 11-12
    prog = client.get(f"{base}/progress").json()
    assert prog["pagination_check"]["status"] == "gap"
    assert prog["pagination_check"]["gaps"][0]["after_leaf"] == 2
    assert prog["pagination_check"]["gaps"][0]["before_leaf"] == 3

    html = client.get("/").text
    for marker in ('leafPaginationIssues(', "pageFilter === 'missed'", 'Missed pages', 'cropShowsRawFor', 'Apply to book &amp; Lock'):
        assert marker in html


def test_capture_fast_paths_live_shell_status_raw_preview_and_pending_proc(client, tmp_path, monkeypatch):
    import io
    from concurrent.futures import Future
    from PIL import Image
    from openscribe.cameras import base as cam_base
    from openscribe.cameras import gphoto2_driver as gpd
    from openscribe.cameras.simulated import SimulatedCamera

    # 1. CameraRig.status() never blocks behind an active capture lock
    rig = cam_base.CameraRig({"left": SimulatedCamera("left")})
    assert rig.status()[0]["ok"] is True
    rig._locks["left"].acquire()
    try:
        busy_stat = rig.status()[0]
        assert busy_stat["ok"] is True and busy_stat["detail"] == "Capturing"
    finally:
        rig._locks["left"].release()

    # 2. Gphoto2Camera.status() fast path when persistent shell is live (no USB auto-detect call)
    cam = gpd.Gphoto2Camera("left", "usb:001,002", model="Canon EOS M50m2")
    monkeypatch.setattr(gpd, "has_live_shell", lambda port, ptp_ip=False: port == "usb:001,002")
    monkeypatch.setattr(gpd, "detect_cameras", lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not probe USB")))
    st_live = cam.status()
    assert st_live["ok"] is True and st_live["model"] == "Canon EOS M50m2"

    # 3. Raw preview endpoint serves <=900px while full /raw serves full size, and get_item honors UUID proc_pending
    station = client.app.state.station
    assert client.post("/api/items", json={"identifier": "sok.fast.preview", "title": "Fast Preview"}).status_code == 201
    assert client.post("/api/items/sok.fast.preview/shoot").status_code == 200
    uid = station._item("sok.fast.preview")["id"]
    raw_p = station._raw_path(uid, 0)
    Image.new("RGB", (2400, 1600), (230, 225, 215)).save(raw_p, "JPEG", quality=90)
    r_prev = client.get("/api/items/sok.fast.preview/leaves/0/raw?size=preview")
    r_full = client.get("/api/items/sok.fast.preview/leaves/0/raw")
    assert r_prev.status_code == 200 and r_full.status_code == 200
    with Image.open(io.BytesIO(r_prev.content)) as ip, Image.open(io.BytesIO(r_full.content)) as ifull:
        assert max(ip.size) <= 900
        assert max(ifull.size) == 2400

    # Simulate an unfinished background _proc_job keyed by item UUID
    pend_fut = Future()
    with station._jobs_lock:
        station._proc_jobs[(uid, 0)] = pend_fut
    try:
        got = station.get_item("sok.fast.preview")
        assert got["leaves"][0]["processing"] is True
    finally:
        pend_fut.set_result(None)
        with station._jobs_lock:
            station._proc_jobs.pop((uid, 0), None)


def test_upright_and_retakes_optimized_and_cleaned_on_finalize(tmp_path):
    """Active upright/ & retakes/ caches stay bounded and compacted while scanning, and vanish on finalize/boot."""
    import io
    from PIL import Image
    from openscribe.config import Settings
    from openscribe.service import Station

    client = signed_in_client(tmp_path, sim_size=(2200, 1600))
    assert client.post("/api/items", json={"identifier": "transient-cleanup-book", "title": "Transient Cleanup"}).status_code == 201
    base = "/api/items/transient-cleanup-book"
    for _ in range(10):  # 20 leaves (0..19)
        assert client.post(f"{base}/shoot").status_code == 200
    svc = client.app.state.station
    idir = svc.item_dir("transient-cleanup-book")

    # 1. Opening >16 full-res upright views evicts older cached files down to 16
    for ln in range(19):
        assert client.get(f"{base}/leaves/{ln}/image").status_code == 200
    full_upright = [p for p in (idir / "upright").glob("*.jpg") if "_raw_p" not in p.name]
    assert len(full_upright) == 16

    # 2. Repeated retakes on the same leaf replace prior retake, and oversized retake JPEGs get compacted <= 1600px
    assert client.post(f"{base}/leaves/2/retake").status_code == 200
    assert (idir / "retakes" / "0002_r1.jpg").is_file()
    # Plant a large realistic capture (>250 KB, >1600px) before 2nd retake to exercise compaction + replacement
    big_im = Image.new("RGB", (2400, 1800), (235, 228, 210))
    for y in range(0, 1800, 7):
        for x in range(0, 2400, 11):
            big_im.putpixel((x, y), ((x * 13) % 255, (y * 17) % 255, 100))
    buf = io.BytesIO()
    big_im.save(buf, "JPEG", quality=98)
    assert len(buf.getvalue()) > 250_000
    (idir / "capture" / "0002.jpg").write_bytes(buf.getvalue())
    assert client.post(f"{base}/leaves/2/retake").status_code == 200
    assert not (idir / "retakes" / "0002_r1.jpg").exists()
    r2 = idir / "retakes" / "0002_r2.jpg"
    assert r2.is_file() and r2.stat().st_size < len(buf.getvalue())
    with Image.open(r2) as rim:
        assert max(rim.size) <= 1600

    # 3. Finish clears upright/; Package clears both upright/ and retakes/
    assert client.post(f"{base}/finish").status_code == 200
    assert not (idir / "upright").exists()
    assert client.post(f"{base}/package").status_code == 200
    assert not (idir / "upright").exists()
    assert not (idir / "retakes").exists()

    # 4. Leftover upright/ and retakes/ on already-finalized books are reclaimed automatically on Station startup
    for d in ("upright", "retakes"):
        (idir / d).mkdir(parents=True, exist_ok=True)
        (idir / d / "stale.jpg").write_bytes(b"stale")
    svc2 = Station(Settings(data_dir=svc.root, portal_sync_seconds=0))
    try:
        assert not (idir / "upright").exists()
        assert not (idir / "retakes").exists()
    finally:
        svc2.close()


def test_audit_and_clean_redundant_retakes_and_caps_future_retakes(client):
    """Audit & clear unwanted 4x retakes/undo/upright copies and cap active retakes to 1 file going forward."""
    svc = client.app.state.station

    # Book A: active scribing with 4x retake on leaf 2 and another retake on leaf 1 -> only 1 file retained in retakes/
    assert client.post("/api/items", json={"identifier": "retake-active-1", "title": "Retake Active"}).status_code == 201
    assert client.post("/api/items/retake-active-1/shoot").status_code == 200
    assert client.post("/api/items/retake-active-1/shoot").status_code == 200
    for _ in range(4):
        assert client.post("/api/items/retake-active-1/leaves/2/retake").status_code == 200
    assert client.post("/api/items/retake-active-1/leaves/1/retake").status_code == 200

    adir = svc.item_dir("retake-active-1")
    assert len(list((adir / "retakes").glob("*.jpg"))) == 1
    undo_img_dirs = [s for s in svc._undo_steps("retake-active-1") if any((s / d).is_dir() for d in ("capture", "raw", "originals"))]
    assert len(undo_img_dirs) == 1

    # Book B: ready_for_packaging with legacy bloated retakes/, .undo/, upright/ from an earlier version
    assert client.post("/api/items", json={"identifier": "retake-legacy-2", "title": "Retake Legacy"}).status_code == 201
    assert client.post("/api/items/retake-legacy-2/shoot").status_code == 200
    assert client.post("/api/items/retake-legacy-2/shoot").status_code == 200
    assert client.post("/api/items/retake-legacy-2/finish").status_code == 200
    assert not (svc.item_dir("retake-legacy-2") / "retakes").exists()

    bdir = svc.item_dir("retake-legacy-2")
    (bdir / "retakes").mkdir(parents=True, exist_ok=True)
    for r in range(1, 5):
        (bdir / "retakes" / f"0002_r{r}.jpg").write_bytes(b"X" * 50_000)
    (bdir / "upright").mkdir(parents=True, exist_ok=True)
    (bdir / "upright" / "0002.jpg").write_bytes(b"U" * 20_000)
    u_old = bdir / ".undo" / "0000000000000001_0001"
    u_old.mkdir(parents=True, exist_ok=True)
    (u_old / "meta.json").write_text('{"kind":"meta","label":"Old"}')
    (u_old / "extra.jpg").write_bytes(b"O" * 30_000)

    # Audit detects both the 4x retake page on Book A and 250 KB reclaimable legacy bloat on Book B
    audit = client.get("/api/station/redundant-copies")
    assert audit.status_code == 200, audit.text
    aj = audit.json()
    assert aj["books_with_high_retakes"] >= 1
    assert aj["total_retake_files"] >= 5
    by_id = {b["identifier"]: b for b in aj["books"]}
    assert by_id["retake-active-1"]["high_retake_leaves"][0]["retakes"] == 4
    assert by_id["retake-legacy-2"]["reclaimable_bytes"] >= 250_000

    # Clean reclaims legacy bloat + active retakes/ while keeping raw/capture/latest 1 undo on scribing
    cln = client.post("/api/station/clean-redundant")
    assert cln.status_code == 200, cln.text
    cj = cln.json()
    assert cj["ok"] is True
    assert cj["files_removed"] >= 7
    assert cj["bytes_freed"] >= 250_000
    assert not (bdir / "retakes").exists()
    assert not (bdir / "upright").exists()
    assert not (bdir / ".undo").exists()
    assert not (adir / "retakes").exists()
    assert len([s for s in svc._undo_steps("retake-active-1") if any((s / d).is_dir() for d in ("capture", "raw", "originals"))]) == 1
    assert (adir / "capture" / "0002.jpg").is_file()
    assert (bdir / "capture" / "0002.jpg").is_file()

    # Startup cleanup also clears leftover transient dirs on ready_for_packaging books automatically
    from openscribe.config import Settings as _Settings
    from openscribe.service import Station as _Station

    (bdir / "retakes").mkdir(parents=True, exist_ok=True)
    (bdir / "retakes" / "legacy.jpg").write_bytes(b"Z" * 1000)
    svc2 = _Station(_Settings(data_dir=svc.root, portal_sync_seconds=0))
    try:
        assert not (bdir / "retakes").exists()
    finally:
        svc2.close()


def test_get_item_no_redundant_writes_and_thumb_cache_fallback(client, monkeypatch):
    """Repeated get_item calls avoid redundant SQLite writes and versioned thumbs use immutable caching + small fallback."""
    import shutil

    assert client.post("/api/items", json={"identifier": "fast-pages-book", "title": "Fast Pages"}).status_code == 201
    assert client.post("/api/items/fast-pages-book/shoot").status_code == 200
    assert client.post("/api/items/fast-pages-book/shoot").status_code == 200

    svc = client.app.state.station
    # First get_item warms any missing cached metadata
    assert client.get("/api/items/fast-pages-book").status_code == 200

    # Delete raw/ (like after raw_only prune) — second get_item must still do ZERO SQLite leaf writes on subsequent views
    shutil.rmtree(svc.item_dir("fast-pages-book") / "raw", ignore_errors=True)
    # Warm once so DB reflects has_raw without raw_bytes
    assert client.get("/api/items/fast-pages-book").status_code == 200

    write_calls = []
    orig_bulk = svc.store.bulk_update_leaf_fields
    monkeypatch.setattr(svc.store, "bulk_update_leaf_fields", lambda *a, **kw: (write_calls.append(a), orig_bulk(*a, **kw))[1])
    assert client.get("/api/items/fast-pages-book").status_code == 200
    assert len(write_calls) == 0

    # Remove thumbs/small/0001.jpg -> small thumb falls back to thumbs/0001.jpg and returns immutable Cache-Control when ?v= is set
    (svc.item_dir("fast-pages-book") / "thumbs" / "small" / "0001.jpg").unlink(missing_ok=True)
    th = client.get("/api/items/fast-pages-book/leaves/1/thumb?size=small&v=1")
    assert th.status_code == 200
    assert "immutable" in th.headers.get("cache-control", "")


def test_page_number_repair_avoids_mid_book_one_and_fixes_from_beginning_in_review(client):
    """Spurious p. 1 in the middle does not override beginning offsets, and Review can explicitly start p. 1 from Cover or Leaf 2."""
    assert client.post("/api/items", json={"identifier": "mid-one-book", "title": "Mid One"}).status_code == 201
    for _ in range(5):
        assert client.post("/api/items/mid-one-book/shoot").status_code == 200
    # Finish capture -> now in Review (ready_for_packaging), 10 leaves (0=Color Card, 1=Cover, 2..7=Normal, 8=Cover, 9=Color Card)
    assert client.post("/api/items/mid-one-book/finish").status_code == 200

    # Simulate tied/noisy OCR: early leaves match Cover=1 offset (L2=2, L3=3) while L6=1, L7=2 look like a tied mid-book p. 1
    assert client.patch("/api/items/mid-one-book/leaves/2", json={"printed_page": 2, "propagate_forward": False}).status_code == 200
    assert client.patch("/api/items/mid-one-book/leaves/3", json={"printed_page": 3, "propagate_forward": False}).status_code == 200
    assert client.patch("/api/items/mid-one-book/leaves/6", json={"printed_page": 1, "propagate_forward": False}).status_code == 200
    assert client.patch("/api/items/mid-one-book/leaves/7", json={"printed_page": 2, "propagate_forward": False}).status_code == 200

    auto = client.post("/api/items/mid-one-book/resolve-page-numbers", json={"fallback_start_first": False})
    assert auto.status_code == 200, auto.text
    aj = auto.json()
    assert aj["repaired"] is True and aj["gaps_after"] == 0
    assert aj["anchor_leaf"] == 1 and aj["start_page"] == 1

    # Explicit operator override during Review: start p. 1 on first Normal page (Leaf 2) clears Cover & fixes sequence cleanly
    ov = client.post("/api/items/mid-one-book/resolve-page-numbers", json={"anchor_leaf": 2, "start_page": 1})
    assert ov.status_code == 200 and ov.json()["gaps_after"] == 0
    leaves = {l["leaf_number"]: l for l in ov.json()["item"]["leaves"]}
    assert leaves[1]["printed_page"] is None
    assert [leaves[n]["printed_page"] for n in range(2, 8)] == [1, 2, 3, 4, 5, 6]





























