"""担当者が Issue に書き残すコメント。"""
from __future__ import annotations

import pytest
from fake_bos import forget
from fastapi.testclient import TestClient
from test_auth import OPERATOR, VIEWER, bearer, certs, token  # noqa: F401
from test_auth import http as secured  # noqa: F401

from workorder import state
from workorder.domain.issue import Issue
from workorder.main import app


@pytest.fixture
def http():
    return TestClient(app)


def _issue(id_: str = "i1") -> str:
    state.issues[id_] = Issue(issue_id=id_, title="照明", issue_type="FacilityAsset")
    return f"/issues/{id_}/comments"


def test_comments_are_kept_in_order_per_issue(http):
    url, other = _issue(), _issue("i2")
    first = http.post(url, json={"body": " 現地を確認した\n部品待ち "})
    assert first.status_code == 201
    assert (first.json()["body"], first.json()["author"]) == ("現地を確認した\n部品待ち", "unauthenticated")
    http.post(other, json={"body": "別の件"})
    assert http.patch("/issues/i1/resolve").status_code == 200
    second = http.post(url, json={"body": "完了の後の記録"})  # 完了にした Issue にも書ける
    state.issue_comments = dict(reversed(state.issue_comments.items()))  # 再起動の後は、書いた順に並ばない
    assert http.get(url).json() == [first.json(), second.json()]


@pytest.mark.parametrize("body", [
    {}, {"body": ""}, {"body": " \n"}, {"body": "あ" * 2001}, {"body": "a", "author": "x"}])
def test_rejected_comments(http, body):
    url = _issue()
    assert http.post(url, json=body).status_code == 422
    assert http.get(url).json() == []


def test_unknown_issue_and_no_way_to_change_a_comment(http):
    assert http.get("/issues/x/comments").status_code == 404
    assert http.post("/issues/x/comments", json={"body": "a"}).status_code == 404
    url = _issue()
    id_ = http.post(url, json={"body": "a"}).json()["comment_id"]
    for method in ("PUT", "PATCH", "DELETE"):
        assert http.request(method, url, json={"body": "b"}).status_code == 405
        assert http.request(method, f"{url}/{id_}", json={"body": "b"}).status_code == 404


def test_author_is_the_token_subject_and_a_viewer_only_reads(secured):  # noqa: F811
    url = _issue()
    assert secured.post(url, json={"body": "a"}, headers=bearer(token(VIEWER))).status_code == 403
    written = secured.post(url, json={"body": "a"}, headers=bearer(token(OPERATOR, sub="boss")))
    assert (written.status_code, written.json()["author"]) == (201, "boss")
    assert secured.get(url, headers=bearer(token(VIEWER))).json() == [written.json()]


def test_comments_survive_a_restart(bos, monkeypatch, tmp_path):
    monkeypatch.setenv("BUILDING_OS_URL", bos.url)
    monkeypatch.setenv("BUILDING_OS_TOKEN", "t1")
    monkeypatch.setenv("WO_DB_PATH", str(tmp_path / "wo.db"))
    with TestClient(app) as http:
        issue = http.post("/issues", json={"title": "t", "issue_type": "EHS"}).json()["issue_id"]
        url = f"/issues/{issue}/comments"
        before = [http.post(url, json={"body": str(i)}).json() for i in range(5)]
    forget()
    with TestClient(app) as http:
        assert http.get(url).json() == before
