/* Shell components: Rail (left nav), TopBar, KPI strip, FilterBar, Manifesto */

const { useState, useEffect } = React;

/* ------- tiny inline icons (no library) ------- */
function Icon({ name, size = 14 }) {
  const s = size, sw = 1.6;
  const common = {
    width: s, height: s, viewBox: "0 0 24 24",
    fill: "none", stroke: "currentColor",
    strokeWidth: sw, strokeLinecap: "round", strokeLinejoin: "round", "aria-hidden": true,
  };
  switch (name) {
    case "home":     return <svg {...common}><path d="M3 11l9-8 9 8v10a1 1 0 0 1-1 1h-5v-7h-6v7H4a1 1 0 0 1-1-1V11z"/></svg>;
    case "flow":     return <svg {...common}><path d="M4 6h6M14 6h6M4 12h6M14 12h6M4 18h6M14 18h6"/></svg>;
    case "alert":    return <svg {...common}><path d="M12 9v4M12 17h.01M10.3 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/></svg>;
    case "queue":    return <svg {...common}><path d="M5 4h14M5 10h14M5 16h14M5 22h14"/></svg>;
    case "calendar": return <svg {...common}><rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/></svg>;
    case "settings": return <svg {...common}><circle cx="12" cy="12" r="3"/><path d="M19 12a7 7 0 0 0-.1-1.2l2-1.6-2-3.5-2.4.9a7 7 0 0 0-2-1.2L14 3h-4l-.5 2.4a7 7 0 0 0-2 1.2l-2.4-.9-2 3.5 2 1.6A7 7 0 0 0 5 12a7 7 0 0 0 .1 1.2l-2 1.6 2 3.5 2.4-.9a7 7 0 0 0 2 1.2L10 21h4l.5-2.4a7 7 0 0 0 2-1.2l2.4.9 2-3.5-2-1.6c.07-.4.1-.8.1-1.2z"/></svg>;
    case "search":   return <svg {...common}><circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/></svg>;
    case "filter":   return <svg {...common}><path d="M22 3H2l8 9.5V19l4 2v-8.5L22 3z"/></svg>;
    case "x":        return <svg {...common}><path d="m6 6 12 12M6 18 18 6"/></svg>;
    case "chev":     return <svg {...common}><path d="m9 18 6-6-6-6"/></svg>;
    case "down":     return <svg {...common}><path d="m6 9 6 6 6-6"/></svg>;
    case "person":   return <svg {...common}><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg>;
    case "sensor":   return <svg {...common}><path d="M2 12h3M19 12h3M12 2v3M12 19v3M5 5l2 2M17 17l2 2M5 19l2-2M17 7l2-2"/><circle cx="12" cy="12" r="3"/></svg>;
    case "clock":    return <svg {...common}><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>;
    case "pin":      return <svg {...common}><path d="M12 22s7-7.5 7-13a7 7 0 0 0-14 0c0 5.5 7 13 7 13z"/><circle cx="12" cy="9" r="2.5"/></svg>;
    case "info":     return <svg {...common}><circle cx="12" cy="12" r="9"/><path d="M12 8h.01M11 12h1v5h1"/></svg>;
    case "check":    return <svg {...common}><path d="m5 12 5 5 9-11"/></svg>;
    case "external": return <svg {...common}><path d="M14 3h7v7M21 3l-9 9M5 5h6M5 11v8h14v-6"/></svg>;
    case "arrow":    return <svg {...common}><path d="M5 12h14M13 6l6 6-6 6"/></svg>;
    case "moon":     return <svg {...common}><path d="M21 12.79A9 9 0 1 1 11.21 3a7 7 0 0 0 9.79 9.79z"/></svg>;
    case "sun":      return <svg {...common}><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41"/></svg>;
    case "plus":     return <svg {...common}><path d="M12 5v14M5 12h14"/></svg>;
    case "wrench":   return <svg {...common}><path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/></svg>;
    default: return null;
  }
}

/* ------- 前面の窓。中身があるあいだだけ置く ------- */

/* 押したボタンが消えたり使えなくなったりして、フォーカスが外れたら、同じ欄に戻す */
function keepFocus(root) {
  let last = null;
  const lost = () => !root.contains(document.activeElement);
  const restore = () => requestAnimationFrame(() => {
    if (!last || !root.open || !lost()) return;
    if (!last.el.isConnected) (last.section.isConnected ? last.section : root).focus({ preventScroll: true });
    else if (!last.el.disabled) last.el.focus({ preventScroll: true });
  });
  root.addEventListener("focusin", e => { last = { el: e.target, section: e.target.closest("section") || root }; });
  root.addEventListener("focusout", e => requestAnimationFrame(() => {
    // 何も無い所を押して外したときは、戻さない
    if (last?.el === e.target && e.target.isConnected && !e.target.disabled && lost()) last = null;
  }));
  const observer = new MutationObserver(restore);
  observer.observe(root, { childList: true, subtree: true, attributeFilter: ["disabled"] });
  return () => observer.disconnect();
}

