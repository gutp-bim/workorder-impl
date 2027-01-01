/* Detail drawer — vertical chain, timeline, action cards */

const { useState: useDrawerState } = React;

async function executeAction(action, flow) {
  const resp = await apiFetch("/ops/actions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(action.request(flow)),
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(typeof data.detail === "string" ? data.detail : `HTTP ${resp.status}`);
  return data;
}

function VerticalChain({ flow }) {
  return (
    <ol className="chain-vertical">
      {flow.chain.map((n, i) => {
        const meta = window.STATUS_META[n.status] || { label: "—" };
        const stepCls = chainNodeClass(n.status, n.problem);
        return (
          <li key={i} className={"chain-step " + stepCls}>
            <span className="marker" aria-hidden="true">
              {stepCls.includes("is-done") ? "✓" :
               stepCls.includes("is-warn") || stepCls.includes("is-danger") ? "!" :
               stepCls.includes("is-active") ? "·" : i + 1}
            </span>
            <div className="body">
              <div className="name">
                {window.CHAIN_LABELS[n.kind][0]}
                {n.id && <span className="id mono">{n.id}</span>}
              </div>
              <div className="desc">
                {n.status === "not_started"
                  ? "未着手"
                  : meta.label}
                {n.problem && (() => {
                  const pm = window.PROBLEM_TYPES[n.problem];
                  return pm ? ` · ${pm.label}` : "";
                })()}
              </div>
            </div>
          </li>
        );
      })}
    </ol>
  );
}

function Timeline({ entries }) {
  return (
    <div className="timeline">
      {entries.map((e, i) => {
        const d = new Date(e.t);
        const when = d.toLocaleString("ja-JP", {
          month: "2-digit", day: "2-digit",
          hour: "2-digit", minute: "2-digit",
        });
        return (
          <div key={i} className="timeline-row">
            <span className="when">{when}</span>
            <div className="what">
              <span className="evt">{e.evt}</span>
              <span className="who">{e.who}</span>
              {(e.from || e.to) && (
                <span className="delta">
                  {e.from || "∅"} <Icon name="arrow" size={10} /> {e.to || "∅"}
                </span>
              )}
            </div>
          </div>
        );
      })}
    </div>
  );
}

/* 今の状態でできる操作。見本データには無い */
const FLOW_ACTIONS = [
  { key: "approve_report", at: "報告を承認して Issue を作る", desc: "Issue はレビュー待ちになります", done: "Issue を作りました。",
    when: f => f.reportId, request: f => ({ targetType: "report", targetId: f.reportId, action: "approve" }) },
  { key: "reject_report", at: "報告を却下", desc: "Issue を作らずに評価を終えます", tone: "danger", done: "報告を却下しました。",
    ask: { title: "報告を却下しますか？", text: "報告は一覧から消えます。この操作は取り消せません。", yes: "却下する", tone: "danger" },
    when: f => f.reportId, request: f => ({ targetType: "report", targetId: f.reportId, action: "evaluate" }) },
  { key: "confirm_issue", at: "Issue を承認", desc: "レビューを終えて、対応を始めます", done: "Issue を承認しました。",
    when: f => f.problems.includes("pending_review"),
    request: f => ({ targetType: "issue", targetId: f.id, action: "review", payload: { action: "accept" } }) },
  { key: "reject_issue", at: "承認せずに戻す", desc: "Issue は完了にならず、対応中のまま残ります", tone: "danger", done: "承認せずに戻しました。",
    when: f => f.problems.includes("pending_review"),
    request: f => ({ targetType: "issue", targetId: f.id, action: "review", payload: { action: "reject" } }) },
  { key: "raise_priority", at: "優先度を上げる", desc: "P3 → P2 → P1 の順に 1 段", done: "優先度を上げました。",
    when: f => f.topTicketId && f.priority !== "P1" && !f.resolved,
    request: f => ({ targetType: "ticket", targetId: f.topTicketId, action: "raise-priority" }) },
];
const pickActions = (flow) => flow.isLive ? FLOW_ACTIONS.filter(a => a.when(flow)) : [];

const REPORT_REASONS = {
  portal_unavailable: "ポータルに接続できません", portal_refused: "ポータルに拒否されました（権限の設定）",
  portal_unexpected_response: "ポータルの応答を読めません", not_found: "ポータルに受付が見つかりません",
  no_contact: "申請者の連絡先がありません", email_unverified: "申請者のメールアドレスが未確認です",
  invalid_email: "メールアドレスの形式が正しくありません", recipient_refused: "宛先が拒否されました",
  smtp_auth: "メールサーバーの認証に失敗しました", smtp_rejected: "メールサーバーに拒否されました",
  smtp_unavailable: "メールサーバーに接続できません", internal_error: "内部エラー",
};
const reasonText = (code) => REPORT_REASONS[code] || code;

/* 問合せの本文・連絡先の表示と、申請者への完了報告。本文と連絡先は押したときだけ取り、画面を閉じると消える */
function InquiryPanel({ flow, onActionDone }) {
  const [detail, setDetail] = useDrawerState(null);
  const [message, setMessage] = useDrawerState(flow.report?.message || "");
  const [saved, setSaved] = useDrawerState(message); // 最後に送った文
  const [busy, setBusy] = useDrawerState(false);
  const [error, setError] = useDrawerState(null);

  useDraft(message !== saved);

  const run = async (work) => {
    setBusy(true);
    setError(null);
    try {
      await work();
    } catch (err) {
      setError(reasonText(err.message));
    } finally {
      setBusy(false);
    }
  };
  const read = async (resp) => {
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(typeof data.detail === "string" ? data.detail : `HTTP ${resp.status}`);
    return data;
  };
  const lookUp = () => run(async () => setDetail(await read(await apiFetch(`/issues/${flow.id}/inquiry`))));
  const act = (action, payload) => run(async () => {
    await read(await apiFetch("/ops/actions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ targetType: "issue", targetId: flow.id, action, payload }),
    }));
    if ("message" in payload) setSaved(message);
    onActionDone?.();
  });

  const { report, resolved } = flow;
  const canSend = flow.canReport && (!resolved || !report || report.status === "failed");
  const rows = detail ? [
    ["本文", detail.body],
    ["場所", detail.location && [detail.location.label, detail.location.note].filter(Boolean).join("・")],
    ...Object.entries(detail.field_values).map(window.inquiryFieldRow),
    ["写真", detail.attachment_count ? `${detail.attachment_count} 枚（ポータルで確認）` : null],
    ["申請者", detail.submitter.display_name || "不明"],
    ["メール", detail.submitter.email
      ? detail.submitter.email + (detail.submitter.email_verified ? "" : "（未確認）") : "なし"],
  ].filter(([, v]) => v) : [];

  return (
    <section className="inquiry-panel" tabIndex={-1}>
      <h3 className="section-title">問合せ · 受付番号 {flow.inquiry.receipt_no || "不明"}</h3>
      {error && <p className="message danger" role="alert">{error}</p>}
      {detail ? (
        <window.Facts rows={rows} />
      ) : flow.canLookUp ? (
        <button className="btn" disabled={busy} onClick={lookUp}>本文と連絡先を表示</button>
      ) : (
        <p className="hint">本文と連絡先は表示できません（ポータルへの照会が未設定か、受付番号が不明）。</p>
      )}
      {report && (
        <p>
          申請者への報告: {{ sent: "送信済み", pending: "送信待ち", failed: "送れませんでした" }[report.status]}
          {report.reason && `（${reasonText(report.reason)}）`}
        </p>
      )}
      {(canSend || !resolved) && (
        <div className="stack">
          {flow.canReport ? (
            <textarea className="input" name="report_message" autoComplete="off" value={message} onChange={e => setMessage(e.target.value)} maxLength={2000} rows={3}
                      aria-label="申請者への連絡文" placeholder="申請者への連絡文（省略できます）…" />
          ) : (
            <p className="hint">申請者にはメールで報告できません（未設定か、受付番号が不明）。</p>
          )}
          <div className="buttons">
            {canSend && (
              <window.ConfirmButton className="btn primary" disabled={busy}
                ask={{ title: "申請者にメールを送りますか？", yes: "送る",
                       text: `${resolved ? "" : "この Issue を完了にして、"}申請者に完了を知らせるメールを送ります。この操作は取り消せません。` }}
                onConfirm={() => act(resolved ? "report" : "resolve",
                                     resolved ? { message } : { message, notify_submitter: true })}>
                {resolved ? "申請者に報告する" : "完了にして申請者に報告"}
              </window.ConfirmButton>
            )}
            {!resolved && (
              <window.ConfirmButton className="btn" disabled={busy} onConfirm={() => act("resolve", { notify_submitter: false })}
                ask={{ title: "報告せずに完了にしますか？", yes: "完了にする",
                       text: "この Issue を完了にします。申請者にメールは送りません。完了は取り消せません。" }}>
                報告せずに完了
              </window.ConfirmButton>
            )}
          </div>
        </div>
      )}
    </section>
  );
}

