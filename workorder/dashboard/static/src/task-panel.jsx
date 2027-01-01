/* task-panel.jsx — WorkOrder に作業（ServiceTask）を足す
 * GET /ops/work-orders ・ POST /ops/work-orders/{id}/tasks
 */

const { useState: useTaskState } = React;

function StatusBadge({ status }) {
  const m = window.WORK_ORDER_STATUS[status] || { label: status, tone: "muted" };
  return <span className={"badge " + m.tone}>{m.label}</span>;
}

const NEW_TASK = { title: "", description: "", performed_at: "", performed_on: "" };

function TaskPanel() {
  const [version, setVersion] = useTaskState(0); // 登録したら読み直して、作業の件数を合わせる
  const [orderId, setOrderId] = useTaskState("");
  const [form, setForm] = useTaskState(NEW_TASK);
  const [busy, setBusy] = useTaskState(false);
  const [result, setResult] = useTaskState(null); // { tone, text }
  const { items: orders, error } = useList(`/ops/work-orders?v=${version}`);
  useDraft(Object.values(form).some(v => v.trim()));
  const set = (key) => (e) => setForm({ ...form, [key]: e.target.value });

  const submit = async (e) => {
    e.preventDefault();
    setBusy(true);
    setResult(null);
    const task = Object.fromEntries(Object.entries(form).map(([k, v]) => [k, v.trim()]).filter(([, v]) => v));
    try {
      const resp = await apiFetch(`/ops/work-orders/${orderId}/tasks`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(task),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) throw new Error(typeof data.detail === "string" ? data.detail : `HTTP ${resp.status}`);
      setResult({ tone: "ok", text: `「${task.title}」を追加しました。` });
      setForm(NEW_TASK);
      setVersion(v => v + 1);
    } catch (err) {
      setResult({ tone: "danger", text: err.message });
    } finally {
      setBusy(false);
    }
  };

  const head = <window.PageHead title="作業の追加">WorkOrder を選んで、作業（ServiceTask）を足します。</window.PageHead>;
  if (!orders?.length) {
    return (
      <div className="page narrow">
        {head}
        {error ? <p className="message danger" role="alert">WorkOrder を読めません（{error}）。</p>
          : <p className="quiet">{orders ? "WorkOrder がありません。先に見積を承認してください。" : "読み込み中…"}</p>}
      </div>
    );
  }
  return (
    <div className="page narrow">
      {head}
      {error && <p className="message danger" role="alert">WorkOrder を読み直せません（{error}）。作業の件数は古いままです。</p>}
      <form className="card form" autoComplete="off" onSubmit={submit}>
        <window.Field wide text="対象の WorkOrder（必須）">
          <select name="work_order" required value={orderId} onChange={e => setOrderId(e.target.value)}>
            <option value="">選んでください</option>
            {orders.map(w => (
              <option key={w.work_order_id} value={w.work_order_id}>
                {w.title}（{workOrderTypeLabel(w.work_order_type)}・{WORK_ORDER_STATUS[w.work_order_status]?.label || w.work_order_status}・作業 {w.task_ids.length} 件・{w.work_order_id.slice(0, 8)}）
              </option>
            ))}
          </select>
        </window.Field>
        <window.Field wide text="作業の名前（必須）">
          <input name="task_title" required pattern=".*\S.*" value={form.title} onChange={set("title")} placeholder="例: 煙感知器の清掃と動作確認…" />
        </window.Field>
        <window.Field wide text="内容">
          <textarea name="task_description" rows={3} value={form.description} onChange={set("description")} placeholder="手順や注意…" />
        </window.Field>
        <window.Field text="実施場所の ID">
          <input name="task_place" spellCheck={false} value={form.performed_at} onChange={set("performed_at")} placeholder="例: rec:Space-001…" />
        </window.Field>
        <window.Field text="対象設備の ID">
          <input name="task_asset" spellCheck={false} value={form.performed_on} onChange={set("performed_on")} placeholder="例: rec:Asset-fan-01…" />
        </window.Field>
        <div className="wide buttons">
          <button type="submit" className="btn primary" disabled={busy}>{busy ? "追加中…" : "作業を追加"}</button>
        </div>
        <div className="wide" role={result?.tone === "danger" ? "alert" : "status"}>
          {result && <p className={"message " + result.tone}>{result.text}</p>}
        </div>
      </form>
    </div>
  );
}

Object.assign(window, { StatusBadge, TaskPanel });
