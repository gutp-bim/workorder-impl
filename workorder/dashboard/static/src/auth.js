/* ログイン（認可コード + PKCE）と、API の呼び出し。
   トークンはこのページのメモリにだけ置く。再読み込みすると Keycloak に戻るが、ログイン中なら入力は要らない。 */
(() => {
  const PENDING = "ops_login";
  const redirectUri = `${location.origin}/dashboard/`;
  let config = null, tokens = null, refreshing = null, subject = null;

  const b64url = (bytes) =>
    btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  const random = () => b64url(crypto.getRandomValues(new Uint8Array(32)));
  const endpoint = (name) => `${config.issuer}/protocol/openid-connect/${name}`;

  function notice(message) {
    let el = document.getElementById("ops-auth-notice");
    if (!el) {
      el = document.createElement("div");
      el.id = "ops-auth-notice";
      el.setAttribute("role", "alert");
      el.style.cssText = "position:fixed;left:50%;bottom:24px;transform:translateX(-50%);z-index:9999;" +
        "padding:12px 18px;border-radius:8px;background:#7f1d1d;color:#fff;font-size:13px;max-width:90vw";
      document.body.append(el);
    }
    el.textContent = message;
    const button = document.createElement("button");
    button.textContent = "ログインし直す";
    button.style.cssText = "margin-left:14px;color:#fff;background:none;border:1px solid #fff;" +
      "border-radius:4px;padding:2px 8px;cursor:pointer";
    button.onclick = logout;
    el.append(button);
  }

  /* back は、ログインの前に開いていた画面の状態（URL の ? から後ろ） */
  async function login(back = "") {
    if (!window.isSecureContext) {
      notice("ログインには https か localhost でのアクセスが必要です。");
      throw new Error("insecure context");
    }
    const pending = { state: random(), verifier: random(), back };
    sessionStorage.setItem(PENDING, JSON.stringify(pending));
    const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(pending.verifier));
    location.assign(`${endpoint("auth")}?${new URLSearchParams({
      client_id: config.client_id, response_type: "code", scope: "openid", redirect_uri: redirectUri,
      state: pending.state, code_challenge: b64url(new Uint8Array(digest)), code_challenge_method: "S256",
    })}`);
    return new Promise(() => {}); // 画面が移るまで待たせる
  }

  async function requestTokens(params) {
    const resp = await fetch(endpoint("token"), {
      method: "POST", body: new URLSearchParams({ client_id: config.client_id, ...params }),
    });
    if (!resp.ok) throw new Error(`token endpoint: ${resp.status}`);
    const body = await resp.json();
    tokens = { access: body.access_token, refresh: body.refresh_token, id: body.id_token,
               renewAt: Date.now() + (body.expires_in - Math.min(30, body.expires_in / 2)) * 1000 };
  }

  async function start() {
    const resp = await fetch("/auth/config");
    if (!resp.ok) throw new Error(`/auth/config: ${resp.status}`);
    config = await resp.json();
    if (!config.enabled) return null;

    const query = new URLSearchParams(location.search);
    const pending = JSON.parse(sessionStorage.getItem(PENDING) || "null");
    sessionStorage.removeItem(PENDING);
    if (!query.has("state") || !(query.has("code") || query.has("error"))) return login(location.search);
    history.replaceState(null, "", redirectUri + (pending?.back || ""));
    if (!pending || pending.state !== query.get("state")) return login(pending?.back);
    if (query.has("error")) throw new Error(query.get("error"));
    await requestTokens({ grant_type: "authorization_code", code: query.get("code"),
                          redirect_uri: redirectUri, code_verifier: pending.verifier });
    const part = tokens.access.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
    const claims = JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(part), (c) => c.charCodeAt(0))));
    subject = claims.sub;
    return claims.preferred_username || "ログイン中";
  }

  const ready = start();
  ready.catch((err) => notice(`ログインできませんでした（${err.message}）。`));

  async function apiFetch(url, options = {}) {
    await ready;
    if (!config.enabled) return fetch(url, options);
    if (Date.now() >= tokens.renewAt) {
      refreshing ??= requestTokens({ grant_type: "refresh_token", refresh_token: tokens.refresh })
        .finally(() => { refreshing = null; });
      try { await refreshing; } catch (err) {
        notice("ログインの期限が切れました。");
        throw err;
      }
    }
    const resp = await fetch(url, {
      ...options, headers: { ...options.headers, Authorization: `Bearer ${tokens.access}` },
    });
    if (resp.status === 401) notice("ログインを確認できませんでした。");
    if (resp.status === 403) {
      notice((options.method || "GET") === "GET"
        ? "このアカウントには、ワークオーダーを見る権限がありません。"
        : "このアカウントには、ワークオーダーを変更する権限がありません。");
    }
    return resp;
  }

  function logout() {
    if (!tokens) { location.assign(redirectUri); return; }
    location.assign(`${endpoint("logout")}?${new URLSearchParams({
      client_id: config.client_id, id_token_hint: tokens.id, post_logout_redirect_uri: redirectUri,
    })}`);
  }

  window.apiFetch = apiFetch;
  window.opsAuth = { ready, logout, subject: () => subject };
})();