/* 開いているあいだだけ置く */
function DetailDrawer({ flow, buildingName, notice, onCloseNotice, onClose, onActionDone, onFlowAction }) {
  const [executing, setExecuting] = useDrawerState(null);
  const [actionError, setActionError] = useDrawerState(null);

  const handleAction = async (action) => {
    setExecuting(action.key);
    setActionError(null);
    try {
      const { result } = await executeAction(action, flow);
      onFlowAction(action.done, flow.reportId ? result.issue_id || null : flow.id);
    } catch (err) {
      setActionError(err.message);
    } finally {
      setExecuting(null);
    }
  };

  // Reset result when flow changes
  React.useEffect(() => { setActionError(null); }, [flow.id]);

  const actions = pickActions(flow);

  return (
    <window.Dialog className="drawer" label="drawer-title" onClose={onClose}>
        <div className="drawer-head">
          <div className="meta">
            <div className="id mono" translate="no">{flow.id}</div>
            <h2 id="drawer-title">{flow.title}</h2>
            <div className="submeta">
              <PriorityBadge p={flow.priority} />
              {(flow.problems.length ? flow.problems : ["none"]).map(p => <ProblemTag key={p} kind={p} />)}
              <span><Icon name="pin" size={11} /> {[buildingName, flow.place].filter(Boolean).join(" · ") || "場所の情報なし"}</span>
              <span><Icon name="clock" size={11} /> {window.fmtDateTime(flow.openedAt)} 発生</span>
              {flow.woType && <span><Icon name="check" size={11} /> {window.workOrderTypeLabel(flow.woType)}</span>}
            </div>
          </div>
          <button className="drawer-close" onClick={onClose} aria-label="閉じる">
            <Icon name="x" size={14} />
          </button>
        </div>

        <window.Toaster notice={notice} onClose={onCloseNotice} />

        <div className="drawer-body">
          {/* Note */}
          {flow.note && (
            <p className="note written">{flow.note}</p>
          )}

          {/* Chain (vertical) */}
          <div>
            <h3 className="section-title">進みの状態</h3>
            <VerticalChain flow={flow} />
          </div>

          {flow.isLive && flow.inquiry && (
            <InquiryPanel key={flow.id} flow={flow} onActionDone={onActionDone} />
          )}

          {flow.isLive && !flow.reportId && (
            <window.TicketPanel key={`ticket:${flow.id}`} flow={flow} onChanged={onActionDone} />
          )}

          {flow.isLive && !flow.reportId && <window.CommentPanel key={`comment:${flow.id}`} flow={flow} />}

          {!flow.isLive && <p className="hint">見本データなので、操作はできません。</p>}

          {/* Actions */}
          {actions.length > 0 && <section tabIndex={-1}>
            <h3 className="section-title">操作</h3>

            {actionError && <p className="message danger" role="alert">{actionError}</p>}

            <div className="actions-grid">
              {actions.map(a => {
                const isRunning = executing === a.key;
                const Card = a.ask ? window.ConfirmButton : "button";
                return (
                  <Card key={a.key} className={"action-card" + (a.tone === "danger" ? " danger" : "")}
                        {...(a.ask ? { ask: a.ask, onConfirm: () => handleAction(a) } : { onClick: () => handleAction(a) })}
                        disabled={!!executing}>
                    <span className="at">
                      {isRunning ? "処理中…" : a.at}
                    </span>
                    <span className="desc">{a.desc}</span>
                  </Card>
                );
              })}
            </div>
          </section>}

          {/* 実データの状態の移り変わりは、まだ記録していない */}
          {flow.timeline?.length > 0 && (
            <div>
              <h3 className="section-title">状態の移り変わり</h3>
              <Timeline entries={flow.timeline} />
            </div>
          )}

        </div>
    </window.Dialog>
  );
}

Object.assign(window, { DetailDrawer, VerticalChain, Timeline, pickActions });
