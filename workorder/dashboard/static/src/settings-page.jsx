/* settings-page.jsx — 表示の設定。この端末のブラウザーに残す */

const SETTINGS = [
  ["theme", "テーマ", "画面の明るさ", [["light", "明るい"], ["dark", "暗い"]]],
  ["density", "密度", "一覧の行の高さ", [["comfortable", "ゆったり"], ["compact", "詰める"]]],
  ["sample", "見本データ", "説明用の作り物のフローを一覧に混ぜる。操作はできない", [[false, "出さない"], [true, "出す"]]],
];

function SettingsPage({ settings, onChange }) {
  return (
    <div className="page narrow">
      <window.PageHead title="表示の設定">この端末のブラウザーに保存されます。</window.PageHead>
      <div className="settings">
        {SETTINGS.map(([key, label, hint, options]) => (
          <div key={key} className="setting">
            <div><div>{label}</div><div className="hint">{hint}</div></div>
            <div className="tabs" role="group" aria-label={label}>
              {options.map(([value, text]) => (
                <button key={String(value)} className="tab" aria-pressed={settings[key] === value}
                        onClick={() => onChange(key, value)}>{text}</button>
              ))}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

window.SettingsPage = SettingsPage;
