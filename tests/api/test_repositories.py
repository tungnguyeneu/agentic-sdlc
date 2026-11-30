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
