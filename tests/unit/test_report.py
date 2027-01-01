"""問合せの照会（ポータル）と、申請者への完了報告（メール）。メールは手元の SMTP サーバーで実際に受ける。"""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from email import message_from_bytes, policy

import httpx
import pytest
import respx
from aiosmtpd.controller import Controller
from fake_bos import forget
from fastapi.testclient import TestClient
from test_auth import ISS, OPERATOR, VIEWER, bearer, jwk, token

from workorder import state
from workorder.auth import Auth
from workorder.bos.auth import BuildingOSAuth
from workorder.domain.inquiry_report import utcnow
from workorder.domain.issue import InquiryOrigin, Issue
from workorder.mailer import Mailer, MailError
from workorder.main import app
from workorder.portal import PortalClient, PortalError
from workorder.store import Store
from workorder.tasks import notify
from workorder.tasks import report as mod

PORTAL = "http://portal.test"
URL = f"{PORTAL}/api/integrations/inquiries/B1/000042"
EMAIL, BODY = "person@tenant.example", "水が垂れています"
SMTP_HOST = "127.0.0.1"


def inquiry(**submitter) -> dict:
    return {
        "receiptNo": "000042", "buildingId": "B1", "type": {"code": "leak", "title": "水漏れ"}, "severity": "major",
        "location": {"level": "space", "id": "R101", "label": "会議室A", "note": "窓側"}, "body": BODY,
        "fieldValues": {"since": "朝から"}, "attachmentCount": 1, "createdAt": "2026-12-01T00:00:00.000Z",
        "submitter": {"displayName": "申請 者", "email": EMAIL, "emailVerified": True, **submitter},
    }


class Inbox:
    """受けたメールを貯める SMTP サーバー。`replies` があれば、宛先への応答に順に使う。"""

    def __init__(self) -> None:
        self.mails: list = []
        self.rcpts: list[list[str]] = []
        self.replies: list[str] = []
        self.on_mail = self.on_quit = ""

    async def handle_MAIL(self, server, session, envelope, address, options):
        if self.on_mail:
            return self.on_mail
        envelope.mail_from = address
        return "250 OK"

    async def handle_QUIT(self, server, session, envelope):
        return self.on_quit or "221 Bye"

    async def handle_RCPT(self, server, session, envelope, address, options):
        if self.replies:
            return self.replies.pop(0)
        envelope.rcpt_tos.append(address)
        return "250 OK"

    async def handle_DATA(self, server, session, envelope):
        self.rcpts.append(envelope.rcpt_tos)
        self.mails.append(message_from_bytes(envelope.content, policy=policy.default))
        return "250 OK"


@pytest.fixture
def inbox():
    box = Inbox()
    controller = Controller(box, hostname=SMTP_HOST, port=0)
    # port=0 では aiosmtpd の起動確認が使えないので、空きポートを先に選ぶ
    import socket
    with socket.socket() as probe:
        probe.bind((SMTP_HOST, 0))
        controller.port = probe.getsockname()[1]
    controller.start()
    box.port = controller.port
    yield box
    controller.stop()


@pytest.fixture
def portal():
    with respx.mock:
        yield respx.get(URL).respond(json=inquiry())


@pytest.fixture
def service(inbox, portal):
    state.portal = PortalClient(PORTAL, BuildingOSAuth(static_token="t"))
    state.reporter = mod.ReportService(state.portal, Mailer(SMTP_HOST, inbox.port, "FM <fm@bldg.example>", "none"))
    return state.reporter


@pytest.fixture
def http():
    return TestClient(app)


def same_thread() -> httpx.AsyncClient:
    """SQLite を開いたテストで使う。TestClient は API を別のスレッドで動かすので、保存できない。"""
    return httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://app")


def make_issue(receipt_no: str | None = "000042", id_: str = "i1") -> Issue:
    issue = Issue(
        issue_id=id_, title="[問合せ] 水漏れ", issue_type="FacilityAsset", derived_from_type="Inquiry",
        inquiry=InquiryOrigin(point_id="P", seq=1, building_id="B1", receipt_no=receipt_no),
    )
    state.issues[id_] = issue
    return issue


def failures() -> list[str]:
    return [n.payload for n in notify.deliveries() if n.topic == "inquiry.report.failed"]


