# 運用メモ

PoC の実装です。`WO_AUTH=off` で動かすと、ポートに届く人は誰でも記録を読み書きできます。手元の確認だけに使ってください。

## 起動と停止

```bash
docker compose up -d --build --wait
docker compose down          # 記録は残る。-v を付けると記録も消える
```

以前の構成（`nats`・`backend`・`ops-dashboard`）から切り替えるときは、`--remove-orphans` を付けて起動します。記録のボリューム `backend-data` は引き継がれます。

コンテナは 1 つだけ動かします。SQLite のファイルは 1 つのプロセスだけが開け、2 つ目は `database is locked` で起動に失敗します。

## 確認

認証を付けているときは、`/healthz` 以外に `-H "Authorization: Bearer $WO_TOKEN"` を足します。

```bash
curl http://localhost:8000/healthz
curl http://localhost:8000/intake/status    # 問合せの購読と、見つからない番号
curl http://localhost:8000/ops/problems     # 確認待ち・未払い
curl http://localhost:8000/deliveries       # 通知の配信履歴
docker compose logs -f workorder
```

画面は `http://localhost:8000/dashboard` です。

## 担い手の登録と割り当て

`WO_AUTH=off` では利用者が分からないので、`/my` は使えません。

1. Keycloak で、担い手の利用者（ロボットなら service account）に `workorder-worker` のロールを付ける。realm にロールが無ければ、`infra/keycloak/workorder.partial.json` をもう一度取り込む（既にあるものは変わらない）。
2. その利用者の ID（トークンの `sub`）を登録し、返ってきた `worker_id` で作業を割り当てる。

   ```bash
   api() { curl -H "Authorization: Bearer $WO_TOKEN" -H "Content-Type: application/json" "$@"; }
   api http://localhost:8000/workers -d '{"sub":"<sub>","kind":"human"}'
   api http://localhost:8000/assignments -d '{"task_id":"<作業>","worker_ids":["<worker_id>"],"lead_worker_id":"<worker_id>","work_type":"wt-inspection","building_id":"B1"}'
   api -X PATCH http://localhost:8000/assignments/<assignment_id>/withdraw   # 取り下げ
   ```

担い手を止めるときは `PATCH /workers/{worker_id}` で `{"active": false}` にします。持っている割り当ては残るので、取り下げてから別の担い手に割り当て直してください。

## 自動の割り当て

