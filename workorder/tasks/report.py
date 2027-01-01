"""問合せの申請者への、対応完了の報告（メール）。

Issue を完了にしたときに `request()` で未送信として記録し、背後の `ReportService.run()` が送る。宛先は送る直前に
ポータルから取り、保存しない。ポータルやメールサーバーが止まっていれば、間隔を空けて送り直す。
送った直後に止まると、同じメールをもう一度送ることがある（Message-ID は同じ）。
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import timedelta

from .. import state
from ..domain import topics
from ..domain.inquiry_report import InquiryReport, ReportStatus, utcnow
from ..domain.issue import InquiryOrigin, Issue
from ..mailer import Mailer, MailError
from ..portal import InquiryDetail, PortalClient, PortalError
from .notify import enqueue

logger = logging.getLogger(__name__)

_BACKOFF_SEC = (30.0, 3600.0)
_GIVE_UP = timedelta(days=3)


class _Undeliverable(Exception):
    """送り直しても直らない。"""


def compose(inquiry: InquiryDetail, message: str | None) -> tuple[str, str]:
    """件名と本文。問合せの本文は載せない（転送や誤送信で広がらないように）。"""
    details = [f"受付番号: {inquiry.receipt_no}"]
    if inquiry.type.title:
        details.append(f"種別: {inquiry.type.title}")
    if inquiry.location:
        details.append(f"場所: {inquiry.location.label}")
    parts = [
        f"{inquiry.submitter.display_name} 様" if inquiry.submitter.display_name else "お問い合わせいただいた方へ",
        "お問い合わせいただいた件の対応が完了しましたので、お知らせします。",
        "\n".join(details),
        *([f"担当者からの連絡:\n{message}"] if message else []),
        "このメールは自動で送信しています。",
    ]
    return f"[問合せ] 受付番号 {inquiry.receipt_no} の対応が完了しました", "\n\n".join(parts) + "\n"


class ReportService:
    def __init__(self, portal: PortalClient, mailer: Mailer) -> None:
        self._portal, self._mailer = portal, mailer
        self._wake = asyncio.Event()

    def request(self, issue: Issue, message: str | None) -> InquiryReport:
        """報告を未送信として記録する。前に失敗した報告があれば置き換える。"""
        report = InquiryReport(issue_id=issue.issue_id, message=message)
        state.inquiry_reports[issue.issue_id] = report
        self._wake.set()
        return report

    async def run(self) -> None:
        while True:
            self._wake.clear()
            try:
                await self.send_due()
            except Exception:
                logger.exception("report: sending failed")
                await asyncio.sleep(5)
                continue
            waiting = [r.next_try_at for r in state.inquiry_reports.values() if r.status == ReportStatus.PENDING]
            delay = max(0.0, (min(waiting) - utcnow()).total_seconds()) if waiting else None
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=delay)
            except TimeoutError:
                pass

    async def send_due(self) -> None:
        now = utcnow()
        due = [r for r in state.inquiry_reports.values()
               if r.status == ReportStatus.PENDING and r.next_try_at <= now]
        for report in sorted(due, key=lambda r: r.next_try_at):
            self._save()  # きっかけの記録を保存できるまでは送らない
            await self._attempt(report)
            self._save()

    @staticmethod
    def _save() -> None:
        if state.store:
            state.store.flush()

    async def _attempt(self, report: InquiryReport) -> None:
        report.attempts += 1
        permanent = False
        try:
            await self._send(report)
        except _Undeliverable as exc:
            report.reason, permanent = str(exc), True
        except MailError as exc:
            report.reason, permanent = exc.reason, exc.permanent
        except PortalError as exc:
            report.reason = exc.reason
        except Exception as exc:
            # 例外の文は個人情報を含みうるので、型だけを残す
            logger.error("report: unexpected %s for issue %s", type(exc).__name__, report.issue_id)
            report.reason = "internal_error"
        else:
            report.status, report.reason, report.sent_at = ReportStatus.SENT, None, utcnow()
            logger.info("report: sent for issue %s", report.issue_id)
            return

        now = utcnow()
        if permanent or now - report.created_at >= _GIVE_UP:
            report.status = ReportStatus.FAILED
            logger.error("report: gave up on issue %s (%s)", report.issue_id, report.reason)
            enqueue(topics.INQUIRY_REPORT_FAILED, json.dumps({"issue_id": report.issue_id, "reason": report.reason}))
            return
        delay = min(_BACKOFF_SEC[0] * 2 ** min(report.attempts - 1, 20), _BACKOFF_SEC[1])
        report.next_try_at = now + timedelta(seconds=delay)
        logger.warning("report: issue %s not sent (%s), retrying in %.0fs", report.issue_id, report.reason, delay)

    async def _send(self, report: InquiryReport) -> None:
        origin: InquiryOrigin | None = state.issues[report.issue_id].inquiry
        if origin is None or not origin.receipt_no:
            raise _Undeliverable("no_receipt_no")
        inquiry = await self._portal.get_inquiry(origin.building_id, origin.receipt_no)
        if not inquiry.submitter.email:
            raise _Undeliverable("no_contact")
        if not inquiry.submitter.email_verified:
            raise _Undeliverable("email_unverified")
        subject, body = compose(inquiry, report.message)
        message_id = f"inquiry-report.{report.issue_id}.{int(report.created_at.timestamp())}"
        await self._mailer.send(inquiry.submitter.email, subject, body, message_id)


def from_env(portal: PortalClient | None) -> ReportService | None:
    mailer = Mailer.from_env()
    if mailer and not portal:
        raise RuntimeError("SMTP_HOST needs PORTAL_API_URL: the address comes from the portal")
    return ReportService(portal, mailer) if portal and mailer else None
