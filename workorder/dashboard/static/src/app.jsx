/* CS-OPS-DASHBOARD — main app */

const { useState, useEffect, useMemo, useCallback, useRef } = React;

const REFRESH_SEC = 30;
const PAGE_ROWS = 100; // 一度に出す行の数
/* 一覧の 3 つの見方。左のメニューで切り替える */
const FLOW_VIEWS = {
  flows:    { lead: "受付から支払いまでの進みです。急ぐものから順に並びます。", match: () => true },
  problems: { lead: "人の対応を待っているフローです。", match: f => f.problems.length > 0 },
  reports:  { lead: "評価を待っている報告です。承認すると Issue になります。",
              match: f => f.problems.some(p => p === "report_pending" || p === "stale_report") },
};

const problemsOf = (flags) => Object.keys(PROBLEM_TYPES).filter(key => key !== "none" && flags.includes(key));

function toFlow(bff) {
  const { issue } = bff;
  const tickets = [...bff.tickets].sort((a, b) => a.priority - b.priority);
  const [ticket] = tickets;
  // Ticket が複数あるときは、出している Ticket につながる WorkOrder と支払いを選ぶ
  const wo = bff.work_orders.find(w => !ticket || w.ticket_id === ticket.ticket_id);
  const payment = bff.payments.find(p => p.applies_to_work_order_id === wo?.work_order_id);
  const origin = { IoTEvent: "iot", Report: "report", Inquiry: "inquiry" }[issue.derived_from_type]
    || (tickets.some(t => t.schedule_id) ? "schedule" : "manual");
  const problems = problemsOf(bff.problem_flags);
  return {
    id: issue.issue_id,
    priority: bff.priority_level,
    origin,
    buildingId: issue.inquiry?.building_id || null,
    place: issue.inquiry?.location_name || issue.inquiry?.location_id || null,
    title: issue.title,
    woType: wo?.work_order_type || null,
    issueType: issue.issue_type,
    openedAt: issue.detected_at,
    problems,
    problem: problems[0] || "none",
    note: issue.description,
    chain: [
      { kind: "observation", id: issue.derived_from_id,
        status: origin === "report" ? "report_approved"
          : origin === "iot" || origin === "inquiry" ? "iot_received" : "not_started" },
      { kind: "issue", id: issue.issue_id,
        status: { PendingReview: "pending_review", Resolved: "closed" }[issue.issue_status] || "open" },
      { kind: "ticket", id: ticket?.ticket_id,
        status: !ticket ? "not_started" : wo ? "estimate_approved"
          : tickets.length === 1 && problems.includes("approval_wait") ? "estimate_pending" : "ticket_open" },
      { kind: "workorder", id: wo?.work_order_id,
        status: wo ? { InProgress: "wo_in_progress", Completed: "wo_completed" }[wo.work_order_status] || "wo_open"
          : "not_started" },
      { kind: "payment", id: payment?.payment_id,
        status: !payment ? "not_started" : payment.payment_status === "Paid" ? "pay_paid" : "pay_pending" },
    ],
    isLive: true,
    tickets: bff.tickets,
    workOrders: bff.work_orders,
    topTicketId: ticket?.ticket_id || null, // 一覧の優先度は、最も高い Ticket のもの。上げるのも、その Ticket
    inquiry: issue.inquiry,
    resolved: issue.issue_status === "Resolved",
    report: bff.inquiry_report,
    canLookUp: bff.can_look_up,
    canReport: bff.can_report,
  };
}

/* まだ Issue になっていない報告 */
function reportToFlow(report) {
  return {
    id: report.report_id, reportId: report.report_id, priority: "P2", origin: "report", buildingId: null, place: null,
    title: report.title, note: report.report_comment, openedAt: report.received_at, isLive: true,
    problems: ["report_pending"], problem: "report_pending",
    chain: [{ kind: "observation", id: report.report_id, status: "report_pending" },
            ...["issue", "ticket", "workorder", "payment"].map(kind => ({ kind, id: null, status: "not_started" }))],
  };
}