function Dialog({ className, label, role, onClose, children }) {
  const ref = React.useRef(null);
  const pressed = React.useRef(false); // 中で押して外で離したとき（文字の選択など）は閉じない
  React.useLayoutEffect(() => {
    const dialog = ref.current;
    dialog.showModal();
    const stop = keepFocus(dialog);
    return () => {
      stop();
      dialog.close(); // フォーカスは、開く前の場所に戻る
      if (document.activeElement === document.body) document.getElementById("main")?.focus({ preventScroll: true });
    };
  }, []);
  return (
    <dialog ref={ref} className={className} role={role} aria-labelledby={label} tabIndex={-1}
            onCancel={e => { if (e.target === ref.current) { e.preventDefault(); onClose(); } }}
            onKeyDown={e => {
              if (e.key !== "Escape" || e.nativeEvent.isComposing) return;
              e.preventDefault(); e.stopPropagation(); onClose();
            }}
            onPointerDown={e => { pressed.current = e.target === ref.current; }}
            onClick={e => { if (pressed.current && e.target === ref.current) onClose(); }}>
      {children}
    </dialog>
  );
}

/* 取り消せない操作や、入力の破棄の前に確かめる */
function Confirm({ title, text, yes, no = "やめる", tone = "primary", onYes, onNo }) {
  const id = React.useId();
  return (
    <Dialog className="confirm" role="alertdialog" label={id} onClose={onNo}>
      <div className="confirm-body">
        <h2 id={id}>{title}</h2>
        <p>{text}</p>
        <div className="confirm-actions">
          <button className="btn" onClick={onNo}>{no}</button>
          <button className={"btn " + tone} onClick={onYes}>{yes}</button>
        </div>
      </div>
    </Dialog>
  );
}

/* 押すと、まず確かめるボタン。ask は Confirm の題名・説明・ボタンの文字 */
function ConfirmButton({ ask, onConfirm, children, ...button }) {
  const [asking, setAsking] = React.useState(false);
  return (
    <React.Fragment>
      <button type="button" aria-haspopup="dialog" {...button} onClick={() => setAsking(true)}>{children}</button>
      {asking && <Confirm {...ask} onNo={() => setAsking(false)} onYes={() => { setAsking(false); onConfirm(); }} />}
    </React.Fragment>
  );
}

/* 終わった操作の知らせ。読み上げのため、枠は先に置いておく */
function Toaster({ notice, onClose }) {
  return (
    <div className="toaster" role="status">
      {notice && (
        <div className={"toast " + notice.tone}>
          <span>{notice.text}</span>
          <button className="btn sm ghost" onClick={onClose} aria-label="知らせを閉じる"><Icon name="x" size={12} /></button>
        </div>
      )}
    </div>
  );
}

/* ------- Left navigation rail ------- */
function Rail({ active, onChange, counts }) {
  return (
    <nav className="rail" aria-label="メニュー">
      <div className="rail-brand" translate="no">
        <div className="rail-brand-mark">OPS</div>
        <div className="rail-brand-text">
          <span className="name">FM Ops Console</span>
          <span className="id">CS-OPS-DASHBOARD</span>
        </div>
      </div>

      <div className="rail-section">運用</div>
      <RailItem id="overview" icon="home"
                active={active} onChange={onChange} />
      <RailItem id="flows" icon="flow" badge={counts.flows}
                active={active} onChange={onChange} />
      <RailItem id="problems" icon="alert" badge={counts.problems}
                active={active} onChange={onChange} problem={counts.problems > 0} />
      <RailItem id="reports" icon="queue" badge={counts.reports}
                active={active} onChange={onChange} />

      <div className="rail-section">操作</div>
      <RailItem id="reviews" icon="person" badge={counts.reviews}
                active={active} onChange={onChange} problem={counts.reviews > 0} />
      <RailItem id="tasks" icon="wrench"
                active={active} onChange={onChange} />
      <RailItem id="workorders" icon="check"
                active={active} onChange={onChange} />

      <div className="rail-section">設定</div>
      <RailItem id="schedules" icon="calendar"
                active={active} onChange={onChange} />
      <RailItem id="settings" icon="settings"
                active={active} onChange={onChange} />
    </nav>
  );
}
function RailItem({ id, icon, badge, active, onChange, problem }) {
  return (
    <a className={"rail-item" + (problem ? " is-problem" : "")} href={`?view=${id}`}
       aria-current={active === id ? "page" : undefined}
       onClick={e => {
         if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return; // 別のタブで開く
         e.preventDefault(); onChange(id);
       }}>
      <Icon name={icon} />
      <span>{window.VIEW_TITLES[id]}</span>
      {badge != null && <span className="badge num">{badge}</span>}
    </a>
  );
}

