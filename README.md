# Campus Chime System

大学施設向けの自動放送システム。Raspberry Pi 3 Model B（Raspberry Pi OS **Lite**）上に常駐し、

- **平日 10:00〜16:00 の毎正時** に NHK 風の時報「ポ・ポ・ポ・ポーン」＋「午前10時をお知らせしたのだ。」
- **12 時** に、大津の**現在の天気と気温**を読み上げ
- その直後に、**「ひとこと」を再生**
- **平日 16:57** に閉館アナウンス＋「蛍の光」（2 秒フェードイン）

を無人で自動再生します。読み上げはすべて VOICEVOX・ずんだもんの声です。学園祭や年末年始などの**休館日**は設定に書いておくと鳴らさず、行事や点検で**今日だけ止めたい**ときはコマンド 1 つで止められます（祝日は自動では休みません）。

```
09:59:57  ポ、ポ、ポ、    ← 短音 3 回（440Hz）
10:00:00              ポーン ← 長音（880Hz）が正時ちょうど
10:00:01  「午前10時をお知らせしたのだ。」
10:00:04  「今日やることを、三つだけ決めてみるのだ。」   ← 12 時以外は天気なし
   :
12:00:01  「正午をお知らせしたのだ。」
12:00:04  「今の大津の天気はくもりなのだ。」「気温は28度なのだ。」
12:00:10  「お昼の時間なのだ。しっかり食べて、午後にそなえるのだ。」
   :
16:57:00  「午後五時をお知らせするのだ。とっとと帰るのだ」→「蛍の光」♪
```

---

## 1. 目的

- 職員による**手動放送を不要**にする
- 無人・無操作で、**毎日確実に定刻放送が行われる状態**を維持する
- 時報で校内の時間感覚をそろえ、閉館時刻の接近を知らせる

## 2. これまでの経緯

| 版 | 時期 | 内容 |
|---|---|---|
| v1.x | 2025/11 | 初版。天気ボット `weather.py` とデスクトップ環境が同居する Pi に相乗り。音飛び・パス不一致・`pkill` 依存などの問題があった |
| v2.0.0 | 2026/08 | OS を Lite に入れ替えて**チャイム専用機化**する方針を策定（設計のみ） |
| v3.0.0 | 2026/08 | **時報機能・おまけ機能を追加**し、v2.0.0 の専用機化と同時に実装 |
| v4.0.0 | 2026/09 | 読み上げを**ずんだもんの声と「なのだ」調に統一**（全文言を事前生成して同梱）。天気予報を**現在の天気と気温**にし、大津・京都の 2 地点を 2 時間おきに流す。詳細は [CHANGELOG.md](CHANGELOG.md) |
| v5.0.0 | 2026/09 | 作り置きに無い文言を実行時に合成していた**Open JTalk のフォールバックをコードごと削除**し、**VOICEVOX:ずんだもんの作り置き音声のみ**にした（フォールバックがあると、壊れていても「それらしく」鳴ってしまうため）。作り置きに無い文言は**その 1 文だけ無音**になる（放送本体は止まらない）。詳細は [CHANGELOG.md](CHANGELOG.md) |
| v5.1.0 | 2026/09 | 天気予報を**12 時の 1 回だけ**にした（それまでは 2 時間おき）。あわせてレビューで見つけた不具合（予備のひとことが無音になる、`--prune` がひとことの音声を消す）を直した。詳細は [CHANGELOG.md](CHANGELOG.md) |
| v5.2.0 | 2026/09 | 天気予報を**大津だけ**にした（それまでは大津・京都の 2 地点）。詳細は [CHANGELOG.md](CHANGELOG.md) |
| v5.3.0 | 2026/09 | **事故の芽の修正**（通信の途中切断や設定の書き間違いでも時報音は鳴る、UTF-8 以外で保存した `config.json` の原因が日本語で分かり、BOM 付き UTF-8 も読める、`journalctl -p err` が効く ほか）。詳細は [CHANGELOG.md](CHANGELOG.md) |
| v6.0.0 | 2026/10 | 整理（設定キーの削除）。使えない気象庁の天気取得と、旧い「天気かひとことを抽選する」方式（`extra_segment.mode="choice"`）を削除し、時報のあとは「（12 時だけ）天気 → ひとこと」の 1 経路にした。`config.json` に残った廃止キーは警告して無視する（放送は止まらない）。読み上げ文言と作り置き音声は変わらない。詳細は [CHANGELOG.md](CHANGELOG.md) |
| v6.1.0 | 2026/10 | 道具（点検・状態表示・更新）。`--check`（設置状態の点検）・`--status`（いまの状態と直近の放送）・`--wait-idle`・`bash scripts/update.sh`（更新を 1 行で）を追加。設定の書き間違いを候補つきで知らせ、そのままでは動かせない値だけを既定値に置き換える。放送ごとの結果を `cache/history.jsonl` に残す。放送の時刻と内容、読み上げ文言と作り置き音声は変わらない。詳細は [CHANGELOG.md](CHANGELOG.md) |
| v6.2.0 | 2026/10 | 新機能（休館日・一時休止・音量）。休館日を `schedule.closures` に書ける（祝日も開館するため、祝日は自動では休まない）。`--pause-today` / `--pause-until` / `--pause-off` で放送を一時的に止める（再起動は不要）。種類ごとの音量（`audio.volume`）。`systemctl stop` / `restart` で再生がすぐ止まる。あわせて、**安全面の点検と強化**を追加した（`sudo bash scripts/security_check.sh` は読むだけで現状を点検し、`sudo bash scripts/harden.sh` は手順ごとに選んで強化する。元に戻す仕組みを付けてあるが、本物の Pi ではまだ動かしておらず、限界もある。運用の手引きは [docs/SECURITY.md](docs/SECURITY.md)）。既定の設定では放送の時刻と内容、読み上げ文言と作り置き音声は変わらない。詳細は [CHANGELOG.md](CHANGELOG.md) |
| **v6.2.1** | **2026/12** | **不具合の修正**。時計が飛んでも違う時刻に鳴らさない（予定の時刻から 210 秒を超えて過ぎた回は「見送り」にし、時計が戻ったら予定を選び直す）。再生できない音源は飛ばして残りを鳴らし、壊れた時報音は作り直す。CI のテストの実行環境を固定し、手順書の誤り（OS の版・git の導入順・音の出力先・時報の時間帯の例・休館日の確かめ方）を直した。時計が合っていて音源が壊れていなければ、放送の時刻と内容は変わらず、読み上げ文言と作り置き音声も変わらない。詳細は [CHANGELOG.md](CHANGELOG.md) |

