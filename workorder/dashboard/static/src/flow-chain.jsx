/* Flow chain visualization & flow row */

/* Map status -> chain node state */
function chainNodeClass(status, hasProblem) {
  if (hasProblem === "conflicted" || hasProblem === "overdue") return "is-danger";
  if (hasProblem === "pending_review" || hasProblem === "stale_report" || hasProblem === "approval_wait") return "is-warn";
  if (status === "not_started") return "is-muted";
  if (status === "pay_unsettled") return "is-warn";
  const t = (window.STATUS_META[status] || {}).tone;
  if (t === "ok")   return "is-done";
  if (t === "info") return "is-active";
  if (t === "warn") return "is-warn";
  if (t === "danger") return "is-danger";
  return "is-muted";
}
function chainLinkClass(left, right) {
  const leftOk  = left  && left.status  !== "not_started";
  const rightOk = right && right.status !== "not_started";
  if (leftOk && rightOk) return "is-active";
  if (leftOk && !rightOk) return "is-pending";
  return "";
}

/* 段の名前と、狭い所での短い名前 */
const CHAIN_LABELS = {
  observation: ["受付・検知", "受付"], issue: ["Issue", "Issue"], ticket: ["Ticket", "Ticket"],
  workorder: ["WorkOrder", "WO"], payment: ["支払い", "支払い"],
};

function Chain({ chain }) {
  return (
    <ol className="chain" aria-label="進みの状態">
      {chain.map((n, i) => {
        const cls = chainNodeClass(n.status, n.problem);
        const meta = window.STATUS_META[n.status] || { label: "—" };
        return (
          <React.Fragment key={i}>
            <li className={"node " + cls}>
              <span className="sr">{CHAIN_LABELS[n.kind][0]}: {n.status === "not_started" ? "未着手" : meta.label}</span>
              <span className="node-pill" aria-hidden="true">
                {n.status === "not_started" ? CHAIN_LABELS[n.kind][1] : meta.label}
              </span>
            </li>
            {i < chain.length - 1 && (
              <li aria-hidden="true" className={"link " + chainLinkClass(chain[i], chain[i+1])} />
            )}
          </React.Fragment>
        );
      })}
    </ol>
  );
}

function PriorityBadge({ p }) {
  return <span className={"priority-badge " + p.toLowerCase()}>{p}</span>;
}

function ProblemTag({ kind }) {
  const meta = window.PROBLEM_TYPES[kind];
  return (
    <span className={"problem-tag " + meta.tone}>
      {meta.label}
    </span>
  );
}

function OriginPill({ origin }) {
  const m = window.ORIGIN_META[origin] || {};
  return (
    <span className="origin-pill">
      <Icon name={m.icon} size={11} />
      {m.label}
    </span>
  );
}

function FlowRow({ flow, buildingName, selected, onSelect }) {
  const probTone = window.PROBLEM_TYPES[flow.problem].tone;
  const cls = "flow-row" +
    (selected ? " is-selected" : "") +
    " is-problem-" + probTone;

  return (
    <li className={cls}>
      <div className="col-priority">
        <PriorityBadge p={flow.priority} />
        <OriginPill origin={flow.origin} />
      </div>

      <div className="col-meta">
        {/* 押せる範囲は、行の全体に広げてある（styles.css） */}
        <button className="title" aria-haspopup="dialog" onClick={() => onSelect(flow.id)}>{flow.title}</button>
        <div className="submeta">
          <span className="id mono">{flow.id.slice(0, 8)}</span>
          <span className="loc"><Icon name="pin" size={12} /><span>{[buildingName, flow.place].filter(Boolean).join(" · ") || "場所の情報なし"}</span></span>
        </div>
      </div>

      <div className="col-chain">
        <Chain chain={flow.chain} />
      </div>

      <div className="col-problem">
        <ProblemTag kind={flow.problem} />
        {flow.woType && <span className="hint">{window.workOrderTypeLabel(flow.woType)}</span>}
      </div>

      <div className="col-updated">
        <span className="when">{window.fmtElapsed(flow.openedAt)}</span>
        <span>発生</span>
      </div>
    </li>
  );
}

Object.assign(window, { CHAIN_LABELS, Chain, FlowRow, ProblemTag, OriginPill, PriorityBadge });
