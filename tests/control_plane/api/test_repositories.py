from fastapi.testclient import TestClient


def test_create_repository_201(client: TestClient) -> None:
    r = client.post("/api/repositories", json={"name": "sample", "url": "file:///r.git", "build_tool": "gradle"})
    assert r.status_code == 201
    body = r.json()
    assert body["name"] == "sample"
    assert body["url"] == "file:///r.git"
    assert body["stack"] == "java"
    assert body["build_tool"] == "gradle"
    assert body["autonomy_level"] == "supervised"
    assert isinstance(body["id"], int)


def test_duplicate_repository_409(client: TestClient) -> None:
    payload = {"name": "sample", "url": "file:///r.git"}
    assert client.post("/api/repositories", json=payload).status_code == 201
    assert client.post("/api/repositories", json=payload).status_code == 409


def test_repository_validation_422(client: TestClient) -> None:
    assert client.post("/api/repositories", json={"name": "a", "url": ""}).status_code == 422
    assert client.post("/api/repositories", json={"name": "a", "url": "u", "build_tool": "ant"}).status_code == 422


def test_hostile_url_422(client: TestClient) -> None:
    for url in ("ext::sh -c x", "--upload-pack=x", "git@host:x.git", "https://u:p@h/x.git"):
        assert client.post("/api/repositories", json={"name": "a", "url": url}).status_code == 422, url


def test_list_and_get_repositories(client: TestClient) -> None:
    a = client.post("/api/repositories", json={"name": "a", "url": "file:///a.git"}).json()
    b = client.post("/api/repositories", json={"name": "b", "url": "file:///b.git", "config": {"x": 1}}).json()
    assert [r["name"] for r in client.get("/api/repositories").json()] == ["a", "b"]
    one = client.get(f"/api/repositories/{b['id']}").json()
    assert (one["name"], one["config"]) == ("b", {"x": 1})
    assert client.get("/api/repositories/999").status_code == 404
    assert a["config"] == {}


def test_patch_repository_validates_config(client: TestClient) -> None:
    from sqlalchemy import select

    from sdlc_control_plane.db.models import AuditEvent
    from sdlc_control_plane.db.session import session_scope

    repo = client.post("/api/repositories", json={"name": "a", "url": "file:///a.git"}).json()
    bad = client.patch(f"/api/repositories/{repo['id']}", json={"config": {"coverage": {"threshold": 2}}})
    assert bad.status_code == 422
    assert "threshold" in bad.text
    assert client.get(f"/api/repositories/{repo['id']}").json()["config"] == {}
    good = {"autonomy_level": "standard", "build_tool": "maven", "config": {"retry_caps": {"change_rounds": 1}}}
    r = client.patch(f"/api/repositories/{repo['id']}", json=good)
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["autonomy_level"], body["build_tool"], body["config"]) == (
        "standard",
        "maven",
        {"retry_caps": {"change_rounds": 1}},
    )
    assert client.patch(f"/api/repositories/{repo['id']}", json={"autonomy_level": "yolo"}).status_code == 422
    nulls = client.patch(f"/api/repositories/{repo['id']}", json={"config": None, "build_tool": None}).json()
    assert (nulls["config"], nulls["build_tool"]) == ({"retry_caps": {"change_rounds": 1}}, None)
    assert client.patch("/api/repositories/999", json={}).status_code == 404
    with session_scope(client.app.state.session_factory) as s:  # type: ignore[attr-defined]
        actions = list(s.scalars(select(AuditEvent.action)))
    assert actions.count("repository.updated") == 2
