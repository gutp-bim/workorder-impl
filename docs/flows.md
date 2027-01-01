# フローと状態遷移

処理はすべて 1 つのプロセスの中で、直接の呼び出しで進みます。記録は SQLite に残り、再起動しても失われません。

## 主な流れ

```text
IoTEvent・Report・問合せ → Issue → Ticket → Estimate の承認 → WorkOrder → Payment
```

1. 起点から Issue ができる。
   - **IoTEvent**（`POST /ingest/iot-event`）：`event_state` が `ACTIVE` のとき。
   - **Report**（`POST /ingest/report`）：確度が 70 以上のとき。低いときは、担当者が承認すると作られる。
   - **問合せ**：テナントポータルの受付を Building OS から読む（[設定](configuration.md)）。
2. 担当者が Ticket を起票し、Estimate を作って承認する。画面では、Issue の詳細の「対応（Ticket）」で行う。自動の割り当てが「入」のビルの問合せでは、この手順を待たずに WorkOrder ができる（[受付からの作業の作成](#受付からの作業の作成)）。
3. 承認すると、作業を 1 件付けた WorkOrder ができ、`wo.assigned` を通知する。
4. 作業がすべて終わると WorkOrder が完了する。Payment を作り、支払い済みにする。

## 問合せの取り込み

1. 受付の Point を gRPC の `WatchLatest` で購読し、新しい受付を知る。
2. 要約を REST で読み、Issue を作る。計測点が指定されていれば、点のある部屋を引く。場所や分類が分からなければ確認待ちにする。
3. 番号が飛んでいたら、期間を指定して読み直す。見つからなければ間隔を空けて繰り返し、8 日であきらめて `intake.gap.abandoned` を通知する。
4. 同じ受付が 2 回届いても、Point と受付番号の組で除く。

### 受付からの作業の作成

`auto_assign` が「入」のビル（[設定](api.md#ビルごとの設定)）では、新しい受付を取り込んだ時点で、Ticket・WorkOrder・作業も 1 件ずつ作ります。Estimate は作らず、`wo.assigned` も通知しません。担い手への割り当ては、保存した後に[別の処理](#自動の割り当て)がします。

- 受付・Issue・Ticket・WorkOrder・作業・`task.created` を 1 つのトランザクションで保存する。途中で落ちると何も残らず、次の取り込みで 1 組だけできる。
- 確認待ち（`PendingReview`）の Issue からも作る。後から作ると、待ち時間が実施記録から抜けるため。ビルの業務 ID が分からない受付からは作らない。
- 場所・ビル・題名は[承認でできる作業](#承認でできる作業)と同じ決まり。Ticket と WorkOrder の題名も、作業と同じにする。`work_type` だけは、種別から[対応表](configuration.md#自動の割り当て)で決める。
- `task.created` の時刻は、問合せの時刻でなく、受付を取り込んだ時刻。
- 入・切は、取り込んだ時点で見る。「入」にする前に取り込んだ受付と、「切」の間に取り込んだ受付には、後からも作らない。取り込みが遅れた古い受付でも、取り込んだときに「入」なら作る。
- この Ticket の Estimate を後で承認しても、承認を記録するだけで、WorkOrder は増やさず、通知もしない。

作業には、自動の割り当ての対象であることの印（`auto_source`）を残します。受付から作った作業は `inquiry` です。`external_ref` つきの `POST /work-orders` でできた作業も、その時点で作業のビルの `auto_assign` が「入」なら `periodic` になります。印は作ったときに決まり、要求では決められず、API の応答には出ません。

## 優先度

Ticket の `priority` は、小さいほど高い優先度です。作るときに省くと、対応する問合せの重大度から決めます。問合せが複数なら最も重いものに合わせ、重大度が分からなければ 50 にします。受付から自動で作る Ticket も同じ決まりです。

| 重大度 | `priority` | 画面 | 画面の範囲 |
|---|---|---|---|
| 3（最も重い） | 10 | P1 | 30 以下 |
| 2、不明 | 50 | P2 | 31〜70 |
| 1 | 90 | P3 | 71 以上 |

画面は、Issue の Ticket のうち最も高い優先度を出し、Ticket が無ければ重大度から同じ決まりで出します。終わっていない P1 は、一覧で最も重い問題と同じ段に並びます。担当者は「優先度を上げる」で 1 段ずつ上げられます（P3 → 50、P2 → 10）。

`priority` は自動の割り当ての順番には使いません（順番は重大度と発生順で決まります）。

## 自動の割り当て

`auto_source` の印があり、ビルの `auto_assign` が「入」で、終わっていない作業を、方策 `policy:auto` が割り当てます（規則 `auto-assign/1`）。「切」の間は、割り当ても取り下げもしません。「切」の間も時間切れの時間は進むので、「入」に戻すとすぐに取り下げることがあります。

受付の取り込み、`POST /work-orders`、担い手の報告、担い手とビルの設定の変更、管理者の取り下げの後と、起動の直後、`AUTO_CHECK_INTERVAL_SEC` ごとに動きます。記録と時刻だけから決めるので、同じ状態では何度動いても結果は変わりません。もとの変更を保存してから動き、方策が失敗しても、取り込みや報告は失敗しません。失敗したら何も残さず、次に動いたときに決め直します。

1. **時間切れ**：割り当ててから、代表の勤務時間の中で `AUTO_START_TIMEOUT_MIN` たっても開始の報告が無ければ取り下げる。続けて `AUTO_MAX_TIMEOUTS` 回に達したら確認待ちにする。開始の報告があれば数え直す。代表の勤務時間を消すと、時間は進まない。
2. **確認待ち**：下の表の理由があれば、割り当てずに人の確認を待つ。一度確認待ちにした作業には、設定を変えても手を出さない。
3. **順番**：重大度 3 の問合せが先で、ほかは発生順（同じなら作業の ID 順）。割り当てられない作業があっても、後の作業に進む。進行中の作業は止めない。
4. **候補**：有効で、そのビルの担当で、その種類の作業ができ、勤務時間の中で、終わっていない割り当て（中断中と、手動のものを含む）を持たない担い手。
5. **選び方**：手が空いてからいちばん長い人から、`headcount` 人（無ければ 1 人）。空いた時刻は、取り下げの時刻か、完了・失敗の報告を受けた時刻。一度も割り当てられていない人を最も長いとみなし、同じなら `worker_id` の順。最初の人を代表にする。時間切れの後は、前の割り当ての人たちを除いて足りれば除く。

管理者が割り当てか取り下げをした作業には、その後、方策は手を出しません。

### 確認待ちを進める

確認待ちの作業は、画面の「人の確認待ち」か `GET /auto-reviews` で見ます。操作のロールの人が作業の種類と場所を決めて進めると、確認待ちが解け、続けて方策が割り当てます。

- 種類は必ず決める。場所は、作業のビルか、その中のフロア・スペース・機器か、「場所なし」。分かるうちで最も細かい場所を選ぶ。
- 進めた後は、受付の内容（要約・種別・場所）を理由に確認待ちへ戻さない。時間切れの回数は数え直す。時間切れが続くか、担い手が失敗を報告すると、もう一度確認待ちになる。
- 進めた人（トークンの `sub`。`WO_AUTH=off` では `unauthenticated`）と時刻を、判断の記録に残す。作業の発生の時刻は変わらない。
- ビルの `auto_assign` が「切」の間は、一覧には出るが進められない。「入」に戻すか、`POST /assignments` で割り当てる。
- 管理者が割り当てか取り下げをした作業は、確認待ちの一覧に出ない。

### 判断の記録

判断を、SQLite の `auto_decisions` に 1 件ずつ残します。割り当て・取り下げの出来事と業務の記録と、同じトランザクションで保存します。`task_events` と同じ追記だけの表で、氏名・受付番号・自由文は入れません。`GET /auto-decisions` で読めます。

| 結果 | 理由 | いつ |
|---|---|---|
| `assigned` | null | 割り当てた |
| `withdrawn` | `start_timeout` | 時間切れで取り下げた |
| `needs_review` | `invalid_data` | 受付の要約を読めない |
| | `unmapped_category` | 作業の種類が決まらない |
| | `unknown_location` | 問合せの場所が分からない。定期の業務では見ない |
| | `start_timeout_limit` | 時間切れが続いた |
| | `work_failed` | 担い手が失敗を報告した |
| `waiting` | `no_qualified_worker` | ビル・種類・有効の条件に合う人がいない |
| | `outside_work_hours` | 勤務時間の中の人がいない |
| | `no_free_worker` | 手の空いた人がいない |
| | `headcount_short` | 手の空いた人が、人数に足りない |
| `released` | null | 人が確認待ちを進めた。`actor` はその人の `sub` |
| `issue_resolved` | null | [Issue を自動で完了にした](#issue-の自動の完了)。`issue_id` に Issue、`task_id` に最後に終わった作業を入れる |

作業ができたときの確認待ちと、待ちの理由は、上から順に見て最初に当てはまるものです。待ちは、すべての割り当てを終えた後の空きで決め、理由が変わったときだけ残します。

## Issue の自動の完了

ビルの `auto_complete` が「入」のとき、Issue につながる作業がすべて担い手の完了の報告で終わると、最後の報告を受けた時点で Issue を完了にし、問合せなら申請者に報告します（連絡文は付けません）。`auto_assign` とは別の設定で、手動で割り当てた作業も数えます。

- つながる作業は、その Issue のすべての Ticket の、すべての WorkOrder の作業。作業がまだ無い Ticket は見ない。
- 終わっていない作業、失敗のままの作業、管理者が閉じた作業が 1 件でもあれば、自動では完了にしない。担当者が完了にする。
- つながる作業か問合せのビルに「切」のものがあれば、完了にしない。
- 既に完了にした Issue と、報告を頼んだことのある Issue には何もしない。報告の設定か受付番号が無ければ、Issue の完了だけを行う。
- 完了の報告を受けたときだけ見る。「切」の間に終わった作業の Issue は、後で「入」にしても完了にならない。
- 担い手の報告・Issue・申請者への報告・判断の記録を、1 つのトランザクションで保存する。報告の送り直しや再起動で、報告は増えない。

## Issue のコメント

担当者は、確認したことや引き継ぎを Issue に書き残せます。追記だけで、修正と削除はできません。申請者へのメールと、担い手の画面の API には出ません。viewer も読めるので、問合せの本文と連絡先は書き写さないでください。

## 申請者への完了の報告

1. 担当者が問合せの Issue を完了にするか、[自動で完了](#issue-の自動の完了)になる。担当者は、連絡文を添えることも、報告せずに完了にすることもできる。
2. 未送信の報告を Issue と一緒に保存し、応答とは別に送る。宛先は送る直前にポータルから取る。
3. ポータルやメールサーバーが止まっていれば、30 秒から 1 時間まで間隔を延ばして 3 日間送り直す。
4. 送り直しても直らないとき（連絡先が無い・アドレスが未確認・宛先の拒否など）と、3 日を過ぎたときは `failed` にし、`inquiry.report.failed` を通知する。画面か `POST /issues/{id}/report` で送り直せる。

送った直後に止まると、同じメールが 2 回届くことがあります（Message-ID は同じ）。メールには受付番号・種別・場所・連絡文を載せ、問合せの本文は載せません。

## Report の評価

受け取った Report は、評価されるまで未評価として残ります。`ESCALATION_THRESHOLD_SEC` を過ぎると `obs.report.escalation` を 1 回だけ通知します。評価済みにすると、その Report から作った Open の Issue は `PendingReview` になります。

## 予防保全

起動の直後と `SCHEDULE_INTERVAL_SEC` ごとに、期限の来たスケジュールを調べます。期限が来ていれば、Issue・Ticket・承認済みの Estimate・WorkOrder を作り、次の期限を `interval_days` 日後にします。

## 緊急の WorkOrder

`POST /work-orders/emergency` は、Ticket と承認を待たずに `InProgress` の WorkOrder を作ります。

緊急の WorkOrder を完了にすると、残っている作業も終わったことになります。

## 承認でできる作業

- **問合せから来たもの**（Ticket の Issue に `inquiry` がある）：題名は種別の表示名から作る。受付番号・氏名・本文と、Issue・Ticket・Estimate の題名や説明は写さない。`building_id` に問合せのビルを、場所がビル・フロア・スペースなら `performed_at`、機器なら `performed_on` に dtId を入れる。複数の問合せで食い違う項目は null にする。
- **それ以外**：題名は Ticket の題名。担い手には見せず、代わりに作業の種類の表示名を見せる。

`work_type`・`headcount`・`planned_minutes` は推測せず、null のままにします。

## 作業の出来事

作業に起きたことを、SQLite の `task_events` に 1 件ずつ残します。業務の記録と同じトランザクションで保存するので、片方だけが残ることはありません。追記だけの表で、更新と削除は SQLite のトリガーが拒みます。氏名・受付番号・題名・本文は入れません。そのまま読む API は無く、[実施記録](#実施記録)にまとめて書き出します。

| 種類（`kind`） | いつ | 中身（`body`） |
|---|---|---|
| `task.created` | 作業ができたとき（手動・緊急・作業の追加・Estimate の承認・予防保全・受付の取り込み） | `origin`・`demand_ref`・`due_at` |
| `task.closed` | 運用者が作業か緊急の WorkOrder を完了にしたとき。まだ終わっていなかった作業ごとに 1 件 | `via`（`complete` か `complete-emergency`） |
| `task.assigned` | 作業を割り当てたとき | `assignment_id`・`headcount`（担い手の数）・`lead_worker_id`・`workers`（担い手ごとの `worker_id` と、そのときの `kind`） |
| `task.withdrawn` | 割り当てを取り下げたとき | `task.assigned` と同じ |
| `task.started`・`task.interrupted`・`task.resumed`・`task.completed`・`task.failed` | 担い手が作業の進みを報告したとき | `report_id`・`assignment_id`・`worker_id`（報告した代表）・`reason`（無ければ null）・`received_at`（受けた時刻） |

`task.closed` は運用者の操作の記録で、担い手の報告による完了ではありません。担い手の報告の `occurred_at` は、受けた時刻でなく、担い手が伝えた起きた時刻です。報告の送り直しは、起動時にこの表から戻した記録で見分けます。

`origin` は、上から順に見て最初に当てはまるものです。

| `origin` | 条件 |
|---|---|
| `periodic` | WorkOrder か Ticket に `external_ref` があるか、予防保全スケジュールから来た |
| `inquiry` | Ticket の Issue に、問合せから来たものがある |
| `fault` | Ticket の Issue に、IoTEvent から来たものがある |
| `manual` | ほか |

`demand_ref` は WorkOrder の `external_ref`、`due_at` は Ticket の期限です（無ければ null。時差の無い期限は UTC とみなす）。この表ができる前の作業には、`task.created` をさかのぼって足しません。

## 実施記録

`POST /work-records/exports` は、作業の出来事を 1 作業 1 行にまとめて書き出します（IF-BSSP-035）。期間内に発生した（`task.created` の時刻）作業を、終わっていないものも含めて、発生の時刻・`record_id` の順に出します。`task.created` の無い、この表ができる前の作業は出ません。担い手の ID・題名・受付番号・自由文は出しません。

| `outcome` | 条件 | `ended_at` |
|---|---|---|
| `closed` | 担い手の完了の報告が無いまま、運用者が閉じた | 閉じた時刻 |
| `completed` | 完了の報告がある | 報告の `occurred_at` |
| `failed` | 最後の割り当てが失敗で終わり、割り当て直していない | 報告の `occurred_at` |
| `open` | ほか | null |

`cancelled` は、取り消しの操作がまだ無いので出ません。

- **作業の項目**：種類・ビル・場所・設備は、書き出すときの値。場所と設備は sbr: の IRI でなければ null。
- **割り当て**：`assigned_at` は最初の割り当て、`performer` は最後の割り当て（`kind` は代表の種類、`headcount` は担い手の数）、`reassigned` は 2 回目以降の割り当ての数。`started_at` は最初の開始の報告。
- **`work_minutes`**：開始・再開から、中断・完了・失敗・取り下げまでの区間の合計（分）。人数は掛けない。時計のずれで終わりが始まりより前になった区間は 0 分。一度も開始していない作業と、`open`・`closed` では null。
- **中断**：再開、次の担い手の開始、失敗、運用者が閉じた時刻のどれかで終わる。取り下げでは終わらない。終わっていなければ `ended_at` は null。
- **`failure_reason`**：`failed` のときだけ入る。割り当て直した後は、途中の失敗を出さない。

## 通知

| 種類 | いつ |
|---|---|
| `wo.assigned` | WorkOrder が Estimate の承認か緊急の発行でできたとき |
| `wo.emergency.completed` | 緊急の WorkOrder が完了したとき |
| `obs.report.escalation` | Report が未評価のまま残ったとき |
| `intake.gap.abandoned` | 問合せの番号が見つからないままになったとき |
| `inquiry.report.failed` | 申請者に完了を報告できなかったとき |

通知は、きっかけになった記録と一緒に未送信として保存し、操作の応答とは別に古い順に送ります。失敗すると 1 秒・2 秒空けて 3 回まで試します。送り終える前に止まった通知は、次の起動で送ります。送った直後に止まると、同じ通知が 2 回届くことがあります。

## 状態遷移

### Issue

| From | Trigger | To |
|---|---|---|
| none | 作成（API・IoTEvent・Report・問合せ・予防保全） | `Open` |
| none | 問合せの場所・分類・要約が分からない | `PendingReview` |
| `Open` | 起点の Report が評価済みになる | `PendingReview` |
| `Open` or `PendingReview` | `PATCH /issues/{id}/review` with `{"action":"accept"}` | `UnderReview` |
| `Open`, `PendingReview`, or `UnderReview` | `PATCH /issues/{id}/review` with `{"action":"reject"}` | `Open` |
| any non-resolved status | `PATCH /issues/{id}/resolve` or [自動の完了](#issue-の自動の完了) | `Resolved` |

`Resolved` の Issue は review できません。

### Estimate

| From | Trigger | To |
|---|---|---|
| none | `POST /estimates` | `Draft` |
| `Draft` | `PATCH /estimates/{id}/approve` | `Approved` |

承認すると、作業を 1 件付けた WorkOrder を 1 件作ります。受付から作った Ticket では作りません。

### WorkOrder

| From | Trigger | To |
|---|---|---|
| none | `POST /work-orders`、Estimate の承認、or 自動の割り当てが「入」のビルの受付 | `Open` |
| none | `POST /work-orders/emergency` | `InProgress` |
| `Open` | 初回 task 完了 | `InProgress` |
| `Open` | 担い手による最初の開始の報告 | `InProgress` |
| `Open` | booking confirm | `InProgress` |
| `Open` or `InProgress` | 全 task 完了 | `Completed` |
| `InProgress` emergency WO | `PATCH /work-orders/{id}/complete-emergency` | `Completed` |

`Completed` の WorkOrder には task を追加できません。担い手の報告で進んだときの `started_at`・`done_at` と作業の `completed_at` には、報告の `occurred_at` を UTC で入れます。`done_at` は、最後に終わった作業の時刻です。

### 割り当て

| From | Trigger | To |
|---|---|---|
| none | `POST /assignments` or [自動の割り当て](#自動の割り当て) | `assigned` |
| `assigned` | `started` の報告 | `in_progress` |
| `in_progress` | `interrupted` の報告 | `interrupted` |
| `interrupted` | `resumed` の報告 | `in_progress` |
| `in_progress` | `completed` の報告 | `completed` |
| `assigned`, `in_progress`, or `interrupted` | `failed` の報告 | `failed` |
| `assigned`, `in_progress`, or `interrupted` | `PATCH /assignments/{id}/withdraw` | `withdrawn` |
| `assigned`（自動で割り当てたもの） | 時間切れ | `withdrawn` |

報告は、代表が `POST /my/assignments/{id}/reports` で送ります。表に無い進み方は 409 で、何も記録しません。

終わっていない割り当て（`assigned`・`in_progress`・`interrupted`）は、1 つの作業に 1 つまでです。それがある作業は、取り下げるまで運用者の操作では完了にできません。割り当てても WorkOrder の状態は変わりません。

- **完了**：作業を完了にする。すべての作業が終わると WorkOrder も完了にする。Issue は、ビルの設定が「入」なら[自動で完了](#issue-の自動の完了)にする。
- **失敗**：作業は終わっていないままにする。運用者が割り当て直せる。WorkOrder の状態は変わらない。

### Booking

| From | Trigger | To |
|---|---|---|
| none | `POST /bookings` | `Tentative` |
| `Tentative` | `PATCH /bookings/{id}/confirm` | `Confirmed` |

同一 WorkOrder の booking は、重複する時間帯を拒否します。

### Payment

| From | Trigger | To |
|---|---|---|
| none | `POST /payments` | `Pending` |
| `Pending` | `PATCH /payments/{id}/mark-paid` | `Paid` |