v1.x で起きていた問題と、v3.0.0 での解決は次のとおりです。

| v1.x の問題 | v3.0.0 での対応 |
|---|---|
| 音飛び・カクつき | mixer を `buffer=4096` などのパラメータ明示で初期化。再生後に `mixer.quit()` |
| デスクトップ常駐によるメモリ圧迫 | OS を **Lite** にして GUI を撤去 |
| `weather.py` を `pkill` で殺す設計 | 競合プロセスごと廃止。`pkill` 処理を削除（天気予報は**外部 API から取得する新機能**として復活） |
| ドキュメントと systemd のパス不一致 | 設置パスを `/home/pi/campus-chime` に統一。`scripts/setup.sh` が不一致を検出して警告 |
| 実装とコメントの時刻表記のずれ | 時刻はすべて設定ファイル由来に。ハードコードされた時刻表記を撤廃 |

## 3. できること

| 機能 | 内容 |
|---|---|
| 時報 | 平日 10:00〜16:00 の毎正時。短音 3 回のあと、**正時ちょうど**に長音が鳴る |
| 時刻の読み上げ | 「午前10時をお知らせしたのだ。」（12:00 は「正午をお知らせしたのだ。」） |
| 天気予報 | 12 時に大津の**現在の**天気と気温。閉館放送には付かない |
| おまけ | 時報のあとに「ひとこと」を再生（天気の有無に関わらず毎回） |
| 閉館放送 | 平日 16:57 にアナウンス → 「蛍の光」（2 秒フェードイン） |
| 平日限定稼働 | 土日は再生しない。**祝日は自動では休まない**（祝日も開館するため。休む祝日は下の「休館日」に書く） |
| 休館日 | 設定の `schedule.closures` に書いた日（1 日ずつ、または期間）は、時報も閉館放送も鳴らさない。学園祭や年末年始など、その年だけの休みに使う。書き方の正しくない項目は、その項目だけ無視して鳴らす（`--check` が警告する） |
| 今日だけ止める | `--pause-today`（今日だけ）・`--pause-until 日付`（その日まで。今日から最長 31 日）で、時報と閉館放送を止める。**常駐中のサービスにそのまま効く**（再起動は要らない）。`--pause-off` で戻し、期限が来れば自然に戻る。記録が壊れていても、鳴らす側に倒す |
| 音量 | `audio.volume` で、時報音・読み上げ・蛍の光の音量を別々に絞れる（0.0〜1.0）。**ALSA（OS）の音量は高めに固定し、アプリ側で絞る** |
| 停止への即応 | `systemctl stop` / `restart` で、再生中の音も 1 秒ほどで止まる（フェードアウト）。1 つの音源が鳴り終わらなくても、上限の秒数（WAV は音の長さ ＋ 10 秒、MP3 などは `audio.max_segment_seconds`）で打ち切る（打ち切った回は、残りを鳴らさずに終わる） |
| 二重再生防止 | 同一日・同一イベントは 1 回だけ。**再起動しても状態を保持** |
| 取りこぼし防止 | 起動が数十秒遅れた場合は追いかけ再生（既定 120 秒以内） |
| 時計が飛んだとき | 再生の直前に、予定の時刻から 210 秒（追いかけ再生の猶予 120 秒 ＋ 90 秒）を超えて過ぎていたら鳴らさない（履歴は「見送り」）。待っているあいだに時計が戻ったら、予定を選び直す。残る限界は [docs/KNOWLEDGE_BASE.md](docs/KNOWLEDGE_BASE.md) 4-5 |
| 壊れた音源 | 再生できない音源は飛ばして、残りを鳴らす。時報音のファイルが壊れていたら作り直す |
| 自動復旧 | systemd により電源投入後に自動起動、異常終了時も再起動 |
| 点検・状態の確認 | `--check` で設置状態（設定・作り置きの声・音源・書き込み先）を、`--status` でいまの状態（版・時刻の同期・サービス・放送の休止・直近の放送・次の予定・近い休館日）を確認。どちらも鳴らさず、何も書かない |
| 放送の履歴 | 放送ごとの結果（成功・一部のみ・失敗・エラー・止めていた・見送り・中断）と、無音だった文言・音源ファイルが無くて鳴らせなかった部品を `cache/history.jsonl` に残す（`--status` で直近 8 件）。書けなくても放送は止めない |
| 更新 | `bash scripts/update.sh` が、取り込み・放送中の待機・再起動・結果の表示までを行う |
| 安全面の点検と強化 | `sudo bash scripts/security_check.sh` が、Pi のアドレスが学外から届きうるものか・SSH・sudo・防火壁・OS とカーネルの更新・時刻の同期などを、読むだけで点検する（`sudo` を付けないと、root が要る項目は調べられず「不明」になり、点検は完全ではないと表示する）。`sudo bash scripts/harden.sh 手順名` が、直し方を手順ごとに行う（変える前に条件を確かめ、変えたあとに確かめ、確かめられなければ自分で戻す。`--rollback` で戻せる。SSH と防火壁は、確定しなければ自動で元に戻る。ただし、本物の Pi ではまだ一度も動かしておらず、強制終了や電源断などでは戻らない場合がある。締め出されたときの戻し方は [docs/SECURITY.md](docs/SECURITY.md) 7 節。**最初は `--dry-run` で内容を見て、1 手順ずつ行う**）。読み方と進め方は [docs/SECURITY.md](docs/SECURITY.md) |
| オフライン動作 | 天気取得に失敗しても時報・ひとこと・蛍の光は必ず鳴る（天気だけ黙って飛ばす） |
| 声の統一 | 読み上げる文言をすべて事前生成して同梱（138 件）。**Pi 上で音声合成は発生しない** |
| 環境自動判定 | WSL 等の開発環境では音を出さない Mock モード |
| 設定ファイル | 時刻・曜日・読み上げ文言・地域などを `config.json` で変更（コード改変不要） |