# ── 完了の報告 ────────────────────────────────────────────────────────────────

async def test_resolving_an_inquiry_mails_the_submitter(service, inbox, portal, caplog, tmp_path):
    http = same_thread()
    caplog.set_level(logging.DEBUG)
    state.store = Store(str(tmp_path / "wo.db"))
    make_issue()
    resp = await http.patch("/issues/i1/resolve", json={"message": " 配管を交換しました。 "})
    assert (resp.status_code, resp.json()["issue_status"]) == (200, "Resolved")
    assert (await http.get("/issues/i1/report")).json()["status"] == "pending"
    assert not portal.called  # 応答は送信を待たない

    await service.send_due()
    report = (await http.get("/issues/i1/report")).json()
    assert (report["status"], report["reason"], report["attempts"]) == ("sent", None, 1)
    [mail] = inbox.mails
    assert inbox.rcpts == [[EMAIL]]
    assert mail["Subject"] == "[問合せ] 受付番号 000042 の対応が完了しました"
    assert (mail["To"], mail["From"]) == (EMAIL, "FM <fm@bldg.example>")
    text = mail.get_content()
    for part in ("申請 者 様", "000042", "水漏れ", "会議室A", "配管を交換しました。"):
        assert part in text
    assert BODY not in text
    assert portal.calls.last.request.headers["Authorization"] == "Bearer t"

    # 2 回は送らない
    await http.patch("/issues/i1/resolve", json={"message": "again"})
    await service.send_due()
    assert len(inbox.mails) == 1
    assert (await http.post("/issues/i1/report", json={})).status_code == 409

    # 連絡先と本文は、ログにも保存先にも残らない
    saved = " ".join(row[0] for row in state.store.db.execute("SELECT body FROM records"))
    assert "配管" in saved
    logged = " ".join(r.getMessage() for r in caplog.records if r.name != "mail.log")  # テスト用のサーバーのログを除く
    for secret in (EMAIL, BODY):
        assert secret not in logged and secret not in saved
    state.store.close()


async def test_resolving_without_a_report(http, service, inbox):
    make_issue()
    assert http.patch("/issues/i1/resolve", json={"notify_submitter": False}).status_code == 200
    assert http.get("/issues/i1/report").status_code == 404
    # 後から報告できる
    assert http.post("/issues/i1/report", json={"message": "済"}).status_code == 202
    await service.send_due()
    assert len(inbox.mails) == 1


def test_asking_for_a_report_on_an_already_resolved_issue(http, service):
    make_issue()
    http.patch("/issues/i1/resolve", json={"notify_submitter": False})
    ask = {"notify_submitter": True, "message": "済"}
    assert http.patch("/issues/i1/resolve", json=ask).status_code == 200
    assert state.inquiry_reports["i1"].message == "済"
    assert http.patch("/issues/i1/resolve", json=ask).status_code == 409  # もう頼んである


def test_report_that_cannot_be_sent_is_refused_only_when_asked_for(http, service):
    make_issue(receipt_no=None)
    assert http.patch("/issues/i1/resolve", json={"notify_submitter": True}).status_code == 409
    assert state.issues["i1"].issue_status == "Open"
    assert http.patch("/issues/i1/resolve").status_code == 200
    assert state.inquiry_reports == {}

    make_issue(id_="i2")
    assert http.post("/issues/i2/report", json={}).status_code == 409  # まだ完了していない
    state.reporter = None
    assert http.patch("/issues/i2/resolve", json={"notify_submitter": True}).status_code == 409
    assert http.patch("/issues/i2/resolve").status_code == 200

    plain = http.post("/issues", json={"title": "t", "issue_type": "EHS"}).json()["issue_id"]
    assert http.patch(f"/issues/{plain}/resolve").status_code == 200
    assert http.patch("/issues/none/resolve").status_code == 404


