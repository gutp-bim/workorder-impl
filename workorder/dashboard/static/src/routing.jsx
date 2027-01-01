/* routing.jsx — 画面の状態を URL に持たせる。入力の途中で離れるときは確かめる */

const { useState: useRouteState, useEffect: useRouteEffect, useRef: useRouteRef } = React;

const VIEW_TITLES = {
  overview: "概要", flows: "フロー一覧", problems: "問題キュー", reports: "報告の評価", reviews: "人の確認待ち",
  tasks: "作業の追加", workorders: "WorkOrder 一覧", schedules: "予防保全スケジュール", settings: "表示の設定",
};
const FILTER_KEYS = ["building", "issueType", "priority", "period", "origin"];
const ROUTE_KEYS = ["q", "problem", ...FILTER_KEYS, "status", "issue"];

function readRoute() {
  const params = new URLSearchParams(location.search);
  const view = params.get("view");
  return { view: Object.hasOwn(VIEW_TITLES, view) ? view : "flows",
           ...Object.fromEntries(ROUTE_KEYS.map(key => [key, params.get(key) || ""])) };
}
const routeUrl = (route) =>
  `${location.pathname}?${new URLSearchParams(Object.entries(route).filter(([, value]) => value))}`;

/* まだ保存していない入力。dirty のあいだ、離れる前に確かめる */
const drafts = new Set();
function useDraft(dirty) {
  useRouteEffect(() => {
    if (!dirty) return;
    const draft = {};
    drafts.add(draft);
    return () => drafts.delete(draft);
  }, [dirty]);
}
window.addEventListener("beforeunload", e => { if (drafts.size) e.preventDefault(); });

function useRoute() {
  const [route, setRoute] = useRouteState(readRoute);
  const [leave, setLeave] = useRouteState(null); // 確かめているあいだ { run }。run で離れる
  const now = useRouteRef(route);
  const pos = useRouteRef(0); // 履歴の中の位置。history.state.pos と同じ
  const discarding = useRouteRef(false); // 破棄すると決めた 1 回の移動だけ、確かめずに通す
  const restoring = useRouteRef(false); // 離れるのを止めて、元の位置に戻しているあいだ

  const show = (next) => { discarding.current = false; now.current = next; setRoute(next); };
  const leaves = (next) => drafts.size > 0 && !discarding.current && (next.view !== now.current.view || next.issue !== now.current.issue);
  const attempt = (next, run) => leaves(next) ? setLeave({ run }) : run();

  /* 画面と詳細は履歴に積む。絞り込みは積まずに書き替える（replace） */
  const go = (patch, { replace = false, opened = false } = {}) => {
    const next = { ...now.current, ...patch };
    if (routeUrl(next) === routeUrl(now.current)) return;
    attempt(next, () => {
      if (replace) history.replaceState(history.state, "", routeUrl(next));
      else history.pushState({ pos: ++pos.current, opened }, "", routeUrl(next));
      show(next);
    });
  };
  /* 詳細を閉じる。この画面で開いたなら、開く前の履歴に戻る */
  const close = () => attempt({ ...now.current, issue: "" }, () => {
    if (history.state?.opened) history.back(); else go({ issue: "" }, { replace: true });
  });

  useRouteEffect(() => {
    const onPop = () => {
      if (restoring.current) { restoring.current = false; return; }
      const next = readRoute();
      const moved = (history.state?.pos ?? pos.current) - pos.current;
      if (moved && leaves(next)) { // 確かめるあいだは、元の位置に戻しておく。履歴は積まない
        restoring.current = true;
        history.go(-moved);
        setLeave({ run: () => history.go(moved) });
        return;
      }
      pos.current += moved;
      show(next);
    };
    const start = () => {
      pos.current = history.state?.pos ?? 0;
      history.replaceState({ ...history.state, pos: pos.current }, "");
      show(readRoute());
    };
    window.addEventListener("popstate", onPop);
    window.opsAuth.ready.then(start, () => {}); // ログインから戻ると、開いていた URL になっている
    return () => window.removeEventListener("popstate", onPop);
  }, []);

  const confirm = leave && {
    stay: () => setLeave(null),
    discard: () => { setLeave(null); discarding.current = true; leave.run(); },
  };
  return { route, go, close, confirm, current: () => now.current };
}

Object.assign(window, { VIEW_TITLES, FILTER_KEYS, useDraft, useRoute });