**対象外:** 祝日の自動判定（休む日は `schedule.closures` に書く）、音量の遠隔調整（設定は現地の `config.json` で行う）、Web UI

## 4. ディレクトリ構成

```
/home/pi/campus-chime/
├── README.md                  # 本ファイル
├── CHANGELOG.md               # 変更履歴
├── campus_chime.py            # [Main] エントリポイント（CLI）
├── campus_chime.service       # [Config] systemd ユニット定義
├── config.example.json        # [Config] 設定の雛形（全項目入り）
├── config.json                # [Config] 現地設定（Git 管理外・任意）
├── requirements.txt           # [Dep] 依存ライブラリ
├── chime/                     # [Lib] アプリケーション本体
│   ├── app.py                 #   常駐ループ・各サービスの組み立て
│   ├── audio.py               #   再生（pygame / 外部コマンド / mock。音量・停止要求・打ち切り）
│   ├── buildinfo.py           #   版とコミットの表示（--version）
│   ├── check.py               #   設置状態の点検（--check）
│   ├── cli.py                 #   コマンドライン処理（休止の操作 --pause-* を含む）
│   ├── closures.py            #   休館日の暦（schedule.closures）
│   ├── config.py              #   設定の既定値と読み込み
│   ├── configcheck.py         #   設定の検査（書き間違いの発見・危ない値の置き換え）
│   ├── env.py                 #   実行環境の判定
│   ├── history.py             #   放送の履歴（cache/history.jsonl）
│   ├── jsonfile.py            #   JSON の読み書き（読めないときは日本語の案内）
│   ├── logsetup.py            #   ログの設定（journal に重大度を伝える）
│   ├── pause.py               #   「今日だけ止める」の記録（cache/pause.json）
│   ├── phrases.py             #   読み上げうる全文言の列挙（作り置きの対象）
│   ├── quotes.py              #   「ひとこと」の選択
│   ├── scheduler.py           #   次のイベントの算出（休館日を除く）と待機
│   ├── sequence.py            #   再生シーケンスの組み立て
│   ├── state.py               #   再生状態の永続化
│   ├── status.py              #   いまの状態の表示と放送中の待機（--status / --wait-idle）
│   ├── timesignal.py          #   時報音の合成・読み上げ文言
│   ├── tts.py                 #   音声合成（2 エンジン＋キャッシュ）
│   └── weather.py             #   天気予報の取得
├── assets/                    # [Res] 音声リソース
│   ├── announce.wav           #   閉館アナウンス（VOICEVOX:ずんだもん）
│   ├── hotaru.mp3             #   蛍の光（Auld Lang Syne / Public Domain）
│   ├── quotes.json            #   「ひとこと」定義
│   ├── voice/                 #   事前生成した音声
│   └── generated/             #   自動生成される時報音（Git 管理外）
├── cache/                     # [Run] 状態・放送の履歴・休止の記録・音声キャッシュ・サービスに反映した版の記録（Git 管理外）
├── scripts/
│   ├── setup.sh               #   導入スクリプト（冪等）
│   ├── update.sh              #   更新スクリプト（取り込み・放送中の待機・再起動・結果の表示）
│   ├── security_check.sh      #   セキュリティの点検（読むだけ。何も変えない）
│   ├── harden.sh              #   セキュリティの強化（段階ごとに選んで実行。元に戻す仕組みつき）
│   ├── generate_voicevox.py   #   VOICEVOX で定型文を事前生成
│   ├── dump_example_config.py #   config.example.json の再生成
│   └── tag_releases.py        #   版のタグ付け（GitHub Actions が実行）
├── tests/                     # ユニットテスト（外部依存なし）
└── docs/
    ├── REQUIREMENTS.md        # 要件定義書（何を・なぜ作るか）
    ├── SPECIFICATION.md       # 仕様書（どう実装するか）
    ├── SETUP.md               # 再構築手順書（OS 書き込みから）
    ├── KNOWLEDGE_BASE.md      # 運用ナレッジ・トラブル対応
    ├── SECURITY.md            # セキュリティの手引き（点検と強化の進め方・脆弱性の報告の窓口）
    ├── SECURITY_REVIEW.md     # セキュリティレビューの記録
    └── DEVELOPMENT_LOG.md     # 開発履歴
```