@pytest.mark.parametrize(("submitter", "reason"), [
    ({"email": None, "emailVerified": False}, "no_contact"),
    ({"emailVerified": False}, "email_unverified"),
    ({"email": "a@x.example, b@y.example"}, "invalid_email"),
    ({"email": "a@x.example\nBcc: b@y.example"}, "invalid_email"),
])
async def test_undeliverable_address_fails_at_once_and_is_reported(http, service, inbox, portal, submitter, reason):
    portal.respond(json=inquiry(**submitter))
    make_issue()
    http.patch("/issues/i1/resolve", json={"message": "交換しました"})
    await service.send_due()
    report = state.inquiry_reports["i1"]
    assert (report.status, report.reason, inbox.mails) == ("failed", reason, [])
    assert len(failures()) == 1 and "example" not in failures()[0]
    assert "report_failed" in http.get("/ops/flows/i1").json()["problem_flags"]

    # 直してから送り直せる
    portal.respond(json=inquiry())
    assert http.post("/issues/i1/report", json={}).status_code == 202
    await service.send_due()
    assert (state.inquiry_reports["i1"].status, len(inbox.mails)) == ("sent", 1)
    assert "交換しました" in inbox.mails[0].get_content()  # 前の連絡文を引き継ぐ


@pytest.mark.parametrize("trouble", ["portal", "smtp"])
async def test_outage_is_retried_until_it_recovers_or_gives_up(http, service, inbox, portal, trouble):
    make_issue()
    if trouble == "portal":
        portal.respond(503)
    inbox.replies = ["451 try later"] * 2
    http.patch("/issues/i1/resolve")
    report = state.inquiry_reports["i1"]
    delays = []
    for _ in range(2):
        await service.send_due()
        delays.append(round((report.next_try_at - utcnow()).total_seconds()))
        await service.send_due()  # まだ時刻が来ていない
        report.next_try_at = utcnow()
    assert (report.status, report.attempts, delays) == ("pending", 2, [30, 60])
    assert report.reason == ("portal_unavailable" if trouble == "portal" else "recipient_refused")
    assert failures() == []

    if trouble == "portal":
        report.created_at -= timedelta(days=3)
        await service.send_due()
        assert (report.status, len(failures())) == ("failed", 1)
    else:
        await service.send_due()
        assert (report.status, len(inbox.mails)) == ("sent", 1)


async def test_unsent_report_survives_a_restart(service, inbox, tmp_path):
    path = str(tmp_path / "wo.db")
    state.store = Store(path)
    make_issue()
    await same_thread().patch("/issues/i1/resolve", json={"message": "済"})
    state.store.close()
    portal, mailer = state.portal, service._mailer
    forget()

    state.store = Store(path)
    state.store.load()
    svc = mod.ReportService(portal, mailer)
    task = asyncio.create_task(svc.run())
    async with asyncio.timeout(5):
        while not inbox.mails:
            await asyncio.sleep(0.01)
        # 動いている間に頼まれた報告も、待たずに送る
        svc.request(make_issue(id_="i2"), None)
        while len(inbox.mails) < 2:
            await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert "済" in inbox.mails[0].get_content()
    state.store.close()


# ── メールサーバー ────────────────────────────────────────────────────────────

async def test_mail_errors(inbox):
    ok = Mailer(SMTP_HOST, inbox.port, "fm@bldg.example", "none")
    inbox.replies = ["550 no such user"]
    with pytest.raises(MailError) as refused:
        await ok.send(EMAIL, "s", "b", "m")
    assert (refused.value.reason, refused.value.permanent) == ("recipient_refused", True)
    assert EMAIL not in str(refused.value)
    # こちらの設定の誤りは、直せば送れる
    inbox.on_mail = "530 authentication required"
    with pytest.raises(MailError) as sender:
        await ok.send(EMAIL, "s", "b", "m")
    assert (sender.value.reason, sender.value.permanent) == ("smtp_rejected", False)
    inbox.on_mail = ""
    # 暗号化を求めたのにサーバーが対応していなければ、平文では送らない
    with pytest.raises(MailError) as plain:
        await Mailer(SMTP_HOST, inbox.port, "fm@bldg.example").send(EMAIL, "s", "b", "m")
    assert (plain.value.reason, plain.value.permanent, inbox.mails) == ("smtp_unavailable", False, [])
    # 受け付けた後の切断の失敗は、送信の失敗ではない
    inbox.on_quit = "421 shutting down"
    await ok.send(EMAIL, "s", "b", "m")
    assert len(inbox.mails) == 1