担い手に条件を付けてから、ビルを「入」にします。[規則](flows.md#自動の割り当て)のとおりに、受付と計画の番号つきの WorkOrder からできた作業を割り当てます。

```bash
api -X PATCH http://localhost:8000/building-settings/B1 -d '{"auto_assign":true}'     # 「切」に戻すときは false
api http://localhost:8000/building-settings                                           # 今の設定
api -X PATCH http://localhost:8000/workers/<worker_id> -d '{"building_ids":["B1"],"work_types":["wt-cleaning"],"work_hours":{"time_zone":"Asia/Tokyo","shifts":[{"days":["mon","tue","wed","thu","fri"],"start":"09:00","end":"18:00"}]}}'
```

- 「入」にした後に取り込んだ受付から作業ができる。前に取り込んだ受付には作らないので、今までどおり Ticket を起票する。
- `INTAKE_POINTS` に Point を足して古い受付をまとめて取り込むときは、済んでから「入」にする。先に「入」にすると、古い受付からも作業ができる。
- 「切」に戻しても、できた作業と割り当ては残る。
- 割り当てられない理由は `api "http://localhost:8000/auto-decisions?task_id=<作業>"` で見る。`needs_review` の作業は、画面の「人の確認待ち」で種類と場所を決めて進める。受付番号と本文は、そこから Issue を開いて見る。自動に戻さないときは、`POST /assignments` で割り当てる。
- 人が割り当てか取り下げをした作業は、その後、自動では割り当てない。終わるまで人が面倒を見る。
- `{"auto_complete":true}` にすると、作業がすべて担い手の報告で終わった Issue が[自動で完了](flows.md#issue-の自動の完了)になり、申請者にメールが届く。「入」にする前に終わった作業の Issue は、担当者が完了にする。

## 実施記録の書き出し

`WO_EXPORT_DIR` と `WO_SYNTHETIC` を[設定](configuration.md#実施記録の書き出し)してから、期間とビルを指定します。動かしたまま書き出せます。

```bash
curl -H "Authorization: Bearer $WO_TOKEN" -H "Content-Type: application/json" \
  http://localhost:8000/work-records/exports \
  -d '{"period":{"from":"2026-12-01T00:00:00+09:00","to":"2027-01-01T00:00:00+09:00"},"building_ids":["B1"]}'
docker compose cp workorder:/data/exports/<directory> ./   # directory は応答の値
```

- 書き出すたびに新しいディレクトリができ、`work-records.jsonl`（1 作業 1 行）と `work-records.meta.json` が入る。前のものは上書きしない。古いものは自動では消えないので、要らなくなったら手で消す。
- meta は最後に書く。meta の無いディレクトリは、途中で止まった書き出しなので使わない。
- 応答の `unknown_building_count` が 0 でなければ、ビルの決まっていない作業がある。作業を割り当てるときに `building_id` を決めると、次の書き出しから出る。

## 記録のバックアップ

ファイルは動いているプロセスが占有しているので、止めてからコピーします。

```bash
docker compose stop
docker compose cp workorder:/data ./backup
docker compose start
```

## 切り分け

| 症状 | 見る所 |
|---|---|
| 起動しない | ログの `set WO_AUTH_ISSUER`（認証の設定が無い）、ログの `database is locked`（別のプロセスが使用中）、`INTAKE_POINTS` の書式、ログの `AUTO_… is invalid`（自動の割り当ての設定が不正） |
| 401 になる | ログの `auth: token refused`。`iss` は `WO_AUTH_ISSUER` と一致し、`aud` に `workorder` が要る |
| `/my` が 403 になる | 応答の `detail`。`workorder-worker` のロール、`/workers` の `sub` と `active`、`WO_AUTH=off` でないか |
| 作業の完了が 409 になる | `/assignments?task_id=<作業>`。終わっていない割り当てを先に取り下げる |
| 実施記録の書き出しが 409 になる | 応答の `detail`。`WO_SYNTHETIC`（`true` か `false`）と `WO_EXPORT_DIR`（絶対パス） |
| 実施記録の書き出しが 500 になる | ログの `work records:`。`WO_EXPORT_DIR` の権限と空き容量 |
| 503 `Cannot reach the identity provider` | ログの `auth: reading the keys failed`。コンテナから届く URL を `WO_AUTH_JWKS_URL` に指定する |
| 問合せが Issue にならない | `/intake/status` の `connected` と `missing`。ログの `intake:` |
| 問合せがすべて確認待ちになる | Issue の `inquiry.review_reasons`。場所が原因なら `/topology/spaces` に構成があるか |
| IoTEvent から Issue ができない | `event_state` が `ACTIVE` か |
| 問合せから作業ができない | `/building-settings/<ビル>` の `auto_assign`。「入」にする前に取り込んだ受付には作らない |
| 作業が自動で割り当てられない | `/auto-decisions?task_id=<作業>` の最後の `result` と `reason`。1 件も無ければ、ビルの `auto_assign`、「入」の間にできた作業か、人が割り当てか取り下げをしていないか。ログの `auto-assign failed` |
| 作業が終わっても Issue が完了にならない | ビルの `auto_complete`。同じ Issue に、終わっていない・失敗のままの・管理者が閉じた作業が無いか |
| 確認待ちを進めると 422 になる | 選んだ場所が、作業のビルか、`/topology/floors`・`/topology/spaces`・`/topology/devices` のそのビルの分にあるか |
| 承認しても WorkOrder ができない | ログの `ticket ... not found`。`already has the work order` なら、受付から作った WorkOrder が既にある |
| 本文と連絡先が 502 `portal_refused` | ポータルの `INQUIRY_LOOKUP_CLIENT_IDS` と、`BUILDING_OS_CLIENT_ID` |
| 本文と連絡先が 404 `not_found` | service account に、そのビルを読む権限があるか（ポータルは、権限が無いときも 404 を返す） |
| 申請者にメールが届かない | `/issues/{id}/report` の `status` と `reason`、ログの `report:` |
| Slack・webhook の通知が届かない | `/deliveries` の `status`、`SLACK_WEBHOOK_URL`・`WEBHOOK_URL` |