> **重要:** 設置パスは `/home/pi/campus-chime` に統一しています。systemd ユニットがこのパスを前提としているため、別の場所に clone する場合はユニットファイルの `WorkingDirectory` と `ExecStart` も書き換えてください。

## 5. 動作環境

| 項目 | 内容 |
|---|---|
| ハードウェア | Raspberry Pi 3 Model B（RAM 1GB / Wi-Fi は 2.4GHz 帯のみ） |
| OS | Raspberry Pi OS **Lite 32bit**（Bookworm 系）/ Headless。いまの標準は Trixie なので、書き込むときに Bookworm 版を選ぶ（[docs/SETUP.md](docs/SETUP.md) 1 章） |
| 言語 | Python 3.9 以上（Bookworm 標準は 3.11） |
| 音声出力 | 3.5mm ジャック または USB スピーカー |
| 音声合成 | VOICEVOX:ずんだもんの作り置き音声（`assets/voice/`）。Pi 上では実行時合成なし |
| 実行ユーザー | `pi` |

## 6. セットアップ

OS の書き込みからの全手順は **[docs/SETUP.md](docs/SETUP.md)** を参照してください。以下は要約です。

```bash
# 1. 取得（パスを変更しないこと。Lite には git が無いことがあるので、先に入れる）
sudo apt update && sudo apt install -y git
sudo mkdir -p /home/pi && sudo chown pi:pi /home/pi
git clone https://github.com/hiroyuki-rdx/chime-5pm.git /home/pi/campus-chime
cd /home/pi/campus-chime

# 2. 導入（依存パッケージ → 音源生成 → サービス登録まで自動）
bash scripts/setup.sh

# 3. 音が出るか確認
python3 campus_chime.py --test-hourly   # 時報
python3 campus_chime.py --test          # 閉館放送

# 4. 設置状態の点検（鳴らさず、何も書かない）
python3 campus_chime.py --check
```

`scripts/setup.sh` は何度実行しても安全です（`config.json` は上書きしません）。途中で `--check` を実行し、NG があれば直し方を表示します（`config.json` を読めないときだけは、サービスを再起動せず（`--no-service` を付けても付けなくても）、「導入は途中です」と表示して終了コード 1 で終わります。直してから、もう一度実行してください）。

### 導入のあと: 安全にする

導入が終わったら、安全面を点検します。読むだけで、何も変えません。`sudo` を付けて実行します（付けないと、root が要る項目は調べられず「不明」と出て、点検の終わりに「点検は完全ではありません」と表示します。「不明」が残っているうちは、安全と確かめられたことにはなりません）。

```bash
sudo bash scripts/security_check.sh
```

Pi が大学のグローバルアドレスを持っていて、学外から届くかもしれないこと、SSH がパスワードで入れること、`sudo` にパスワードが要らないこと、防火壁が無いことなどを、直し方（`scripts/harden.sh` の手順）つきで表示します。直し方は `sudo bash scripts/harden.sh ssh` のように、手順を選んで実行します。SSH と防火壁は、新しい端末で入り直せることを確かめて `--confirm` するまで、10 分で自動で元に戻る仕組みです（`sudo` の手順は、パスワードの確認が終わらなければ 5 分で戻ります）。ただし、`harden.sh` は本物の Pi ではまだ一度も動かしておらず、強制終了や電源断などでは戻らない場合があります。**始める前に [docs/SECURITY.md](docs/SECURITY.md) の 3 節の「始める前に」を読み、`--dry-run` で内容を見て、HDMI ディスプレイとキーボードをつなげる用意をして、1 手順ずつ行ってください。進める順、手順ごとの影響、元に戻し方、毎月の点検、GitHub 側の守りは [docs/SECURITY.md](docs/SECURITY.md) にあります。**あわせて、更新のたびに最新の `main` をそのまま実行する構成なので、`main` へのマージの前に Pull Request を必ず読んでください（[docs/SECURITY.md](docs/SECURITY.md) の 8 節）。

## 7. 使い方

```bash
python3 campus_chime.py                    # 常駐（systemd が実行する形）
python3 campus_chime.py --schedule         # 次回以降の予定を表示（次の 10 件。--schedule 100 のように増やせる）
python3 campus_chime.py --test-hourly      # いまの時刻の時報を即再生
python3 campus_chime.py --test-hourly 12   # 12 時の時報を即再生
python3 campus_chime.py --test             # 閉館放送を即再生
python3 campus_chime.py --test-all         # 時報 → 閉館放送を続けて再生
python3 campus_chime.py --weather          # 天気予報の読み上げ文を確認
python3 campus_chime.py --say "正午をお知らせしたのだ。"   # 任意の文言を読み上げ（作り置きのある文言だけ鳴る）
python3 campus_chime.py --generate-assets  # 時報音の生成と、時刻アナウンスの音声の確認
python3 campus_chime.py --print-config     # 読み込んだ設定を、書かれたとおりに表示（廃止したキーは読み込むときに捨てるので表示されない）
python3 campus_chime.py --dry-run --test   # 音を出さず内容だけ確認
python3 campus_chime.py --check            # 設置状態の点検（設定・作り置きの声・音源・書き込み先。NG があれば終了コード 1）
python3 campus_chime.py --status           # いまの状態（版・時刻の同期・サービス・放送の休止・直近の放送・次の予定・近い休館日。気になる点があれば終了コード 1）
python3 campus_chime.py --wait-idle        # 放送の時間帯なら、終わるまで待つ（最大 360 秒。更新の前に使う。待ちきれなければ終了コード 1）
python3 campus_chime.py --pause-today      # 今日の時報と閉館放送を止める（常駐中のサービスにそのまま効く）
python3 campus_chime.py --pause-until 2026-11-05   # その日（含む）まで止める（今日から最長 31 日）
python3 campus_chime.py --pause-today --reason 点検   # 理由を添えて止める（--status に出る）
python3 campus_chime.py --pause-off        # 止めている放送を再開する
python3 campus_chime.py --version          # 版とコミット（例: campus-chime 6.1.0 (a1b2c3d)）
```