/* ------- Top bar ------- */
const IS_MAC = /Mac|iPhone|iPad/.test(navigator.platform);

function TopBar({ onOpenManifesto, onToggleTheme, theme, query, onQuery }) {
  const search = React.useRef(null);
  React.useEffect(() => {
    const onKey = (e) => {
      if ((IS_MAC ? e.metaKey : e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); search.current.focus(); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  const [user, setUser] = React.useState(null); // 認証なしで動いているときは null のまま
  React.useEffect(() => { window.opsAuth.ready.then(setUser, () => {}); }, []);
  return (
    <header className="topbar">
      <div className="search" role="search">
        <Icon name="search" size={13} />
        <input
          ref={search}
          name="q"
          autoComplete="off"
          spellCheck={false}
          aria-label="フローを検索"
          placeholder="題名・受付番号・場所・ID を検索…"
          value={query}
          onChange={e => onQuery(e.target.value)}
        />
        {query
          ? <button className="clear" onClick={() => { onQuery(""); search.current.focus(); }} aria-label="検索の文字を消す">
              <Icon name="x" size={12} />
            </button>
          : <span className="kbd" aria-hidden="true">{IS_MAC ? "⌘K" : "Ctrl K"}</span>}
      </div>

      <div className="filler" />

      <button className="topbar-pill" onClick={onToggleTheme}
              aria-label={theme === "dark" ? "画面を明るくする" : "画面を暗くする"}>
        <Icon name={theme === "dark" ? "sun" : "moon"} size={13} />
        <span>{theme === "dark" ? "明るく" : "暗く"}</span>
      </button>
      <button className="topbar-pill" onClick={onOpenManifesto}>
        <Icon name="info" size={13} />
        <span>UX 提言</span>
      </button>
      {user && (
        <button className="topbar-pill" onClick={window.opsAuth.logout} title="ログアウト">
          <span>{user}（ログアウト）</span>
        </button>
      )}
    </header>
  );
}

/* ------- KPI tiles ------- */
function KPIBar({ items, selected, onSelect }) {
  return (
    <div className="kpis">
      {items.map(k => {
        return (
          <button key={k.key}
                  className={"kpi " + k.tone}
                  aria-pressed={selected === k.key}
                  onClick={() => onSelect(selected === k.key ? null : k.key)}>
            <span className="stripe" />
            <span className="label">{k.label}</span>
            <span className="row">
              <span className="count">{k.count}</span>
            </span>
            <span className="desc">{k.desc}</span>
          </button>
        );
      })}
    </div>
  );
}

/* ------- 絞り込み ------- */
function FilterBar({ filters, buildings, narrowed, shown, total, onFilter, onClear }) {
  const selects = [
    ["building",  "ビル",   buildings],
    ["issueType", "分類",   Object.entries(window.ISSUE_TYPE_LABELS)],
    ["priority",  "優先度", ["P1", "P2", "P3"].map(p => [p, p])],
    ["period",    "発生",   [["today", "今日"], ["7d", "7 日以内"], ["month", "今月"]]],
    ["origin",    "起源",   Object.entries(window.ORIGIN_META).map(([key, meta]) => [key, meta.label])],
  ];
  return (
    <div className="filter-bar">
      {selects.map(([key, label, options]) => (
        <label key={key} className={"filter-chip" + (filters[key] ? " is-active" : "")}>
          {label}
          <select name={key} value={filters[key]} onChange={e => onFilter(key, e.target.value)}>
            <option value="">すべて</option>
            {options.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
          </select>
        </label>
      ))}
      <span className="shown" role="status">{shown === total ? `${total} 件` : `${total} 件のうち ${shown} 件`}</span>
      {narrowed && <button className="btn sm ghost" onClick={onClear}>解除</button>}
    </div>
  );
}

/* ------- Manifesto overlay (the "UX proposal") ------- */
function Manifesto({ onClose }) {
  return (
    <Dialog className="manifesto" label="manifesto-title" onClose={onClose}>
      <div className="manifesto-body">
        <button className="drawer-close" onClick={onClose} aria-label="閉じる"><Icon name="x" /></button>
        <h2 id="manifesto-title">CS-OPS-DASHBOARD のあるべきUI</h2>
        <p className="lede">
          ISO/IEC/IEEE 15288 に従って 10 CS が <code>Report/IoTEvent → Issue → Ticket → WorkOrder → Payment</code>{" "}
          の業務連鎖を構成する SoS。本 BFF は <strong>IF-OPS-001</strong> を介して 6つのCSのAPIを集約し、データ自身は保持しない。
          したがって UI 設計の核は「分散した状態機械をどう <em>横断俯瞰</em> させ、どう <em>トリアージ</em> させるか」。
        </p>

        <h3>5つの設計原則</h3>
        <div className="princ-grid">
          <div className="princ">
            <div className="n">01</div>
            <h4>Problem-first, not list-first</h4>
            <p>
              FM管理者の主作業は <code>pending_review</code> / <code>conflicted</code> / 滞留 / 精算未完了の<strong>消し込み</strong>。
              一覧ではなく、問題キューを起点に常設する（FUN-OPS-001 の "問題状態にフラグ付与" を最上段に昇格）。
            </p>
          </div>
          <div className="princ">
            <div className="n">02</div>
            <h4>Chain as the unit of attention</h4>
            <p>
              SoS の本質は「鎖」。1行 = 1つの起点から現在状態までのチェーン。
              5つの段（受付 / Issue / Ticket / WorkOrder / 支払い）を常時可視化し、どこで止まっているかを <strong>1秒</strong> で読ませる。
            </p>
          </div>
          <div className="princ">
            <div className="n">03</div>
            <h4>Action lives next to evidence</h4>
            <p>
              <code>POST /ops/actions</code> の転送先は IF-ISSUE-001 / IF-OBS-002 / IF-WO-001 / IF-TICKET-001 と分散している。
              UI 側では進みの状態と並べ、<strong>同じドロワー</strong>で承認・見積・コメントまで済ませる。
            </p>
          </div>
          <div className="princ">
            <div className="n">04</div>
            <h4>State machines, made literal</h4>
            <p>
              Booking が conflicted でも WO 発行は止めない（REQ-SOS-009）／緊急WO は Estimate を飛ばす（REQ-SOS-015）。
              "例外" を別画面に追いやらず、同じチェーン UI 上で<strong>異常分岐</strong>として並べる。
            </p>
          </div>
          <div className="princ">
            <div className="n">05</div>
            <h4>BFF is read-aggregator, not master</h4>
            <p>
              ダッシュボードはデータの正本ではない。UI 上の各 ID 表示は対応 CS の詳細 API への<strong>素通し</strong>として
              位置付け、誤って "二重真実" にしない。各セルから IF へのリンクを明示。
            </p>
          </div>
        </div>

        <h3>情報アーキテクチャ</h3>
        <ol>
          <li><strong>左メニュー</strong>: 概要 / フロー一覧 / 問題キュー / 報告の評価 / 人の確認待ち / 作業の追加 / WorkOrder 一覧 / 予防保全スケジュール / 設定</li>
          <li><strong>問題ごとの件数</strong>: 押すと、その問題だけに絞り込む</li>
          <li><strong>絞り込み</strong>: ビル・分類・優先度・発生・起源</li>
          <li><strong>Chain Table</strong>: 1行＝1フロー。優先度・題名・5つの段・問題・発生からの時間</li>
          <li><strong>詳細ドロワー</strong>: 進みの状態・問合せ・Ticket と見積・コメント・操作</li>
        </ol>

        <h3>意識して外したもの</h3>
        <ul>
          <li>派手なグラフダッシュボード（運用は数字ではなく "次の1件" を求めている）</li>
          <li>左ナビからの深いツリー（鎖の方が CS の境界より大事）</li>
          <li>Issue 単位・Ticket 単位の独立ページ（CS のWeb UI の責務、本BFF はリンクで委譲）</li>
        </ul>

        <div className="manifesto-foot">
          <button className="btn primary" onClick={onClose}>了解、ダッシュボードへ</button>
        </div>
      </div>
    </Dialog>
  );
}

Object.assign(window, { Icon, Dialog, Confirm, ConfirmButton, Toaster, Rail, TopBar, KPIBar, FilterBar, Manifesto });
