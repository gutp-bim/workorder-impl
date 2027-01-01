# 設定

すべて環境変数で設定します。`docker compose` で使うときは、同じ名前の変数をシェルか `.env` に書きます。

| 変数 | コードの既定値 | Compose の値 | 内容 |
|---|---|---|---|
| `WO_PORT` | — | `8000` | ホストに公開するポート（Compose だけ）。 |
| `WO_DB_PATH` | 空 | `/data/workorder.db`（固定） | 記録を保存する SQLite のファイル。空ならメモリ上だけで、再起動で消える。 |
| `WO_AUTH_ISSUER` | 空 | 空 | Keycloak の realm の URL（トークンの `iss`）。ブラウザーからも届くこと。下の「認証」。 |
| `WO_AUTH_CLIENT_ID` | `workorder` | `workorder` | 画面のログインに使うクライアント。トークンの `aud` に含まれていること。 |
| `WO_AUTH_JWKS_URL` | issuer から決める | 空 | 公開鍵の取得先。コンテナから issuer の URL に届かないときに指定する。 |
| `WO_AUTH` | 空 | 空 | `off` で認証しない（手元の確認用）。`WO_AUTH_ISSUER` とは同時に指定できない。どちらも無ければ起動しない。 |
| `WO_EXPORT_DIR` | 空 | 空 | 実施記録を書き出すディレクトリの絶対パス。下の「実施記録の書き出し」。 |
| `WO_SYNTHETIC` | 空 | 空 | この配備の記録が作り物なら `true`、本物なら `false`。書き出しに要る。 |
| `WO_VERSION` | パッケージの版 | 空（パッケージの版） | 実施記録に書く、このシステムの版（commit など）。 |
| `BUILDING_OS_URL` | `http://localhost:5000` | 同左 | Building OS の URL。コンテナから見た URL にする（コンテナの中の `localhost` はホストではない）。 |
| `BUILDING_OS_TOKEN_URL`・`BUILDING_OS_CLIENT_ID`・`BUILDING_OS_CLIENT_SECRET` | 空 | 空 | Building OS の client credentials。3 つそろえて指定する。トークンは期限の前に取り直す。 |
| `BUILDING_OS_TOKEN` | 空 | 空 | 上の 3 つが無いときに使う固定のトークン（手元の確認用）。 |
| `BUILDING_SYNC_INTERVAL_SEC` | `300` | `300`（固定） | ビルの構成を同期する間隔。 |
| `INTAKE_POINTS` | 空 | 空 | 読む受付の Point（下の「問合せの取り込み」）。空なら取り込まない。 |
| `INTAKE_CATEGORY_MAP` | 空 | 空 | ポータルの種別コード → IssueType の追加・上書き。例: `{"lost":"OfficeServices"}` |
| `INTAKE_BACKFILL_DAYS` | `30` | — | 最初の受付より前の番号を探す期間（日）。 |
| `INTAKE_GAP_GIVE_UP_DAYS` | `8` | — | 見つからない番号をあきらめて通知するまでの日数。ポータルの送り直し（7 日）より長くする。 |
| `AUTO_WORK_TYPE_MAP` | 空（下の表） | 空 | 問合せの種別コード → 作業の種類の追加・上書き（下の「自動の割り当て」）。 |
| `AUTO_START_TIMEOUT_MIN` | `60` | `60` | 自動で割り当てた後、代表の勤務時間の中で開始を待つ時間（分）。0 より大きい数。 |
| `AUTO_MAX_TIMEOUTS` | `3` | `3` | 時間切れが続いてこの回数に達したら、人の確認待ちにする。1 以上の整数。 |
| `AUTO_CHECK_INTERVAL_SEC` | `60` | `60` | 時間切れと勤務の始まりを調べる間隔（秒）。1 以上の数。 |
| `ESCALATION_THRESHOLD_SEC` | `1800` | `1800`（固定） | 未評価の Report を通知するまでの秒数。 |
| `ESCALATION_CHECK_INTERVAL_SEC` | `60` | `60`（固定） | 未評価の Report を調べる間隔。 |
| `SCHEDULE_INTERVAL_SEC` | `300` | `300` | 予防保全のスケジュールを調べる間隔。 |
| `PORTAL_API_URL` | 空 | 空 | テナントポータルの BFF の URL。問合せの本文と連絡先の照会に使う（下の「照会と完了の報告」）。空なら照会しない。 |
| `SMTP_HOST` | 空 | 空 | 申請者への完了の報告を送るメールサーバー。空なら送らない。指定するときは `MAIL_FROM`・`PORTAL_API_URL`・`WO_DB_PATH` も要る。 |
| `MAIL_FROM` | 空 | 空 | 差出人。例: `管理センター <fm@example.com>` |
| `SMTP_SECURITY` | `starttls` | 空（`starttls`） | `starttls`・`tls`・`none`。`none` は手元の確認用で、認証とは一緒に使えない。 |
| `SMTP_PORT` | `587`（`tls` は `465`） | 空 | メールサーバーのポート。 |
| `SMTP_USERNAME`・`SMTP_PASSWORD` | 空 | 空 | メールサーバーの認証。2 つそろえて指定する。 |
| `NOTIFY_ADAPTER` | `email` | `email` | `email`・`slack`・`webhook` のどれか。運用への通知の送り先で、申請者へのメールとは別。`email` はログに書くだけ。 |
| `SLACK_WEBHOOK_URL` | 空 | 空 | `slack` のとき必須。 |
| `WEBHOOK_URL` | 空 | 空 | `webhook` のとき必須。 |