`--check` と `--status` は、鳴らさず、何も書きません。`--check` は NG の行ごとに「直し方」を出し、設定ファイルを読めないときは原因を日本語で表示して終了コード 2 になります。読み方は [docs/KNOWLEDGE_BASE.md](docs/KNOWLEDGE_BASE.md) 3-6 を参照してください。共通のオプションは `--config PATH`（設定ファイルを指定）・`--backend {auto,pygame,command,mock}`（再生方法を強制）・`--log-level LEVEL`・`--dry-run` です。

**放送を止める（`--pause-today` / `--pause-until` / `--pause-off`）。** 行事や点検の日に、サービスを止めずに時報と閉館放送だけを止めます。**サービスの利用者（`pi`）で、`sudo` を付けずに**実行します（root では、`cache/` が root の持ち物になってサービスが記録を書けなくなるため、断ります）。実行すると、何を止めて（時報と閉館放送の回数）、いつ再開するかを表示します。常駐中のサービスは、記録の書き換えを見て予定を選び直すので、**再起動は要りません**（書き換えに気づくまで最大 30 秒ほど。`schedule.max_sleep_seconds`）。止められるのは、今日を含めて最長 31 日までです。それより長い休みは、設定の `schedule.closures` に休館日として書きます（[docs/SETUP.md](docs/SETUP.md) 7 章）。期限（終了日）を過ぎれば自然に戻り、`--pause-off` で早く戻すこともできます。`--schedule` と `--status` は、止めているあいだ「止めています: 10/14〜10/15（点検）」のように表示します。止めた回は鳴らさず、再生済みの記録も付けないので、止めた直後に `--pause-off` で戻せば、追いかけて鳴る回があります。開始から 90 秒未満の回は確実に鳴り、開始から 90 秒以上たった回は、120 秒を過ぎるまでにサービスが気づくのが間に合えば鳴ります（サービスが解除に気づくまで最大 30 秒かかるため。`--pause-off` は、確実な回と「間に合えば」の回を分けて表示します）。履歴に「止めていた」と残るのは、**準備に入っていた回**（再生開始の 45 秒前から。`schedule.prepare_lead_seconds`）を止めたときだけです。先に止めた日の回は、履歴にも、その回のログにも残りません（サービスのログに出るのは、記録の書き換えに気づいたときの「休止の記録が変わりました」と、起動時の「休止の記録があります」だけです。止めているあいだは、`--status` の「放送の休止」で分かります）。記録が壊れている・読めないときは、止めていないものとして**鳴らします**（`--status` の「放送の休止」と `--check` が知らせます。`--pause-off` で消せます。`cache/pause.json` がフォルダになっているときだけは、`--pause-off` でも消せないので、手で移すか消します）。記録を書けない・消せないとき（`cache/` が root の持ち物になっているなど）は、終了コード 1 で終わり、`--check` の「書き込み」で直し方を確かめるよう案内します。

WSL 等の開発環境では、音を出さない mock バックエンドが自動選択されます（ログは流れますが音は鳴りません）。実際に鳴らして確かめたい場合は `--backend pygame` を明示してください。詳しくは [SETUP.md](docs/SETUP.md) の「10-6. WSL2 で試すと音が鳴らない」を参照してください。

```bash
python3 campus_chime.py --test-hourly 16 --backend pygame
```

ログの確認:

```bash
journalctl -u campus_chime.service -f
```

## 8. 設定変更

時刻・曜日・読み上げ文言・天気の地域などは `config.json` で変更できます（**コードの書き換えは不要**）。

`config.json` には変えたい項目だけを書いてください。`config.example.json` を丸ごと写さないでください。書き方の例は [docs/SETUP.md](docs/SETUP.md) 7 章を参照してください。

```bash
nano config.json
python3 campus_chime.py --check             # 書き間違いの点検（知らないキー・範囲外の値・綴りの違い。鳴らさない）
sudo systemctl restart campus_chime.service
```

`--check` が `NG` とした値（サービスが動けない値）は、サービスが起動時にその項目だけ既定値に置き換えて動かします。`警告`（鳴らない時刻・曜日の書き間違いなど、動きはするが意図と違うもの）は置き換えず、書いたとおりに動くので、「直し方」を見て自分で直してください（[docs/KNOWLEDGE_BASE.md](docs/KNOWLEDGE_BASE.md) 3-6）。

よく使う項目:

