"""IF-ISSUE-001 — Issue 管理"""
from __future__ import annotations

import logging
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from .. import state
from ..auth import require_operator
from ..domain.inquiry_report import InquiryReport, ReportStatus
from ..domain.issue import Issue, IssueCreate, IssueStatus
from ..domain.issue_comment import IssueComment, IssueCommentCreate
from ..portal import InquiryDetail, PortalError

logger = logging.getLogger(__name__)
router = APIRouter(tags=["issues"])


class ReviewBody(BaseModel):
    action: Literal["accept", "reject"]


class ReportBody(BaseModel):
    """申請者に送る完了の報告。"""
    model_config = ConfigDict(str_strip_whitespace=True)

    message: str | None = Field(None, max_length=2000, description="申請者への連絡文（省略可）")


class ResolveBody(ReportBody):
    notify_submitter: bool | None = Field(
        None, description="問合せの申請者にメールで報告するか。省くと、送れる設定なら送る。true で送れなければ 409",
    )


@router.post("/issues", status_code=201)
async def create_issue(body: IssueCreate) -> Issue:
    record = Issue(issue_id=str(uuid.uuid4()), **body.model_dump())
    state.issues[record.issue_id] = record
    return record


@router.get("/issues/{issue_id}")
async def get_issue(issue_id: str) -> Issue:
    record = state.issues.get(issue_id)
    if not record:
        raise HTTPException(404, detail="Issue not found")
    return record


@router.get("/issues")
async def list_issues() -> list[Issue]:
    return list(state.issues.values())


@router.patch("/issues/{issue_id}/review")
async def review_issue(issue_id: str, body: ReviewBody) -> Issue:
    record = state.issues.get(issue_id)
    if not record:
        raise HTTPException(404, detail="Issue not found")
    if record.issue_status == IssueStatus.RESOLVED:
        raise HTTPException(409, detail="Cannot review a Resolved issue")
    record.issue_status = IssueStatus.UNDER_REVIEW if body.action == "accept" else IssueStatus.OPEN
    return record


@router.patch("/issues/{issue_id}/resolve")
async def resolve_issue(issue_id: str, body: ResolveBody | None = None) -> Issue:
    record = await get_issue(issue_id)
    body = body or ResolveBody()
    if record.issue_status == IssueStatus.RESOLVED:
        if body.notify_submitter:  # 別の人が先に完了にしていた。報告だけを頼む（送信済みなら 409 で知らせる）
            await request_report(issue_id, body)
        return record
    problem = report_problem(record)
    if body.notify_submitter and problem:
        raise HTTPException(409, detail=problem)
    resolve(record, body.message, notify=body.notify_submitter is not False)
    return record


def resolve(record: Issue, message: str | None = None, notify: bool = True) -> None:
    """Issue を完了にし、送れる設定なら申請者への報告を頼む。"""
    record.issue_status = IssueStatus.RESOLVED
    if record.inquiry and notify:
        problem = report_problem(record)
        if state.reporter and not problem:
            state.reporter.request(record, message)
        else:
            logger.warning("issue %s was resolved without a report to the submitter: %s", record.issue_id, problem)


# ── コメント ──────────────────────────────────────────────────────────────────

@router.get("/issues/{issue_id}/comments")
async def list_comments(issue_id: str) -> list[IssueComment]:
    """書いた順に返す。"""
    await get_issue(issue_id)
    found = [c for c in state.issue_comments.values() if c.issue_id == issue_id]
    return sorted(found, key=lambda c: c.created_at)  # 再起動すると、記録は ID の順に並ぶ


@router.post("/issues/{issue_id}/comments", status_code=201)
async def add_comment(issue_id: str, body: IssueCommentCreate, request: Request) -> IssueComment:
    """完了にした Issue にも書ける。"""
    await get_issue(issue_id)
    record = IssueComment(
        comment_id=str(uuid.uuid4()), issue_id=issue_id, body=body.body,
        author=getattr(request.state, "user", None) or "unauthenticated",
    )
    state.issue_comments[record.comment_id] = record
    return record


# ── 問合せ（テナントポータル）────────────────────────────────────────────────

def report_problem(issue: Issue) -> str | None:
    """申請者に報告できない理由。できるなら None。"""
    if not issue.inquiry:
        return "The issue does not come from an inquiry"
    if not issue.inquiry.receipt_no:
        return "The inquiry has no receipt number"
    if not state.reporter:
        return "Reports to the submitter are not configured"
    return None


@router.get("/issues/{issue_id}/inquiry", dependencies=[Depends(require_operator)])
async def get_inquiry(issue_id: str, response: Response) -> InquiryDetail:
    """問合せの本文と申請者の連絡先。その都度ポータルに照会し、保存しない。"""
    record = await get_issue(issue_id)
    if not record.inquiry or not record.inquiry.receipt_no:
        raise HTTPException(409, detail="The issue has no receipt number to look up")
    if not state.portal:
        raise HTTPException(409, detail="The lookup of the portal is not configured")
    response.headers["Cache-Control"] = "no-store"
    try:
        return await state.portal.get_inquiry(record.inquiry.building_id, record.inquiry.receipt_no)
    except PortalError as exc:
        logger.warning("inquiry lookup for issue %s failed (%s)", issue_id, exc.reason)
        raise HTTPException(404 if exc.reason == "not_found" else 502, detail=exc.reason) from exc


@router.get("/issues/{issue_id}/report")
async def get_report(issue_id: str) -> InquiryReport:
    report = state.inquiry_reports.get(issue_id)
    if not report:
        raise HTTPException(404, detail="Report not found")
    return report


@router.post("/issues/{issue_id}/report", status_code=202)
async def request_report(issue_id: str, body: ReportBody) -> InquiryReport:
    """完了した問合せの報告を送る。前の報告が失敗したときと、報告せずに完了にしたときに使う。"""
    record = await get_issue(issue_id)
    if record.issue_status != IssueStatus.RESOLVED:
        raise HTTPException(409, detail="Resolve the issue first")
    if problem := report_problem(record):
        raise HTTPException(409, detail=problem)
    previous = state.inquiry_reports.get(issue_id)
    if previous and previous.status != ReportStatus.FAILED:
        raise HTTPException(409, detail=f"The report is already {previous.status}")
    message = previous.message if previous and body.message is None else body.message
    return state.reporter.request(record, message)