def test_settings(monkeypatch):
    assert mod.from_env(PortalClient.from_env()) is None
    monkeypatch.setenv("SMTP_HOST", "smtp.test")
    with pytest.raises(RuntimeError, match="MAIL_FROM"):
        Mailer.from_env()
    monkeypatch.setenv("MAIL_FROM", "FM <fm@bldg.example>")
    with pytest.raises(RuntimeError, match="PORTAL_API_URL"):
        mod.from_env(None)
    assert (Mailer.from_env().port, Mailer.from_env().security) == (587, "starttls")
    monkeypatch.setenv("SMTP_USERNAME", "u")
    with pytest.raises(RuntimeError, match="SMTP_PASSWORD"):
        Mailer.from_env()
    monkeypatch.setenv("SMTP_PASSWORD", "hidden")
    assert "hidden" not in repr(Mailer.from_env())
    monkeypatch.setenv("SMTP_SECURITY", "none")
    with pytest.raises(RuntimeError, match="clear"):
        Mailer.from_env()


# ── ポータルへの照会 ──────────────────────────────────────────────────────────

def test_lookup_shows_the_body_and_contact_to_operators_only(service, portal, caplog):
    caplog.set_level(logging.INFO)
    make_issue()
    respx.get(f"{ISS}/protocol/openid-connect/certs").respond(json={"keys": [jwk()]})
    state.auth = Auth(ISS)
    http = TestClient(app)
    assert http.get("/issues/i1/inquiry").status_code == 401
    assert http.get("/issues/i1/inquiry", headers=bearer(token(VIEWER))).status_code == 403
    assert not portal.called
    resp = http.get("/issues/i1/inquiry", headers=bearer(token(OPERATOR)))
    assert (resp.status_code, resp.headers["cache-control"]) == (200, "no-store")
    assert (resp.json()["body"], resp.json()["submitter"]["email"]) == (BODY, EMAIL)
    assert "audit: GET /issues/i1/inquiry by u1" in caplog.text
    assert EMAIL not in caplog.text


@pytest.mark.parametrize(("reply", "reason", "status"), [
    ({"status_code": 404}, "not_found", 404),
    ({"status_code": 403}, "portal_refused", 502),
    ({"status_code": 401}, "portal_refused", 502),
    ({"status_code": 503}, "portal_unavailable", 502),
    ({"status_code": 302, "headers": {"location": "http://other.test/"}}, "portal_unavailable", 502),
    ({"text": "<html>"}, "portal_unexpected_response", 502),
    ({"json": {"body": BODY}}, "portal_unexpected_response", 502),
    ({"json": {**inquiry(), "receiptNo": "000043"}}, "portal_unexpected_response", 502),
])
def test_lookup_failures(http, service, portal, reply, reason, status):
    portal.respond(**reply)
    make_issue()
    resp = http.get("/issues/i1/inquiry")
    assert (resp.status_code, resp.json()) == (status, {"detail": reason})


async def test_lookup_keeps_the_ids_inside_the_path(portal):
    client = PortalClient(PORTAL, httpx.Auth())
    route = respx.route(host="portal.test").respond(404)
    with pytest.raises(PortalError):
        await client.get_inquiry("B/../x?y", "1#2")
    assert route.calls.last.request.url.raw_path == b"/api/integrations/inquiries/B%2F..%2Fx%3Fy/1%232"
    calls = route.call_count
    with pytest.raises(PortalError):
        await client.get_inquiry("B1", "..")
    assert route.call_count == calls


def test_lookup_that_cannot_be_made(http):
    make_issue()
    assert http.get("/issues/i1/inquiry").status_code == 409  # 設定が無い
    assert http.get("/issues/none/inquiry").status_code == 404
    assert http.get("/ops/flows/i1").json()["can_look_up"] is False


# ── 画面からの操作 ────────────────────────────────────────────────────────────

def test_actions_from_the_screen(http, service):
    make_issue()
    flow = http.get("/ops/flows/i1").json()
    assert (flow["can_look_up"], flow["can_report"], flow["inquiry_report"]) == (True, True, None)

    def act(action, **payload):
        return http.post("/ops/actions", json={
            "targetType": "issue", "targetId": "i1", "action": action, "payload": payload}).status_code

    assert act("resolve", message="x" * 2001) == 422
    assert act("resolve", message="済", notify_submitter=True) == 200
    flow = http.get("/ops/flows/i1").json()
    assert (flow["issue"]["issue_status"], flow["inquiry_report"]["message"]) == ("Resolved", "済")
    assert act("report") == 409