| やりたいこと | 変更する項目 |
|---|---|
| 時報の時間帯を変える | `schedule.hourly.start_hour` / `end_hour`。時刻の読み上げの作り置きは 10〜16 時の分だけ。外へ広げるなら、PC で音声を作り直す（しないと広げた時刻の読み上げが無音になる。[docs/SETUP.md](docs/SETUP.md) 7・8 章） |
| 特定の時刻だけ止める | `schedule.hourly.skip_hours`（例: `[12]`）。12 時を止めると天気予報も流れなくなる（天気は 12 時だけのため） |
| 閉館放送の時刻を変える | `schedule.closing.hour` / `minute`。読み上げは録音（`assets/announce.wav`。「午後五時…」）なので、言葉も時刻に合わせるなら差し替えが要る（[docs/SETUP.md](docs/SETUP.md) 7 章） |
| 土曜も鳴らす | `schedule.*.weekdays` に `5` を追加（月=0〜日=6） |
| 休館日にする（学園祭・年末年始など） | `schedule.closures.dates`（1 日ずつ）/ `ranges`（期間）。書いた日は時報も閉館放送も鳴らさない。**祝日は自動では休まない**ので、休む祝日は書く（例は [docs/SETUP.md](docs/SETUP.md) 7 章）。反映には再起動が要る |
| 今日だけ・数日だけ止める | 設定は要らない。`--pause-today` / `--pause-until 日付`（今日から最長 31 日）。再起動も要らない（7 章） |
| 音量を絞る | `audio.volume.time_signal`（時報音）/ `voice`（読み上げ）/ `music`（蛍の光）を 0.0〜1.0 で。**ALSA の音量は高めに固定し、ここで絞る**（[docs/SETUP.md](docs/SETUP.md) 4-2・7 章）。外部コマンド（`command`）で再生する方式では、アプリは音量を変えられません |
| 読み上げ文言を変える | `time_signal.announce_template`。変えたら音声の作り直しが要る（しないと時刻アナウンスが無音になる） |
| 天気予報の時刻・地域を変える | `extra_segment.weather_hours`（時刻。音声の作り直しは不要）/ `weather.open_meteo.locations`（地域。既定は大津の 1 か所。足したら音声の作り置きを作り直す。配列は丸ごと置き換わるので大津も書く。[docs/SETUP.md](docs/SETUP.md) 7・8 章） |
| 更新を取り込む | `bash scripts/update.sh`（下の 9 章、[docs/SETUP.md](docs/SETUP.md) 9 章）。**読み上げる文言を変えた場合は、Pi に配る前に PC 側で音声を作り直す**必要がある |
| 読み上げる項目を変える | `weather.sentence_*`（空文字列にするとその文を読まない）。今日の最高気温や降水確率も読めるが、有効にするには音声の作り直しが要る（既定では作り置きしていない） |
| おまけを止める | `extra_segment.enabled` を `false` |

全項目の説明は [docs/SPECIFICATION.md](docs/SPECIFICATION.md) にあります。「ひとこと」の追加・削除は `assets/quotes.json` を編集してください。追加・変更したひとことは作り置きが無く無音になるため、PC 側で音声を作り直してください（9 章「読み上げる言葉を変えたとき」）。反映には再起動が要ります（削除だけなら作り直しは不要です）。

## 9. 更新のしかた

Raspberry Pi にログインして、次の 2 つを実行します（`pi` ユーザーで。`sudo` は付けません）。

```bash
cd /home/pi/campus-chime
```

```bash
bash scripts/update.sh
```

`scripts/update.sh` は、次を順に行います。何度実行しても安全で、`config.json` は上書きしません。

1. いまの版の表示と、手元の変更（Git 管理下のファイルの書き換え）の確認
2. `git pull --ff-only` で最新版を取り込む
3. 放送の時間帯なら、終わるまで待つ（`--wait-idle`。最大 360 秒）
4. `scripts/setup.sh --no-apt`（時報音の生成・設置状態の点検・サービスの再起動）
5. 新しい版と、いまの状態（`--status`）の表示

次のときは、**何も変えずに**理由を表示して止まります: root で実行した / Git 管理下のファイルを手元で書き換えている（ファイルごとに `git restore --source=HEAD --staged --worktree -- <ファイル>` が案内されます） / `git` が状態を読めない / ブランチではなく特定のコミットを見ている / `git pull` できない（ネットワークの断・履歴の食い違いのほか、権限・ディスクの問題・手元の Git 管理外のファイルの衝突。原因ごとの案内は次の段落。権限とディスクの問題のときは、取り込みが途中まで進んでいることがあります）。

`git pull` が止まる原因は、`git` の表示から見分けて案内します。ネットワークや履歴の食い違い（既定の案内）のほか、権限（`Permission denied` など。以前に `sudo` で `git` を実行して、リポジトリの中に root のファイルが残っているときです。表示される `sudo chown -R pi:pi /home/pi/campus-chime` で持ち主を直します）、ディスクの問題（`No space left on device`・`Read-only file system`・`Input/output error`・`Disk quota exceeded`。リポジトリのある SD カードがいっぱいか、エラーのあとで読み取り専用に切り替わっているときです。権限の語句と一緒に出ても、ディスクの問題として案内します。表示される `df -h`（空き容量）と `dmesg | tail -n 30`（ディスクのエラー）で確かめます。読み取り専用は再起動で戻ることがありますが、くり返すときは SD カードの交換を考えてください）、手元の Git 管理外のファイルが新しい版のファイルと同じ名前で上書きされてしまうとき（`would be overwritten`。そのファイルを移すか消します）を見分けます。権限とディスクの問題のときは、取り込みが途中まで進んでいることがあるので、直したあとの次の実行で「手元の変更」として案内が出たら、その表示に従ってください。

