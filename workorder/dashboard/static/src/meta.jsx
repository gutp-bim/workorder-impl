/* 表示名と、画面で共通に使う小さな道具 */

/* 重い順。1 つのフローに複数あるときは、先に書いたものを代表にする。sample は見本データにだけ出る */
const PROBLEM_TYPES = {
  overdue:        { label: "期限超過",       tone: "danger", desc: "Ticket の期限を過ぎた" },
  conflicted:     { label: "予約の競合",     tone: "danger", desc: "時間帯の調整が要る", sample: true },
  pending_review: { label: "レビュー待ち",   tone: "warn",   desc: "Issue の採否を決める" },
  report_pending: { label: "報告の評価待ち", tone: "warn",   desc: "Issue にするか決める" },
  stale_report:   { label: "報告の滞留",     tone: "warn",   desc: "24 時間を超えて未評価", sample: true },
  approval_wait:  { label: "見積の承認待ち", tone: "warn",   desc: "承認すると WorkOrder ができる" },
  report_failed:  { label: "メール未達",     tone: "warn",   desc: "申請者に完了を伝えられない" },
  unpaid:         { label: "支払い待ち",     tone: "info",   desc: "作業は完了" },
  unsettled:      { label: "精算未完了",     tone: "info",   desc: "緊急の作業の事後処理", sample: true },
  none:           { label: "正常",           tone: "ok" },
};

const STATUS_META = {
  iot_received:       { label: "受信",         tone: "ok" },
  report_pending:     { label: "評価待ち",     tone: "warn" },
  report_approved:    { label: "評価済み",     tone: "ok" },
  report_rejected:    { label: "却下",         tone: "muted" },
  pending_review:     { label: "レビュー待ち", tone: "warn" },
  open:               { label: "対応中",       tone: "info" },
  closed:             { label: "完了",         tone: "ok" },
  ticket_open:        { label: "起票済み",     tone: "info" },
  estimate_pending:   { label: "承認待ち",     tone: "warn" },
  estimate_approved:  { label: "承認済み",     tone: "ok" },
  wo_open:            { label: "未着手",       tone: "info" },
  wo_in_progress:     { label: "進行中",       tone: "warn" },
  wo_completed:       { label: "完了",         tone: "ok" },
  booking_confirmed:  { label: "確定",         tone: "ok" },
  booking_conflicted: { label: "競合",         tone: "danger" },
  pay_pending:        { label: "未払い",       tone: "warn" },
  pay_paid:           { label: "支払い済み",   tone: "ok" },
  pay_unsettled:      { label: "精算未完了",   tone: "info" },
  not_started:        { label: "—",            tone: "muted" },
};

const ORIGIN_META = {
  report:   { label: "報告",   icon: "person" },
  inquiry:  { label: "問合せ", icon: "person" },
  iot:      { label: "機器",   icon: "sensor" },
  schedule: { label: "定期",   icon: "clock" },
  manual:   { label: "手動",   icon: "person" },
};

const ISSUE_TYPE_LABELS = {
  FacilityAsset: "設備資産", ITInfrastructure: "IT インフラ", EHS: "環境・健康・安全",
  SpaceDesign: "スペース設計", Operations: "オペレーション管理", OfficeServices: "オフィスサービス",
};

const WORK_ORDER_TYPE_LABELS = {
  PreventiveMaintenance: "予防保全", CorrectiveMaintenance: "是正対応", Inspection: "点検", EmergencyMaintenance: "緊急対応",
};
const workOrderTypeLabel = (type) => WORK_ORDER_TYPE_LABELS[type] || type || "—";

const WORK_ORDER_STATUS = {
  Open:       { label: "未着手", tone: "info" },
  InProgress: { label: "進行中", tone: "warn" },
  Completed:  { label: "完了",   tone: "ok" },
};

/* サーバーの時刻。時差の無いものは UTC */
const opsDate = (iso) => new Date(/(Z|[+-]\d\d:?\d\d)$/.test(iso) ? iso : `${iso}Z`);
const fmtDateTime = (iso) =>
  iso ? opsDate(iso).toLocaleString("ja-JP", { dateStyle: "medium", timeStyle: "short" }) : "—";

function fmtElapsed(iso, now = Date.now()) {
  const minutes = Math.floor((now - opsDate(iso)) / 60000);
  if (minutes < 1) return "たった今"; // 端末の時計が少し遅れているときも
  if (minutes < 60) return `${minutes} 分前`;
  if (minutes < 60 * 24) return `${Math.floor(minutes / 60)} 時間前`;
  return `${Math.floor(minutes / 60 / 24)} 日前`;
}

/* この端末に残す表示の設定 */
const SETTING_DEFAULTS = { density: "comfortable", theme: "light", sample: false };
function useSettings() {
  const [settings, setSettings] = React.useState(() => {
    try { return { ...SETTING_DEFAULTS, ...JSON.parse(localStorage.getItem("ops_settings") || "{}") }; }
    catch { return SETTING_DEFAULTS; }
  });
  const setSetting = (key, value) => setSettings(prev => {
    const next = { ...prev, [key]: value };
    try { localStorage.setItem("ops_settings", JSON.stringify(next)); } catch { /* 残せない端末では、この画面の間だけ */ }
    return next;
  });
  return [settings, setSetting];
}

/* 問合せの種別ごとの追加項目の表示名。ポータルの照会は項目のキーと値だけを返すので、標準の種別の分をここに持つ。
   ポータルで足した項目など、ここに無いものはキーと値のまま出す */
const INQUIRY_FIELDS = new Map([
  ["feeling",   { label: "体感", options: new Map([["hot", "暑い"], ["cold", "寒い"], ["draft", "風が気になる"]]) }],
  ["equipment", { label: "設備の名前" }],
]);
const inquiryFieldRow = ([key, value]) => {
  const field = INQUIRY_FIELDS.get(key);
  return [field?.label || key, field?.options?.get(value) || (typeof value === "string" ? value : JSON.stringify(value))];
};

Object.assign(window, {
  PROBLEM_TYPES, STATUS_META, ORIGIN_META, ISSUE_TYPE_LABELS, WORK_ORDER_STATUS, workOrderTypeLabel,
  inquiryFieldRow, opsDate, fmtDateTime, fmtElapsed, useSettings,
});
