# API リファレンス

すべて 1 つのプロセスが `http://localhost:8000` で提供します（ポートは `WO_PORT` で変えられます）。項目ごとの型は `/docs`、OpenAPI は `/openapi.json` で見られます。

認証を付けているときは、`Authorization: Bearer <アクセストークン>` が要ります。`GET` は `workorder-viewer` か `workorder-operator`、それ以外は `workorder-operator` のロールを求めます。`/my` の下だけは別で、どのメソッドも `workorder-worker` を求め、ほかの 2 つのロールだけでは使えません。`workorder-worker` だけでは、`/my` の外の API は使えません。トークンが無い・使えないときは 401、ロールが無いときは 403、Keycloak から公開鍵を取れないときは 503 を返します。`/healthz`・`/auth/config`・`/dashboard` の画面のファイルだけは、トークン無しで読めます。`/docs` もトークンが要るので、`WO_AUTH=off` の環境で見てください。

変更の要求には、SQLite に保存してから応答します。保存できなければ 500 を返します。

## 共通・構成

| Method | Path | 内容 |
|---|---|---|
| `GET` | `/healthz` | ヘルスチェック。 |
| `GET` | `/auth/config` | 画面がログインに使う設定。 |
| `GET` | `/topology/buildings` | 同期済みのビル一覧。 |
| `GET` | `/topology/buildings/{building_dt_id}/floors` | ビルのフロア一覧。 |
| `GET` | `/topology/floors` | フロア一覧。`building_dt_id` は必須。dtId が URL の形のビルでは、上のパスでは引けないのでこちらを使う。 |
| `GET` | `/topology/spaces` | スペース一覧。`building_dt_id` で絞れる。 |
| `GET` | `/topology/devices` | 機器一覧。`building_dt_id` で絞れる。 |
| `POST` | `/topology/sync` | Building OS からの同期を始める（完了は待たない）。 |

## ビルごとの設定

| Method | Path | 内容 |
|---|---|---|
| `GET` | `/building-settings` | 一度でも設定したビルの一覧。 |
| `GET` | `/building-settings/{building_id}` | 1 つのビルの設定。設定の無いビルでは、どれも `false`。 |
| `PATCH` | `/building-settings/{building_id}` | 設定を変える。`workorder-operator` だけ。省いた項目（null も同じ）は変えない。 |

`building_id` はビルの業務 ID です。ビルが実際にあるかは確かめません。body の項目は次のとおりで、値は `true` か `false`、知らない項目があれば 422 になります。