取り込んだあとで止まることもあります: 放送の時間帯が 360 秒待っても終わらない / `config.json` を読めない / `setup.sh` が失敗した。このときコードは新しい版ですが、サービスはまだ再起動されておらず、古い版のまま動き続けます（`setup.sh` が失敗したときは、再起動の前に止まったことが多いです）。原因を直して、**もう一度 `bash scripts/update.sh` を実行**してください。すでに最新版でも、サービスに反映した版の記録（`cache/deployed_commit`。`setup.sh` が再起動に成功したときに書きます）がいまの版と合わないので、続きから反映します。元の版へ戻す手順（`git reset --hard <元のコミット>` と `bash scripts/setup.sh --no-apt`）は、コードを更新した回の終わり（取り込みのあとで止まった回を含む）に表示します（実行はしません）。続きから反映する回（コードがすでに最新のとき）には表示しないので、戻す可能性があるなら、止まった回の表示を控えておいてください。

> **重要:** **16:55〜17:02（閉館放送の前後）は、更新も再起動もしないでください。** `update.sh` は放送の時間帯が終わるまで待ってから再起動するので、この時間帯に実行すると、`update.sh` は最大約 6 分（放送の時間帯の余裕を含む、待つ上限です。閉館放送そのものの長さではありません）待つことがあります。手で再起動すると、再生は停止の要求から 1 秒ほどで止まります（フェードアウト）が、**その回の放送は途中で終わります**。音を出し始めていた回は再生済みとして記録するので、鳴り直しません（「直近の放送」には「中断」と残ります）。音を出す前に止まった回は何も記録しないので、再起動のあと、開始から 120 秒以内なら鳴り直します。

### 手で更新するとき（予備の手順）

**v6.1.0 より前の版（v6.0.0 以前）から、初めて更新するとき**は、手元にまだ `update.sh` も `--wait-idle` も無い（実行すると `unrecognized arguments` で終了コード 2 になる）ので、一度だけ次の順に実行します。放送の時間帯を待つ仕組みが無いので、**16:55〜17:02（閉館放送の前後）を避けて**ください。

```bash
cd /home/pi/campus-chime
```

```bash
git pull
```

```bash
bash scripts/setup.sh --no-apt
```

`scripts/setup.sh --no-apt` は、時報音の生成、時刻アナウンスの音声の確認、設置状態の点検、サービスの登録し直しと再起動までを行います（`restart` の 1 行は要りません）。何度実行しても安全で、`config.json` は上書きしません。これで v6.1.0 以降になるので、次の更新からは `bash scripts/update.sh` で行えます。

**`update.sh` が途中で止まったとき**は、もう一度 `bash scripts/update.sh` を実行するのが簡単です（続きから反映します）。手で進めるなら、コードはもう新しい版なので `--wait-idle` が使えます。放送の時間帯が終わるのを待ってから、導入スクリプトを実行します。

```bash
cd /home/pi/campus-chime
```

```bash
python3 campus_chime.py --wait-idle
```

```bash
bash scripts/setup.sh --no-apt
```

```bash
sudo systemctl restart campus_chime.service
```

`--wait-idle` は、放送の時間帯でなければすぐ終わります。`scripts/setup.sh --no-apt` はサービスの再起動までを行うので、`restart` は念のための 1 行です。

### 確認する

```bash
python3 campus_chime.py --status
```

```bash
python3 campus_chime.py --test-hourly 12
```

- [ ] 末尾に「気になる点は見つかりませんでした。」と出る（サービスが「動作中（active）」、作り置きの音声が「すべてそろっています」）。あわせて「自動起動」が「有効」であることも見る（「無効」でも「要確認」にはならない）
- [ ] **読み上げがすべて聞こえる**（時刻・天気・ひとことに無音が無い）
- [ ] 時報 → 時刻 → 天気（大津）→ ひとこと の順に鳴る

電源を入れ直せば自動で動きます（`systemd` に登録済み）。`--status` の「自動起動」が「有効」なら、自動起動します。

### うまくいかないとき

