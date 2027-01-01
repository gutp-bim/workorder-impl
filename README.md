# workorder-impl

建物 FM のワークオーダー管理。機器のイベント・現場の報告・テナントの問合せから、Issue・Ticket・WorkOrder・Payment までをつなぎます。

![運用ダッシュボードの概要: フローの件数、問題の種類ごとの件数、ビル別・起源別の内訳（試験用のデータ）](docs/images/dashboard.png)

```text
Building OS ──問合せ・IoTEvent──▶ workorder（1 コンテナ）──通知──▶ Slack・webhook
                                    ├ 業務の API
                                    ├ 運用ダッシュボード /dashboard
                                    └ SQLite
```

## できること

| 項目 | 内容 |
|---|---|
| 受け付ける | テナントポータルの問合せを Building OS 経由で取り込み、Issue にする。機器のイベントと報告からも作る |
| 進める | Issue の採否、Ticket の作成・修正、見積の承認、WorkOrder、支払いの記録。問合せの重大度は優先度に反映する |
| 情報を足す | Issue にコメントを残す。問合せの本文と連絡先は、保存せずにポータルへ照会して見せる |
| 割り当てる | 担い手（人・ロボット）の登録、手動と自動の割り当て、作業の開始から完了までの報告 |
| 伝える | 完了を申請者にメールで、運用の通知を Slack・webhook で送る |
| 残す | 作業を 1 作業 1 行の実施記録に書き出す |

運用ダッシュボードは、キーボードだけで操作できます。絞り込みと開いている Issue は URL に残り、テーマは明るい・暗いから選べます。

自動の割り当てと Issue の自動の完了は、ビルごとに「入」にするまで動きません。問合せの取り込みは[設定](docs/configuration.md)が要ります。

## 使い方

```bash
export WO_AUTH=off                  # 手元の確認用。認証なしで動かす
docker compose up -d --build --wait
bash demo/e2e_iot_to_payment.sh     # IoTEvent から Payment まで通す（jq が要る）
```

画面は <http://localhost:8000/dashboard>、API の一覧は <http://localhost:8000/docs> です。説明用の見本データは、画面の「表示の設定」で出せます（既定では出ません）。

ほかの人が使える所で動かすときは、`WO_AUTH=off` にせず、Keycloak のログインを設定します（[認証](docs/configuration.md#認証)）。どちらも指定しないと起動しません。

テナントポータルの問合せを取り込むには、Building OS の接続先と `INTAKE_POINTS` を設定します（[設定](docs/configuration.md)）。

## 構成

```text
workorder/
  main.py        起動・周期処理・ルーティング
  state.py       メモリ上の記録と、ビルの構成
  auth.py        トークンの検証とロール
  store.py       SQLite への保存と、取り込みの進み具合
  domain/        記録の型（Pydantic）と通知の種類
  api/           業務の API
  tasks/         問合せの取り込み・自動の割り当て・Report の評価・予防保全・通知
  bos/           Building OS のクライアント（REST・gRPC-web）
  dashboard/     運用ダッシュボードの API と画面
tests/unit/      単体テスト（Building OS はフェイクのサーバー）
tests/e2e/       コンテナに対するテスト
```

- 処理はプロセスの中で直接呼び出します。メッセージバスは使いません。外部のシステムとは Building OS を経由してやり取りします。
- SQLite を使うので、**コンテナは 1 つだけ**動かします。複数台が必要になったら PostgreSQL に替えます。
- 以前は 10 のサービスを NATS でつないでいましたが、1 つのプロセスにまとめました。コードのコメントの `FUN-*`・`IF-*` は、設計の要件の番号です。以前の構成から切り替える手順は[運用メモ](docs/operations.md#起動と停止)にあります。

## ドキュメント

| 文書 | 内容 |
|---|---|
| [docs/api.md](docs/api.md) | HTTP API |
| [docs/flows.md](docs/flows.md) | 業務の流れ・状態遷移・通知 |
| [docs/configuration.md](docs/configuration.md) | 環境変数・問合せの取り込みの設定 |
| [docs/operations.md](docs/operations.md) | 起動・確認・バックアップ・切り分け |

## 開発

```bash
uv sync
WO_AUTH=off uv run uvicorn workorder.main:app --reload    # 記録を残すなら WO_DB_PATH を付ける
uv run ruff check .
uv run pytest                                 # 単体テスト
WO_PORT=18000 bash scripts/e2e_test.sh        # 専用のコンテナで E2E。普段の記録には触らない
```

CI は、ruff・単体テスト・Compose の検査を push と PR で、E2E を手動で動かします。

## 残っている課題

| 項目 | 今の状態 |
|---|---|
| 担い手 | 登録・割り当て・作業の進みの報告は API だけで、画面は無い |
| 自動の割り当て | 確認待ちの作業は、画面で種類と場所を決めて進められる。ビルごとの入・切を変える画面は無く、API だけ |
| 認可 | 読み取り・変更と、担い手が自分の割り当てを見て報告する権限の 3 種だけ。ビルごとの制限や、承認・支払いだけを分ける権限は無い。操作した人は、コメントを書いた人と確認待ちを進めた人のほかは、ログに残すだけ |
| 問合せの完了 | 自動の完了（`auto_complete`）が「入」のビルでは、作業がすべて担い手の報告で終わると Issue も完了になり、申請者にメールが届く。既定は「切」で、担当者が画面で完了にする |
| 運用への通知 | `NOTIFY_ADAPTER=email` はログに書くだけ |
| 通知 | 3 回失敗した通知は `/deliveries` に `error` で残るだけで、送り直す手段は無い |
| ダッシュボード | 状態遷移の記録が無く、いつ誰が進めたかを画面で追えない。画面のファイルはブラウザで変換するので、開くときに外部の CDN に届く必要がある。幅 768px 未満には合わせていない |
| 可観測性 | ログだけ |

## OWL スキーマ対応メモ

`workorder-ontologies` の OWL 定義にあるバグ・タイポを Pydantic 側で正規化しています。

| Pydantic フィールド | OWL プロパティ | 備考 |
|---|---|---|
| `currency` | `gutp:currncy` | OWL タイポを正規化 |
| `task.work_order_id` | `gutp:isServiceTaskOf` | OWL の `isWorkOrderOf` 参照は typo |
| `task_id: str` | `gutp:taskID (xsd:dateTime)` | OWL 型宣言バグ → str |
| `payment.applies_to_work_order_id` | `gutp:appliesTo` | OWL range が rec:Agent はバグ → WorkOrder |
| `report_confidence: int` | `gutp:reportConfidence (xsd:string)` | コメント「確信度」より int が正 |

本来は `workorder-ontologies` 側で直し、契約テストで確かめる項目です。
