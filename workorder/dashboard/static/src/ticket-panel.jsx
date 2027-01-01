/* ticket-panel.jsx — 詳細ドロワーの「対応（Ticket）」。Ticket の作成・修正と、見積の作成・承認
 * POST /tickets ・ PATCH /tickets/{id} ・ GET /tickets/{id}/estimates ・ POST /estimates ・ PATCH /estimates/{id}/approve
 * WorkOrder がもうある Ticket では、見積は見るだけにする。
 */

const { useState: useTicketState, useEffect: useTicketEffect } = React;

const ticketLocalInput = (iso) => {
  if (!iso) return "";
  const d = window.opsDate(iso);
  return new Date(d - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
};
const ticketYen = (value, currency) =>
  currency === "JPY" ? `${Number(value).toLocaleString("ja-JP")} 円` : `${value} ${currency}`;
const ticketHours = (iso) => {
  const m = /^PT(\d+)M$/.exec(iso);
  return m ? `${Number(m[1]) / 60} 時間` : iso;
};

/* 問合せの題名には受付番号が入る。Ticket の題名は WorkOrder に引き継がれるので、種別と場所だけで作る */
function ticketDefaultTitle(flow) {
  if (!flow.inquiry) return flow.title;
  const label = flow.title.replace(/^\[問合せ\]\s*/, "").replace(/（受付番号[^）]*）$/, "");
  return `${label}の対応${flow.place ? `（${flow.place}）` : ""}`;
}

async function ticketCall(url, method, body) {
  const resp = await apiFetch(url, method && {
    method, headers: { "Content-Type": "application/json" }, body: body && JSON.stringify(body),
  });
  const data = await resp.json().catch(() => ({}));
  if (resp.ok) return data;
  throw new Error(resp.status === 422 ? "入力の形が正しくありません"
    : typeof data.detail === "string" ? data.detail : `HTTP ${resp.status}`);
}

/* 入力欄と名前。wide は 2 列ぶんの幅 */
function Field({ text, wide, children }) {
  return <label className={"field" + (wide ? " wide" : "")}>{text}{children}</label>;
}

/* 名前と値の表 */
function Facts({ rows }) {
  return (
    <dl className="facts">
      {rows.map(([k, v]) => <React.Fragment key={k}><dt>{k}</dt><dd>{v}</dd></React.Fragment>)}
    </dl>
  );
}

/* ticket が無ければ作成、あれば変えた項目だけを送る */
function TicketForm({ flow, ticket, busy, onSubmit, onCancel }) {
  // 開いた時点の値と比べる。開いている間に一覧が更新されても、触っていない項目を送らない
  const [before] = useTicketState({
    title: ticket ? ticket.title : ticketDefaultTitle(flow), due: ticketLocalInput(ticket?.due_at),
    budget: ticket?.budget ?? "", description: ticket?.description ?? "",
  });
  const [form, setForm] = useTicketState(before);
  useDraft(Object.keys(before).some(key => form[key] !== before[key]));
  const set = (key) => (e) => setForm({ ...form, [key]: e.target.value });
  const submit = (e) => {
    e.preventDefault();
    const values = {
      title: form.title.trim(), due_at: form.due ? new Date(form.due).toISOString() : null,
      budget: form.budget === "" ? null : String(form.budget), description: form.description.trim() || null,
    };
    if (!ticket) return onSubmit({ ...values, addresses_issue_ids: [flow.id] });
    const source = { title: "title", due_at: "due", budget: "budget", description: "description" };
    onSubmit(Object.fromEntries(Object.entries(values).filter(([k]) => form[source[k]] !== before[source[k]])));
  };
  return (
    <form className="form" autoComplete="off" onSubmit={submit}>
      <Field wide text="題名（必須）">
        <input name="ticket_title" autoFocus required pattern=".*\S.*" value={form.title} onChange={set("title")} />
      </Field>
      <Field text="期限">
        <input name="ticket_due" type="datetime-local" value={form.due} onChange={set("due")} />
      </Field>
      <Field text={`予算（${ticket?.currency || "JPY"}）`}>
        <input name="ticket_budget" type="number" min="0" step="any" value={form.budget} onChange={set("budget")} />
      </Field>
      <Field wide text="説明">
        <textarea name="ticket_description" rows={3} value={form.description} onChange={set("description")}
                  placeholder="対応の方針や注意。問合せの本文と連絡先は書き写さない…" />
      </Field>
      <div className="wide buttons">
        <button type="submit" className="btn primary" disabled={busy}>{ticket ? "保存" : "Ticket を作る"}</button>
        <button type="button" className="btn ghost" disabled={busy} onClick={onCancel}>やめる</button>
      </div>
    </form>
  );
}

function EstimateForm({ ticket, busy, onSubmit, onCancel }) {
  const [form, setForm] = useTicketState({ cost: "", hours: "", description: "" });
  useDraft(Object.values(form).some(Boolean));
  const set = (key) => (e) => setForm({ ...form, [key]: e.target.value });
  const submit = (e) => {
    e.preventDefault();
    onSubmit({
      ticket_id: ticket.ticket_id, title: ticket.title, estimated_cost: String(form.cost),
      estimated_duration: `PT${Math.round(Number(form.hours) * 60)}M`, description: form.description.trim() || null,
    });
  };
  return (
    <form className="form" autoComplete="off" onSubmit={submit}>
      <Field text="費用（JPY・必須）">
        <input name="estimate_cost" autoFocus type="number" min="0" step="any" required value={form.cost} onChange={set("cost")} />
      </Field>
      <Field text="作業の見込み（時間・必須）">
        <input name="estimate_hours" type="number" min="0.25" step="0.25" required value={form.hours} onChange={set("hours")} />
      </Field>
      <Field wide text="内容（WorkOrder の説明になる）">
        <textarea name="estimate_description" rows={2} value={form.description} onChange={set("description")} />
      </Field>
      <div className="wide buttons">
        <button type="submit" className="btn primary" disabled={busy}>見積を登録</button>
        <button type="button" className="btn ghost" disabled={busy} onClick={onCancel}>やめる</button>
      </div>
    </form>
  );
}

function TicketCard({ flow, ticket, onChanged }) {
  const [editing, setEditing] = useTicketState(null); // null | "ticket" | "estimate"
  const [estimates, setEstimates] = useTicketState(null); // 読めるまで null
  const [busy, setBusy] = useTicketState(false);
  const [error, setError] = useTicketState(null);
  // 承認の直後は、flow がまだ古い。別の見積も承認して WorkOrder を 2 つ作らないよう、承認済みの見積でも見分ける
  const ordered = flow.workOrders.some(w => w.ticket_id === ticket.ticket_id)
    || !!estimates?.some(e => e.estimate_status === "approved");
  const url = `/tickets/${ticket.ticket_id}`;

  const load = async () => setEstimates(await ticketCall(`${url}/estimates`));
  useTicketEffect(() => { load().catch(err => setError(err.message)); }, [ticket.ticket_id]);

  const run = async (work) => {
    setBusy(true);
    setError(null);
    try {
      await work();
      setEditing(null);
      onChanged();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };
  const save = (changes) => run(async () => {
    if (Object.keys(changes).length) await ticketCall(url, "PATCH", changes);
  });
  const addEstimate = (body) => run(async () => { await ticketCall("/estimates", "POST", body); await load(); });
  const approve = (id) => run(async () => {
    const approved = await ticketCall(`/estimates/${id}/approve`, "PATCH");
    setEstimates(list => list.map(e => e.estimate_id === id ? approved : e));
  });

  const rows = [
    ["題名", ticket.title],
    ["期限", window.fmtDateTime(ticket.due_at)],
    ["予算", ticket.budget != null ? ticketYen(ticket.budget, ticket.currency) : "—"],
    ["説明", ticket.description || "—"],
  ];
  return (
    <div className="card">
      {error && <p className="message danger" role="alert">{error}</p>}
      {editing === "ticket" ? (
        <TicketForm flow={flow} ticket={ticket} busy={busy} onSubmit={save} onCancel={() => setEditing(null)} />
      ) : (
        <React.Fragment>
          <Facts rows={rows} />
          {!flow.resolved && (
            <div><button className="btn sm" disabled={busy} onClick={() => setEditing("ticket")}>Ticket を修正</button></div>
          )}
        </React.Fragment>
      )}

      {estimates?.map(e => (
        <div key={e.estimate_id} className="estimate-row">
          <div>
            <b>見積</b> {ticketYen(e.estimated_cost, e.currency)}・{ticketHours(e.estimated_duration)}
            {e.description && <div className="hint">{e.description}</div>}
          </div>
          {e.estimate_status === "approved" ? <span className="badge ok">承認済</span>
            : ordered || flow.resolved ? <span className="badge muted">未承認</span>
            : <window.ConfirmButton className="btn sm primary" disabled={busy} onConfirm={() => approve(e.estimate_id)}
                ask={{ title: "この見積を承認しますか？", yes: "承認する",
                       text: `${ticketYen(e.estimated_cost, e.currency)}の見積を承認し、WorkOrder を作ります。この操作は取り消せません。` }}>
                承認して WorkOrder を作る
              </window.ConfirmButton>}
        </div>
      ))}
      {estimates && !ordered && !flow.resolved && (
        editing === "estimate"
          ? <EstimateForm ticket={ticket} busy={busy} onSubmit={addEstimate} onCancel={() => setEditing(null)} />
          : <div><button className="btn sm" disabled={busy} onClick={() => setEditing("estimate")}>見積を追加</button></div>
      )}
    </div>
  );
}

function TicketPanel({ flow, onChanged }) {
  const [creating, setCreating] = useTicketState(false);
  const [created, setCreated] = useTicketState(null); // flow が読み直されるまで、作った Ticket を出す
  const [busy, setBusy] = useTicketState(false);
  const [error, setError] = useTicketState(null);
  const tickets = flow.tickets.length || !created ? flow.tickets : [created];
  if (!tickets.length && flow.resolved) return null;

  const create = async (body) => {
    setBusy(true);
    setError(null);
    try {
      setCreated(await ticketCall("/tickets", "POST", body));
      setCreating(false);
      onChanged();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="ticket-panel" tabIndex={-1}>
      <h3 className="section-title">対応（Ticket）</h3>
      {error && <p className="message danger" role="alert">{error}</p>}
      {tickets.map(t => <TicketCard key={t.ticket_id} flow={flow} ticket={t} onChanged={onChanged} />)}
      {!tickets.length && (creating
        ? <TicketForm flow={flow} busy={busy} onSubmit={create} onCancel={() => setCreating(false)} />
        : <button className="btn" onClick={() => setCreating(true)}>この Issue から Ticket を作る</button>)}
    </section>
  );
}

Object.assign(window, { Field, Facts, TicketPanel });