| 症状 | 原因と対処 |
|---|---|
| **読み上げが無音になる（文言が聞こえない）** | 作り置きが無い（言葉を変えた場合は PC 側での作業が要る。下記）か、`config.json` が古い可能性があります。`python3 campus_chime.py --check` の「作り置きの音声」に、声の無い文言が出ます。[SETUP.md](docs/SETUP.md) の「10-7. 読み上げが無音になる」を参照 |
| 12 時以外に天気が流れない | **仕様です。** 天気は 12 時の 1 回だけ |
| 決まった日に鳴らない | `python3 campus_chime.py --status` の「放送の休止」「休館日（今後 14 日）」と、`--schedule 100` の「止めています」「休館 …」の行を見る。`--pause-*` で止めたか、設定の `schedule.closures`（休館日）に書いた日です。止めていたなら `--pause-off`、休館日なら `config.json` から消して再起動する。祝日は自動では休まない |
| 音が小さい・大きい | OS の音量（`alsamixer`）と、設定の `audio.volume` の両方を見る。ALSA は高めに固定し、アプリ側で絞る運用です（[docs/SETUP.md](docs/SETUP.md) 4-2） |
| 「見送り」と出る／時刻を直したら放送が抜けた・違う時刻に鳴った | 時計がずれたか、準備に時間がかかりすぎています。`--status` の「現在時刻」「時刻の同期」を確かめる。[docs/KNOWLEDGE_BASE.md](docs/KNOWLEDGE_BASE.md) 4-5 |
| 放送が途中で終わった | `--status` の「直近の放送」が「中断」なら、再生の途中でサービスの停止・再起動を受けています（更新や手での再起動が放送と重なった）。16:55〜17:02 は避ける |
| ログに「v6.0.0 で廃止しました」と出る | `config.json` に、廃止した古い設定の行が残っています。値は無視されて放送は止まりません。`python3 campus_chime.py --check` の「設定」に警告で出る行（「直し方: この行を消してください」）を `config.json` から消してください（天気を流す時刻は `extra_segment.weather_hours`）。[docs/KNOWLEDGE_BASE.md](docs/KNOWLEDGE_BASE.md) 3-3 |
| 天気だけ流れない | 時刻の読み上げも聞こえない場合は `config.json` が古い可能性大。[SETUP.md](docs/SETUP.md) の「10-7. 読み上げが無音になる」を参照。時刻の読み上げが聞こえる場合はネットワークか時刻のずれ。[SETUP.md](docs/SETUP.md) の「10-5. 天気予報だけ流れない」を参照 |
| 音が鳴らない | [docs/SETUP.md](docs/SETUP.md) 10 章 |
| サービスが動いていない・放送されたか分からない | `python3 campus_chime.py --status` で、サービスの状態と直近の放送を見る。詳しいログは `journalctl -u campus_chime.service -n 50` |
| 原因が分からない | `python3 campus_chime.py --check`（NG の行に直し方が出る）と `--status` の出力を見る。問い合わせるときも、この 2 つの出力を添える |

### 読み上げる言葉を変えたとき

読み上げ音声はあらかじめ作って同梱してあり、**言葉と 1 文字単位で結びついています**。時報の言い回し・ひとこと・天気の文や**天気を読む地点**を変えた場合、時報の時間帯を 10〜16 時の外へ広げた場合は、Pi に配る前に **PC 側で音声を作り直す**必要があります（Pi では作れません）。

手順は **[docs/SETUP.md](docs/SETUP.md) 9 章 B** にあります。作り直したあと、このページの `bash scripts/update.sh` に戻ってください。

## 10. テスト

外部依存なし（ネットワーク・音声デバイス不要）で実行できます。

```bash
python3 -m unittest discover -s tests -t . -v
```

### 版のタグ

`main` にマージされると、GitHub Actions（`.github/workflows/tag.yml`）が版のタグ（`v5.2.0` 以降）を自動で付けます。PR は「Create a merge commit」（または「Squash and merge」）でマージしてください。「Rebase and merge」では、タグが PR の版を上げたコミットに付いてしまいます。

ただし **`v5.2.0` と `v5.3.0` は、Actions からは付けられません。** GitHub は、`.github/workflows` の中身が既定ブランチと違う古いコミットを指すタグの作成を、Actions のトークン（`GITHUB_TOKEN`。`workflows` 権限を付けられない）では断るためです。この 2 つは、**人が自分のマシンから 1 回だけ**作って送ります。タグ付けの実行は緑のまま終わり、断られたタグごとに警告（Actions の画面の注釈）が出て、そのまま打てるコマンドが書いてあります。

```bash
git fetch origin && git tag -a v5.2.0 <警告に書かれたコミットの sha> -m v5.2.0 && git push origin v5.2.0
```

`v5.3.0` も同じ形です。送ったあとの実行では、すでにあるタグとして扱われます。以降の版は、マージ直後の `main` の先頭のコミットに付くため、自動で付きます（同じ警告が出たら、同じ手順で人が付けます）。

## 11. ドキュメント

| ファイル | 内容 |
|---|---|
| [docs/REQUIREMENTS.md](docs/REQUIREMENTS.md) | 要件定義書。目的・背景・機能要件・非機能要件・将来課題 |
| [docs/SPECIFICATION.md](docs/SPECIFICATION.md) | 仕様書。設定項目・モジュール・systemd・テスト仕様 |
| [docs/SETUP.md](docs/SETUP.md) | 再構築手順書。OS 書き込みから運用開始まで |
| [docs/KNOWLEDGE_BASE.md](docs/KNOWLEDGE_BASE.md) | 運用ナレッジ・トラブルシューティング |
| [docs/SECURITY.md](docs/SECURITY.md) | セキュリティの手引き。点検（`security_check.sh`）と強化（`harden.sh`）の進め方、手順ごとの影響と元に戻し方、締め出されたときの復旧、毎月の点検、GitHub 側の守り、脆弱性の報告の窓口 |
| [docs/SECURITY_REVIEW.md](docs/SECURITY_REVIEW.md) | セキュリティレビューの記録。見つけた問題の評価と、対応の状況 |
| [docs/DEVELOPMENT_LOG.md](docs/DEVELOPMENT_LOG.md) | 開発履歴 |
| [CHANGELOG.md](CHANGELOG.md) | 変更履歴 |

## 12. ライセンス・クレジット

- **合成音声（`announce.wav` および `assets/voice/` の作り置き音声）:** VOICEVOX:ずんだもん
- **楽曲:** Auld Lang Syne（Public Domain / Copyright Free）
- **天気予報:** [Open-Meteo](https://open-meteo.com/)（CC BY 4.0）
- **時報音:** 本リポジトリのコードが実行時に合成（音源ファイルの同梱なし）
