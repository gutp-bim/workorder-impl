/* review-page.jsx — 自動の割り当てで、人の確認待ちになった作業 (nav=reviews)
 * GET  /auto-reviews                    一覧
 * POST /auto-reviews/{task_id}/release  種類と場所を決めて進める
 * 受付番号と本文はここに出さず、Issue の画面（詳細ドロワー）で見る。
 */

const { useState: useReviewState, useEffect: useReviewEffect } = React;

const REVIEW_REASONS = {
  invalid_data:        "受付の要約を読めない",
  unmapped_category:   "作業の種類が決まらない",
  unknown_location:    "場所が分からない",
  start_timeout_limit: "開始されないまま時間切れが続いた",
  work_failed:         "担い手が失敗を報告した",
};
const REVIEW_WAITING = {
  no_qualified_worker: "条件に合う担い手がいません",
  outside_work_hours:  "勤務時間の中の担い手がいません",
  no_free_worker:      "手の空いた担い手がいません",
  headcount_short:     "手の空いた担い手が人数に足りません",
};
const REVIEW_WORK_TYPES = {
  "wt-inspection":          "点検",
  "wt-cleaning":            "清掃",
  "wt-monitoring-patrol":   "監視・巡回",
  "wt-measurement":         "測定",
  "wt-check-investigation": "確認・調査",
  "wt-repair-replacement":  "修繕・交換",
  "wt-adjustment":          "調整",
  "wt-arrangement-contact": "手配・連絡",
};
const REVIEW_NO_PLACE = "__none__"; // 「場所なし」。まだ選んでいない "" と分ける

function reviewElapsed(iso) {
  const min = Math.max(0, Math.floor((Date.now() - new Date(iso)) / 60000));
  if (min < 60) return `${min}分`;
  if (min < 1440) return `${Math.floor(min / 60)}時間${min % 60}分`;
  return `${Math.floor(min / 1440)}日${Math.floor((min % 1440) / 60)}時間`;
}

async function reviewRead(resp) {
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(typeof data.detail === "string" ? data.detail : `HTTP ${resp.status}`);
  return data;
}

/* 進めた後の、この作業の最後の判断 */
function reviewOutcome(decision) {
  if (decision.result === "assigned") return "進めました。担い手に割り当てました。";
  if (decision.result === "waiting") {
    return `進めました。${REVIEW_WAITING[decision.reason] || decision.reason}。空きしだい、自動で割り当てます。`;
  }
  return "進めました。割り当ては、次に方策が動いたときに決まります。";
}

function ReviewForm({ item, building, onDone, onCancel }) {
  const [places, setPlaces]     = useReviewState(null); // { floors, spaces, devices }
  const [workType, setWorkType] = useReviewState(item.work_type || "");
  const [place, setPlace]       = useReviewState("");
  const [busy, setBusy]         = useReviewState(false);
  const [error, setError]       = useReviewState(null);

  useReviewEffect(() => {
    let gone = false;
    const load = async () => {
      if (!building) return { floors: [], spaces: [], devices: [] };
      const query = `?building_dt_id=${encodeURIComponent(building.dt_id)}`;
      const [floors, spaces, devices] = await Promise.all(
        ["floors", "spaces", "devices"].map(async kind => reviewRead(await apiFetch(`/topology/${kind}${query}`))));
      return { floors, spaces, devices };
    };
    load().then(found => {
      if (gone) return;
      setPlaces(found);
      // 今の場所が、ビルかその中にあれば、選んでおく
      if ([building, ...found.floors, ...found.spaces, ...found.devices].some(p => p?.dt_id === item.location_dt_id)) {
        setPlace(current => current || item.location_dt_id);
      }
    }).catch(err => { if (!gone) { setPlaces({ floors: [], spaces: [], devices: [] }); setError(`場所を読めません: ${err.message}`); } });
    return () => { gone = true; };
  }, [item.task_id, building?.dt_id]);

  const submit = async (e) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const decision = await reviewRead(await apiFetch(`/auto-reviews/${encodeURIComponent(item.task_id)}/release`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ work_type: workType, location_dt_id: place === REVIEW_NO_PLACE ? null : place }),
      }));
      onDone(reviewOutcome(decision));
    } catch (err) {
      setError(err.message);
      setBusy(false);
    }
  };

  const options = (nodes) => nodes.map(p => (
    <option key={p.dt_id} value={p.dt_id}>
      {[p.floor_name, p.name].filter(Boolean).join(" · ")}（{p.id}）
    </option>
  ));

  return (
    <form className="form" autoComplete="off" onSubmit={submit}>
      <label className="field">
        作業の種類（必須）
        <select name="work_type" autoFocus required value={workType} onChange={e => setWorkType(e.target.value)}>
          <option value="">選んでください</option>
          {Object.entries(REVIEW_WORK_TYPES).map(([code, name]) => <option key={code} value={code}>{name}</option>)}
        </select>
      </label>
      <label className="field">
        場所（必須）
        <select name="location" required value={place} onChange={e => setPlace(e.target.value)}
                disabled={!places}>
          <option value="">{places ? "選んでください" : "読み込み中…"}</option>
          <option value={REVIEW_NO_PLACE}>場所なし</option>
          {building && <optgroup label="ビル">{options([building])}</optgroup>}
          {places?.floors.length > 0 && <optgroup label="フロア">{options(places.floors)}</optgroup>}
          {places?.spaces.length > 0 && <optgroup label="スペース">{options(places.spaces)}</optgroup>}
          {places?.devices.length > 0 && <optgroup label="機器">{options(places.devices)}</optgroup>}
        </select>
      </label>
      {error && <p className="message danger wide" role="alert">{error}</p>}
      <div className="wide buttons">
        <button type="submit" className="btn primary" disabled={busy || !places}>{busy ? "処理中…" : "この内容で進める"}</button>
        <button type="button" className="btn ghost" disabled={busy} onClick={onCancel}>やめる</button>
      </div>
    </form>
  );
}