「—」は `docker-compose.yml` に無い変数です。使うときは `environment` に足します。

## 実施記録の書き出し

```bash
export WO_EXPORT_DIR=/data/exports    # コンテナの中のパス。記録と同じボリューム（/data）の下に置ける
export WO_SYNTHETIC=…                 # true か false。配備ごとに決める
export WO_VERSION=$(git rev-parse HEAD)
```

- `WO_EXPORT_DIR` か `WO_SYNTHETIC` が未設定か不正なら、書き出しは 409 になり、何も書かない。ほかの機能は使える。
- `WO_SYNTHETIC` には既定値が無い。作り物の記録と本物の記録を取り違えないように、必ず選ぶ。小文字の `true`・`false` だけを受け付ける。
- `WO_EXPORT_DIR` は、無ければ書き出すときに作る。相対パスは使えない。

## 認証

Building OS・テナントポータルと同じ Keycloak の realm を使う。同じ realm にテナントの利用者もいるので、ログインできるだけでは使えず、次の realm ロールが要る。

| ロール | できること |
|---|---|
| `workorder-viewer` | 読み取り |
| `workorder-operator` | 読み取りと変更 |
| `workorder-worker` | `/my` の下（自分の割り当て）だけ。担い手としての登録も要る（[運用メモ](operations.md#担い手の登録と割り当て)） |

1. realm にロールとクライアント `workorder` を足す。既にあるものは変えない。`localhost:8000` 以外で使うときは、先にファイルの `redirectUris` を `https://<ホスト>/dashboard/` に書き換える。

   ```bash
   kcadm.sh create partialImport -r building-os -o -f infra/keycloak/workorder.partial.json
   ```

2. 使う人（かグループ）にロールを付ける。
3. issuer を指定して起動する。

   ```bash
   export WO_AUTH_ISSUER=https://sso.example.com/realms/building-os
   docker compose up -d --build --wait
   ```

- 画面のログインには、https か localhost でのアクセスが要る。
- 手元の Keycloak を `http://localhost:8080` で使うときは、コンテナからは届かないので、`WO_AUTH_JWKS_URL=http://<コンテナから届くホスト>:8080/realms/building-os/protocol/openid-connect/certs` を足す。
- 画面以外（IoTEvent を送るシステムなど）は、そのシステム用のクライアントを client credentials で作り、service account にロールを付ける。トークンの `aud` に `workorder`、`realm_access.roles` にロールが入るように、クライアントに mapper を付ける（`workorder` クライアントの `workorder-audience`・`workorder-realm-roles` と同じもの）。Building OS の realm には標準の `roles` スコープが無いので、mapper を省くとロールが入らず 403 になる。
- 変更の要求は、操作した人の ID（`sub`）と一緒にログに残す（`audit:`）。

## 問合せの取り込み（受付の Point）

テナントポータルの問合せを、Building OS の受付の Point から読み、1 件ごとに Issue を作る。契約は gutp-building-os-ri の `docs/guides/tenant-inquiry-intake.md`。

```bash
INTAKE_POINTS='[{"pointId":"B1-INQUIRY","buildingId":"B1"}]'
```

- `pointId` は受付の Point、`buildingId` はそのビルの業務 ID（どちらも `sbco:id`）。運用の途中から読み始めるときは、`"startSeq": 120` で古い受付を飛ばせる。
- Building OS のトークンには、受付の Point とビルの構成を読む権限が要る（`viewer` ロールとビルの read）。
- 場所や分類が分からない受付と、要約を読めない受付は、確認待ち（`PendingReview`）の Issue になる。理由は `inquiry.review_reasons` に入る。計測点を指定した問合せは、Building OS に聞いて、点のある部屋（分からなければフロア）を場所にする。センサーは直す対象とは限らないので、対象の設備には入れない。聞けなかったときは確認待ちになり、後から自動では引き直さない。
- 接続と、まだ見つからない番号は `GET /intake/status` で見る。見つからないまま `INTAKE_GAP_GIVE_UP_DAYS` を過ぎた番号は、`intake.gap.abandoned` として通知する。
- コンテナは 1 つだけ動かす。SQLite のファイルは 1 つのプロセスだけが開け、2 つ目は起動に失敗する。

## 自動の割り当て

ビルごとの入・切は、環境変数でなく API で決める（[ビルごとの設定](api.md#ビルごとの設定)）。既定は「切」。環境変数で決めるのは、全体の設定だけ。不正な値があれば起動しない。

受付から作る作業の種類は、問合せの種別コードから次の表で決める。表に無い種別と、要約を読めない受付では、推測せず null にする。

| 種別コード | 作業の種類 |
|---|---|
| `hvac`・`equipment-failure` | `wt-check-investigation` |
| `lighting` | `wt-repair-replacement` |
| `cleaning` | `wt-cleaning` |

`AUTO_WORK_TYPE_MAP` は、この表に重ねる。null にした種別は表から外れる。

```bash
AUTO_WORK_TYPE_MAP='{"accessibility":"wt-arrangement-contact","hvac":null}'
```

Issue の種類を決める `INTAKE_CATEGORY_MAP` とは別のもので、互いに影響しない。

## 問合せの照会と完了の報告

受付の Point には本文も申請者も載らないので、ポータルに照会する。契約は tenant-portal の `docs/spec/inquiry.md` §3.3。

1. Keycloak に service account を作る。tenant-portal の `infra/keycloak/apply.sh` に `WORKORDER_SVC_CLIENT_SECRET` と `WORKORDER_BUILDING_IDS` を渡すと `workorder-svc` ができる。Building OS とポータルの両方に、このクライアントを使う。
2. ポータルの BFF に `INQUIRY_LOOKUP_CLIENT_IDS=workorder-svc` を設定する。
3. この backend を設定する。

   ```bash
   export BUILDING_OS_CLIENT_ID=workorder-svc BUILDING_OS_CLIENT_SECRET=…   # BUILDING_OS_TOKEN_URL も
   export PORTAL_API_URL=http://portal-bff:4000        # コンテナから届く URL
   export SMTP_HOST=smtp.example.com MAIL_FROM='管理センター <fm@example.com>'
   ```

- 本文と連絡先は、画面で開くたびにポータルから取り、保存しない。見られるのは `workorder-operator` だけで、見た人をログに残す（`audit:`）。
- 宛先も送る直前に取り、保存もログへの記録もしない。
- 申請者のメールアドレスが Keycloak で未確認（`emailVerified` が false）なら送らない。
