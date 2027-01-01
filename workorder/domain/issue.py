"""
Issue 階層スキーマ
OWL: gutp:Issue, gutp:StandardIssue, gutp:NonStandardIssue (core.ttl)

IssueType は gutp:IssueTypeScheme の SKOS Concept に準拠する。
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class IssueType(StrEnum):
    """gutp:issueType に対応する SKOS Concept の prefLabel 列挙。"""
    FACILITY_ASSET = "FacilityAsset"       # 設備資産
    IT_INFRASTRUCTURE = "ITInfrastructure"  # ITインフラ
    EHS = "EHS"                             # 環境・健康・安全
    SPACE_DESIGN = "SpaceDesign"           # スペース設計
    OPERATIONS = "Operations"              # オペレーション管理
    OFFICE_SERVICES = "OfficeServices"     # オフィスサービス


class IssueStatus(StrEnum):
    OPEN = "Open"
    PENDING_REVIEW = "PendingReview"
    UNDER_REVIEW = "UnderReview"
    RESOLVED = "Resolved"


class InquiryOrigin(BaseModel):
    """Issue の起点になった、テナントポータルの問合せ（受付の Point の `inquiry-intake/1`）。

    本文・申請者・連絡先は持たない。要るときは building_id と receipt_no の組でポータルに照会する。
    """
    point_id: str = Field(description="受付の Point の業務 ID（sbco:id）")
    seq: int = Field(description="Point ごとの通し番号")
    building_id: str = Field(description="ビルの業務 ID")
    receipt_no: str | None = Field(None, description="受付番号（ビルごとに一意）")
    category: str | None = Field(None, description="ポータルの種別コード")
    severity: int | None = Field(None, ge=1, le=3, description="重大度 1〜3（3 が最も重い）")
    location_id: str | None = Field(None, description="場所の業務 ID")
    location_level: Literal["building", "floor", "space", "device"] | None = Field(None, description="場所の階層")
    location_dt_id: str | None = Field(None, description="解決した場所の dtId")
    location_name: str | None = Field(None, description="解決した場所の表示名")
    review_reasons: list[str] = Field(default_factory=list, description="人の確認が要る理由（無ければ空）")


class IssueCreate(BaseModel):
    """Issue 生成リクエスト（gutp:Issue）。

    derived_from_id: gutp:derivedFrom — 起点 ObservationObject の ID。
                     予防保全起源の StandardIssue では None を許容する。
    """
    model_config = ConfigDict(str_strip_whitespace=True)

    title: str = Field(description="gutp:title（必須）")
    issue_type: IssueType = Field(description="gutp:issueType SKOS Concept（必須）")
    derived_from_id: str | None = Field(
        None,
        description="IoTEvent.iot_event_id、Report.report_id、または問合せの「Point:通し番号」（定型Issueは None 可）",
    )
    derived_from_type: Literal["IoTEvent", "Report", "Inquiry"] | None = Field(None)
    inquiry: InquiryOrigin | None = Field(None, description="問合せが起点のときの受付の情報")
    description: str | None = Field(None, description="gutp:description")
    detected_at: datetime = Field(default_factory=datetime.utcnow, description="gutp:detectedAt")
    is_standard: bool = Field(True, description="True=StandardIssue / False=NonStandardIssue")


class Issue(IssueCreate):
    """永続化済み Issue。"""
    issue_id: str = Field(description="gutp:issueID — システム払出 UUID")
    issue_status: IssueStatus = Field(IssueStatus.OPEN, description="gutp:issueStatus")


class StandardIssue(Issue):
    """gutp:StandardIssue — FM定型業務・SLA条件から生成。"""
    is_standard: Literal[True] = True


class NonStandardIssue(Issue):
    """gutp:NonStandardIssue — トレンド分析・複合異常から生成。"""
    is_standard: Literal[False] = False