const sampleFlows = () => window.SAMPLE_FLOWS.map(f => ({
  ...f, buildingId: window.SAMPLE_BUILDINGS.find(b => b.id === f.building).name, // 実際のビルの ID と混ざらないよう、名前を使う
  place: [f.floor, f.space].filter(Boolean).join(" · "),
  problems: problemsOf([f.problem]), isLive: false,
}));

function exportFlowsCSV(flows, buildingName) {
  const rows = [
    ["ID", "題名", "優先度", "問題", "ビル", "場所", "起源", "発生"],
    ...flows.map(f => [f.id, f.title, f.priority, f.problems.map(p => PROBLEM_TYPES[p].label).join("・"),
                       buildingName(f.buildingId), f.place, ORIGIN_META[f.origin].label, fmtDateTime(f.openedAt)]),
  ];
  // 表計算ソフトが式として読まないよう、記号で始まる文は文字として渡す
  const cell = (v) => `"${String(v ?? "").replace(/^(?=[=+\-@\t\r])/, "'").replace(/"/g, '""')}"`;
  const text = "\uFEFF" + rows.map(row => row.map(cell).join(",")).join("\n");
  const url = URL.createObjectURL(new Blob([text], { type: "text/csv;charset=utf-8;" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = `flows_${new Date().toLocaleDateString("sv-SE")}.csv`;
  a.click();
  URL.revokeObjectURL(url);
}

function periodStart(period) {
  const now = new Date();
  if (period === "today") return new Date(now.getFullYear(), now.getMonth(), now.getDate());
  if (period === "7d") return new Date(now - 7 * 86400000);
  return new Date(now.getFullYear(), now.getMonth(), 1);
}

const readJson = async (url) => {
  const resp = await apiFetch(url);
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  return resp.json();
};

function App() {
  const [settings, setSetting] = useSettings();
  const [live, setLive]               = useState({ flows: null, at: null, error: null }); // flows は読めるまで null
  const [reviews, setReviews]         = useState({ items: null, error: null }); // 自動の割り当てで、人の確認待ちの作業
  const [buildings, setBuildings]     = useState([]);
  const { route, go, close, confirm, current } = useRoute();
  const { view: nav, problem: kpi, q: query } = route;
  const [opening, setOpening]         = useState(null); // 一覧を読み直しながら開いている Issue
  const [rows, setRows]               = useState(PAGE_ROWS);
  const [bulkState, setBulkState]     = useState(null); // null | "confirm" | "running"
  const [notice, setNotice]           = useState(null); // { tone, text } 終わった操作の知らせ
  const [manifestoOpen, setManifesto] = useState(() => {
    try { return localStorage.getItem("ops_manifesto_seen") !== "1"; }
    catch { return true; }
  });
  const closeManifesto = () => {
    try { localStorage.setItem("ops_manifesto_seen", "1"); } catch {}
    setManifesto(false);
  };

  React.useLayoutEffect(() => { 
    document.documentElement.dataset.theme = settings.theme;
    document.querySelector("meta[name=theme-color]").content = settings.theme === "dark" ? "#14181d" : "#ffffff";
  }, [settings.theme]);
  useEffect(() => { document.title = `${VIEW_TITLES[nav]} — FM Ops Console`; }, [nav]);

  const flowRequest = useRef(0);
  const fetchFlows = useCallback(() => {
    const request = ++flowRequest.current; // 遅れて届いた古い応答で、新しい表示を戻さない
    return readJson("/ops/flows")
      .then(data => {
        if (request !== flowRequest.current) return;
        setLive({ flows: [...data.pending_reports.map(reportToFlow), ...data.flows.map(toFlow)], at: new Date(), error: null });
      })
      .catch(err => { if (request === flowRequest.current) setLive(prev => ({ ...prev, error: err.message })); });
  }, []);
  const fetchReviews = useCallback(() =>
    readJson("/auto-reviews")
      .then(items => setReviews({ items, error: null }))
      .catch(err => setReviews(prev => ({ ...prev, error: err.message }))), []);

  useEffect(() => {
    const refresh = () => { if (!document.hidden) { fetchFlows(); fetchReviews(); } };
    refresh();
    readJson("/topology/buildings").then(setBuildings).catch(() => {}); // 読めなければ、ビルは ID で出す
    const timer = setInterval(refresh, REFRESH_SEC * 1000);
    document.addEventListener("visibilitychange", refresh);
    return () => { clearInterval(timer); document.removeEventListener("visibilitychange", refresh); };
  }, []);

  const allFlows = useMemo(() => [...(live.flows || []), ...(settings.sample ? sampleFlows() : [])],
                           [live.flows, settings.sample]);
  const buildingName = useCallback((id) =>
    buildings.find(b => b.id === id)?.name || id, [buildings]);

  const view = FLOW_VIEWS[nav];
  const inView = useMemo(() => (view ? allFlows.filter(view.match) : []), [view, allFlows]);

  const shownFlows = useMemo(() => {
    const q = query.trim().toLowerCase();
    const since = route.period && periodStart(route.period);
    const toneOrder = { danger: 0, warn: 1, info: 2, ok: 3 };
    // 終わっていない P1 は、問題の印が無くても、最も重い問題と同じ段に置く
    const rank = (f) => f.priority === "P1" && f.isLive && !f.resolved ? 0 : toneOrder[PROBLEM_TYPES[f.problem].tone];
    return inView
      .filter(f => (!kpi || f.problems.includes(kpi))
        && (!route.building || f.buildingId === route.building)
        && (!route.issueType || f.issueType === route.issueType)
        && (!route.priority || f.priority === route.priority)
        && (!route.origin || f.origin === route.origin)
        && (!since || opsDate(f.openedAt) >= since)
        && (!q || [f.title, f.id, f.place, buildingName(f.buildingId), ...f.chain.map(c => c.id)]
          .some(text => text?.toLowerCase().includes(q))))
      .sort((a, b) => rank(a) - rank(b) || a.priority.localeCompare(b.priority) || opsDate(b.openedAt) - opsDate(a.openedAt));
  }, [inView, route, buildingName]);

  const counts = {
    flows: live.flows && allFlows.length,
    problems: live.flows && allFlows.filter(FLOW_VIEWS.problems.match).length,
    reports: live.flows && allFlows.filter(FLOW_VIEWS.reports.match).length,
    reviews: reviews.items?.length,
  };
  const tiles = Object.entries(PROBLEM_TYPES)
    .filter(([key]) => key !== "none")
    .map(([key, meta]) => ({ key, ...meta, count: allFlows.filter(f => f.problems.includes(key)).length }))
    .filter(tile => !tile.sample || tile.count);

  const bulkTargets = shownFlows.filter(f => f.isLive && f.problems.includes("pending_review"));
  const selectedFlow = route.issue && allFlows.find(f => f.id === route.issue);

  const onNav = (id) => go({ view: id, problem: "" });
  const onSelectFlow = (id) => { setNotice(null); go({ issue: id }, { opened: true }); };
  /* 一覧にまだ無いかもしれない Issue を開く。読み終わるのを待たないので、後から押したものや移った先を上書きしない */
  const openIssue = (id) => {
    onSelectFlow(id);
    setOpening(id);
    fetchFlows().finally(() => setOpening(now => now === id ? null : now));
  };
  /* 報告を承認すると、フローは新しい Issue に変わる。却下すると無くなる（id が null） */
  const onFlowAction = async (text, id) => {
    await fetchFlows();
    setNotice({ tone: "ok", text });
    if (current().issue !== route.issue) return; // 待つあいだに、閉じたか別のものを開いた
    if (id) go({ issue: id }, { replace: true }); else close();
  };
  const narrowing = ["problem", "q", ...FILTER_KEYS];
  const clearFilters = () => go(Object.fromEntries(narrowing.map(key => [key, ""])), { replace: true });
  const narrowed = narrowing.some(key => route[key].trim());

  const handleBulkReview = async () => {
    setBulkState("running");
    let ok = 0, failed = 0;
    for (const f of bulkTargets) {
      try {
        const resp = await apiFetch("/ops/actions", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ targetType: "issue", targetId: f.id, action: "review", payload: { action: "accept" } }),
        });
        if (resp.ok) ok++; else failed++;
      } catch { failed++; }
    }
    setNotice({ tone: failed ? "warn" : "ok",
                text: `${ok} 件を承認しました。${failed ? `${failed} 件は承認できませんでした。` : ""}` });
    setBulkState(null);
    fetchFlows();
  };

  return (
    <div className="app" data-density={settings.density}>
      <a className="skip" href="#main"
         onClick={e => { e.preventDefault(); document.getElementById("main").focus(); }}>本文へ移動</a>
      <window.Rail active={nav} onChange={onNav} counts={counts} />
      <window.TopBar onOpenManifesto={() => setManifesto(true)}
                     theme={settings.theme}
                     onToggleTheme={() => setSetting("theme", settings.theme === "dark" ? "light" : "dark")}
                     query={query}
                     onQuery={(q) => go({ q, view: view ? nav : "flows" }, { replace: !!view })} />

      <main className="main" id="main" tabIndex={nav === "overview" || nav === "schedules" ? 0 : -1 /* 押せるものが無い画面も、キーで送れるように */}>
        {route.issue && live.flows && !selectedFlow && opening !== route.issue && (
          <p className="message lost" role="status">
            この URL のフロー（{route.issue}）は見つかりません。 <button className="btn sm" onClick={close}>閉じる</button>
          </p>
        )}
        {nav === "tasks" && <window.TaskPanel />}
        {nav === "reviews" && (
          <window.ReviewPage items={reviews.items} error={reviews.error} onReload={fetchReviews}
                             onOpenIssue={openIssue} />
        )}
        {nav === "overview" && <OverviewPanel ready={!!live.flows} error={live.error} flows={allFlows} tiles={tiles} buildingName={buildingName} />}
        {nav === "workorders" && <window.WorkOrdersPage status={route.status} onStatus={status => go({ status }, { replace: true })} />}
        {nav === "schedules" && <window.SchedulePage />}
        {nav === "settings" && <window.SettingsPage settings={settings} onChange={setSetting} />}

        {view && (
          <React.Fragment>
            <window.PageHead title={VIEW_TITLES[nav]} actions={
              <React.Fragment>
                <span className="refreshed">
                  {live.error ? <span role="alert">更新できません（{live.error}）。</span> : null}
                  {live.at ? `${live.at.toLocaleTimeString("ja-JP")} の内容・${REFRESH_SEC} 秒ごとに更新` : ""}
                </span>
                <button className="btn ghost" onClick={() => exportFlowsCSV(shownFlows, buildingName)} disabled={!shownFlows.length}>
                  <Icon name="external" size={12} /> CSV
                </button>
                {bulkTargets.length > 0 && (
                  <button className="btn primary" onClick={() => setBulkState("confirm")} disabled={bulkState === "running"}>
                    <Icon name="check" size={12} />
                    {bulkState === "running" ? "処理中…" : `レビュー待ち ${bulkTargets.length} 件をまとめて承認`}
                  </button>
                )}
              </React.Fragment>
            }>{view.lead}</window.PageHead>

            {nav !== "reports" && live.flows && <window.KPIBar items={tiles} selected={kpi} onSelect={key => go({ problem: key || "" }, { replace: true })} />}
            <window.FilterBar filters={route} narrowed={narrowed} shown={shownFlows.length} total={inView.length}
                              onFilter={(key, value) => go({ [key]: value }, { replace: true })} onClear={clearFilters}
                              buildings={[...new Set([...inView.map(f => f.buildingId), route.building].filter(Boolean))].map(id => [id, buildingName(id)])} />

            <div className="flow-area">
              {!live.flows && !settings.sample ? (
                <p className="quiet">{live.error ? "一覧を読めません。30 秒ごとに自動でやり直します。" : "読み込み中…"}</p>
              ) : shownFlows.length === 0 ? (
                <div className="quiet">
                  {narrowed ? "条件に合うフローはありません。" : "対象のフローはありません。"}
                  {narrowed && <p><button className="btn" onClick={clearFilters}>絞り込みを解除</button></p>}
                </div>
              ) : (
                <ul className="flow-table" aria-label={VIEW_TITLES[nav]}>
                  {shownFlows.slice(0, rows).map(f => (
                    <window.FlowRow key={f.id} flow={f} buildingName={buildingName(f.buildingId)}
                                    selected={route.issue === f.id} onSelect={onSelectFlow} />
                  ))}
                </ul>
              )}
              {shownFlows.length > rows && (
                <p className="quiet"><button className="btn" onClick={() => setRows(rows + PAGE_ROWS)}>
                  続きを表示（残り {shownFlows.length - rows} 件）
                </button></p>
              )}
            </div>
          </React.Fragment>
        )}
      </main>

      {bulkState === "confirm" && (
        <window.Confirm title="レビュー待ちをまとめて承認"
                        text={`今の条件に合うレビュー待ち ${bulkTargets.length} 件を承認します。この操作は取り消せません。`}
                        yes={`${bulkTargets.length} 件を承認`} onYes={handleBulkReview} onNo={() => setBulkState(null)} />
      )}

      {confirm && ( // 詳細より先に閉じて、フォーカスを順に戻す
        <window.Confirm title="入力の途中です" text="書いた内容は、まだ保存されていません。" tone="danger"
                        no="入力に戻る" onNo={confirm.stay} yes="破棄して閉じる" onYes={confirm.discard} />
      )}

      {/* 詳細を開いているあいだは、外の知らせは読み上げられないので、詳細の中に出す */}
      <window.Toaster notice={selectedFlow ? null : notice} onClose={() => setNotice(null)} />
      {selectedFlow && (
        <window.DetailDrawer flow={selectedFlow} buildingName={buildingName(selectedFlow.buildingId)}
                             notice={notice} onCloseNotice={() => setNotice(null)}
                             onClose={close} onActionDone={fetchFlows} onFlowAction={onFlowAction} />
      )}
      {manifestoOpen && <window.Manifesto onClose={closeManifesto} />}
    </div>
  );
}

