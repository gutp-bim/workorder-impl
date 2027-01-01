/* comment-panel.jsx — 詳細ドロワーの「コメント」。担当者の間の記録で、追記だけ
 * GET・POST /issues/{id}/comments
 */

const { useState: useCommentState, useEffect: useCommentEffect } = React;

function CommentPanel({ flow }) {
  const [comments, setComments] = useCommentState(null); // 読めるまで null
  const [me, setMe] = useCommentState(null);
  const [body, setBody] = useCommentState("");
  const [busy, setBusy] = useCommentState(false);
  const [error, setError] = useCommentState(null);
  const url = `/issues/${flow.id}/comments`;
  useDraft(!!body.trim());

  const call = async (options) => {
    const resp = await apiFetch(url, options);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(typeof data.detail === "string" ? data.detail : `HTTP ${resp.status}`);
    return data;
  };
  const run = async (work) => {
    setBusy(true);
    setError(null);
    try {
      await work();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };
  useCommentEffect(() => {
    window.opsAuth.ready.then(() => setMe(window.opsAuth.subject())).catch(() => {});
    run(async () => setComments(await call()));
  }, []);

  const submit = (e) => {
    e.preventDefault();
    if (!body.trim()) { setError("コメントを入力してください"); return; }
    run(async () => {
      await call({
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ body }),
      });
      setBody("");
      setComments(await call());
    });
  };
  /* 氏名は持たないので、自分のほかは ID の先頭で見分ける */
  const who = (author) => author === me ? "自分"
    : author === "unauthenticated" ? "担当者（認証なし）" : `担当者 ${author.slice(0, 8)}`;

  return (
    <section className="comment-panel" tabIndex={-1}>
      <h3 className="section-title">コメント</h3>
      {error && <p className="message danger" role="alert">{error}</p>}
      {comments?.length > 0 && (
        <ol className="comments">
          {comments.map(c => (
            <li key={c.comment_id}>
              <div className="hint">{window.fmtDateTime(c.created_at)} · {who(c.author)}</div>
              <div className="written">{c.body}</div>
            </li>
          ))}
        </ol>
      )}
      <form className="stack" autoComplete="off" onSubmit={submit}>
        <textarea className="input" name="comment" value={body} onChange={e => setBody(e.target.value)} maxLength={2000} rows={2}
                  aria-label="コメント" placeholder="確認したことや引き継ぎ。問合せの本文と連絡先は書き写さない…" />
        <div className="buttons">
          <button type="submit" className="btn" disabled={busy}>コメントを残す</button>
          <span className="hint">申請者には送られません。後から直せません。</span>
        </div>
      </form>
    </section>
  );
}

window.CommentPanel = CommentPanel;
