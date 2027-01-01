"""テナントポータルへの照会。受付の Point には要約しか載らないので、問合せの本文と申請者の連絡先はここから取る。

契約: tenant-portal の docs/spec/inquiry.md §3.3（ADR-0023）。トークンは Building OS と同じものを使う。
取った内容は個人情報なので、保存もログへの記録もしない。
"""
from __future__ import annotations

import os
from typing import Any
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ValidationError

from .bos.auth import BuildingOSAuth


class PortalError(Exception):
    """照会できなかった。`reason` は記録と画面に出す短い符号（`domain/inquiry_report.py`）。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class InquiryType(BaseModel):
    code: str | None
    title: str | None


class InquiryLocation(BaseModel):
    label: str
    note: str | None = None


class Submitter(BaseModel):
    display_name: str | None
    email: str | None
    email_verified: bool


class InquiryDetail(BaseModel):
    """問合せ 1 件の本文と連絡先。"""
    receipt_no: str
    building_id: str
    type: InquiryType
    location: InquiryLocation | None
    body: str
    field_values: dict[str, Any]
    attachment_count: int
    submitter: Submitter
    created_at: str


def _snake(raw: dict[str, Any]) -> dict[str, Any]:
    who = raw["submitter"]
    return {
        **raw,
        "receipt_no": raw["receiptNo"], "building_id": raw["buildingId"], "field_values": raw["fieldValues"],
        "attachment_count": raw["attachmentCount"], "created_at": raw["createdAt"],
        "submitter": {**who, "display_name": who["displayName"], "email_verified": who["emailVerified"]},
    }


class PortalClient:
    def __init__(self, base_url: str, auth: httpx.Auth, timeout: float = 15.0) -> None:
        self._base_url, self._auth, self._timeout = base_url.rstrip("/"), auth, timeout

    @classmethod
    def from_env(cls) -> PortalClient | None:
        url = os.getenv("PORTAL_API_URL", "")
        return cls(url, BuildingOSAuth.from_env()) if url else None

    async def get_inquiry(self, building_id: str, receipt_no: str) -> InquiryDetail:
        if {building_id, receipt_no} & {".", ".."}:  # URL の正規化で別のパスになる
            raise PortalError("not_found")
        path = f"/api/integrations/inquiries/{quote(building_id, safe='')}/{quote(receipt_no, safe='')}"
        try:
            async with httpx.AsyncClient(auth=self._auth, timeout=self._timeout) as client:
                resp = await client.get(self._base_url + path)
        except httpx.HTTPError as exc:  # トークンを取れないときも含む
            raise PortalError("portal_unavailable") from exc
        if resp.status_code != 200:
            reasons = {401: "portal_refused", 403: "portal_refused", 404: "not_found"}
            raise PortalError(reasons.get(resp.status_code, "portal_unavailable"))
        try:
            detail = InquiryDetail.model_validate(_snake(resp.json()))
        except (ValidationError, ValueError, KeyError, TypeError):
            # 元の例外は本文を含むので、つなげない
            raise PortalError("portal_unexpected_response") from None
        if (detail.building_id, detail.receipt_no) != (building_id, receipt_no):
            raise PortalError("portal_unexpected_response")
        return detail