function OverviewPanel({ ready, error, flows, tiles, buildingName }) {
  const isProblem = f => f.problems.length > 0;
  const buildings = [...new Set(flows.map(f => f.buildingId))].map(id => ({
    id, name: id ? buildingName(id) : "ビルの情報なし", flows: flows.filter(f => f.buildingId === id),
  }));
  const stats = [
    ["フロー", flows.length, "すべて", "info"],
    ["要対応", flows.filter(isProblem).length, "問題の印があるもの", "warn"],
    ["対応中", flows.filter(f => !isProblem(f) && !f.resolved).length, "問題の印なし", "info"],
    ["完了", flows.filter(f => !isProblem(f) && f.resolved).length, "問題の印なし", "ok"],
  ];
  const table = (title, heads, rows) => (
    <section>
      <h2 className="block-title">{title}</h2>
      <table className="list">
        <thead><tr>{heads.map(h => <th key={h} scope="col">{h}</th>)}</tr></thead>
        <tbody>{rows}</tbody>
      </table>
    </section>
  );
  return (
    <div className="page">
      <window.PageHead title="概要">フロー全体の件数です。</window.PageHead>
      {error && <p className="message danger" role="alert">更新できません（{error}）。</p>}
      {!ready ? !error && <p className="quiet">読み込み中…</p> : (
        <React.Fragment>
          <div className="stats">
            {stats.map(([label, value, sub, tone]) => (
              <div key={label} className={"stat " + tone}>
                <span className="label">{label}</span><span className="value num">{value}</span><span className="sub">{sub}</span>
              </div>
            ))}
          </div>
          {table("問題の種類", ["種類", "件数", "説明"], tiles.map(t => (
            <tr key={t.key}><td><span className={"dot " + t.tone} />{t.label}</td><td className="num">{t.count}</td><td>{t.desc}</td></tr>
          )))}
          <div className="columns">
            {table("ビル別", ["ビル", "合計", "要対応"], buildings.map(b => (
              <tr key={b.id || ""}><td>{b.name}</td><td className="num">{b.flows.length}</td><td className="num">{b.flows.filter(isProblem).length}</td></tr>
            )))}
            {table("起源別", ["起源", "件数"], Object.entries(ORIGIN_META).map(([key, meta]) => (
              <tr key={key}><td>{meta.label}</td><td className="num">{flows.filter(f => f.origin === key).length}</td></tr>
            )))}
          </div>
        </React.Fragment>
      )}
    </div>
  );
}

window.App = App;
ReactDOM.createRoot(document.getElementById("root")).render(<App />);
