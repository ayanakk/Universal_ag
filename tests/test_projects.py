import importlib
import io

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIVERSAL_AG_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("UNIVERSAL_AG_PROJECTS_DIR", str(tmp_path / "projects"))
    import server.paths, server.db
    importlib.reload(server.paths)
    importlib.reload(server.db)
    import server.services.dubsteps, server.services.pipeline, server.routes, server.project_routes, server.dub_routes, server.main
    for m in (server.services.dubsteps, server.services.pipeline, server.routes, server.project_routes, server.dub_routes, server.main):
        importlib.reload(m)
    return TestClient(server.main.app)


def test_project_lifecycle_persists(client, tmp_path, tiny_video):
    r = client.post("/api/projects", json={"name": "Demo", "description": "d", "target_langs": ["en", "hi"]})
    assert r.status_code == 200
    pid = r.json()["id"]
    assert r.json()["has_video"] is False

    # convert without a video is rejected
    assert client.post(f"/api/projects/{pid}/convert").status_code == 400

    r = client.post(f"/api/projects/{pid}/video", files={"video": ("clip.mp4", io.BytesIO(tiny_video), "video/mp4")})
    assert r.status_code == 200 and r.json()["has_video"] and r.json()["video_size"] == len(tiny_video)
    assert client.get(f"/api/projects/{pid}/video").content[:4] == tiny_video[:4]

    r = client.post(f"/api/projects/{pid}/video", files={"video": ("a.txt", io.BytesIO(b"x"), "text/plain")})
    assert r.status_code == 400

    r = client.patch(f"/api/projects/{pid}", json={"name": "Renamed", "start_time": 2, "end_time": 5})
    assert r.json()["name"] == "Renamed" and r.json()["end_time"] == 5
    assert client.patch(f"/api/projects/{pid}", json={"end_time": 1}).status_code == 400
    r = client.patch(f"/api/projects/{pid}", json={"start_time": None, "end_time": None})
    assert r.json()["start_time"] is None

    # "restart": the data is read back from SQLite
    got = client.get(f"/api/projects/{pid}").json()
    assert got["name"] == "Renamed" and got["target_langs"] == ["en", "hi"] and got["has_video"]
    assert [p["id"] for p in client.get("/api/projects").json()] == [pid]

    assert client.delete(f"/api/projects/{pid}").status_code == 200
    assert client.get(f"/api/projects/{pid}").status_code == 404
    assert not (tmp_path / "projects" / pid).exists()


def test_validation(client):
    assert client.post("/api/projects", json={"name": "  "}).status_code == 400
    assert client.post("/api/projects", json={"name": "x", "target_langs": []}).status_code == 400