| 項目 | 値 |
|---|---|
| `auto_assign` | 自動の割り当て。「入」（`true`）の間に取り込んだ問合せから、作業を作る（[フロー](flows.md#受付からの作業の作成)）、担い手に割り当てる（[規則](flows.md#自動の割り当て)）。「切」の間は、新しく割り当てず、取り下げもしない |
| `auto_complete` | 自動の完了。「入」の間は、つながる作業がすべて担い手の報告で終わった Issue を完了にし、申請者に報告する（[規則](flows.md#issue-の自動の完了)） |

## 問合せの取り込み

| Method | Path | 内容 |
|---|---|---|
| `GET` | `/intake/status` | 受付の Point ごとの購読の状態・最後の番号・まだ見つからない番号。設定は [configuration.md](configuration.md)。 |

## 観測

| Method | Path | 内容 |
|---|---|---|
| `POST` | `/ingest/iot-event` | IoTEvent を受け取る。`event_state` が `ACTIVE` なら Issue を作る。 |
| `POST` | `/ingest/report` | Report を受け取る。確度 70 以上なら Issue を作る。 |
| `GET` | `/iot-events/{iot_event_id}` | IoTEvent の取得。 |
| `GET` | `/reports/{report_id}` | Report の取得。 |
| `POST` | `/reports/{report_id}/evaluate` | 評価済みにする。この Report から作った Open の Issue は `PendingReview` になる。 |
| `POST` | `/reports/{report_id}/approve` | Report を承認する。Issue が無ければ作り、評価済みにする。 |

## Issue

| Method | Path | 内容 |
|---|---|---|
| `POST` | `/issues` | 作成。 |
| `GET` | `/issues`、`/issues/{issue_id}` | 一覧・取得。 |
| `PATCH` | `/issues/{issue_id}/review` | レビュー。body は `{"action": "accept"}` か `{"action": "reject"}`。解決済みなら 409。 |
| `PATCH` | `/issues/{issue_id}/resolve` | 解決済みにする。問合せなら申請者にメールで報告する。body（省略可）は `{"message": "連絡文", "notify_submitter": true}`。`notify_submitter` を省くと、送れる設定なら送る。`true` で送れないか送信済みなら 409、`false` なら送らない。 |
| `GET` | `/issues/{issue_id}/comments` | 担当者のコメント。書いた順。`author` は書いた人のトークンの `sub`。 |
| `POST` | `/issues/{issue_id}/comments` | コメントを足す。body は `{"body": "1〜2000 字"}`。解決済みの Issue にも書ける。修正と削除の口は無い。 |
| `GET` | `/issues/{issue_id}/inquiry` | 問合せの本文と申請者の連絡先をポータルから取る。`workorder-operator` だけ。照会できない設定なら 409、ポータルに無ければ 404、取れなければ 502。 |
| `GET` | `/issues/{issue_id}/report` | 完了の報告の状態（`pending`・`sent`・`failed`）と、送れなかった理由。 |
| `POST` | `/issues/{issue_id}/report` | 解決済みの問合せの報告を送る。前の報告が `failed` のときと、報告せずに完了にしたときに使う。`message` を省くと前の連絡文を使う。送信待ち・送信済みなら 409。 |

## Ticket・Estimate

| Method | Path | 内容 |
|---|---|---|
| `POST` | `/tickets` | 作成。`external_ref`（[計画の番号](#計画の番号)）を付けられる。`priority` は小さいほど高く、省くと[重大度から決まる](flows.md#優先度)。 |
| `GET` | `/tickets`、`/tickets/{ticket_id}` | 一覧・取得。 |
| `GET` | `/tickets/{ticket_id}/estimates` | Ticket の Estimate 一覧。 |
| `PATCH` | `/tickets/{ticket_id}` | 題名・説明・期限・予算（`title`・`description`・`due_at`・`budget`）を直す。送った項目だけを変え、null を送ると消える（`title` は消せない）。知らない項目は 422。できている WorkOrder と作業の題名は変わらない。 |
| `PATCH` | `/tickets/{ticket_id}/raise-priority` | [画面の優先度](flows.md#優先度)を 1 段上げる。既に P1 なら 409。 |
| `POST` | `/estimates` | 既存の Ticket に Estimate を作る。 |
| `PATCH` | `/estimates/{estimate_id}/approve` | 承認する。作業を 1 件付けた WorkOrder を作り、`wo.assigned` を通知する。[受付から作った](flows.md#受付からの作業の作成) Ticket なら、承認を記録するだけで、WorkOrder も通知も増やさない。 承認済みなら 409。 |

## WorkOrder・予約

| Method | Path | 内容 |
|---|---|---|
| `POST` | `/work-orders` | 手動で作る。`external_ref`（[計画の番号](#計画の番号)）を付けられる。 |
| `POST` | `/work-orders/emergency` | 緊急の WorkOrder を `InProgress` で作り、`wo.assigned` を通知する。 |
| `GET` | `/work-orders`、`/work-orders/{wo_id}` | 一覧・取得。 |
| `POST` | `/work-orders/{wo_id}/tasks` | 作業を足す。完了済みなら 409。 |
| `PATCH` | `/work-orders/{wo_id}/tasks/{task_id}/complete` | 作業を完了する。すべて終わると WorkOrder も完了する。終わっていない割り当てがあれば 409（先に取り下げる）。 |
| `PATCH` | `/work-orders/{wo_id}/complete-emergency` | 緊急の WorkOrder を、残っている作業ごと完了し、`wo.emergency.completed` を通知する。終わっていない割り当てのある作業が 1 つでもあれば、何も完了にせず 409。 |
| `POST` | `/bookings` | 仮予約を作る。同じ WorkOrder で時間帯が重なると 409。 |
| `PATCH` | `/bookings/{booking_id}/confirm` | 予約を確定する。Open の WorkOrder は `InProgress` になる。 |

### 作業の項目

作業（`tasks` の 1 件と `/work-orders/{wo_id}/tasks` の body）には、次の項目を付けられます。どれも省略でき、省略と null は同じ意味です。範囲外の値は 422 になります。

| 項目 | 値 |
|---|---|
| `work_type` | `wt-inspection`・`wt-cleaning`・`wt-monitoring-patrol`・`wt-measurement`・`wt-check-investigation`・`wt-repair-replacement`・`wt-adjustment`・`wt-arrangement-contact` のどれか |
| `building_id` | ビルの業務 ID（空文字は不可） |
| `headcount` | 人数。1 以上の整数 |
| `planned_minutes` | 予定の時間（分）。0 より大きい有限の数 |

### 計画の番号

`POST /tickets` と `POST /work-orders` に `external_ref`（空文字は不可）を付けると、同じ要求を安全に送り直せます。番号の重なりは、Ticket と WorkOrder で別々に見ます。

| 要求 | 応答 |
|---|---|
| 初めての番号 | 201。新しく作る |
| 同じ番号・同じ内容 | 200。前に作ったものを今の状態で返し、何も作らない |
| 同じ番号・違う内容 | 409。何も作らない |
| 番号が無い | 201。毎回新しく作る |

内容は、その番号の最初の要求と比べます。作った後に作業を足したり状態が変わったりしても、送り直しは 200 です。時刻は瞬間で比べ、時差の無い値は UTC とみなします。`priority` を省いた要求と、値を付けた要求は、違う内容として扱います。

## 担い手・割り当て

| Method | Path | 内容 |
|---|---|---|
| `POST` | `/workers` | 担い手の登録。body は `{"sub", "kind", "active"}`。`sub` はトークンの `sub` で、登録済みなら 409。`kind` は `human` か `robot`。`active` を省くと有効。[自動の割り当ての条件](#担い手の条件)も付けられる。 |
| `GET` | `/workers` | 担い手の一覧。 |
| `PATCH` | `/workers/{worker_id}` | `kind`・`active`・条件を変える。省いた項目（null も同じ）は変えない。 |
| `POST` | `/assignments` | 作業を割り当てる。body は下のとおり。 |
| `GET` | `/assignments` | 割り当ての一覧。終わったもの・取り下げたものも含め、割り当てた順に返す。`task_id` で絞れる。 |
| `PATCH` | `/assignments/{assignment_id}/withdraw` | 取り下げる。終わっていない割り当てでなければ 409。取り下げた作業は、割り当て直せる。 |
| `GET` | `/my/assignments` | 自分の割り当てのうち、終わっていないものを割り当てた順に返す（IF-BSSP-034）。 |
| `POST` | `/my/assignments/{assignment_id}/reports` | 作業の開始・中断・再開・完了・失敗を報告する（IF-BSSP-034）。代表だけ。[作業の進みの報告](#作業の進みの報告)を見る。 |

`POST /assignments` の body は次のとおりです。

| 項目 | 値 |
|---|---|
| `task_id` | 作業の ID |
| `worker_ids` | 担い手の `worker_id`。1 人以上で、重複は不可 |
| `lead_worker_id` | 代表。`worker_ids` の中の 1 人 |
| `work_type`・`building_id` | 作業の項目が null のときに、ここで決める。決めた値は作業に残り、取り下げても消えない |

- 作業か担い手が無ければ 404 になります。
- 次のときは 409 で、何も変えません。
  - 作業が終わっている、終わっていない割り当てがある
  - 無効な担い手がいる
  - `work_type` か `building_id` が決まらない、または作業に既にある値と違う

`GET /my/assignments` は、登録の無い担い手・無効な担い手と、`WO_AUTH=off` のときに 403 を返します。`space_iri`・`equipment_iri` は、作業の `performed_at`・`performed_on` が `https://www.sbco.or.jp/ont/resource/` で始まる IRI のときだけ入り、ほかは null です。`space_iri` は、部屋のほかにフロアやビルのこともあります。`title` は、作業の種類の表示名（例：`点検`）です。問合せの承認か受付の取り込みでできた作業では、問合せの種別から作った題名（例：`問合せの対応（空調）`）です。作業に手で付けた題名は、氏名や受付番号が入りうるので返しません。

### 担い手の条件

担い手の登録と変更では、自動の割り当ての条件を付けられます。どれも省略でき、決めていない条件は応答に出ません。どれかが空の担い手は、自動の割り当ての候補になりません。手動の割り当てには影響しません。

| 項目 | 値 |
|---|---|
| `building_ids` | 担当のビルの業務 ID の一覧。重複と空文字は不可 |
| `work_types` | できる[作業の種類](#作業の項目)の一覧。重複は不可 |
| `work_hours` | 勤務時間。`time_zone`（IANA の時間帯の名前）と `shifts`（時間帯の一覧） |

```json
{"building_ids": ["B1"], "work_types": ["wt-cleaning"],
 "work_hours": {"time_zone": "Asia/Tokyo", "shifts": [
   {"days": ["mon", "tue", "wed", "thu", "fri"], "start": "09:00", "end": "18:00"},
   {"days": ["fri"], "start": "22:00", "end": "06:00"}]}}
```

- `days` は始まる曜日で、`mon`・`tue`・`wed`・`thu`・`fri`・`sat`・`sun` のどれか（1 つ以上、重複は不可）です。
- `start`・`end` は `HH:MM`（`00:00`〜`23:59`）です。`end` が `start` より前なら、翌日の `end` までです。同じ時刻は不可なので、24 時間の勤務は 2 つに分けます。
- 時間帯は重なってもよく、重なりは 1 回だけ数えます。
- 時計が進んで飛ばされた時刻は、切り替わりの瞬間とみなします。時計が戻って 2 回ある時刻は、1 回目とみなします。
- 条件を消すときは、空の一覧（`work_hours` では空の `shifts`）を渡します。一覧と `work_hours` は、丸ごと置き換わります。

### 自動の割り当ての判断

| Method | Path | 内容 |
|---|---|---|
| `GET` | `/auto-decisions` | 自動の割り当ての判断を、記録した順に返す。`task_id` で絞れる。変更と削除の口は無い。 |

| 項目 | 値 |
|---|---|
| `decided_at` | 判断した時刻（時差つき） |
| `actor`・`rule` | 操作者 `policy:auto`（`released` では、進めた人のトークンの `sub`）と、規則の版 `auto-assign/1` |
| `task_id` | 作業の ID。`issue_resolved` では、最後に終わった作業 |
| `result` | `assigned`（割り当て）・`withdrawn`（取り下げ）・`needs_review`（人の確認待ち）・`waiting`（待ち）・`released`（人が確認待ちを進めた）・`issue_resolved`（Issue を自動で完了にした） |
| `reason` | [理由の符号](flows.md#判断の記録)。`assigned`・`released`・`issue_resolved` では null |
| `assignment_id` | 割り当て・取り下げと、`start_timeout_limit`・`work_failed`・`issue_resolved` のもとになった割り当て。ほかは null |
| `issue_id` | `issue_resolved` で完了にした Issue。ほかは null |

### 人の確認待ち

| Method | Path | 内容 |
|---|---|---|
| `GET` | `/auto-reviews` | 人の確認待ちの作業を、発生した順に返す。 |
| `POST` | `/auto-reviews/{task_id}/release` | 種類と場所を決めて進め、自動の割り当てに戻す（[フロー](flows.md#確認待ちを進める)）。`workorder-operator` だけ。続けて方策を動かし、この作業の最後の判断（`assigned`・`waiting` など）を返す。 |

一覧の項目は次のとおりです。受付番号と本文は返しません（`/issues/{issue_id}` で見ます）。

| 項目 | 値 |
|---|---|
| `task_id`・`work_order_id` | 作業と WorkOrder の ID |
| `issue_id` | 起点の問合せの Issue。定期の業務では null |
| `building_id`・`auto_assign` | ビルの業務 ID と、その自動の割り当て。`false` の間は進められない |
| `reason` | [確認待ちの理由の符号](flows.md#判断の記録) |
| `created_at` | 作業が発生した時刻（時差つき） |
| `auto_source` | `inquiry`（問合せ）か `periodic`（定期の業務） |
| `category` | 問合せの種別の表示名。表に無い種別は符号のまま。読めなければ null |
| `work_type` | 今の作業の種類。決まっていなければ null |
| `location`・`location_dt_id` | 場所の表示名（無ければ ID）と、作業の場所の dtId。無ければ null |

進めるときの body は、どちらの項目も省けません。知らない項目があれば 422 になります。

| 項目 | 値 |
|---|---|
| `work_type` | [作業の種類](#作業の項目) |
| `location_dt_id` | 作業のビルか、その中のフロア・スペース・機器の dtId（`/topology/buildings`・`/topology/floors`・`/topology/spaces`・`/topology/devices` の `dt_id`）。null は「場所なし」 |

作業が無ければ 404、確認待ちでないかビルの `auto_assign` が「切」なら 409、別のビルの場所なら 422 で、何も変えません。

### 作業の進みの報告

`POST /my/assignments/{assignment_id}/reports` の body は次のとおりです。知らない項目があれば 422 になります。

| 項目 | 値 |
|---|---|
| `report_id` | 報告する側が決める UUID（小文字）。送り直すときは同じ値を使う |
| `kind` | `started`・`interrupted`・`resumed`・`completed`・`failed` のどれか |
| `occurred_at` | 起きた時刻。RFC 3339 で、時差が要る |
| `reason` | `interrupted` では `waiting_parts`・`waiting_people`・`equipment_fault`・`access_blocked`・`end_of_work_hours`・`other`、`failed` では `location_unknown`・`no_access`・`cannot_repair`・`other` のどれかが要る。ほかの種類には付けられない |

応答は `report_id`・`assignment_id`・`state`（報告した後の状態）・`received_at`（受けた時刻）です。形の誤りは、割り当ての有無や状態によらず 422 です。形が正しければ、上から順に見て最初に当てはまるものを返します。201 のほかは、何も記録しません。

| 条件 | 応答 |
|---|---|
| 自分の割り当てに無い | 404 |
| 代表でない | 403 |
| `report_id` が記録済みで、割り当ても内容も同じ | 200。前と同じ応答を返す。完了や取り下げの後でも同じ |
| `report_id` が記録済みで、割り当てか内容が違う | 409 |
| 取り下げられた、または今の状態からは進めない（[割り当ての状態遷移](flows.md#割り当て)） | 409 |
| `occurred_at` が、同じ作業の直前の報告より前か、受けた時刻より 5 分を超えて先 | 422 |
| ほか | 201。記録する |

内容の時刻は瞬間で比べるので、時差の書き方が違っても同じとみなします。直前の報告には、割り当て直す前の報告も含みます。

## 実施記録の書き出し

| Method | Path | 内容 |
|---|---|---|
| `POST` | `/work-records/exports` | 期間内に発生した作業を、1 作業 1 行のファイルに書き出す（IF-BSSP-035）。`workorder-operator` だけ。 |

```json
{"period": {"from": "2026-12-01T00:00:00+09:00", "to": "2027-01-01T00:00:00+09:00"}, "building_ids": ["B1"]}
```

- `period` は作業が発生した時刻の範囲で、`from` を含み `to` を含みません。どちらも時差が要り、`from` は `to` より前です。
- `building_ids` はビルの業務 ID です。1 つ以上で、重複と空文字は不可です。
- 知らない項目があれば 422 になります。書き出す場所は、要求からは指定できません（[設定](configuration.md#実施記録の書き出し)）。

応答は次のとおりです。

| 項目 | 値 |
|---|---|
| `directory` | `WO_EXPORT_DIR` の下にできたディレクトリの名前。書き出すたびに新しくなる |
| `record_count`・`records_sha256` | `work-records.jsonl` の行数と SHA-256 |
| `unknown_building_count` | 期間内に発生したが、ビルが分からず出せなかった作業の件数（`building_ids` とは関係なく数える） |

| 状態 | 条件 |
|---|---|
| 201 | 書き出した。0 件でも、0 行のファイルと meta ができる |
| 409 | `WO_SYNTHETIC` か `WO_EXPORT_DIR` が未設定か不正。何も書かない |
| 422 | 要求の形が合わない |
| 500 | 記録の保存か、ファイルの書き込みに失敗した。meta は残らず、前の書き出しは変わらない |

行の作り方は[フロー](flows.md#実施記録)にあります。

## Payment

| Method | Path | 内容 |
|---|---|---|
| `POST` | `/payments` | 作成。WorkOrder があることだけを確かめ、完了済みかは見ない。 |
| `GET` | `/payments`、`/payments/{payment_id}` | 一覧・取得。 |
| `PATCH` | `/payments/{payment_id}/mark-paid` | 支払い済みにする。 |

## 予防保全・通知

| Method | Path | 内容 |
|---|---|---|
| `POST` | `/schedules` | スケジュールの作成。 |
| `GET` | `/schedules` | 一覧。 |
| `DELETE` | `/schedules/{schedule_id}` | 削除。 |
| `GET` | `/deliveries` | 通知の配信履歴を古い順に返す。`status` は `pending`・`success`・`error`。送り終えたものは新しい 1000 件を残す。 |

## 運用ダッシュボード

| Method | Path | 内容 |
|---|---|---|
| `GET` | `/dashboard` | 画面。 |
| `GET` | `/ops/flows`、`/ops/flows/{flow_id}` | Issue → Ticket → WorkOrder → Payment の連鎖。`priority_level` は[画面の優先度](flows.md#優先度)。`problem_flags` は `overdue`（期限超過）・`pending_review`（確認待ち）・`approval_wait`（見積の承認待ち）・`report_failed`（完了のメールを送れない）・`unpaid`（未払い）。一覧には、まだ Issue になっていない評価待ちの報告も `pending_reports` で付く。 |
| `GET` | `/ops/flows/{flow_id}/timeline` | 状態遷移の記録。未実装で、空を返す。 |
| `GET` | `/ops/problems` | `problem_flags` のある連鎖だけ。 |
| `GET` | `/ops/work-orders` | WorkOrder 一覧。 |
| `POST` | `/ops/work-orders/{wo_id}/tasks` | 作業を足す。 |
| `GET` | `/ops/tickets/{ticket_id}/estimates` | Ticket の Estimate 一覧。 |
| `POST` | `/ops/actions` | 画面からの操作。下の組み合わせだけを受け付け、ほかは 400。 |

`/ops/actions` の body は `{"targetType", "targetId", "action", "payload"}` です。

| `targetType` | `action` |
|---|---|
| `issue` | `review`（payload は `{"action": "accept"}` など）、`resolve` |
| `report` | `approve`、`evaluate` |
| `estimate` | `approve` |
| `workorder` | `complete-emergency` |
| `ticket` | `raise-priority` |
| `ticket_create`、`estimate_create` | なし（payload に作成の内容） |
