/* work-orders-page.jsx — WorkOrder の一覧と、予防保全のスケジュール */

const { useState: useListState, useEffect: useListEffect } = React;

/* items は読めるまで null */
function useList(url) {
  const [list, setList] = useListState({ items: null, error: null });
  useListEffect(() => {
    apiFetch(url)
      .then(r => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
      .then(items => setList({ items, error: null }))
      .catch(err => setList(prev => ({ ...prev, error: err.message }))); // 読み直しの失敗では、前の一覧を残す
  }, [url]);
  return list;
}

function ListTable({ list, heads, empty, children }) {
  if (list.error) return <p className="message danger" role="alert">一覧を読めません（{list.error}）。少し待って、画面を開き直してください。</p>;
  if (!list.items) return <p className="quiet">読み込み中…</p>;
  if (!React.Children.count(children)) return <p className="quiet">{empty}</p>;
  return (
    <table className="list">
      <thead><tr>{heads.map(h => <th key={h} scope="col">{h}</th>)}</tr></thead>
      <tbody>{children}</tbody>
    </table>
  );
}

function PageHead({ title, children, actions }) {
  return (
    <div className="page-header">
      <div className="page-title"><h1>{title}</h1><p>{children}</p></div>
      {actions && <div className="page-actions">{actions}</div>}
    </div>
  );
}

const WORK_ORDER_FILTERS = [
  ["all", "すべて", () => true],
  ["Open", "未着手", w => w.work_order_status === "Open"],
  ["InProgress", "進行中", w => w.work_order_status === "InProgress"],
  ["Completed", "完了", w => w.work_order_status === "Completed"],
];

function WorkOrdersPage({ status, onStatus }) {
  const list = useList("/ops/work-orders");
  const [filter, , matches] = WORK_ORDER_FILTERS.find(([key]) => key === status) || WORK_ORDER_FILTERS[0];
  const shown = (list.items || [])
    .filter(matches)
    .sort((a, b) => opsDate(b.created_at) - opsDate(a.created_at));
  return (
    <div className="page">
      <PageHead title="WorkOrder 一覧">作業の指示と、進みの状態です。新しい順に並びます。</PageHead>
      <div className="tabs" role="group" aria-label="状態で絞り込む">
        {WORK_ORDER_FILTERS.map(([key, label, match]) => (
          <button key={key} className="tab" aria-pressed={filter === key} onClick={() => onStatus(key === "all" ? "" : key)}>
            {label}{list.items && <span className="count num">{list.items.filter(match).length}</span>}
          </button>
        ))}
      </div>
      <ListTable list={list} heads={["題名", "種類", "状態", "作業", "作成"]} empty="該当する WorkOrder はありません。">
        {shown.map(w => (
          <tr key={w.work_order_id}>
            <td>{w.title}</td>
            <td>{workOrderTypeLabel(w.work_order_type)}</td>
            <td><StatusBadge status={w.work_order_status} /></td>
            <td className="num">{w.task_ids.length} 件</td>
            <td className="num">{fmtDateTime(w.created_at)}</td>
          </tr>
        ))}
      </ListTable>
    </div>
  );
}

function SchedulePage() {
  const list = useList("/schedules");
  return (
    <div className="page">
      <PageHead title="予防保全スケジュール">
        次の予定が来ると、Issue・Ticket・WorkOrder を自動で作ります。登録と削除は API で行います。
      </PageHead>
      <ListTable list={list} heads={["題名", "分類", "間隔", "次の予定", "前回"]}
                 empty="登録されたスケジュールはありません。">
        {(list.items || []).map(s => (
          <tr key={s.schedule_id}>
            <td>{s.title}</td>
            <td>{ISSUE_TYPE_LABELS[s.issue_type] || s.issue_type}</td>
            <td className="num">{s.interval_days} 日ごと</td>
            <td className="num">{fmtDateTime(s.next_trigger_at)}</td>
            <td className="num">{fmtDateTime(s.last_triggered_at)}</td>
          </tr>
        ))}
      </ListTable>
    </div>
  );
}

Object.assign(window, { useList, PageHead, WorkOrdersPage, SchedulePage });