function ReviewPage({ items, error, onReload, onOpenIssue }) {
  const [buildings, setBuildings] = useReviewState([]);
  const [opened, setOpened]       = useReviewState(null); // 開いている作業の ID
  const [notice, setNotice]       = useReviewState(null);
  const noticeRef = React.useRef(null);

  useReviewEffect(() => {
    onReload();
    apiFetch("/topology/buildings").then(r => r.ok ? r.json() : []).then(setBuildings).catch(() => {});
  }, []);

  const done = (message) => {
    setNotice(message);
    setOpened(null);
    onReload();
    noticeRef.current.focus(); // 押したボタンは行ごと消える
  };

  return (
    <div className="page">
      <window.PageHead title="人の確認待ち" actions={<button className="btn ghost" onClick={onReload}>再読み込み</button>}>
        自動で割り当てられなかった作業です。作業の種類と場所を決めて進めると、自動の割り当てに戻ります。
      </window.PageHead>

      <div role="status" ref={noticeRef} tabIndex={-1}>{notice && <p className="message ok">{notice}</p>}</div>
      {error && <p className="message danger" role="alert">一覧を読めません（{error}）。</p>}

      {!items ? (
        !error && <p className="quiet">読み込み中…</p>
      ) : items.length === 0 ? (
        <p className="quiet">確認待ちの作業はありません。</p>
      ) : (
        <table className="list">
          <thead>
            <tr>
              {["ビル", "理由", "発生から", "種別", "場所", ""].map((h, i) => (
                <th key={i} scope="col">{h || <span className="sr">操作</span>}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {items.map(item => {
              const building = buildings.find(b => b.id === item.building_id);
              return (
                <React.Fragment key={item.task_id}>
                  <tr>
                    <td>{building?.name || item.building_id}</td>
                    <td>{REVIEW_REASONS[item.reason] || item.reason}</td>
                    <td title={new Date(item.created_at).toLocaleString("ja-JP")}>
                      {reviewElapsed(item.created_at)}
                    </td>
                    <td>
                      {item.auto_source === "periodic" ? "定期の業務" : item.category || "不明"}
                    </td>
                    <td>{item.location || (item.reason === "invalid_data" ? "不明" : "場所なし")}</td>
                    <td className="act">
                      {item.issue_id && (
                        <button className="btn sm ghost" onClick={() => onOpenIssue(item.issue_id)}>Issue を見る</button>
                      )}{" "}
                      {item.auto_assign ? (
                        <button className="btn sm" aria-expanded={opened === item.task_id}
                                onClick={() => { setNotice(null); setOpened(opened === item.task_id ? null : item.task_id); }}>
                          進める
                        </button>
                      ) : <span className="hint">自動の割り当てが「切」</span>}
                    </td>
                  </tr>
                  {opened === item.task_id && (
                    <tr>
                      <td colSpan={6} className="opened">
                        <ReviewForm item={item} building={building} onDone={done} onCancel={() => setOpened(null)} />
                      </td>
                    </tr>
                  )}
                </React.Fragment>
              );
            })}
          </tbody>
        </table>
      )}
    </div>
  );
}

window.ReviewPage = ReviewPage;
