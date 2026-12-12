import json

import pytest
from fastapi.testclient import TestClient

from ecutech import licensing
from ecutech.ai import assistant
from ecutech.core.binfile import EcuBinary
from ecutech.core.project import Project
from ecutech.core.synth import make_demo_bin
from ecutech.web import server


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "PROJECT_DIR", tmp_path)
    return TestClient(server.app)


def test_full_workflow(client):
    st = client.post("/api/projects/demo?fuel=petrol").json()
    pid = st["id"]
    assert len(st["maps"]) >= 9
    prev = client.post(f"/api/projects/{pid}/solutions/stage1/preview", json={"params": {"torque_pct": 25}}).json()
    assert prev["ok"] and prev["modifications"]
    st = client.post(f"/api/projects/{pid}/apply").json()
    assert st["modified_zones"] > 0 and st["can_undo"]
    r = client.get(f"/api/projects/{pid}/download")
    assert r.status_code == 200 and len(r.content) == 512 * 1024
    pack = client.get(f"/api/projects/{pid}/mappack")
    assert json.loads(pack.content)["format"] == "ecutech-mappack"
    mid = st["maps"][0]["id"]
    m = client.get(f"/api/projects/{pid}/maps/{mid}").json()
    m2 = client.post(f"/api/projects/{pid}/maps/{mid}/edit",
                     json={"operation": "add", "value": 1.5, "rows": [0, 0], "cols": [0, 1]}).json()
    assert m2["values"][0][0] == pytest.approx(m["values"][0][0] + 1.5)
    st = client.post(f"/api/projects/{pid}/undo").json()
    st = client.post(f"/api/projects/{pid}/undo").json()
    assert st["modified_zones"] == 0
    assert client.post(f"/api/projects/{pid}/solutions/dpf_off/preview", json={}).status_code == 400


def test_upload_and_mappack_import(client):
    data, _ = make_demo_bin("diesel")
    st = client.post("/api/projects", files={"file": ("x.bin", data)}).json()
    pack = client.get(f"/api/projects/{st['id']}/mappack").content
    st2 = client.post("/api/projects", files={"file": ("y.bin", data)}).json()
    r = client.post(f"/api/projects/{st2['id']}/mappack", files={"file": ("p.ecumap", pack)}).json()
    assert len(r["state"]["maps"]) == len(st["maps"])


def test_licence_sign_verify(tmp_path):
    out = licensing.keygen(tmp_path, install_public=False)
    pub = (out / "license_pub.pem").read_bytes()
    tok = licensing.issue(out / "license_private.pem", "Garage Test", days=30, tier="standard")
    r = licensing.verify(tok, pub)
    assert r["valid"] and r["tier"] == "standard"
    bad = tok[:-3] + ("AAA" if tok[-3:] != "AAA" else "BBB")
    assert not licensing.verify(bad, pub)["valid"]
    other = licensing.issue(out / "license_private.pem", "X", days=30, machine="DEADBEEF")
    assert not licensing.verify(other, pub)["valid"]


def test_ai_digest_serializable_and_no_credentials(monkeypatch):
    p = Project(EcuBinary(make_demo_bin("petrol")[0]))
    p.scan()
    json.dumps([assistant.map_digest(p.ecu, m) for m in p.maps])
    monkeypatch.setattr(assistant, "_client", lambda: (_ for _ in ()).throw(assistant.AIUnavailable("x")))
    with pytest.raises(assistant.AIUnavailable):
        assistant.plan(p.ecu, p.info, p.maps, "stage 1")


def test_multimap_api(client):
    st = client.post("/api/projects/demo?fuel=petrol&thorough=true").json()
    pid = st["id"]
    assert "banks" in st and st["multimap_capable"] is False
    r = client.post(f"/api/projects/{pid}/multimap", json={"preset": "road_track"}).json()
    assert len(r["variants"]) == 3
    dl = client.get(f"/api/projects/{pid}/multimap/1/download")
    assert dl.status_code == 200 and len(dl.content) == 512 * 1024
    # commutation interne refusée sans profil
    bad = client.post(f"/api/projects/{pid}/multimap", json={"preset": "road_track", "switched": True})
    assert bad.status_code == 400
    b = client.get(f"/api/projects/{pid}/banks").json()
    assert "banks" in b
