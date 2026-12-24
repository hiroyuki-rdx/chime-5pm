"""文書の記載と実装の一致を確かめるテスト（標準ライブラリのみ）。

文書に書いた ``--say`` の例が作り置きに無い文言だと、読者が試しても無音になる
（Pi には実行時の合成手段が無い）。版の表記が文書ごとにずれると、どれが最新か
分からなくなる。文書に書いた件数（作り置きの総数、天気コードの語数など）が実装と
ずれると、確認手順の「138 件あるか」で正常な状態を異常と取り違える。廃止した設定
キーが現行の設定として書かれたままだと、読者が書いてしまい、警告が出る。
どれも目で見つけにくいので、機械的に確かめる。

運用の道具（``--check``・``--status``・``--wait-idle``・``scripts/update.sh``）については、
すべてのオプション・モジュール・スクリプト・テストファイルが文書の一覧に載っていること、
文書が指す節が実在すること、出力の例が実装の出力と同じ形であること、待機の秒数や履歴の
件数が実装の定数と一致すること、手作業の確認（``ls … | wc -l`` など）が戻っていないことを
確かめる。

文書に例として載せた文面（履歴の行・``--check`` の出力の文言）は、手で書いた辞書や文字列
ではなく、実装そのものに出させた文面と一致させる（実装が記録できない文面を例にしていた
ことがある）。設定の検査で何を置き換え、何を警告にとどめるかの表も、実装に値を入れて
確かめた結果と一致させる。

休館日（``schedule.closures``）・「今日だけ止める」（``--pause-*``）・種類ごとの音量（``audio.volume``）・
停止要求での再生の停止については、設定例の JSON が実際に読めて効くこと、出力例（``--pause-*``・``--schedule``・
``--status``）が実装に出させた文面と一致すること、既定値・上限・秒数が実装の定数と一致すること、
「再生中は止まらない」「祝日判定は未対応」のような v6.1.0 までの記述が残っていないことを確かめる。
止めた回の履歴は、言い過ぎない（先に止めた日の回は履歴にも回ごとのログにも残らず、準備に入っていた回だけが
``skipped`` になる）ことを、本物の常駐ループで確かめる。設置場所の種類のような、裏づけのない事実も書かない
（祝日も開館する、は運用者の判断として書く）。0 時の時報は鳴る予定の日で休止・休館日が決まること、休館日の行の頭は
「休館」であること、休止の記録を書けない・消せないときの案内、``--check`` が警告するかどうかも、実装と同じに書く。

数え間違い（表の行数と「上の N つ」の食い違い）、言い過ぎ（途中で切れた MP3 を見つけると
書いたのに、先頭しか見ていなかった）、言い落とし（原因ごとの案内、上限の値、簡易の内容で
鳴った放送の表示）も、実装の動きと定数に合わせて確かめる。ソースの書き方（無効な
エスケープの警告）も、ここで確かめる。

セキュリティの文書（``docs/SECURITY.md`` など）については、手順・オプション・ファイルの場所がスクリプトに
あること、時刻（apt のタイマー）・秒数・上限・分数がスクリプトの値と同じであること、適用の前の注意（実機では
未試験・コンソールの用意・放送のない時間）が手順より前にあること、確認の手順が ``sudo`` 付きの点検であること、
「締め出されない」「どれも元に戻せる」のような言い切りが無いこと、新しい端末で打つ確定のコマンドが絶対パスで
あること、運用の手順が点検の画面に出る分類の名前で書かれ、画面に出ない項目の ID を指していないことを確かめる。
点検の ``harden.sh`` の確定待ちの項目（``ssh``・``firewall`` の確定と、``sudo`` だけが止まったときの案内の分け方、
``window`` の読み方）と、``setup.sh`` が再起動の前に作るフォルダ（``cache/``・``assets/generated/``）についても、
文書の記述がスクリプトと同じであることを確かめる。
"""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import glob
import inspect
import io
import json
import os
import re
import shutil
import sys
import tempfile
import textwrap
import unittest
from datetime import date, datetime, timedelta
from typing import List, NamedTuple, Tuple
from unittest import mock
from zoneinfo import ZoneInfo

from tests.support import REPO_ROOT, load_manifest, logs_enabled

from chime import __version__, audio, buildinfo, check, cli, configcheck, phrases, status, timesignal, weather
from chime import config as chime_config
from chime.app import (LATE_MARGIN_SECONDS, MISSING_PREVIEW, NO_EVENTS_RECHECK_SECONDS,
                       RETRY_SECONDS, ChimeApp)
from chime.audio import Segment
from chime.check import INFO_LIMIT, LIST_LIMIT, Result, prerecorded_coverage, render_section, summarize
from chime.config import BASE_DIR, DEFAULT_CONFIG, Config
from chime.history import KEEP_LINES, MAX_LINES, RESULTS, History, make_entry
from chime.pause import MAX_PAUSE_BYTES, MAX_PAUSE_DAYS, PauseStore
from chime.phrases import announcement_phrases, collect_phrases
from chime.quotes import load_quotes
from chime.scheduler import CLOCK_BACK_SECONDS, MAX_LOOKAHEAD_DAYS, Scheduler
from chime.sequence import PlaybackPlan
from chime.state import MAX_RECENT_QUOTES
from chime.tts import normalize_phrase

import tests.test_app as app_tests

CHANGELOG_PATH = os.path.join(REPO_ROOT, "CHANGELOG.md")

#: ``--say "…"`` / ``--say '…'`` / ``--say …``（引数 1 つ分）を拾う。
#: ``--say`` の直後がバッククォートのもの（「`--say` に空文字列を…」のような
#: 文中の言及）は、空白が続かないので拾わない。
_SAY_EXAMPLE = re.compile(r"""--say[ \t]+(?:"([^"\n]*)"|'([^'\n]*)'|([^\s`"']+))""")

#: 文言ではなく、書き方を示す記号（``--say TEXT`` や ``--say "$phrase"`` など）。
_PLACEHOLDER = re.compile(r"^(?:[A-Z_]+|\$.*|<.*>|\{.*\}|\.{3}|…)$")


def say_examples(text: str) -> list:
    """``text`` に書かれた ``--say`` の例の文言を、書かれた順に返す。

    ``TEXT`` や ``$phrase`` のような書き方を示す記号は含めない。
    """
    found = []
    for match in _SAY_EXAMPLE.finditer(text):
        phrase = next(group for group in match.groups() if group is not None)
        if phrase and not _PLACEHOLDER.match(phrase):
            found.append(phrase)
    return found


def doc_paths() -> list:
    return [os.path.join(REPO_ROOT, "README.md")] + sorted(
        glob.glob(os.path.join(REPO_ROOT, "docs", "*.md")))


def current_doc_paths() -> list:
    """現行の仕様として読まれる文書（開発履歴 ``DEVELOPMENT_LOG.md`` を除く）。

    開発履歴は当時の出来事の記録なので、廃止したキーを現在形で書いても構わない。
    """
    return [path for path in doc_paths()
            if os.path.basename(path) != "DEVELOPMENT_LOG.md"]


def read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


class SayExampleExtractionTest(unittest.TestCase):
    """検査そのものが、例を取りこぼさず、記号を拾いすぎないこと。"""

    def test_quoted_and_unquoted_examples(self):
        text = ('python3 campus_chime.py --say "正午をお知らせしたのだ。"   # 読み上げ\n'
                "campus_chime.py --say '午後3時をお知らせしたのだ。'\n"
                "campus_chime.py --say こんにちは      任意の文言を読み上げる\n")
        self.assertEqual(say_examples(text), [
            "正午をお知らせしたのだ。", "午後3時をお知らせしたのだ。", "こんにちは"])

    def test_placeholders_and_mentions_are_not_examples(self):
        text = ("| `--say TEXT` | 任意文言の読み上げ |\n"
                "`--say ... --dry-run` で 1 件ずつ流し\n"
                '--say "$phrase" --dry-run --backend mock\n'
                "`--say`・`--test-hourly` で実行した再生\n"
                "`--say` に空文字列を渡した場合\n"
                '--say ""\n')
        self.assertEqual(say_examples(text), [])

    def test_a_phrase_without_a_shipped_voice_is_detected(self):
        manifest = load_manifest()
        examples = say_examples('python3 campus_chime.py --say "テストです"')
        self.assertEqual(examples, ["テストです"])
        self.assertNotIn(examples[0], manifest)


class SayExamplesInDocsTest(unittest.TestCase):
    """文書に書いた ``--say`` の例は、すべて作り置きにある文言であること。"""

    def setUp(self):
        self.manifest = load_manifest()

    def test_the_examples_in_readme_and_docs_have_shipped_voices(self):
        missing = []
        for path in doc_paths():
            for number, line in enumerate(read_text(path).splitlines(), start=1):
                for phrase in say_examples(line):
                    if phrase not in self.manifest:
                        missing.append("{0}:{1}: {2}".format(
                            os.path.relpath(path, REPO_ROOT), number, phrase))
        self.assertEqual(
            missing, [],
            "作り置き（assets/voice/manifest.json）に無い文言が --say の例に書かれています")

    def test_readme_has_a_say_example(self):
        # 検査が何も拾えないまま通ってしまわないための確認
        self.assertTrue(say_examples(read_text(os.path.join(REPO_ROOT, "README.md"))))

    def test_the_examples_in_the_cli_help_have_shipped_voices(self):
        missing = [phrase for phrase in say_examples(cli.EPILOG) if phrase not in self.manifest]
        self.assertEqual(
            missing, [],
            "chime/cli.py の EPILOG（--help の使用例）に、作り置きに無い文言が書かれています")


class VersionInDocsTest(unittest.TestCase):
    """文書に書いた版が ``chime/__init__.py`` の ``__version__`` と一致すること。"""

    VERSION = r"(\d+\.\d+\.\d+)"

    def test_readme_marks_the_current_version_in_bold_in_the_history_table(self):
        text = read_text(os.path.join(REPO_ROOT, "README.md"))
        bold = re.findall(r"^\|\s*\*\*v{0}\*\*\s*\|".format(self.VERSION), text, re.MULTILINE)
        self.assertEqual(bold, [__version__],
                         "README の版表で太字にする行は、現行版（{0}）の 1 行だけです".format(__version__))

    def test_requirements_header_version(self):
        text = read_text(os.path.join(REPO_ROOT, "docs", "REQUIREMENTS.md"))
        match = re.search(r"\*\*バージョン:\*\*\s*{0}".format(self.VERSION), text)
        self.assertIsNotNone(match, "REQUIREMENTS.md のヘッダに版がありません")
        self.assertEqual(match.group(1), __version__)

    def test_requirements_history_marks_the_current_version_as_this_document(self):
        text = read_text(os.path.join(REPO_ROOT, "docs", "REQUIREMENTS.md"))
        rows = re.findall(r"^\|\s*v{0}\s*\|[^|]*\|\s*本書。".format(self.VERSION), text,
                          re.MULTILINE)
        self.assertEqual(rows, [__version__],
                         "REQUIREMENTS の経緯表で「本書。」と書く行は、現行版（{0}）の 1 行だけです"
                         .format(__version__))

    def test_specification_header_version(self):
        text = read_text(os.path.join(REPO_ROOT, "docs", "SPECIFICATION.md"))
        match = re.search(r"\*\*バージョン:\*\*\s*{0}".format(self.VERSION), text)
        self.assertIsNotNone(match, "SPECIFICATION.md のヘッダに版がありません")
        self.assertEqual(match.group(1), __version__)

    def test_specification_points_at_the_matching_requirements(self):
        text = read_text(os.path.join(REPO_ROOT, "docs", "SPECIFICATION.md"))
        match = re.search(r"\*\*対応要件定義:\*\*\s*`docs/REQUIREMENTS\.md`\s*v{0}"
                          .format(self.VERSION), text)
        self.assertIsNotNone(match, "SPECIFICATION.md のヘッダに対応要件定義の版がありません")
        self.assertEqual(match.group(1), __version__)


# -- CHANGELOG ---------------------------------------------------------------

#: ``## [5.3.0] - 2026-09-29`` のような版の見出し。``## [Unreleased]`` は拾わない。
_CHANGELOG_HEADING = re.compile(r"^## \[(\d+\.\d+\.\d+)\]", re.MULTILINE)

#: 末尾の ``[5.3.0]: https://…`` のようなリンク定義。
_CHANGELOG_LINK = re.compile(r"^\[(\d+\.\d+\.\d+)\]:[ \t]*(\S+)", re.MULTILINE)


def changelog_versions(text: str) -> List[str]:
    """``CHANGELOG`` の版の見出しを、書かれた順（新しい順）に返す。"""
    return _CHANGELOG_HEADING.findall(text)


def changelog_links(text: str) -> dict:
    """``CHANGELOG`` 末尾のリンク定義を ``{版: URL}`` で返す。"""
    return {version: url for version, url in _CHANGELOG_LINK.findall(text)}


class ChangelogParsingTest(unittest.TestCase):
    """検査そのものが、見出しとリンク定義を取り違えないこと。"""

    TEXT = ("# 変更履歴\n\n## [Unreleased]\n\n- 作業中\n\n"
            "## [1.2.0] - 2026-01-02\n\n本文 [1.0.0] を参照\n\n"
            "## [1.0.0] - 2026-01-01\n\n"
            "[1.2.0]: https://example.com/releases/tag/v1.2.0\n"
            "[1.0.0]: https://example.com/releases/tag/v1.0.0\n")

    def test_versions_are_listed_newest_first_and_skip_unreleased(self):
        self.assertEqual(changelog_versions(self.TEXT), ["1.2.0", "1.0.0"])

    def test_links_are_read_from_the_reference_definitions_only(self):
        self.assertEqual(changelog_links(self.TEXT), {
            "1.2.0": "https://example.com/releases/tag/v1.2.0",
            "1.0.0": "https://example.com/releases/tag/v1.0.0",
        })

    def test_a_changelog_without_links_has_none(self):
        self.assertEqual(changelog_links("## [1.0.0] - 2026-01-01\n"), {})


class ChangelogMatchesTheVersionTest(unittest.TestCase):
    """``CHANGELOG.md`` が、現行版（``chime.__version__``）を指していること。"""

    def setUp(self):
        self.text = read_text(CHANGELOG_PATH)

    def test_the_first_version_heading_is_the_current_version(self):
        versions = changelog_versions(self.text)
        self.assertTrue(versions, "CHANGELOG.md に「## [x.y.z]」の見出しがありません")
        self.assertEqual(
            versions[0], __version__,
            "CHANGELOG.md の先頭の版（{0}）が chime/__init__.py の __version__（{1}）と違います。"
            "版を上げるときは両方を更新します".format(versions[0], __version__))

    def test_the_current_version_has_a_link_reference_when_links_are_used(self):
        links = changelog_links(self.text)
        if not links:
            return  # リンク定義を使わない書き方なら、検査することが無い
        self.assertIn(
            __version__, links,
            "CHANGELOG.md の末尾に、現行版（{0}）のリンク定義「[{0}]: https://…」がありません"
            .format(__version__))
        self.assertTrue(
            links[__version__].endswith("v" + __version__),
            "現行版のリンク先が v{0} を指していません（前の版の行を写した書き間違いの疑い）: {1}"
            .format(__version__, links[__version__]))


# -- 文書に書いた件数 ----------------------------------------------------------


class Claim(NamedTuple):
    """文書に書かれた、実装から数えられる数値の記述 1 種類。"""

    path: str        #: ``REPO_ROOT`` からの相対パス
    name: str        #: 何についての記述か（失敗の表示用）
    pattern: str     #: 記述を拾う正規表現。数値は、この順に並ぶグループ
    expected: tuple  #: 各グループの数値（文書の書き方に合わせて文字列と比べる）


def check_claim(text: str, pattern: str, expected: tuple) -> Tuple[int, list]:
    """``pattern`` に一致した箇所の数を、食い違った記述の一覧と共に返す。"""
    wanted = tuple(str(value) for value in expected)
    found = 0
    wrong = []
    for match in re.finditer(pattern, text):
        found += 1
        if match.groups() != wanted:
            wrong.append((match.group(0), match.groups()))
    return found, wrong


def _count_phrases(settings: dict, **overrides) -> int:
    changed = dict(settings)
    changed.update(overrides)
    return len(weather.prerecord_phrases(changed))


class DocumentedCounts:
    """既定の設定から数えた、文書に書かれる件数。"""

    def __init__(self) -> None:
        config = Config(DEFAULT_CONFIG, base_dir=BASE_DIR)
        self.config = config

        # 作り置きの総数（文言の重複は 1 件に数える）と、その内訳
        self.total = len(collect_phrases(config, include_quotes=True))
        self.total_without_quotes = len(collect_phrases(config, include_quotes=False))

        self.announcements = len(set(announcement_phrases(config)))

        quotes = load_quotes(config.path("quotes.file"))
        texts = list(quotes.get("general", []))
        for values in quotes.get("by_hour", {}).values():
            texts.extend(values)
        self.quotes = len(set(texts))

        weather_settings = config.section("weather")
        self.weather = len(weather.prerecord_phrases(weather_settings))
        # 天気の文だけ（地点 × 天気コード）と、気温の文だけ
        silent = {"sentence_temp_max": "", "sentence_pop": ""}
        self.weather_sentences = _count_phrases(weather_settings, sentence_temp="", **silent)
        self.temp_sentences = _count_phrases(weather_settings, sentence_weather="", **silent)

        prerecord = weather_settings["prerecord"]
        self.temp_min = prerecord["temp_min"]
        self.temp_max = prerecord["temp_max"]
        self.wmo_words = len(weather.WMO_CODES)

        # 廃止した設定キーの数（文書は、種類ごとの数も書く）
        removed = list(chime_config.REMOVED_KEYS)
        self.removed = len(removed)
        self.removed_extra_segment = len([k for k in removed if k.startswith("extra_segment.")])
        self.removed_weather = len([k for k in removed if k.startswith("weather.")])


def documented_claims(counts: DocumentedCounts) -> List[Claim]:
    """文書に書かれた件数の記述と、あるべき値の一覧。

    正規表現は書き方に合わせて狭く取る。文書の文言を直したときに一致しなくなったら、
    検査が空振りしないよう、一致が 0 件の記述として失敗する（正規表現を直すこと）。
    """
    total = counts.total
    config = counts.config
    hourly = config.section("schedule.hourly")
    closing = config.section("schedule.closing")
    spec = "docs/SPECIFICATION.md"
    setup = "docs/SETUP.md"
    return [
        # 作り置きの総数
        Claim("README.md", "作り置きの総数", r"事前生成して同梱（(\d+) 件）", (total,)),
        Claim(setup, "作り置きの総数と内訳",
              r"既定の設定では \*\*(\d+) 件\*\*（時刻アナウンス (\d+) ＋ ひとこと (\d+) ＋ 天気 (\d+)。",
              (total, counts.announcements, counts.quotes, counts.weather)),
        Claim(setup, "天気の内訳", r"天気の内訳は、天気の文 (\d+) ＋ 気温の文 (\d+)）",
              (counts.weather_sentences, counts.temp_sentences)),
        # --check / --status の出力に書いた件数（手作業で数える手順は、これに置き換えた）
        Claim(setup, "確認手順の件数（--check）", r"「(\d+) 件すべてそろっています」", (total,)),
        Claim("docs/KNOWLEDGE_BASE.md", "確認手順の件数（--check）",
              r"「(\d+) 件すべてそろっています」", (total,)),
        Claim(setup, "--check の出力例の内訳",
              r"(\d+) 件すべてそろっています（時刻アナウンス (\d+)/(\d+)・ひとこと (\d+)/(\d+)・天気 (\d+)/(\d+)）",
              (total, counts.announcements, counts.announcements, counts.quotes, counts.quotes,
               counts.weather, counts.weather)),
        Claim(setup, "古い config.json の例の内訳",
              r"(\d+) 件中 (\d+) 件の声がありません（時刻アナウンス 0/(\d+)・ひとこと (\d+)/(\d+)・天気 (\d+)/(\d+)）",
              (total, counts.announcements, counts.announcements, counts.quotes, counts.quotes,
               counts.weather, counts.weather)),
        Claim(spec, "起動時のログの作り置きの件数", r"作り置きの音声: (\d+)/(\d+) 件", (total, total)),
        Claim("docs/REQUIREMENTS.md", "作り置きの総数", r"現在は (\d+) 文言すべてが作り置き済み",
              (total,)),
        # 天気コードの語数（WMO_CODES）
        Claim(spec, "天気コードの語数", r"`WMO_CODES`[（・](\d+) 語", (counts.wmo_words,)),
        Claim("docs/REQUIREMENTS.md", "天気コードの語数", r"天気コード（(\d+) 語）",
              (counts.wmo_words,)),
        Claim("docs/KNOWLEDGE_BASE.md", "天気コードの語数", r"天気コード（(\d+) 語）",
              (counts.wmo_words,)),
        # 事前生成する気温の範囲
        Claim(spec, "事前生成する気温の範囲",
              r"\| `prerecord\.temp_min` / `temp_max` \| `(-?\d+)` / `(-?\d+)` \|",
              (counts.temp_min, counts.temp_max)),
        # 設定表の既定値のうち、数えられるもの
        Claim(spec, "時報の時間帯（開始）", r"\| `hourly\.start_hour` \| `(\d+)` \|",
              (hourly["start_hour"],)),
        Claim(spec, "時報の時間帯（終了）", r"\| `hourly\.end_hour` \| `(\d+)` \|",
              (hourly["end_hour"],)),
        Claim(spec, "閉館放送の時刻",
              r"\| `closing\.hour` / `closing\.minute` \| `(\d+)` / `(\d+)` \|",
              (closing["hour"], closing["minute"])),
        Claim(spec, "天気を流す時刻", r"\| `weather_hours` \| `(\[[\d, ]*\])` \|",
              (json.dumps(config.get("extra_segment.weather_hours")),)),
        Claim(spec, "ひとことの直近除外", r"\| `avoid_recent` \| `(\d+)` \|",
              (config.get("quotes.avoid_recent"),)),
        Claim(spec, "天気のキャッシュ時間", r"\| `cache_minutes` \| `(\d+)` \|",
              (config.get("weather.cache_minutes"),)),
        # 状態ファイルが覚えるひとことの件数
        Claim(spec, "状態ファイルが覚えるひとこと", r"`remember_quote\(\)` は直近 (\d+) 件まで保持",
              (MAX_RECENT_QUOTES,)),
        # 廃止した設定キーの数
        Claim(spec, "廃止したキーの数", r"次の (\d+) キーは v6\.0\.0 で廃止した", (counts.removed,)),
        Claim(spec, "廃止したキーの数（extra_segment）", r"`extra_segment` の (\d+) キーが",
              (counts.removed_extra_segment,)),
        Claim(spec, "廃止したキーの数（weather）", r"`weather` の (\d+) キーが",
              (counts.removed_weather,)),
        Claim(setup, "廃止したキーの数（extra_segment）",
              r"廃止した (\d+) 項目 `extra_segment\.mode`", (counts.removed_extra_segment,)),
        Claim(setup, "廃止したキーの数（weather）",
              r"廃止した (\d+) 項目 `weather\.provider`", (counts.removed_weather,)),
        Claim("docs/KNOWLEDGE_BASE.md", "廃止したキーの数", r"廃止した (\d+) キーのうち",
              (counts.removed,)),
    ] + tool_claims() + closure_and_pause_claims()


def tool_claims() -> List[Claim]:
    """道具（``--check``・``--status``・``--wait-idle``・履歴）について文書に書かれた数値と、実装の定数。"""
    readme = "README.md"
    setup = "docs/SETUP.md"
    kb = "docs/KNOWLEDGE_BASE.md"
    spec = "docs/SPECIFICATION.md"
    req = "docs/REQUIREMENTS.md"
    wait = status.WAIT_IDLE_MAX
    window = (int(status.WINDOW_BEFORE_SECONDS), int(status.WINDOW_AFTER_SECONDS["hourly"]),
              int(status.WINDOW_AFTER_SECONDS["closing"]))
    return [
        # --wait-idle の上限と、放送の時間帯
        Claim(readme, "待つ上限", r"(?:待つ（|--wait-idle`。)最大 (\d+) 秒", (wait,)),
        Claim(readme, "待っても終わらないとき", r"(\d+) 秒待っても終わらな", (wait,)),
        Claim(setup, "待つ上限", r"待つのは最大 (\d+) 秒", (wait,)),
        Claim(setup, "待っても終わらないとき", r"(\d+) 秒待っても終わらない", (wait,)),
        Claim(kb, "待つ上限", r"(?:待つ（|--wait-idle`。)最大 (\d+) 秒", (wait,)),
        Claim(req, "待つ上限", r"(?:待つ（|--wait-idle`。)最大 (\d+) 秒", (wait,)),
        Claim(spec, "待つ上限", r"既定・最大(?:とも)? (\d+) 秒", (wait,)),
        Claim(spec, "待つ上限（実機での確認）", r"（(\d+) 秒で終わらなければ 1）", (wait,)),
        Claim(setup, "放送の時間帯",
              r"準備を始める少し前（(\d+) 秒前）から、時報は再生開始の (\d+) 秒後、閉館放送は (\d+) 秒後まで",
              window),
        Claim(kb, "放送の時間帯",
              r"準備を始める (\d+) 秒前から、時報は再生開始の (\d+) 秒後、閉館放送は (\d+) 秒後まで",
              window),
        Claim(spec, "放送の時間帯",
              r"の (\d+) 秒前から、再生開始（`play_at`）の (\d+) 秒後（時報）・(\d+) 秒後（閉館放送",
              window),
        # --status の件数と、外のコマンドの待ち時間
        Claim(readme, "直近の放送の件数", r"`--status` で直近 (\d+) 件", (status.HISTORY_LIMIT,)),
        Claim(kb, "直近の放送と次の予定の件数", r"（新しい順に (\d+) 件まで）、「次の予定」（(\d+) 件）",
              (status.HISTORY_LIMIT, status.UPCOMING_LIMIT)),
        Claim(spec, "直近の放送と次の予定の件数", r"履歴の新しい順に (\d+) 件）・次の予定（(\d+) 件）",
              (status.HISTORY_LIMIT, status.UPCOMING_LIMIT)),
        Claim(kb, "無音の文言を挙げる数", r"（(\d+) 件まで。ほかは件数）", (status.SILENT_LIMIT,)),
        Claim(spec, "無音の文言を挙げる数", r"音にならなかった文言（(\d+) 件まで）", (status.SILENT_LIMIT,)),
        Claim(spec, "欠けた音源を挙げる数", r"欠けた音源（(\d+) 件まで）", (status.MISSING_LIMIT,)),
        Claim(spec, "外のコマンドの待ち時間", r"(\d+) 秒で打ち切", (status.COMMAND_TIMEOUT,)),
        # --check の一覧の件数
        Claim(setup, "足りない文言を挙げる数", r"先頭の (\d+) 件まで）", (LIST_LIMIT,)),
        Claim(setup, "情報を挙げる数", r"先頭の (\d+) 件のあとは", (INFO_LIMIT,)),
        Claim(kb, "足りない文言を挙げる数", r"先頭の (\d+) 件まで一覧が出る", (LIST_LIMIT,)),
        Claim(spec, "足りない文言を挙げる数", r"先頭の (\d+) 件を一覧", (LIST_LIMIT,)),
        Claim(spec, "情報を挙げる数", r"先頭の (\d+) 件まで。残りは件数だけ", (INFO_LIMIT,)),
        # 放送の履歴
        Claim(spec, "履歴の保存先", r"\| `state\.history_file` \| `([^`]+)` \|",
              (DEFAULT_CONFIG["state"]["history_file"],)),
        Claim(kb, "履歴の行数", r"(\d+) 行を超えると新しい (\d+) 行だけに書き直されます",
              (MAX_LINES, KEEP_LINES)),
        Claim(spec, "履歴の行数", r"(\d+) 行（`MAX_LINES`）を超えたら、新しい (\d+) 行（`KEEP_LINES`）",
              (MAX_LINES, KEEP_LINES)),
        # 作り置きの数え上げの上限（起動を遅くしないため）
        Claim(spec, "数え上げる文言の数の上限", r"既定は (\d+) 件（`MAX_COVERAGE_PHRASES`）",
              (phrases.MAX_COVERAGE_PHRASES,)),
        Claim(spec, "数え上げる気温の幅の上限", r"気温の幅は (\d+) 度分（`MAX_TEMP_SPAN`）まで",
              (phrases.MAX_TEMP_SPAN,)),
        # 常駐ループと起動時のログ
        Claim(spec, "予定を求められないときのやり直し", r"(\d+) 秒後にやり直す", (RETRY_SECONDS,)),
        Claim(spec, "起動時の警告に挙げる文言の数", r"件数と先頭 (\d+) 件の文言", (MISSING_PREVIEW,)),
    ]


def service_value(name: str) -> int:
    """``campus_chime.service`` の ``name=数値`` の行の数値。"""
    text = read_text(os.path.join(REPO_ROOT, "campus_chime.service"))
    match = re.search(r"^{0}=(\d+)$".format(name), text, re.MULTILINE)
    assert match is not None, "campus_chime.service に {0} がありません".format(name)
    return int(match.group(1))


def closure_and_pause_claims() -> List[Claim]:
    """休館日・休止・音量・再生の停止について文書に書かれた数値と、実装の定数・既定の設定。"""
    docs = ("README.md", "docs/SETUP.md", "docs/KNOWLEDGE_BASE.md", "docs/SPECIFICATION.md",
            "docs/REQUIREMENTS.md")
    setup, kb, spec = "docs/SETUP.md", "docs/KNOWLEDGE_BASE.md", "docs/SPECIFICATION.md"
    claims = [Claim(path, "休止の最長の日数", r"最長 (\d+) 日", (MAX_PAUSE_DAYS,)) for path in docs]
    claims += [Claim(path, "近い休館日を挙げる日数", r"休館日（今後 (\d+) 日）", (status.CLOSURE_DAYS,))
               for path in (setup, kb, spec)]
    claims += [
        Claim(spec, "予定を探す日数", r"最大 (\d+) 日先まで", (MAX_LOOKAHEAD_DAYS,)),
        Claim(spec, "予定が無いときの再確認", r"(\d+) 分ごとに再確認",
              (NO_EVENTS_RECHECK_SECONDS // 60,)),
        Claim(spec, "停止要求のフェードアウト", r"(\d+) ミリ秒（`STOP_FADEOUT_MS`）",
              (audio.STOP_FADEOUT_MS,)),
        Claim(spec, "WAV の打ち切りの余裕", r"長さに (\d+) 秒（`WAV_TIMEOUT_MARGIN_SECONDS`）",
              (int(audio.WAV_TIMEOUT_MARGIN_SECONDS),)),
        Claim(spec, "休止の記録の大きさの上限", r"(\d+) MiB（`MAX_PAUSE_BYTES`）", (MAX_PAUSE_BYTES // (1024 * 1024),)),
        Claim(spec, "停止のフェードアウトを待つ余裕", r"(\d+) ミリ秒〔`STOP_FADEOUT_MARGIN_MS`〕",
              (audio.STOP_FADEOUT_MARGIN_MS,)),
        Claim(spec, "再生の確認の間隔", r"([\d.]+) 秒（`POLL_SECONDS`）", (audio.POLL_SECONDS,)),
        Claim(spec, "外部コマンドを止める猶予", r"(\d+) 秒（`TERMINATE_GRACE_SECONDS`）",
              (int(audio.TERMINATE_GRACE_SECONDS),)),
        Claim(spec, "音声デバイスの初期化の試行",
              r"(\d+) 回（`MIXER_INIT_ATTEMPTS`）まで試し、(\d+) 秒（`MIXER_INIT_RETRY_SECONDS`）おき",
              (audio.MIXER_INIT_ATTEMPTS, int(audio.MIXER_INIT_RETRY_SECONDS))),
        Claim(spec, "ユニットの停止の待ち時間", r"TimeoutStopSec=(\d+)", (service_value("TimeoutStopSec"),)),
    ]
    # 設定表の既定値（仕様書 3.2 章）。キーの書き方は、表の見出しの節の中の短い形
    schedule, audio_defaults = DEFAULT_CONFIG["schedule"], DEFAULT_CONFIG["audio"]
    # 休止の説明が言う秒数: 実行中のサービスが書き換えに気づくまで（待機の 1 回分）と、準備に入る時刻（再生開始の前）
    claims += [Claim(path, "休止に気づくまでの秒数", r"最大 (\d+) 秒ほど", (int(schedule["max_sleep_seconds"]),))
               for path in ("README.md", setup, kb)]
    claims += [Claim(path, "待機の長さの既定", r"max_sleep_seconds`。既定 (\d+) 秒", (int(schedule["max_sleep_seconds"]),))
               for path in (setup, kb)]
    claims += [Claim(path, "追いかけ再生の猶予の既定", r"catchup_grace_seconds`。既定 (\d+) 秒",
                     (int(schedule["catchup_grace_seconds"]),)) for path in (setup, kb)]
    claims += [Claim(path, "準備に入る秒数", r"再生開始の (\d+) 秒前から", (int(schedule["prepare_lead_seconds"]),))
               for path in ("README.md", setup, kb, spec, "docs/REQUIREMENTS.md")]
    rows = [("closures.dates", schedule["closures"]["dates"]),
            ("closures.ranges", schedule["closures"]["ranges"]),
            ("volume.time_signal", audio_defaults["volume"]["time_signal"]),
            ("volume.voice", audio_defaults["volume"]["voice"]),
            ("volume.music", audio_defaults["volume"]["music"]),
            ("max_segment_seconds", audio_defaults["max_segment_seconds"]),
            ("state.pause_file", DEFAULT_CONFIG["state"]["pause_file"])]
    for key, value in rows:
        shown = value if isinstance(value, str) else json.dumps(value)
        claims.append(Claim(spec, "設定表の既定値 {0}".format(key),
                            r"\| `{0}` \| `([^`]*)` \|".format(re.escape(key)), (shown,)))
    return claims


class ClaimCheckTest(unittest.TestCase):
    """検査そのものが、食い違いを見つけ、記述が消えたことにも気づくこと。"""

    PATTERN = r"（(\d+) 件）"

    def test_a_matching_number_passes(self):
        self.assertEqual(check_claim("同梱（138 件）", self.PATTERN, (138,)), (1, []))

    def test_a_wrong_number_is_reported(self):
        found, wrong = check_claim("同梱（137 件）と（138 件）", self.PATTERN, (138,))
        self.assertEqual(found, 2)
        self.assertEqual(wrong, [("（137 件）", ("137",))])

    def test_every_group_of_a_multi_number_claim_is_compared(self):
        pattern = r"(\d+) ＋ (\d+)"
        self.assertEqual(check_claim("7 ＋ 57", pattern, (7, 57)), (1, []))
        self.assertEqual(check_claim("7 ＋ 56", pattern, (7, 57))[1], [("7 ＋ 56", ("7", "56"))])

    def test_a_missing_statement_is_reported_as_zero_matches(self):
        # 記述が消えた・言い換えられた場合に、通ったことにしない
        self.assertEqual(check_claim("件数の記述なし", self.PATTERN, (138,)), (0, []))


class DocumentedCountsTest(unittest.TestCase):
    """README・文書に書かれた件数が、既定の設定から数えた値と一致すること。"""

    @classmethod
    def setUpClass(cls):
        cls.counts = DocumentedCounts()

    def test_the_breakdown_adds_up_to_the_total(self):
        # 文書は「138 ＝ 7 ＋ 57 ＋ 74」と内訳も書く。数え方がずれていないことの確認
        counts = self.counts
        self.assertEqual(counts.announcements + counts.quotes + counts.weather, counts.total)
        self.assertEqual(counts.weather_sentences + counts.temp_sentences, counts.weather)
        self.assertEqual(counts.temp_sentences, counts.temp_max - counts.temp_min + 1)
        self.assertEqual(counts.total - counts.total_without_quotes, counts.quotes)

    def test_the_counts_stated_in_the_docs_match_the_code(self):
        problems = []
        for claim in documented_claims(self.counts):
            text = read_text(os.path.join(REPO_ROOT, claim.path))
            found, wrong = check_claim(text, claim.pattern, claim.expected)
            if not found:
                problems.append("{0}: {1}: 記述が見つかりません（文書の書き方が変わったなら"
                                "正規表現を直す）: {2}".format(claim.path, claim.name, claim.pattern))
            for quoted, stated in wrong:
                problems.append("{0}: {1}: 文書は {2} と書いていますが、実装から数えると {3} です: {4}"
                                .format(claim.path, claim.name, stated, claim.expected, quoted))
        self.assertEqual(problems, [])


# -- 廃止した設定キー -----------------------------------------------------------

#: 設定キーを指す書き方（``chime.config.REMOVED_KEYS`` の全キーを覆う）。
_REMOVED_KEY_TOKENS = (
    "weather_probability", "always_weather_hours", "always_quote_hours",
    "fallback_to_quote", "max_weather_chars", "extra_segment.mode",
    "weather.provider", "weather.jma",
)

#: 値や、キー名の一部だけを指す書き方（これらも廃止したものを指す）。
_REMOVED_KEY_VARIANTS = ('mode="choice"', '"choice"', "`provider`", "`jma`")

REMOVED_KEY_TOKENS = _REMOVED_KEY_TOKENS + _REMOVED_KEY_VARIANTS

#: 廃止したキーに触れる行が、必ず持つべき語。
REMOVAL_WORD = "廃止"


def lines_naming_removed_keys_without_the_removal_word(text: str) -> List[Tuple[int, str]]:
    """廃止したキーに触れているのに「廃止」と書かれていない行を、行番号付きで返す。

    そうした行は、廃止したキーを現行の設定として説明しているように読める
    （読者が ``config.json`` に書き写し、起動のたびに警告が出る）。
    """
    return [(number, line) for number, line in enumerate(text.splitlines(), start=1)
            if any(token in line for token in REMOVED_KEY_TOKENS)
            and REMOVAL_WORD not in line]


class RemovedKeyCheckerTest(unittest.TestCase):
    """検査そのものが、違反を見つけ、「廃止」と書いた行は通すこと。"""

    def test_a_line_presenting_a_removed_key_as_current_is_flagged(self):
        for line in ("| `weather_probability` | `0.0` | 天気予報が選ばれる確率 |",
                     "| `mode` | `\"both\"` | `choice` = どちらか一方を選ぶ。`extra_segment.mode` |",
                     "`mode=\"choice\"` なら確率で選ぶ",
                     "`weather.provider` を `jma` にする",
                     "| `provider` | `\"open_meteo\"` | 取得先 |",
                     "天気の取得先は `jma` でも選べる",
                     "`max_weather_chars` で文字数を絞る",
                     "`always_weather_hours` / `always_quote_hours` / `fallback_to_quote`",
                     "`weather.jma.area_code` に地域コードを書く",
                     "`mode` は \"choice\" か \"both\"",
                     ):
            with self.subTest(line=line):
                self.assertEqual(
                    lines_naming_removed_keys_without_the_removal_word(line), [(1, line)])

    def test_a_line_saying_the_key_was_removed_is_accepted(self):
        for line in ("v6.0.0 で廃止した `weather_probability` は、書いても無視される",
                     "廃止: `extra_segment.mode=\"choice\"`（`weather_hours` に一本化）",
                     "| `weather.provider` を廃止 | 起動時に警告 |"):
            with self.subTest(line=line):
                self.assertEqual(lines_naming_removed_keys_without_the_removal_word(line), [])

    def test_lines_that_do_not_name_a_removed_key_are_ignored(self):
        text = ("| `weather_hours` | `[12]` | 天気を流す時刻 |\n"
                "| `weather.open_meteo.locations` | 大津 |\n"
                "気象庁の予報文は自由文で作り置きできない\n"
                "provider という語だけでは拾わない\n")
        self.assertEqual(lines_naming_removed_keys_without_the_removal_word(text), [])

    def test_the_line_numbers_point_at_the_violating_lines(self):
        text = "正常な行\n`jma` の行\n廃止した `jma` の行\n`weather_probability` の行\n"
        self.assertEqual(
            [number for number, _ in lines_naming_removed_keys_without_the_removal_word(text)],
            [2, 4])

    def test_every_removed_config_key_is_covered_by_a_token(self):
        # 実装側で廃止するキーが増えたとき、この検査の対象にも足すことを忘れさせない
        uncovered = [key for key in chime_config.REMOVED_KEYS
                     if not any(token in key for token in _REMOVED_KEY_TOKENS)]
        self.assertEqual(uncovered, [])


class RemovedKeysInDocsTest(unittest.TestCase):
    """廃止したキーは、文書で現行の設定として書かれていないこと。"""

    def test_lines_naming_a_removed_key_say_that_it_was_removed(self):
        violations = []
        for path in current_doc_paths():
            text = read_text(path)
            for number, line in lines_naming_removed_keys_without_the_removal_word(text):
                violations.append("{0}:{1}: {2}".format(
                    os.path.relpath(path, REPO_ROOT), number, line.strip()[:100]))
        self.assertEqual(
            violations, [],
            "廃止したキーに触れる行には「{0}」と書いてください（現行の設定に読めてしまいます）"
            .format(REMOVAL_WORD))

    def test_the_docs_do_mention_the_removed_keys_as_removed(self):
        # 検査が何も拾えないまま通ってしまわないための確認。廃止の案内そのものは、
        # 利用者が journalctl の警告を見て調べに来る先として残すべき情報である
        for name in ("docs/SPECIFICATION.md", "docs/SETUP.md", "docs/KNOWLEDGE_BASE.md"):
            with self.subTest(doc=name):
                text = read_text(os.path.join(REPO_ROOT, name))
                mentions = [line for line in text.splitlines()
                            if any(token in line for token in REMOVED_KEY_TOKENS)]
                self.assertTrue(mentions, "{0} に廃止したキーの案内がありません".format(name))

    def test_the_docs_checked_exclude_only_the_development_log(self):
        names = sorted(os.path.relpath(path, REPO_ROOT) for path in current_doc_paths())
        self.assertIn("README.md", names)
        self.assertIn(os.path.join("docs", "SPECIFICATION.md"), names)
        self.assertNotIn(os.path.join("docs", "DEVELOPMENT_LOG.md"), names)


# -- 道具（--check / --status / --wait-idle / update.sh）の文書 ----------------------

README_MD = "README.md"
SETUP_MD = "docs/SETUP.md"
KNOWLEDGE_BASE_MD = "docs/KNOWLEDGE_BASE.md"
SPECIFICATION_MD = "docs/SPECIFICATION.md"
REQUIREMENTS_MD = "docs/REQUIREMENTS.md"
SECURITY_MD = "docs/SECURITY.md"
SECURITY_REVIEW_MD = "docs/SECURITY_REVIEW.md"


def doc(name: str) -> str:
    """``REPO_ROOT`` からの相対パス ``name`` の文書を読む。"""
    return read_text(os.path.join(REPO_ROOT, name))


def section(text: str, start: str, end: str) -> str:
    """``start`` から、その後に最初に現れる ``end`` の手前まで（``start`` が無ければ空文字列）。"""
    first = text.find(start)
    if first < 0:
        return ""
    last = text.find(end, first + len(start))
    return text[first:] if last < 0 else text[first:last]


def fenced_blocks(text: str) -> List[str]:
    """``` で囲まれたコードブロックの中身を、書かれた順に返す。"""
    return re.findall(r"^```[^\n]*\n(.*?)^```", text, re.MULTILINE | re.DOTALL)


def without_fenced_blocks(text: str) -> str:
    return re.sub(r"^```.*?^```", "", text, flags=re.MULTILINE | re.DOTALL)


# -- コマンドのオプション ---------------------------------------------------------

_OPTION = re.compile(r"(?<![\w-])--[a-z][a-z0-9-]*")

#: コマンドの終わり（バッククォート・パイプ・コメント・``&&``・``;``・閉じ括弧・行末）。
_COMMAND_END = re.compile(r"[`|#;)）」\n]|&&")


def options_after(text: str, program: str) -> List[Tuple[int, str]]:
    """``program`` のあとに書かれた ``--option`` を ``(行番号, オプション)`` で返す。

    オプションは、``program`` から同じ行のコマンドの終わりまでの間にあるものだけを拾う
    （``python3 campus_chime.py --check`` の `` ` `` のあとの散文は拾わない）。
    """
    found = []
    for number, line in enumerate(text.splitlines(), start=1):
        start = 0
        while True:
            index = line.find(program, start)
            if index < 0:
                break
            rest = line[index + len(program):]
            end = _COMMAND_END.search(rest)
            if end:
                rest = rest[:end.start()]
            found.extend((number, option) for option in _OPTION.findall(rest))
            start = index + len(program)
    return found


def cli_options() -> set:
    """``campus_chime.py`` の長いオプション（``--help`` を含む）。"""
    parser = cli.build_parser()
    return {option for action in parser._actions
            for option in action.option_strings if option.startswith("--")}


def shell_options(script: str) -> set:
    """シェルスクリプトの ``case`` が受ける長いオプション（行頭の ``--x)`` と ``-h|--x)``）。"""
    text = read_text(os.path.join(REPO_ROOT, "scripts", script))
    return set(re.findall(r"^\s+(?:-[a-z]\|)?(--[a-z][a-z-]*)\)", text, re.MULTILINE))


class OptionExtractionTest(unittest.TestCase):
    """検査そのものが、コマンドのオプションだけを拾うこと。"""

    def options(self, text, program="campus_chime.py"):
        return [option for _, option in options_after(text, program)]

    def test_options_after_the_program_are_found_in_order(self):
        self.assertEqual(
            self.options("python3 campus_chime.py --test-hourly 12 --backend pygame"),
            ["--test-hourly", "--backend"])

    def test_the_end_of_the_command_stops_the_search(self):
        for text in ("`python3 campus_chime.py --check` の「設定」は --foo を見る",
                     "python3 campus_chime.py --check   # --foo は別の話",
                     "python3 campus_chime.py --check && sudo systemctl restart --foo",
                     "python3 campus_chime.py --check | grep --foo",
                     "（python3 campus_chime.py --check）--foo"):
            with self.subTest(text=text):
                self.assertEqual(self.options(text), ["--check"])

    def test_a_line_without_the_program_has_no_options(self):
        self.assertEqual(self.options("journalctl -u campus_chime.service --since today"), [])

    def test_the_service_name_is_not_the_program(self):
        self.assertEqual(self.options("systemctl restart campus_chime.service --now"), [])

    def test_line_numbers_point_at_the_line(self):
        text = "説明\npython3 campus_chime.py --status\n"
        self.assertEqual(options_after(text, "campus_chime.py"), [(2, "--status")])

    def test_a_quoted_phrase_is_not_an_option(self):
        self.assertEqual(self.options('python3 campus_chime.py --say "正午をお知らせしたのだ。"'),
                         ["--say"])

    def test_the_options_of_the_cli_and_the_scripts_are_read(self):
        self.assertIn("--check", cli_options())
        self.assertIn("--help", cli_options())
        self.assertEqual(shell_options("setup.sh"), {"--help", "--no-apt", "--no-service"})
        self.assertEqual(shell_options("update.sh"), {"--help"})
        self.assertEqual(shell_options("security_check.sh"), {"--help", "--user"})
        self.assertEqual(shell_options("harden.sh"),
                         {"--help", "--confirm", "--rollback", "--rollback-pending", "--dry-run", "--force",
                          "--test-sound", "--user", "--revert-after", "--ssh-from", "--ntp-server"})


class CliOptionsInDocsTest(unittest.TestCase):
    """コマンドラインオプションが文書に載っていて、文書に書いたオプションが実在すること。"""

    #: README の使い方の一覧（コードブロック）ではなく、そのあとの説明にまとめて書く共通のオプション。
    COMMON_OPTIONS = {"--config", "--backend", "--log-level"}

    def test_every_option_is_in_the_readme_usage(self):
        usage = section(doc(README_MD), "## 7. 使い方", "## 8.")
        self.assertTrue(usage, "README に 7 章がありません")
        listing = next(block for block in fenced_blocks(usage) if "--schedule" in block)
        missing = sorted(option for option in cli_options() - {"--help"} - self.COMMON_OPTIONS
                         if option not in listing)
        self.assertEqual(missing, [], "README の使い方の一覧（7 章）に載っていません")
        for option in self.COMMON_OPTIONS:
            self.assertIn(option, usage, "README の使い方（7 章）に共通のオプションの説明がありません")

    def test_every_option_is_a_row_of_the_specification_table(self):
        table = section(doc(SPECIFICATION_MD), "### 4.11", "### 4.12")
        self.assertTrue(table, "SPECIFICATION.md に 4.11 章がありません")
        missing = sorted(option for option in cli_options() - {"--help"}
                         if "| `{0}".format(option) not in table)
        self.assertEqual(missing, [], "SPECIFICATION.md 4.11 章の表に載っていません")

    def test_the_options_in_the_requirements_table_exist_and_include_the_new_ones(self):
        table = section(doc(REQUIREMENTS_MD), "### FR-09", "### FR-10")
        listed = set(re.findall(r"^\| `(--[a-z-]+)", table, re.MULTILINE))
        self.assertEqual(sorted(listed - cli_options()), [])
        for option in ("--check", "--status", "--wait-idle", "--version", "--pause-today",
                       "--pause-until", "--pause-off", "--reason"):
            self.assertIn(option, listed, "REQUIREMENTS.md の FR-09 の表に載っていません")

    def test_the_options_written_after_the_commands_exist(self):
        programs = {"campus_chime.py": cli_options(),
                    "scripts/setup.sh": shell_options("setup.sh"),
                    "scripts/update.sh": shell_options("update.sh"),
                    "scripts/security_check.sh": shell_options("security_check.sh"),
                    "scripts/harden.sh": shell_options("harden.sh")}
        unknown = []
        for path in current_doc_paths():
            text = read_text(path)
            for program, valid in programs.items():
                for number, option in options_after(text, program):
                    if option not in valid:
                        unknown.append("{0}:{1}: {2} {3}".format(
                            os.path.relpath(path, REPO_ROOT), number, program, option))
        self.assertEqual(unknown, [], "存在しないオプションが書かれています（綴りの違い、または廃止）")


# -- ファイル・モジュールの一覧 ---------------------------------------------------------


def listed_files(directory: str, suffixes: Tuple[str, ...], prefix: str = "") -> List[str]:
    """``REPO_ROOT`` 内のフォルダにあるファイル名（``__init__.py`` と、フォルダは除く）。"""
    folder = os.path.join(REPO_ROOT, directory)
    return sorted(name for name in os.listdir(folder)
                  if name.startswith(prefix) and name.endswith(suffixes) and name != "__init__.py"
                  and os.path.isfile(os.path.join(folder, name)))


class FileListsInDocsTest(unittest.TestCase):
    """モジュール・スクリプト・テストファイルが、README と仕様書の一覧に載っていること。"""

    def setUp(self):
        self.readme = doc(README_MD)
        self.spec = doc(SPECIFICATION_MD)

    def test_the_readme_tree_lists_exactly_the_modules(self):
        tree = section(self.readme, "├── chime/", "├── assets/")
        self.assertEqual(sorted(re.findall(r"[├└]── (\w+\.py)", tree)),
                         listed_files("chime", (".py",)))

    def test_the_readme_tree_lists_exactly_the_scripts(self):
        tree = section(self.readme, "├── scripts/", "├── tests/")
        self.assertEqual(sorted(re.findall(r"[├└]── ([\w.]+\.(?:sh|py))", tree)),
                         listed_files("scripts", (".sh", ".py")))

    def test_the_specification_names_every_module(self):
        missing = [name for name in listed_files("chime", (".py",))
                   if "`chime/{0}`".format(name) not in self.spec]
        self.assertEqual(missing, [], "SPECIFICATION.md に `chime/<名前>` の記載がありません")

    def test_the_specification_names_every_script_in_its_script_section(self):
        scripts = section(self.spec, "### 4.19", "### 4.20")
        self.assertTrue(scripts, "SPECIFICATION.md に 4.19 章がありません")
        missing = [name for name in listed_files("scripts", (".sh", ".py"))
                   if "| `{0}` |".format(name) not in scripts]
        self.assertEqual(missing, [])

    def test_the_test_table_has_every_test_file_and_only_existing_ones(self):
        table = section(self.spec, "### 10.1", "### 10.2")
        listed = set(re.findall(r"`tests/(test_\w+\.py)`", table))
        self.assertEqual(sorted(listed), listed_files("tests", (".py",), prefix="test_"))


# -- 文書が指す節 -------------------------------------------------------------------

#: 見出しの番号（``## 9.``・``### 10-7.``・``### 4.11``）。
_HEADING_NUMBER = re.compile(r"^#{2,4}[ \t]+(\d+(?:[-.]\d+)*)\.?[ \t]", re.MULTILINE)

#: ``KNOWLEDGE_BASE.md 3-6``・``[SETUP.md](docs/SETUP.md) の「10-6.…``・``SETUP.md 9 章`` のように、
#: ほかの文書の名前に続けて書いた節の番号。
_QUALIFIED_REFERENCE = re.compile(
    r"(SETUP|SPECIFICATION|KNOWLEDGE_BASE|REQUIREMENTS)\.md"
    r"(?:\]\([^)]*\)|[`\])])*[ \t]*(?:の「)?(\d+(?:[-.]\d+)*)(?!\d)")

_CHAPTER_REFERENCE = re.compile(r"(\d+(?:\.\d+)?)[ \t]*章")
_SECTION_REFERENCE = re.compile(r"(?<![\w.#-])(\d+-\d+)(?![\w-])")

_DOC_FILES = {"SETUP": SETUP_MD, "SPECIFICATION": SPECIFICATION_MD,
              "KNOWLEDGE_BASE": KNOWLEDGE_BASE_MD, "REQUIREMENTS": REQUIREMENTS_MD}


def heading_numbers(text: str) -> set:
    return set(_HEADING_NUMBER.findall(text))


def dangling_references(name: str, text: str, headings: dict) -> List[str]:
    """文書 ``name`` が指している、実在しない節の番号（``headings`` は文書名 → 見出しの番号の集合）。"""
    problems = []
    for target, number in _QUALIFIED_REFERENCE.findall(text):
        if number not in headings[_DOC_FILES[target]]:
            problems.append("{0}: {1}.md の {2}".format(name, target, number))
    # 文書名のつかない番号は、その文書自身の節を指す。
    own = _QUALIFIED_REFERENCE.sub(" ", without_fenced_blocks(text))
    found = _CHAPTER_REFERENCE.findall(own)
    if name in (SETUP_MD, KNOWLEDGE_BASE_MD):
        found += _SECTION_REFERENCE.findall(own)
    problems.extend("{0}: {1}".format(name, number) for number in found
                    if number not in headings[name])
    return problems


class SectionReferenceCheckTest(unittest.TestCase):
    """検査そのものが、見出しの番号と、指している番号を取り違えないこと。"""

    HEADINGS = {name: set() for name in _DOC_FILES.values()}
    HEADINGS.update({KNOWLEDGE_BASE_MD: {"3", "3-6"}, SETUP_MD: {"9", "10", "10-7"},
                     SPECIFICATION_MD: {"3.4", "4.11"}, README_MD: {"9"}})

    def test_heading_numbers_of_every_style(self):
        text = ("# 題\n## 9. 更新\n### 10-7. 読み上げ\n### 4.11 `chime/cli.py`（責務）\n"
                "### 版のタグ\n#### FR-09 テスト\n本文 3-6 は見出しではない\n")
        self.assertEqual(heading_numbers(text), {"9", "10-7", "4.11"})

    def test_references_in_every_written_style_are_found(self):
        for text, target, number in (
                ("[docs/KNOWLEDGE_BASE.md](docs/KNOWLEDGE_BASE.md) 3-6", "KNOWLEDGE_BASE", "3-6"),
                ("[SETUP.md](docs/SETUP.md) の「10-6. WSL2 で」", "SETUP", "10-6"),
                ("`docs/SETUP.md` 9 章 B", "SETUP", "9"),
                ("[SETUP.md 10-7](SETUP.md#10-7-読み上げが無音になる)", "SETUP", "10-7"),
                ("SPECIFICATION.md 3.4 章", "SPECIFICATION", "3.4")):
            with self.subTest(text=text):
                self.assertEqual(_QUALIFIED_REFERENCE.findall(text), [(target, number)])

    def test_a_link_and_a_version_after_a_document_name_are_not_references(self):
        for text in ("| [docs/SETUP.md](docs/SETUP.md) | 再構築手順書 |",
                     "`docs/REQUIREMENTS.md` v6.0.0", "SETUP.md#10-7-読み上げ"):
            with self.subTest(text=text):
                self.assertEqual(_QUALIFIED_REFERENCE.findall(text), [])

    def test_a_missing_section_is_reported(self):
        text = "[KB](docs/KNOWLEDGE_BASE.md) 3-9 と SETUP.md 9 章 と 下の 8 章"
        self.assertEqual(
            dangling_references(README_MD, text, self.HEADINGS),
            ["README.md: KNOWLEDGE_BASE.md の 3-9", "README.md: 8"])

    def test_an_existing_section_is_not_reported(self):
        text = "KNOWLEDGE_BASE.md 3-6 と SETUP.md 10-7 と 下の 9 章"
        self.assertEqual(dangling_references(README_MD, text, self.HEADINGS), [])

    def test_the_numbers_without_a_document_name_point_at_the_document_itself(self):
        text = "（3-6）と（3-9）と 10 章と 11 章"
        self.assertCountEqual(
            dangling_references(KNOWLEDGE_BASE_MD, text, self.HEADINGS),
            ["{0}: 3-9".format(KNOWLEDGE_BASE_MD), "{0}: 10".format(KNOWLEDGE_BASE_MD),
             "{0}: 11".format(KNOWLEDGE_BASE_MD)])

    def test_dates_and_versions_in_code_blocks_are_not_section_numbers(self):
        text = "```\n時報 2026-08-27 10:00:00\n```\n本文\n"
        self.assertEqual(dangling_references(SETUP_MD, text, self.HEADINGS), [])


class SectionReferencesInDocsTest(unittest.TestCase):
    """文書が指す節（``KNOWLEDGE_BASE.md 3-6``・``4.14 章`` など）が実在すること。"""

    def test_every_referenced_section_exists(self):
        headings = {name: heading_numbers(doc(name)) for name in
                    (README_MD, SETUP_MD, KNOWLEDGE_BASE_MD, SPECIFICATION_MD, REQUIREMENTS_MD)}
        for path in current_doc_paths():
            # 上の 5 つ以外の文書（SECURITY.md など）の「N 章」も、その文書自身の見出しと照らす
            headings.setdefault(os.path.relpath(path, REPO_ROOT), heading_numbers(read_text(path)))
        problems = []
        for path in current_doc_paths():
            name = os.path.relpath(path, REPO_ROOT)
            problems.extend(dangling_references(name, read_text(path), headings))
        self.assertEqual(problems, [], "実在しない節を指しています（見出しを変えたら参照も直す）")

    def test_the_sections_the_new_tools_refer_to_exist(self):
        # 検査が何も見ないまま通ってしまわないための確認
        self.assertIn("3-6", heading_numbers(doc(KNOWLEDGE_BASE_MD)))
        self.assertIn("4.19", heading_numbers(doc(SPECIFICATION_MD)))
        self.assertIn("9", heading_numbers(doc(SETUP_MD)))
        references = _QUALIFIED_REFERENCE.findall(doc(README_MD)) + \
            _QUALIFIED_REFERENCE.findall(doc(SETUP_MD))
        self.assertIn(("KNOWLEDGE_BASE", "3-6"), references)


# -- 出力の例 -----------------------------------------------------------------------

ZONE = ZoneInfo("Asia/Tokyo")

#: 例に載せる Pi の設置場所（テストでは一時フォルダの中身を、この表記に置き換えて比べる）。
EXAMPLE_HOME = "/home/pi/campus-chime"


def _merge(base: dict, extra: dict) -> None:
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value


def _app_in(directory: str, **overrides) -> ChimeApp:
    """``directory`` の中だけに書く、音を出さない（mock）本物の ``ChimeApp``。

    読み上げのエンジンは作り置きだけにする（VOICEVOX ENGINE への通信をしない）。
    """
    data = copy.deepcopy(DEFAULT_CONFIG)
    _merge(data, overrides)
    data["state"] = {"file": os.path.join(directory, "state.json"),
                     "history_file": os.path.join(directory, "history.jsonl"),
                     "pause_file": os.path.join(directory, "pause.json")}
    data["audio"]["mock_max_seconds"] = 0
    data["tts"]["engines"] = ["prerecorded"]
    return ChimeApp(Config(data, base_dir=BASE_DIR), backend="mock")


def _event(app: ChimeApp, day: date, key: str):
    return next(event for event in app.scheduler.events_for_date(day) if event.key == key)


def _broadcast(app: ChimeApp, event, plan: PlaybackPlan) -> None:
    """``ChimeApp.run_event`` の、再生して履歴に残す部分（組み立ては呼び出し側が済ませた）。"""
    outcome = app.play_with_result(plan)
    app._record_history(event, plan, outcome)


def real_history_lines(directory: str) -> List[str]:
    """本物の組み立て・再生・履歴の追記・読み出しを通した、「直近の放送」の行（新しい順）。

    KNOWLEDGE_BASE.md 3-6 の例は、手で書いた辞書ではなく、この実装そのものが記録する
    文面でなければならない（例: 必須の音源が再生の直前に消えたときの ``PlaybackError`` の
    文面、音源ファイルが無くて積めなかった部品の名前）。ファイルは ``directory`` の
    中だけに作り、その場所は ``EXAMPLE_HOME`` の表記に置き換えて返す。
    """
    home = os.path.join(directory, "home")
    assets = os.path.join(home, "assets")
    os.makedirs(assets)

    # 10/07 10:00 時報: 鳴らせるものが 1 つも無かった（任意の部品が、再生の直前に無い）
    app = _app_in(directory)
    event = _event(app, date(2026, 10, 7), "hourly:10")
    _broadcast(app, event, PlaybackPlan(event=event, segments=[
        Segment(os.path.join(directory, "none.wav"), label="読み上げ", optional=True)]))

    # 10/07 16:57 閉館放送: 組み立てのあと、再生の直前に蛍の光のファイルが無くなった
    music = os.path.join(assets, "hotaru.mp3")
    with open(music, "wb") as handle:
        handle.write(b"x")
    app = _app_in(directory, closing={"music_file": music})
    event = _event(app, date(2026, 10, 7), "closing")
    plan = app.builder.build_closing()
    os.remove(music)
    _broadcast(app, event, plan)

    # 10/08 12:00 時報: 作り置きの無い文が、その 1 文だけ無音になった
    voices = os.path.join(directory, "voice")
    os.makedirs(voices)
    noon = "正午をお知らせしたのだ。"
    manifest = load_manifest()
    shutil.copy(os.path.join(REPO_ROOT, "assets", "voice", manifest[noon]), voices)
    with open(os.path.join(voices, "manifest.json"), "w", encoding="utf-8") as handle:
        json.dump({noon: manifest[noon]}, handle, ensure_ascii=False)
    app = _app_in(directory, tts={"prerecorded_dir": voices})
    event = _event(app, date(2026, 10, 8), "hourly:12")
    _broadcast(app, event, app.builder.build_texts([noon, "今の大津の天気はくもりなのだ。"]))

    # 10/08 16:57 閉館放送: 閉館アナウンスの音源ファイルが無く、組み立てのときに省かれた
    app = _app_in(directory, closing={"announce_file": os.path.join(assets, "announce.wav")})
    event = _event(app, date(2026, 10, 8), "closing")
    _broadcast(app, event, app.builder.build_closing())

    # 10/09 10:00 時報: 組み立てに失敗して、最小の内容（時報音だけ）で鳴った。結果は成功のまま
    app = _app_in(directory, time_signal={"output_file": os.path.join(directory, "time_signal.wav")})
    event = _event(app, date(2026, 10, 9), "hourly:10")
    with mock.patch.object(app.builder, "build", side_effect=RuntimeError("組み立ての失敗")), \
            mock.patch("chime.app.logger"):
        plan = app._build_plan(event)
    _broadcast(app, event, plan)

    # 10/09 16:57 閉館放送: すべて鳴った
    app = _app_in(directory)
    event = _event(app, date(2026, 10, 9), "closing")
    _broadcast(app, event, app.builder.build_closing())

    # 10/12 10:00 時報: 「今日だけ止める」で止めていたので、鳴らさなかった
    app = _app_in(directory)
    app.pause = PauseStore(app.pause.path, today=lambda: date(2026, 10, 12))
    app.pause.set(date(2026, 10, 12), "設備点検", now=datetime(2026, 10, 12, 9, 0, tzinfo=ZONE))
    event = _event(app, date(2026, 10, 12), "hourly:10")
    with mock.patch("chime.app.logger"):
        app._skip_if_paused(event)
    os.remove(app.pause.path)

    # 10/12 16:57 閉館放送: 閉館アナウンスのあと、蛍の光の前に停止の要求を受けて止まった
    app = _app_in(directory)
    event = _event(app, date(2026, 10, 12), "closing")
    plan = app.builder.build_closing()
    play_one = app.player.play_one

    def play_one_then_stop(segment):
        play_one(segment)
        app.stop_event.set()

    with mock.patch.object(app.player, "play_one", play_one_then_stop), \
            mock.patch("chime.app.logger"):
        _broadcast(app, event, plan)

    entries = History(os.path.join(directory, "history.jsonl")).recent(status.HISTORY_LIMIT)
    return [status.describe_entry(entry, ZONE).replace(home, EXAMPLE_HOME) for entry in entries]


def example_status(config: Config) -> status.Status:
    """SETUP.md 6-2 の例と同じ、正常な状態（2026-08-26 20:07:15。サービスは動作中）。"""
    now = datetime(2026, 8, 26, 20, 7, 15, tzinfo=ZONE)
    scheduler = Scheduler(config.section("schedule"), ZONE,
                          timesignal.lead_seconds(config.section("time_signal")),
                          clock=lambda: now)
    return status.Status(
        version="campus-chime 6.1.0 (a1b2c3d)", now=now, ntp=True, active="active",
        enabled="enabled", backend="pygame", production=True, history=[],
        upcoming=scheduler.upcoming(limit=status.UPCOMING_LIMIT),
        coverage=prerecorded_coverage(config), zone=ZONE)


def block_starting_with(text: str, first_line: str) -> str:
    """``first_line`` で始まるコードブロックの中身（無ければ空文字列）。"""
    for block in fenced_blocks(text):
        if block.startswith(first_line):
            return block
    return ""


def pi_like_install(directory: str, config_data=None) -> Config:
    """``directory`` に、Pi の設置場所（正常な状態）を再現し、その設定を返す。

    同梱の音源・作り置き・ひとこと定義はリポジトリのものへのリンク、時報音はここで生成、
    ``cache/`` は空（サービスが一度動いたあとのように、書ける状態）、``config.json`` は
    ``config_data``（省略時は空の上書き）。``--check`` の出力例と同じ表示になる。
    """
    assets = os.path.join(directory, "assets")
    os.makedirs(os.path.join(assets, "generated"))
    os.makedirs(os.path.join(directory, "cache"))
    for name in ("announce.wav", "hotaru.mp3", "quotes.json", "voice"):
        os.symlink(os.path.join(REPO_ROOT, "assets", name), os.path.join(assets, name))
    settings = DEFAULT_CONFIG["time_signal"]
    timesignal.generate_time_signal(os.path.join(assets, "generated", "time_signal.wav"),
                                    settings, DEFAULT_CONFIG["audio"]["mixer"])
    with open(os.path.join(directory, "config.json"), "w", encoding="utf-8") as handle:
        json.dump(config_data or {}, handle, ensure_ascii=False)
    return chime_config.load_config(base_dir=directory)


def check_output(config: Config) -> List[str]:
    """``--check`` の出力の行（Pi の利用者 ``pi:pi`` で実行したことにする）。"""
    out = io.StringIO()
    check.run_check(config, out, euid=1000, account="pi:pi")
    return out.getvalue().replace(config.base_dir, EXAMPLE_HOME).splitlines()


class OutputExamplesTest(unittest.TestCase):
    """文書に載せた ``--status`` / ``--check`` の出力例が、実装の出力と同じ形であること。"""

    @classmethod
    def setUpClass(cls):
        cls.config = Config(DEFAULT_CONFIG, base_dir=BASE_DIR)
        cls.sample = example_status(cls.config)
        cls.rendered = status.render_status(cls.sample, status.attention(cls.sample))
        cls.setup = doc(SETUP_MD)
        cls.knowledge_base = doc(KNOWLEDGE_BASE_MD)

    def test_the_status_example_in_setup_is_what_status_prints(self):
        block = block_starting_with(self.setup, "campus-chime ")
        self.assertTrue(block, "SETUP.md 6-2 に --status の出力例がありません")
        self.assertEqual(block.rstrip("\n"), "\n".join(self.rendered))

    def test_the_healthy_example_has_no_reason_to_check(self):
        self.assertEqual(status.attention(self.sample), [])
        self.assertEqual(self.rendered[-1], "気になる点は見つかりませんでした。")

    def test_the_status_labels_are_the_rows_of_the_real_output(self):
        labels = []
        for line in self.rendered[2:]:
            if not line:
                break
            labels.append(re.split(r"\s{2,}", line, maxsplit=1)[0])
        self.assertEqual(labels, ["現在時刻", "時刻の同期", "サービス", "自動起動", "再生方法",
                                  "作り置きの音声", "放送の休止"])
        for label in labels:
            self.assertIn("「{0}」".format(label), self.knowledge_base)

    def test_the_closing_line_of_each_tool_is_quoted_as_printed(self):
        ok = [Result(check.OK, "x")]
        self.assertEqual(summarize(ok), "結果: すべて OK です。")
        for name in (SETUP_MD, SPECIFICATION_MD):
            with self.subTest(doc=name):
                self.assertIn("結果: すべて OK です。", doc(name))
        for name in (README_MD, SETUP_MD, KNOWLEDGE_BASE_MD, SPECIFICATION_MD, REQUIREMENTS_MD):
            with self.subTest(doc=name):
                self.assertIn("気になる点は見つかりませんでした。", doc(name))

    def test_the_check_example_in_setup_is_what_check_prints(self):
        with tempfile.TemporaryDirectory() as directory:
            printed = check_output(pi_like_install(directory))
        block = block_starting_with(self.setup, "== 設定 ==")
        self.assertEqual(block.rstrip("\n").splitlines(), printed)

    def test_the_stale_config_example_in_setup_uses_lines_check_really_prints(self):
        # 旧版の既定値を丸ごと写した config.json（時刻アナウンスの文言が古い）。
        # 例は「情報」の行を省いて載せているので、載せた行がすべて実際の出力にあることを確かめる
        stale = copy.deepcopy(DEFAULT_CONFIG)
        stale["time_signal"]["announce_template"] = "{period}{hour}時をお知らせしました。"
        stale["time_signal"]["noon_template"] = "正午をお知らせしました。"
        with tempfile.TemporaryDirectory() as directory:
            printed = check_output(pi_like_install(directory, stale))
        blocks = [block for block in fenced_blocks(self.setup) if block.startswith("== 設定 ==")]
        self.assertEqual(len(blocks), 2, "SETUP.md に --check の出力例が 2 つ（6-2 と 10-7）ありません")
        omitted = "  （同じ形の「情報」が続く）"
        shown = [line for line in blocks[1].rstrip("\n").splitlines() if line != omitted]
        self.assertEqual([line for line in shown if line not in printed], [])
        self.assertIn(omitted, blocks[1])
        # 省いたのは「情報」の行だけ。NG の行（声の無い文言の一覧）は 1 行も省かない
        voices = printed[printed.index("== 作り置きの音声 =="):]
        self.assertEqual(voices[:voices.index("")], shown[shown.index("== 作り置きの音声 =="):])

    def test_the_check_example_follows_the_real_layout(self):
        headings = [heading for heading, _ in check.collect(self.config)]
        self.assertEqual(headings, ["設定", "作り置きの音声", "音源", "書き込み"])
        block = block_starting_with(self.setup, "== 設定 ==")
        self.assertTrue(block, "SETUP.md 6-2 に --check の出力例がありません")
        self.assertEqual(re.findall(r"^== (.+) ==$", block, re.MULTILINE), headings)
        self.assertEqual(block.rstrip("\n").splitlines()[-1], "結果: すべて OK です。")
        for line in block.splitlines():
            if re.match(r"^  \S", line):   # 項目の行（続きの行は、もっと深く字下げされる）
                self.assertRegex(line, r"^  (?:OK  |NG  |情報|警告)  \S", line)
        for heading in headings:
            self.assertIn("「{0}」".format(heading), self.knowledge_base)

    def test_the_marks_of_a_check_line_are_the_ones_the_docs_explain(self):
        marks = []
        for level in (check.OK, check.INFO, check.WARNING, check.NG):
            lines = render_section("見出し", [Result(level, "項目")])
            marks.append(lines[1].split()[0])
        self.assertEqual(marks, ["OK", "情報", "警告", "NG"])
        self.assertIn("`OK`・`情報`・`警告`・`NG`", self.knowledge_base)

    def test_the_history_example_is_what_status_prints(self):
        # 実装に放送させて、履歴に記録された行を読み出し、--status が表示する行と比べる
        with tempfile.TemporaryDirectory() as directory:
            lines = real_history_lines(directory)
        self.assertEqual(len(lines), status.HISTORY_LIMIT)
        self.assertIn("\n".join(lines), self.knowledge_base)

    def test_the_result_words_of_a_history_line_are_explained(self):
        words = []
        for result in RESULTS:
            line = status.describe_entry(
                {"kind": "hourly", "result": result, "at": "2026-10-08T12:00:00+09:00"}, ZONE)
            words.append(line.split()[3])
        self.assertEqual(words, ["成功", "一部のみ", "失敗", "エラー", "止めていた", "中断"])
        for word in words:
            self.assertIn("| {0} |".format(word), self.knowledge_base)

    def test_the_reasons_to_check_are_explained(self):
        def reasons(**overrides):
            values = dict(vars(self.sample))
            values.update(overrides)
            return status.attention(status.Status(**values))

        missing = type(self.sample.coverage)(total=2, missing=["x"], by_kind={})
        # 音源ファイルが無くて積めなかった部品がある放送は、結果が一部のみでも要確認にする
        dropped = dict(history=[{"result": "partial", "missing": ["閉館アナウンス"]}])
        # 内容を組み立てられず、最小のプランで鳴った放送は、結果が成功でも要確認にする
        degraded = dict(history=[{"result": "ok", "degraded": True}])
        # tts.engines に prerecorded が無いと、声がそろっていても Pi は無音になる
        silent = dict(prerecorded_enabled=False)
        # 停止要求で途中で止まった放送。結果は「中断」で、失敗とは別の理由として挙げる
        interrupted = dict(history=[{"result": "interrupted", "played": 1, "total": 2}])
        cases = (dict(ntp=False), dict(active="inactive"), dict(backend="mock"),
                 dict(history=[{"result": "failed"}]), dropped, degraded, interrupted, silent,
                 dict(coverage=missing))
        for overrides in cases:
            reason = reasons(**overrides)
            self.assertEqual(len(reason), 1, overrides)
            # 「（」の前までが、文書の表に載っている言い方
            stated = re.split(r"（|\d+ 件", reason[0])[0]
            with self.subTest(reason=reason[0]):
                self.assertIn(stated, self.knowledge_base)

    def test_the_version_examples_have_the_shape_of_the_real_output(self):
        shape = re.compile(r"campus-chime \d+\.\d+\.\d+ \((?:[0-9a-f]{7}|unknown)\)")
        with tempfile.TemporaryDirectory() as empty:
            self.assertRegex(buildinfo.version_string(empty), shape)
        examples = []
        for name in (README_MD, SETUP_MD, KNOWLEDGE_BASE_MD, SPECIFICATION_MD, REQUIREMENTS_MD):
            examples.extend(re.findall(r"campus-chime \d+\.\d+\.\d+ \([^)]*\)", doc(name)))
        self.assertTrue(examples)
        for example in examples:
            self.assertRegex(example, shape)


# -- 置き換えた手作業の確認 ---------------------------------------------------------

#: ``--check`` / ``--status`` で置き換えた、手作業の確認。文書に戻っていないこと。
REPLACED_MANUAL_CHECKS = (
    (re.compile(r"ls\s+assets/voice/\*\.wav\s*\|\s*wc\s+-l"),
     "作り置きの数え上げは --check の「作り置きの音声」"),
    (re.compile(r"grep\s+-c\s+\S+\s+config\.json"),
     "古い config.json の判定は --check の「設定」と「作り置きの音声」"),
    (re.compile(r"python3?\s+-c\s+[\"']import\s+json"),
     "設定値を読み出す python -c ではなく --check"),
    (re.compile(r"journalctl[^\n]*\|\s*grep\s+(?:廃止|既定値|合成できませんでした)"),
     "journalctl の grep ではなく --check（設定）と --status（直近の放送）"),
)


def manual_checks(text: str) -> List[Tuple[int, str]]:
    """``text`` にある、置き換えたはずの手作業の確認を ``(行番号, その行)`` で返す。"""
    return [(number, line.strip()) for number, line in enumerate(text.splitlines(), start=1)
            if any(pattern.search(line) for pattern, _ in REPLACED_MANUAL_CHECKS)]


class ManualCheckDetectionTest(unittest.TestCase):
    """検査そのものが、置き換えた手作業の確認を見つけ、ほかのコマンドは通すこと。"""

    def test_each_replaced_check_is_found(self):
        for line in ("ls assets/voice/*.wav | wc -l",
                     'grep -c "お知らせしました" config.json',
                     "python3 campus_chime.py --print-config | python3 -c \"import json,sys; x\"",
                     'journalctl -u campus_chime.service -n 50 | grep 既定値',
                     'journalctl -u campus_chime.service --since "5 min ago" | grep 廃止',
                     "journalctl -u campus_chime.service -n 50 --no-pager | grep 合成できませんでした"):
            with self.subTest(line=line):
                self.assertEqual(len(manual_checks(line)), 1)

    def test_other_commands_are_not_found(self):
        text = ("journalctl -u campus_chime.service -f\n"
                "journalctl -u campus_chime.service -p err --since -7d\n"
                "grep dtparam=audio /boot/firmware/config.txt\n"
                "python3 campus_chime.py --check\n")
        self.assertEqual(manual_checks(text), [])

    def test_line_numbers_point_at_the_line(self):
        self.assertEqual(manual_checks("説明\nls assets/voice/*.wav | wc -l\n"),
                         [(2, "ls assets/voice/*.wav | wc -l")])


class ManualChecksInDocsTest(unittest.TestCase):
    """手作業の確認を ``--check`` / ``--status`` に置き換えたままであること。"""

    def test_the_replaced_checks_are_not_in_the_docs(self):
        found = []
        for path in current_doc_paths():
            for number, line in manual_checks(read_text(path)):
                found.append("{0}:{1}: {2}".format(os.path.relpath(path, REPO_ROOT), number, line))
        self.assertEqual(found, [], "手作業の確認が戻っています（--check / --status を使う）")

    def test_the_docs_point_at_the_tools_instead(self):
        for name in (README_MD, SETUP_MD, KNOWLEDGE_BASE_MD):
            text = doc(name)
            for needle in ("--check", "--status", "bash scripts/update.sh"):
                with self.subTest(doc=name, needle=needle):
                    self.assertIn(needle, text)


class DocTestCase(unittest.TestCase):
    """文書に記述があることを確かめるテストの土台（失敗の表示に文書全体を出さない）。"""

    def assertInDoc(self, needle: str, text: str, name: str) -> None:
        if needle not in text:
            self.fail("{0} に次の記述がありません:\n{1}".format(name, needle))

    def assertNotInDoc(self, needle: str, text: str, name: str) -> None:
        if needle in text:
            self.fail("{0} に、書いてはいけない次の記述があります:\n{1}".format(name, needle))


#: 手で更新する 2 つの手順の目印（README・SETUP・KNOWLEDGE_BASE が、この言い方で書く）。
FIRST_UPDATE_MARK = "初めて更新するとき"
STOPPED_UPDATE_MARK = "途中で止まったとき"


def manual_procedures(text: str) -> Tuple[str, str]:
    """手で更新する 2 つの手順の本文を ``(初めての更新, update.sh が止まったとき)`` で返す。

    1 つ目は、``update.sh`` も ``--wait-idle`` もまだ無い版（v6.1.0 より前）から初めて更新する手順。
    2 つ目は、``update.sh`` が途中で止まって手で進める手順（すでに新しい版のコードが手元にある）。
    1 つ目は 2 つ目の目印の手前まで、2 つ目は文書の終わりまで。目印が無ければ空文字列。
    """
    first = text.find(FIRST_UPDATE_MARK)
    stopped = text.find(STOPPED_UPDATE_MARK, first + 1) if first >= 0 else -1
    if first < 0 or stopped < 0:
        return "", ""
    return text[first:stopped], text[stopped:]


class ManualProceduresTest(DocTestCase):
    """検査そのものが、2 つの手順を取り分けること。"""

    TEXT = ("前置き\n**v6.1.0 より前から初めて更新するとき**\n```\ngit pull\n```\n"
            "**update.sh が途中で止まったとき**\n```\npython3 campus_chime.py --wait-idle\n```\n")

    def test_the_two_procedures_are_split_at_the_second_mark(self):
        first, second = manual_procedures(self.TEXT)
        self.assertIn("git pull", first)
        self.assertNotIn("--wait-idle", first)
        self.assertIn("--wait-idle", second)

    def test_a_document_without_the_marks_has_no_procedures(self):
        self.assertEqual(manual_procedures("手順なし"), ("", ""))
        self.assertEqual(manual_procedures("初めて更新するとき だけ"), ("", ""))


class UpdateProcedureInDocsTest(DocTestCase):
    """更新の手順が ``update.sh`` で、手で更新する予備の手順が実在する版の動きに合っていること。"""

    UPDATE_SH = os.path.join(REPO_ROOT, "scripts", "update.sh")
    SETUP_SH = os.path.join(REPO_ROOT, "scripts", "setup.sh")

    def test_the_script_the_docs_name_exists(self):
        self.assertTrue(os.path.isfile(self.UPDATE_SH))

    def test_the_first_update_from_before_6_1_0_does_not_use_wait_idle(self):
        # --wait-idle は v6.1.0 で入った。それより前の版で実行すると
        # 「unrecognized arguments」で終了コード 2 になり、手順の最初で止まる
        for name in (README_MD, SETUP_MD, KNOWLEDGE_BASE_MD):
            with self.subTest(doc=name):
                first, _ = manual_procedures(doc(name))
                self.assertTrue(first, "{0} に「{1}」の手順がありません".format(name, FIRST_UPDATE_MARK))
                blocks = "\n".join(fenced_blocks(first))
                self.assertNotInDoc("--wait-idle", blocks, name)
                self.assertInDoc("git pull", blocks, name)
                self.assertInDoc("bash scripts/setup.sh --no-apt", blocks, name)
                self.assertLess(blocks.index("git pull"), blocks.index("bash scripts/setup.sh --no-apt"),
                                "{0}: git pull は setup.sh より先".format(name))
                # --wait-idle で待てないので、放送の時間帯を避けて実行することを伝える
                self.assertInDoc("16:55〜17:02", first, name)
                # 以降は update.sh で更新できる
                self.assertInDoc("bash scripts/update.sh", first, name)

    def test_the_procedure_for_a_stopped_update_waits_before_setup(self):
        # update.sh が止まったとき、コードはもう新しい版（--wait-idle がある）。
        # 放送の時間帯を待ってから setup.sh を実行する
        for name in (README_MD, SETUP_MD, KNOWLEDGE_BASE_MD):
            with self.subTest(doc=name):
                _, stopped = manual_procedures(doc(name))
                self.assertTrue(stopped, "{0} に「{1}」の手順がありません".format(name, STOPPED_UPDATE_MARK))
                commands = []
                for block in fenced_blocks(stopped):
                    commands.append(block)
                    if "bash scripts/setup.sh --no-apt" in block:
                        break
                joined = "\n".join(commands)
                self.assertInDoc("python3 campus_chime.py --wait-idle", joined, name)
                self.assertLess(joined.index("--wait-idle"), joined.index("bash scripts/setup.sh --no-apt"))
                # もう一度 update.sh を実行すれば続きから反映する（記録で判断する）こと
                self.assertInDoc("bash scripts/update.sh", stopped, name)

    def test_a_manual_restart_still_waits_for_the_broadcast(self):
        for name in (README_MD, SETUP_MD, KNOWLEDGE_BASE_MD):
            with self.subTest(doc=name):
                self.assertInDoc("sudo systemctl restart campus_chime.service", doc(name), name)
        self.assertInDoc("python3 campus_chime.py --wait-idle && sudo systemctl restart campus_chime.service",
                         doc(KNOWLEDGE_BASE_MD), KNOWLEDGE_BASE_MD)

    def test_the_stopping_reasons_in_setup_match_the_script(self):
        script = read_text(self.UPDATE_SH)
        table = section(doc(SETUP_MD), "| 止まる理由 | 対処 |", "\n\n")
        for reason, needle in (("root", "id -u"), ("書き換わっている", "git status --porcelain"),
                               ("持ち主が違う", "status.err"),
                               ("detached HEAD", "git symbolic-ref"), ("`git pull` できない", "--ff-only"),
                               ("360 秒待っても", "--wait-idle"),
                               ("`config.json` を読めない", "wait_status}\" -eq 2"),
                               ("`setup.sh` が失敗", "setup.sh\" --no-apt")):
            with self.subTest(reason=reason):
                self.assertIn(reason, table)
                self.assertIn(needle, script)

    def test_the_restore_advice_is_the_command_the_script_prints(self):
        # git checkout -- <ファイル> は、git add 済みの変更を戻せない（案内どおりに実行しても、
        # 次の実行で同じ理由でまた断られる）。スクリプトが案内する、HEAD の内容に戻す形を載せる
        command = "git restore --source=HEAD --staged --worktree --"
        self.assertIn(command, read_text(self.UPDATE_SH))
        table = section(doc(SETUP_MD), "| 止まる理由 | 対処 |", "\n\n")
        self.assertInDoc(command, table, SETUP_MD)
        self.assertNotInDoc("表示された `git checkout -- <ファイル>` で", table, SETUP_MD)

    def test_the_record_of_the_deployed_version_is_the_one_the_scripts_use(self):
        # update.sh は cache/deployed_commit（setup.sh が再起動に成功したときに書く）を見て、
        # すでに最新版でも「サービスが古い版のまま」を見分ける
        recorded = re.search(r'DEPLOYED_FILE="\$\{REPO_DIR\}/([\w/.]+)"', read_text(self.UPDATE_SH))
        self.assertIsNotNone(recorded)
        path = recorded.group(1)
        self.assertEqual(path, "cache/deployed_commit")
        self.assertIn("cache/deployed_commit", read_text(self.SETUP_SH))
        for name in (SPECIFICATION_MD, SETUP_MD, KNOWLEDGE_BASE_MD):
            self.assertInDoc(path, doc(name), name)

    def test_an_up_to_date_checkout_is_not_called_finished_when_the_service_is_old(self):
        for name in (SPECIFICATION_MD, SETUP_MD):
            with self.subTest(doc=name):
                self.assertInDoc("すでに最新版でも", doc(name), name)

    def test_setup_exits_with_1_when_it_withholds_the_restart(self):
        self.assertRegex(read_text(self.SETUP_SH), r'restart_withheld[^\n]*-eq 1[\s\S]*exit 1')
        steps = section(doc(SETUP_MD), "## 5. 本体を導入する", "## 6.")
        self.assertInDoc("終了コード 1", steps, SETUP_MD)
        self.assertInDoc("終了コード 1", section(doc(SPECIFICATION_MD), "### 4.19", "\n---\n"), SPECIFICATION_MD)


class TagDocsTest(unittest.TestCase):
    """版のタグの説明（人が付ける 2 つの版と、そのコマンド）が実装と食い違わないこと。"""

    @classmethod
    def setUpClass(cls):
        scripts = os.path.join(REPO_ROOT, "scripts")
        if scripts not in sys.path:
            sys.path.insert(0, scripts)
        import tag_releases
        cls.tag_releases = tag_releases

    def test_the_two_old_tags_and_the_reason_are_documented(self):
        for name in (README_MD, SPECIFICATION_MD):
            text = doc(name)
            for needle in ("v5.2.0", "v5.3.0", "GITHUB_TOKEN", "workflows"):
                with self.subTest(doc=name, needle=needle):
                    self.assertIn(needle, text)

    def test_the_command_in_the_docs_is_the_one_the_warning_prints(self):
        with tempfile.TemporaryDirectory() as not_a_repository:
            message = self.tag_releases._workflows_message(
                not_a_repository, "origin", "v5.2.0", "reason")
        head = "git fetch origin && git tag -a v5.2.0 "
        tail = " -m v5.2.0 && git push origin v5.2.0"
        self.assertIn(head, message)
        self.assertIn(tail, message)
        for name in (README_MD, SPECIFICATION_MD):
            text = doc(name)
            with self.subTest(doc=name):
                self.assertIn(head, text)
                self.assertIn(tail, text)

    def test_the_old_tag_exception_is_not_described_as_automatic(self):
        # 「手でタグを作る必要はない」と言い切ると、v5.2.0 / v5.3.0 を付け忘れる
        for name in (README_MD, SPECIFICATION_MD):
            with self.subTest(doc=name):
                self.assertNotIn("手でタグを作る必要はありません", doc(name))
                self.assertNotIn("手でタグを作る必要はなく、", doc(name))


# -- 表の形 -----------------------------------------------------------------------

def split_cells(line: str) -> List[str]:
    r"""表の 1 行を、セルに分ける（``\|`` はセルの区切りではない）。"""
    parts = re.split(r"(?<!\\)\|", line.strip())
    return [cell.strip() for cell in parts[1:-1]]


def table_blocks(text: str) -> List[List[Tuple[int, str]]]:
    """コードブロックの外にある表を、``(行番号, 行)`` の並びで返す（`|` で始まる連続した行）。"""
    blocks: List[List[Tuple[int, str]]] = []
    current: List[Tuple[int, str]] = []
    fenced = False
    for number, line in enumerate(text.splitlines(), start=1):
        if line.startswith("```"):
            fenced = not fenced
        elif not fenced and line.lstrip().startswith("|"):
            current.append((number, line))
            continue
        if current:
            blocks.append(current)
            current = []
    if current:
        blocks.append(current)
    return blocks


def ragged_rows(text: str) -> List[Tuple[int, int, int]]:
    """見出し行とセルの数が違う表の行を ``(行番号, セルの数, 見出しのセルの数)`` で返す。

    GFM は、見出しより多いセルを表示しない。2 つの行が改行なしでつながると、後ろの行が
    前の行の続きのセルになり、表示から消える。
    """
    found = []
    for block in table_blocks(text):
        expected = len(split_cells(block[0][1]))
        found.extend((number, len(split_cells(line)), expected) for number, line in block
                     if len(split_cells(line)) != expected)
    return found


class RaggedRowDetectionTest(unittest.TestCase):
    """検査そのものが、つながってしまった行を見つけ、正しい表は通すこと。"""

    def test_two_rows_glued_into_one_line_are_found(self):
        text = "| a | b |\n|---|---|\n| 1 | 2 || 3 | 4 |\n| 5 | 6 |\n"
        self.assertEqual(ragged_rows(text), [(3, 5, 2)])

    def test_a_well_formed_table_and_an_escaped_pipe_are_accepted(self):
        text = "| a | b |\n|---|---|\n| `x \\| y` | 2 |\n\n文\n\n| c |\n|---|\n| 1 |\n"
        self.assertEqual(ragged_rows(text), [])

    def test_tables_inside_code_blocks_are_ignored(self):
        text = "```\n| a | b |\n| 1 | 2 || 3 |\n```\n"
        self.assertEqual(ragged_rows(text), [])


class TablesInDocsTest(unittest.TestCase):
    """どの表の行も、見出しと同じ数のセルを持つこと（表示から消える行を作らない）。"""

    def test_no_row_has_a_different_number_of_cells_than_its_header(self):
        problems = []
        for path in current_doc_paths():
            for number, cells, expected in ragged_rows(read_text(path)):
                problems.append("{0}:{1}: セルが {2} 個（見出しは {3} 個）".format(
                    os.path.relpath(path, REPO_ROOT), number, cells, expected))
        self.assertEqual(problems, [], "改行が抜けて行がつながっています")


# -- CI の書き方 ------------------------------------------------------------------

class CiWordingInDocsTest(DocTestCase):
    """CI の ``bash -n`` の説明が、ci.yml の書き方（1 本ずつ）と合っていること。"""

    CI_YML = os.path.join(REPO_ROOT, ".github", "workflows", "ci.yml")

    def test_ci_runs_bash_n_once_per_script(self):
        # bash -n a.sh b.sh は a.sh しか調べない（b.sh は引数として渡されるだけ）
        ci = read_text(self.CI_YML)
        self.assertIn('for f in scripts/*.sh; do', ci)
        self.assertIn('bash -n "$f"', ci)
        self.assertIn("shellcheck scripts/*.sh", ci)
        self.assertIsNone(re.search(r"bash -n [^\n]*\.sh[^\n]*\.sh", ci),
                          "1 回の bash -n に複数のファイルを渡さない")

    def test_the_docs_say_every_script_is_checked_one_by_one(self):
        for name in (SPECIFICATION_MD, REQUIREMENTS_MD):
            with self.subTest(doc=name):
                text = doc(name)
                self.assertInDoc("scripts/*.sh", text, name)
                self.assertInDoc("1 本ずつ", text, name)
                self.assertInDoc("bash -n", text, name)
        # 2 本を並べて 1 回の bash -n で調べるかのような書き方は残さない
        self.assertNotInDoc("`scripts/setup.sh` と `scripts/update.sh` の構文（`bash -n`）",
                            doc(SPECIFICATION_MD), SPECIFICATION_MD)
        self.assertNotInDoc("シェルスクリプト（`scripts/setup.sh`・`scripts/update.sh`）を CI で",
                            doc(REQUIREMENTS_MD), REQUIREMENTS_MD)


# -- 文面 ------------------------------------------------------------------------

class WordingInDocsTest(DocTestCase):
    """読み違えやすい書き方を直したままであること。"""

    def test_six_minutes_is_the_update_wait_not_the_length_of_the_broadcast(self):
        # 閉館放送そのものは約 2.5 分（announce.wav 約 4 秒 + hotaru.mp3 約 139 秒）。
        # 最大約 6 分は、update.sh が放送の時間帯を待つ上限（--wait-idle の上限）
        minutes = status.WAIT_IDLE_MAX // 60
        self.assertEqual(minutes * 60, status.WAIT_IDLE_MAX)
        for name in (README_MD, SETUP_MD):
            with self.subTest(doc=name):
                text = doc(name)
                found, wrong = check_claim(text, r"`update\.sh` は最大約 (\d+) 分", (minutes,))
                self.assertEqual((found, wrong), (1, []), "{0}: update.sh が待つ最大の時間の記述".format(name))
                self.assertIsNone(re.search(r"閉館放送は[^。\n]*約 \d+ 分", text),
                                  "閉館放送そのものの長さと読める書き方")

    def test_print_config_does_not_show_the_removed_keys(self):
        # 廃止したキーは読み込むときに捨てられるので、--print-config には出ない。
        # 知らないキー（綴りの間違い）は、そのまま出る
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "config.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"extra_segment": {"mode": "choice"}, "typo_key": 1}, handle)
            shown = chime_config.load_config(path).data
        self.assertNotIn("mode", shown["extra_segment"])
        self.assertEqual(shown["typo_key"], 1)
        # README は使い方の一覧の 1 行、仕様書は 4.11 章の表の 1 行
        for name, start in ((README_MD, "python3 campus_chime.py --print-config"),
                            (SPECIFICATION_MD, "| `--print-config` |")):
            with self.subTest(doc=name):
                lines = [line for line in doc(name).splitlines() if line.startswith(start)]
                self.assertEqual(len(lines), 1, "{0} に --print-config の説明がありません".format(name))
                self.assertIn("書かれたとおり", lines[0])
                self.assertIn("廃止", lines[0])


# -- 放送の履歴 --------------------------------------------------------------------

class HistoryEntryInDocsTest(DocTestCase):
    """履歴の 1 行の項目が、仕様書の表に全部載っていること。"""

    def test_every_field_of_an_entry_is_a_row_of_the_specification_table(self):
        entry = make_entry(at=datetime(2026, 10, 8, 12, 0, tzinfo=ZONE), key="hourly:12",
                           kind="hourly", played=1, total=1, error="x", reason="休止: 点検",
                           late_seconds=211)
        table = section(doc(SPECIFICATION_MD), "### 4.16", "### 4.17")
        for field in entry:
            with self.subTest(field=field):
                self.assertInDoc("`{0}`".format(field), table, SPECIFICATION_MD)

    def test_a_part_dropped_at_build_time_makes_the_result_partial(self):
        # played == total でも、必須の部品（音源ファイル）が積めなかったなら「すべて鳴った」ではない
        entry = make_entry(at=datetime(2026, 10, 8, 16, 57, tzinfo=ZONE), key="closing",
                           kind="closing", played=1, total=1, missing=["閉館アナウンス"])
        self.assertEqual(entry["result"], "partial")
        self.assertEqual(entry["missing"], ["閉館アナウンス"])
        self.assertEqual(make_entry(at=datetime(2026, 10, 8, 16, 57, tzinfo=ZONE), key="closing",
                                    kind="closing", played=2, total=2)["result"], "ok")
        table = section(doc(SPECIFICATION_MD), "### 4.16", "### 4.17")
        self.assertInDoc("`missing`", table, SPECIFICATION_MD)
        kb = section(doc(KNOWLEDGE_BASE_MD), "### 3-6.", "\n---\n")
        self.assertInDoc("欠けた音源:", kb, KNOWLEDGE_BASE_MD)

    def test_status_shows_the_missing_parts_of_the_last_broadcast(self):
        line = status.describe_entry(
            {"kind": "closing", "result": "partial", "at": "2026-10-08T16:57:00+09:00",
             "missing": ["閉館アナウンス"]}, ZONE)
        self.assertTrue(line.endswith("欠けた音源: 「閉館アナウンス」"), line)
        self.assertInDoc("欠けた音源", section(doc(SPECIFICATION_MD), "### 4.15", "### 4.16"),
                         SPECIFICATION_MD)


# -- 設定の検査（3.5 章） ----------------------------------------------------------------

def config_paths(default=DEFAULT_CONFIG, prefix: str = "") -> List[str]:
    """既定設定の全キーを、ドット区切りのパスで列挙する（自由形式の節の中身は含めない）。"""
    free_form = {"time_signal.hour_readings", "audio.commands"}
    paths = []
    for key, value in default.items():
        path = prefix + key
        paths.append(path)
        if isinstance(value, dict) and path not in free_form:
            paths.extend(config_paths(value, path + "."))
    return paths


#: 実装に入れて、どの重大度になるかを調べる値。型の違う値・範囲外の値・巨大な値・書き方の違い。
PROBE_VALUES = (None, True, 0, -1, 1, 24, 10 ** 30, 1.5, float("nan"), "abc", "9", "LOUD",
                "%(foo)s", [], ["x"], [[1]], ["a"], [0, 7], {}, {"a": 1}, 5)


def set_at(data: dict, key: str, value) -> None:
    *parents, leaf = key.split(".")
    node = data
    for part in parents:
        node = node[part]
    node[leaf] = value


def probed_levels() -> Tuple[set, set]:
    """全キーに ``PROBE_VALUES`` を 1 つずつ入れて ``validate`` にかけ、error・warning が付いたキーの集合を返す。

    再生方式が ``mock`` のときの結果も合わせる（外部コマンドの表 ``audio.commands`` は、
    表を読む再生方式のときだけ error になり、読まない間は warning にとどまる）。
    """
    errors, warnings = set(), set()
    for backend in (DEFAULT_CONFIG["audio"]["backend"], "mock"):
        for key in config_paths():
            for value in PROBE_VALUES:
                data = copy.deepcopy(DEFAULT_CONFIG)
                data["audio"]["backend"] = backend
                set_at(data, key, copy.deepcopy(value))
                for finding in configcheck.validate(Config(data, base_dir=BASE_DIR)):
                    (errors if finding.level == configcheck.ERROR else warnings).add(finding.key)
    return errors, warnings


def rule_table(spec: str) -> List[List[str]]:
    """仕様書 3.5 章の、規則の表（``対象 | error | warning``）の行（見出しと区切りを除く）。"""
    body = section(spec, "### 3.5", "\n## 4.")
    for block in table_blocks(body):
        header = split_cells(block[0][1])
        if header[:1] == ["対象"] and len(header) == 3:
            return [split_cells(line) for _, line in block[2:]]
    return []


def keys_in(cell: str) -> set:
    """セルの中でバッククォートに囲んだ、既定設定にあるキー。"""
    known = set(config_paths())
    return {token for token in re.findall(r"`([a-z_]+(?:\.[a-z_]+)*)`", cell) if token in known}


class ConfigCheckPolicyInDocsTest(DocTestCase):
    """仕様書 3.5 章の「どの値を置き換え、どの値を警告にとどめるか」が、実装の動きと一致すること。"""

    @classmethod
    def setUpClass(cls):
        cls.spec = doc(SPECIFICATION_MD)
        cls.rows = rule_table(cls.spec)
        cls.errors, cls.warnings = probed_levels()

    def test_the_table_exists_with_a_row_for_each_kind_of_rule(self):
        self.assertGreaterEqual(len(self.rows), 6)
        for row in self.rows:
            self.assertEqual(len(row), 3)

    def test_the_keys_in_the_error_column_are_exactly_the_keys_that_can_be_errors(self):
        # 置き換わるキーの一覧は、実装と過不足なく一致させる（書き漏れると、置き換えられて
        # 驚く。書きすぎると、警告で済むはずの値を直さずに済ませる）
        documented = set()
        for row in self.rows:
            documented |= keys_in(row[1])
        self.assertEqual(sorted(documented - self.errors), [], "文書は error と書いているが、実装は error にしない")
        self.assertEqual(sorted(self.errors - documented), [], "実装は error にするが、文書に書かれていない")

    def test_the_keys_in_the_warning_column_can_really_be_warnings(self):
        documented = set()
        for row in self.rows:
            documented |= keys_in(row[2])
        self.assertTrue(documented)
        self.assertEqual(sorted(documented - self.warnings), [])

    def test_values_the_runtime_tolerates_are_kept_as_written(self):
        # 前の版が例外なく動かしていた設定は、警告にとどめて、値を置き換えない。
        # 仕様書 3.5 章は、次の例を挙げる
        tolerated = (
            ("schedule.hourly.weekdays", [0, 1, 2, 3, 4, 5, 7]),   # 土曜は鳴り続ける
            ("schedule.hourly.skip_hours", [12, 24]),              # 休みにした 12 時は、休みのまま
            ("schedule.hourly.start_hour", "9"),                   # 数値の書き方の違い
            ("schedule.closing.minute", 55.0),
            ("schedule.hourly.end_hour", 24),                      # 範囲外の時刻は鳴らさないだけ
            ("schedule.hourly", None),                             # 時報を null にしたら、鳴らない
            ("weather.open_meteo.locations", [{"label": "x", "latitude": 99, "longitude": 0}]),
            ("time_signal.announce_template", "{foo}時"),          # 既定の文言に切り替わる
        )
        for key, value in tolerated:
            with self.subTest(key=key):
                data = copy.deepcopy(DEFAULT_CONFIG)
                set_at(data, key, value)
                config = Config(data, base_dir=BASE_DIR)
                fixed, errors = configcheck.sanitized(config)
                self.assertEqual(errors, [])
                self.assertEqual(fixed.data, config.data)
                self.assertTrue(configcheck.validate(config), "警告は出る")
                self.assertInDoc("`{0}`".format(key), section(self.spec, "### 3.5", "\n## 4."), SPECIFICATION_MD)

    def test_only_the_broken_elements_of_a_list_are_removed(self):
        broken = (
            ("schedule.hourly.skip_hours", [12, "x"], [12]),
            ("schedule.hourly.weekdays", [0, [1], 2], [0, 2]),
            ("schedule.closing.weekdays", [4, {"a": 1}], [4]),
            ("audio.commands", {"wav": ["aplay", "{path}"], "mp3": 5}, {"wav": ["aplay", "{path}"]}),
        )
        for key, value, expected in broken:
            with self.subTest(key=key):
                data = copy.deepcopy(DEFAULT_CONFIG)
                set_at(data, key, value)
                fixed, errors = configcheck.sanitized(Config(data, base_dir=BASE_DIR))
                self.assertEqual([finding.key for finding in errors], [key])
                node = fixed.data
                for part in key.split("."):
                    node = node[part]
                self.assertEqual(node, expected)
        text = section(self.spec, "### 3.5", "\n## 4.")
        self.assertInDoc("その要素だけ", text, SPECIFICATION_MD)

    def test_a_check_that_fails_by_itself_is_a_warning_and_does_not_stop_startup(self):
        broken = lambda config: 1 / 0  # noqa: E731
        with mock.patch.object(configcheck, "_check_timezone", broken):
            findings = configcheck.validate(Config(DEFAULT_CONFIG, base_dir=BASE_DIR))
        self.assertEqual([finding.level for finding in findings], [configcheck.WARNING])
        self.assertInDoc("検査できませんでした", self.spec, SPECIFICATION_MD)

    def test_the_limits_in_the_table_are_the_ones_in_the_code(self):
        claims = [
            Claim(SPECIFICATION_MD, "時報の時刻を調べる範囲の上限",
                  r"調べる範囲（`end_hour` − `start_hour` \+ 1）が ([\d,]+) 件を超える",
                  ("{0:,}".format(configcheck._MAX_HOUR_SPAN),)),
            Claim(SPECIFICATION_MD, "セグメントの間の無音の上限",
                  r"`audio\.gap_ms` が負、または ([\d,]+) ミリ秒を超える",
                  ("{0:,}".format(configcheck._MAX_GAP_MS),)),
            Claim(SPECIFICATION_MD, "気温の読み上げ文の数の上限（警告）",
                  r"気温の読み上げ文が (\d+) 件を超える", (configcheck._MAX_TEMP_VALUES,)),
            Claim(SPECIFICATION_MD, "待機の分割単位の下限", r"`schedule\.max_sleep_seconds` が (\d+) 未満",
                  (next(rule.minimum for rule in configcheck._NUMBERS
                        if rule.key == "schedule.max_sleep_seconds"),)),
        ]
        problems = []
        for claim in claims:
            found, wrong = check_claim(doc(claim.path), claim.pattern, claim.expected)
            if not found:
                problems.append("{0}: 記述が見つかりません: {1}".format(claim.name, claim.pattern))
            problems.extend("{0}: {1}".format(claim.name, quoted) for quoted, _ in wrong)
        self.assertEqual(problems, [])


# -- 点検（--check）の直し方 ---------------------------------------------------------

class CheckFixInDocsTest(DocTestCase):
    """``--check`` の「直し方」の形が、文書に載せたものと同じであること。"""

    def test_a_missing_folder_gets_mkdir_and_a_non_recursive_chown(self):
        # まだ無い場所には、その 1 つだけを作って渡す。実在する祖先（/ や /var/lib）は巻き込まない
        target = EXAMPLE_HOME + "/cache"
        fix = check._directory_fix(target, EXAMPLE_HOME, ["state.file"], "pi:pi", 1000)
        self.assertEqual(fix, "sudo mkdir -p {0} && sudo chown pi:pi {0}".format(target))
        self.assertNotIn("-R", fix)
        for name in (SPECIFICATION_MD, KNOWLEDGE_BASE_MD):
            with self.subTest(doc=name):
                self.assertInDoc(fix, doc(name), name)

    def test_an_existing_folder_owned_by_someone_else_gets_a_recursive_chown(self):
        with tempfile.TemporaryDirectory() as directory:
            owner = os.getuid() if hasattr(os, "getuid") else 0
            fix = check._directory_fix(directory, directory, ["state.file"], "pi:pi", owner + 1)
        self.assertEqual(fix, "sudo chown -R pi:pi {0}".format(directory))
        shown = EXAMPLE_HOME + "/cache"
        for name in (SPECIFICATION_MD, KNOWLEDGE_BASE_MD):
            with self.subTest(doc=name):
                self.assertInDoc("sudo chown -R pi:pi " + shown, doc(name), name)

    def test_an_os_directory_is_never_given_to_the_service_user(self):
        fix = check._directory_fix("/var/lib", "/var/lib", ["tts.cache_dir"], "pi:pi", 1000)
        self.assertNotIn("chown", fix)
        self.assertIn("OS の場所", fix)
        for name in (SPECIFICATION_MD, KNOWLEDGE_BASE_MD):
            with self.subTest(doc=name):
                self.assertInDoc("OS の場所", doc(name), name)

    def test_the_documented_sound_checks_are_the_ones_the_code_makes(self):
        claims = [Claim(SPECIFICATION_MD, "MP3 の最小の大きさ", r"(\d+) バイトに満たない MP3",
                        (check.MIN_MP3_BYTES,))]
        for claim in claims:
            found, wrong = check_claim(doc(claim.path), claim.pattern, claim.expected)
            self.assertEqual((found, wrong), (1, []), claim.name)

    def test_the_check_does_not_report_root_owned_files_that_the_service_can_replace(self):
        # state.json は一時ファイルに書いて置き換えるので、root 所有のファイルが残っていても、
        # 置き場所のフォルダに書ければ困らない。文書も「所有者の NG」を載せない
        for name in (SPECIFICATION_MD, SETUP_MD, KNOWLEDGE_BASE_MD, REQUIREMENTS_MD):
            with self.subTest(doc=name):
                self.assertNotInDoc("root が所有するもの", doc(name), name)
                self.assertNotInDoc("root 所有のものはありません", doc(name), name)
                self.assertNotInDoc("root 所有のものが残っていないか", doc(name), name)


# -- 再点検で見つかった記述の食い違い -----------------------------------------------------

UPDATE_SH = os.path.join(REPO_ROOT, "scripts", "update.sh")
SETUP_SH = os.path.join(REPO_ROOT, "scripts", "setup.sh")


def stopping_table_reasons(text: str) -> List[str]:
    """SETUP.md 9 章 A の「止まる理由」の表の、止まる理由のセル（上から順）。"""
    body = section(text, "| 止まる理由 | 対処 |", "\n\n")
    return [split_cells(line)[0] for line in body.splitlines()[2:]]


#: 元の版へ戻す手順を表示する条件（コードを更新した回だけ）を述べた言い方。
ROLLBACK_CONDITION = re.compile(r"コード(?:が|を)更新(?:された|した)")
#: 元の版へ戻す手順に触れた文。
ROLLBACK_MENTION = re.compile(r"元の版(?:へ|への)戻(?:す|し)")


def rollback_paragraphs(text: str) -> List[str]:
    """元の版へ戻す手順に触れた段落・箇条書き 1 項目・表の 1 行（コードブロックの中は除く）。"""
    pieces = re.split(r"\n\s*\n|\n(?=[-*] |\d+\. |\|)", without_fenced_blocks(text))
    return [piece for piece in pieces if ROLLBACK_MENTION.search(piece)]


#: 元の版へ戻す手順を説明した箇所（文書, 節の始まり, 節の終わり）。
ROLLBACK_SECTIONS = (
    (README_MD, "## 9. 更新のしかた", "### 手で更新するとき"),
    (SETUP_MD, "## 9. 更新のしかた", "### B."),
    (KNOWLEDGE_BASE_MD, "### 3-3.", "### 3-4."),
    (SPECIFICATION_MD, "### 4.19", "\n---\n"),
    (REQUIREMENTS_MD, "### FR-13", "\n---\n"),
)


class RollbackMentionDetectionTest(unittest.TestCase):
    """検査そのものが、段落・箇条書き・表の行を取り分け、コードブロックの中は見ないこと。"""

    def test_paragraphs_list_items_and_table_rows_are_split(self):
        text = ("前置き\n\n- 元の版へ戻す手順は表示するだけ\n- 別の項目\n\n"
                "| 元の版へ戻す手順 | 表の行 |\n| 別の行 | 別 |\n\n```\n元の版へ戻す手順\n```\n")
        self.assertEqual(rollback_paragraphs(text),
                         ["- 元の版へ戻す手順は表示するだけ", "| 元の版へ戻す手順 | 表の行 |"])

    def test_the_condition_is_recognised_in_the_phrasings_the_docs_use(self):
        for phrase in ("コードが更新されたときだけ", "コードを更新した回の終わりに"):
            self.assertTrue(ROLLBACK_CONDITION.search(phrase), phrase)
        self.assertIsNone(ROLLBACK_CONDITION.search("最後に表示します"))


class UpdateStopTableTest(DocTestCase):
    """SETUP.md 9 章 A の「止まる理由」の表と、その前後の数え方・原因の分け方が実装と合っていること。"""

    def test_the_row_counts_written_beside_the_table_are_the_real_counts(self):
        # 行を足したのに「上の 4 つ」のままだった（実際は 5 行あった）
        text = doc(SETUP_MD)
        reasons = stopping_table_reasons(text)
        boundary = next((index for index, reason in enumerate(reasons) if "360 秒" in reason), -1)
        self.assertGreater(boundary, 0, "表の「360 秒待っても終わらない」の行が見つかりません")
        self.assertEqual(re.findall(r"上の (\d+) つは", text), [str(boundary)])
        self.assertEqual(re.findall(r"下の (\d+) つは", text), [str(len(reasons) - boundary)])

    def test_every_cause_of_a_failed_pull_that_the_script_tells_apart_has_a_row(self):
        script = read_text(UPDATE_SH)
        table = section(doc(SETUP_MD), "| 止まる理由 | 対処 |", "\n\n")
        for cause in ("network", "disk", "permission", "untracked"):
            with self.subTest(cause=cause):
                self.assertIn("pull_problem=" + cause, script)
        # 表が git の表示として挙げる語は、スクリプトが見分けに使う語と同じ
        for word in ("Permission denied", "insufficient permission", "would be overwritten",
                     "No space left on device", "Read-only file system", "Input/output error",
                     "Disk quota exceeded"):
            with self.subTest(word=word):
                self.assertIn(word, script)
                self.assertIn(word, table)
        self.assertIn("sudo chown -R ${owner_user", script)
        self.assertInDoc("sudo chown -R pi:pi /home/pi/campus-chime", table, SETUP_MD)
        self.assertInDoc("ネットワーク", table, SETUP_MD)

    def test_the_disk_row_names_the_checks_the_script_shows(self):
        # 空き容量の不足・読み取り専用の SD カードを、ネットワークや権限の問題と取り違えさせない
        script = read_text(UPDATE_SH)
        shown = section(script, "    disk)", "    untracked)")
        rows = [line for line in section(doc(SETUP_MD), "| 止まる理由 | 対処 |", "\n\n").splitlines()
                if "No space left on device" in line]
        self.assertEqual(len(rows), 1)
        for command in ("df -h", "dmesg"):
            with self.subTest(command=command):
                self.assertIn(command, shown)
                self.assertIn(command, rows[0])
        for needle in ("SD カード", "ネットワークの問題ではない"):
            with self.subTest(needle=needle):
                self.assertIn(needle, rows[0])

    def test_a_disk_problem_is_recognised_before_a_permission_word(self):
        # 容量の不足や読み取り専用は、持ち主を直しても直らない。権限の語句と一緒に出ても権限と案内しない
        script = read_text(UPDATE_SH)
        self.assertLess(script.index("pull_problem=disk"), script.index("pull_problem=permission"))
        self.assertInDoc("権限より先に", section(doc(SPECIFICATION_MD), "### 4.19", "\n---\n"), SPECIFICATION_MD)

    def test_the_network_row_counts_the_pull_rows_below_it(self):
        reasons = stopping_table_reasons(doc(SETUP_MD))
        network = next((index for index, reason in enumerate(reasons)
                        if reason.startswith("`git pull` できない（ネットワーク")), -1)
        self.assertGreaterEqual(network, 0, "表の「ネットワークにつながらない」の行が見つかりません")
        below = [reason for reason in reasons[network + 1:] if reason.startswith("`git pull` できない")]
        self.assertEqual(re.findall(r"下の (\d+) つに当てはまらない", reasons[network]), [str(len(below))])

    def test_the_other_docs_name_the_same_causes(self):
        command = "sudo chown -R pi:pi /home/pi/campus-chime"
        for name in (README_MD, KNOWLEDGE_BASE_MD):
            with self.subTest(doc=name):
                self.assertInDoc(command, doc(name), name)
                self.assertInDoc("df -h", doc(name), name)
        spec = section(doc(SPECIFICATION_MD), "### 4.19", "\n---\n")
        for needle in ("権限", "Git 管理外のファイル", "ネットワーク", "ディスク", "No space left on device",
                       "Read-only file system"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, spec, SPECIFICATION_MD)
        for name in (REQUIREMENTS_MD,):
            fr13 = section(doc(name), "### FR-13", "\n---\n")
            self.assertInDoc("権限", fr13, name)
            self.assertInDoc("ディスク", fr13, name)

    def test_the_readme_stop_list_names_every_cause_of_a_failed_pull(self):
        readme = doc(README_MD)
        stop_list = next((line for line in readme.splitlines() if "何も変えずに**理由を表示して止まります" in line), "")
        self.assertTrue(stop_list, "README に、止まる条件の一覧がありません")
        for needle in ("ネットワーク", "権限", "Git 管理外", "ディスク"):
            with self.subTest(needle=needle):
                self.assertIn(needle, stop_list)
        causes = next((paragraph for paragraph in readme.split("\n\n") if paragraph.startswith("`git pull` が止まる原因")), "")
        for needle in ("No space left on device", "Read-only file system", "df -h", "dmesg", "SD カード"):
            with self.subTest(needle=needle):
                self.assertIn(needle, causes)

    def test_a_partly_applied_pull_is_not_called_unchanged(self):
        # 権限やディスクで失敗した pull は途中まで進むことがある。スクリプトも「何も変更していません」と言わない
        script = read_text(UPDATE_SH)
        for label, start, end, word in (("権限", "    permission)", "    disk)", "Permission denied"),
                                        ("ディスク", "    disk)", "    untracked)", "No space left on device")):
            with self.subTest(cause=label):
                self.assertNotIn("何も変更していません", section(script, start, end))
                table = section(doc(SETUP_MD), "| 止まる理由 | 対処 |", "\n\n")
                rows = [line for line in table.splitlines() if word in line]
                self.assertEqual(len(rows), 1)
                self.assertIn("途中", rows[0])
        lead = re.search(r"上の \d+ つは、\*\*何も変えずに\*\*止まります（[^）]*）", doc(SETUP_MD))
        self.assertIsNotNone(lead, "表の前の文に、途中まで進むことがある場合の断りがありません")
        for needle in ("権限", "ディスク"):
            self.assertIn(needle, lead.group(0))

    def test_the_hand_off_when_the_config_is_unreadable_is_worded_like_the_script(self):
        # 急いで setup.sh を手で実行しても、config.json を読めないままでは反映されない
        sentence = "設定を読めないままでは、setup.sh もサービスを再起動しません"
        self.assertIn(sentence, read_text(UPDATE_SH))
        table = section(doc(SETUP_MD), "| 止まる理由 | 対処 |", "\n\n")
        self.assertRegex(table, r"`?setup\.sh`? もサービスを再起動しない")

    def test_the_rollback_is_described_as_shown_only_when_the_code_changed(self):
        # 続きから反映する回（コードが最新）は、元の版へ戻す手順を表示しない。
        # 「最後に、元の版へ戻す手順を表示します」と無条件に書くと、読者は止まった回の表示を捨ててしまう
        script = read_text(UPDATE_SH)
        calls = len(re.findall(r"^\s+print_rollback\b", script, re.MULTILINE))
        guarded = re.findall(r'if \[ "\$\{code_changed\}" -eq 1 \]; then\n\s+print_rollback\b', script)
        self.assertEqual((calls, len(guarded)), (3, 3), "戻す手順の表示は、コードを更新した回だけ")
        problems = []
        for name, start, end in ROLLBACK_SECTIONS:
            mentions = rollback_paragraphs(section(doc(name), start, end))
            self.assertTrue(mentions, "{0} に元の版へ戻す手順の説明がありません".format(name))
            problems.extend("{0}: {1}".format(name, piece.strip()[:60]) for piece in mentions
                            if not ROLLBACK_CONDITION.search(piece))
        self.assertEqual(problems, [], "コードを更新した回にだけ表示することを書いていません")

    def test_the_readme_tells_the_reader_to_keep_the_rollback_of_the_stopped_run(self):
        readme = doc(README_MD)
        self.assertNotInDoc("最後に、元の版へ戻す手順を表示します", readme, README_MD)
        self.assertInDoc("止まった回の表示", readme, README_MD)


class SetupWithoutServiceTest(DocTestCase):
    """設定ファイルを読めないときの ``setup.sh`` は、``--no-service`` でも終了コード 1 で終わること。"""

    def test_the_script_exits_1_after_the_service_step_whether_or_not_it_ran(self):
        script = read_text(SETUP_SH)
        skipped = script.index("--no-service が指定されたため")
        guard = script.index('if [ "${check_status}" -eq 2 ]; then\n  log "導入は途中です"')
        self.assertLess(skipped, guard)
        self.assertIn("exit 1", script[guard:script.index('log "完了"')])

    def test_the_docs_do_not_exempt_no_service(self):
        spec = section(doc(SPECIFICATION_MD), "### 4.19", "\n---\n")
        steps = section(doc(SETUP_MD), "## 5. 本体を導入する", "## 6.")
        for name, text in ((SPECIFICATION_MD, spec), (SETUP_MD, steps), (README_MD, doc(README_MD))):
            with self.subTest(doc=name):
                self.assertInDoc("--no-service", text, name)
        self.assertRegex(spec, r"`--no-service` を付けても[^。]*終了コード 1")
        self.assertRegex(steps, r"`--no-service` を付けても[^。]*終了コード 1")
        self.assertRegex(doc(README_MD), r"`--no-service` を付けても[^。]*終了コード 1")


class HourReadingsInDocsTest(DocTestCase):
    """``time_signal.hour_readings`` が表でないとき・空のときの読み方が、仕様書のとおりであること。"""

    def reading(self, value, hour=16):
        settings = copy.deepcopy(DEFAULT_CONFIG["time_signal"])
        settings["hour_readings"] = value
        return timesignal.hour_parts(hour, settings)["hour_reading"]

    def test_anything_that_is_not_a_table_uses_the_default_readings(self):
        for value in (None, [], 0, False, "", "x", 5, True, [1]):
            with self.subTest(value=value):
                self.assertEqual(self.reading(value), "よじ")

    def test_an_empty_table_means_no_overrides(self):
        self.assertEqual(self.reading({}), "4時")

    def test_the_specification_says_both(self):
        text = section(doc(SPECIFICATION_MD), "### 4.2 ", "### 4.3 ")
        self.assertInDoc("辞書でない値", text, SPECIFICATION_MD)
        self.assertInDoc("空の辞書 `{}`", text, SPECIFICATION_MD)


class HourSpanInDocsTest(DocTestCase):
    """時報の時刻を調べる範囲の上限（10,000,000 件）の境目と、超えたときの直し方が、仕様書のとおりであること。"""

    def config_with(self, **hourly):
        data = copy.deepcopy(DEFAULT_CONFIG)
        data["schedule"]["hourly"].update(hourly)
        return Config(data, base_dir=BASE_DIR)

    def test_the_span_is_allowed_up_to_the_limit_and_only_the_outside_hour_is_reset(self):
        limit = configcheck._MAX_HOUR_SPAN
        end = DEFAULT_CONFIG["schedule"]["hourly"]["end_hour"]
        edge = end + 1 - limit            # 範囲がちょうど上限になる start_hour
        fixed, errors = configcheck.sanitized(self.config_with(start_hour=edge))
        self.assertEqual(errors, [])
        self.assertEqual(fixed.get("schedule.hourly.start_hour"), edge)
        fixed, errors = configcheck.sanitized(self.config_with(start_hour=edge - 1))
        self.assertEqual([finding.key for finding in errors], ["schedule.hourly.start_hour"])
        self.assertEqual(fixed.get("schedule.hourly.start_hour"),
                         DEFAULT_CONFIG["schedule"]["hourly"]["start_hour"])
        self.assertEqual(fixed.get("schedule.hourly.end_hour"), end)

    def test_when_both_hours_are_outside_both_are_reset(self):
        fixed, errors = configcheck.sanitized(
            self.config_with(start_hour=-10 ** 7, end_hour=10 ** 7))
        self.assertEqual(sorted(finding.key for finding in errors),
                         ["schedule.hourly.end_hour", "schedule.hourly.start_hour"])
        self.assertEqual(fixed.get("schedule.hourly.start_hour"),
                         DEFAULT_CONFIG["schedule"]["hourly"]["start_hour"])
        self.assertEqual(fixed.get("schedule.hourly.end_hour"),
                         DEFAULT_CONFIG["schedule"]["hourly"]["end_hour"])

    def test_the_specification_states_the_boundary_and_the_reset(self):
        text = section(doc(SPECIFICATION_MD), "### 3.5", "\n## 4.")
        self.assertInDoc("10,000,000 件ちょうどまでは動かす", text, SPECIFICATION_MD)
        self.assertInDoc("0〜23 の外にあるほうの時（どちらも外なら両方）だけを既定値に戻す", text,
                         SPECIFICATION_MD)


class EnginesWithoutPrerecordedInDocsTest(DocTestCase):
    """``tts.engines`` に ``prerecorded`` が無いとき、各道具がどう言うかが、文書のとおりであること。"""

    EMPTY_ENGINES = (["voicevox"], [], "", {})

    def config_with(self, engines):
        data = copy.deepcopy(DEFAULT_CONFIG)
        data["tts"]["engines"] = engines
        return Config(data, base_dir=BASE_DIR)

    def test_the_config_check_warns_and_keeps_the_value(self):
        for engines in self.EMPTY_ENGINES:
            with self.subTest(engines=engines):
                config = self.config_with(engines)
                found = [finding for finding in configcheck.validate(config)
                         if finding.key == "tts.engines"]
                self.assertEqual([finding.level for finding in found], [configcheck.WARNING])
                fixed, errors = configcheck.sanitized(config)
                self.assertEqual(errors, [])
                self.assertEqual(fixed.data, config.data)

    def test_check_calls_the_voices_ng_even_though_all_of_them_are_on_disk(self):
        for engines in self.EMPTY_ENGINES:
            with self.subTest(engines=engines):
                voices = check.check_voices(self.config_with(engines))
                self.assertEqual(voices[0].level, check.NG)
                self.assertEqual(voices[0].title, "作り置き")
                self.assertIn("無音", voices[0].detail)

    def test_check_does_not_count_the_default_engines_as_a_problem(self):
        voices = check.check_voices(self.config_with(["prerecorded", "voicevox"]))
        self.assertEqual([result.level for result in voices], [check.OK])

    def test_the_docs_say_so(self):
        spec = doc(SPECIFICATION_MD)
        for heading, end in (("### 3.5", "\n## 4."), ("### 4.14 ", "### 4.15 "), ("### 4.15 ", "### 4.16 ")):
            with self.subTest(section=heading):
                self.assertInDoc("`tts.engines` に `prerecorded` が無い", section(spec, heading, end),
                                 SPECIFICATION_MD)
        self.assertInDoc("tts.engines", section(doc(SETUP_MD), "### 6-2.", "### 6-3."), SETUP_MD)
        self.assertInDoc("`tts.engines`", section(doc(REQUIREMENTS_MD), "### FR-11", "### FR-12"),
                         REQUIREMENTS_MD)


class VoicevoxTimeoutsInDocsTest(DocTestCase):
    """VOICEVOX ENGINE の待ち時間の上限（これを超えると起動が例外になる）が、設定の検査と仕様書で一致すること。"""

    KEYS = ("tts.voicevox.timeout_seconds", "tts.voicevox.probe_timeout_seconds")

    def errors_for(self, key, value):
        data = copy.deepcopy(DEFAULT_CONFIG)
        set_at(data, key, value)
        return [finding.key for finding in configcheck.validate(Config(data, base_dir=BASE_DIR))
                if finding.level == configcheck.ERROR]

    def test_a_timeout_beyond_the_socket_limit_is_an_error_and_the_limit_itself_is_not(self):
        limit = configcheck._MAX_TIMEOUT_SECONDS
        for key in self.KEYS:
            for value, expected in ((9e9, []), (limit, []), (limit + 1, [key]), (1e12, [key]),
                                    (-1e12, [key]), (2.5, [])):
                with self.subTest(key=key, value=value):
                    self.assertEqual(self.errors_for(key, value), expected)

    def test_the_limit_is_what_the_socket_accepts(self):
        # 上限の値はソケットに渡せ、1 つ超えると OverflowError になる（文書が理由に挙げる動き）
        import socket
        probe = socket.socket()
        try:
            probe.settimeout(configcheck._MAX_TIMEOUT_SECONDS)
            with self.assertRaises(OverflowError):
                probe.settimeout(configcheck._MAX_TIMEOUT_SECONDS * 2)
        finally:
            probe.close()

    def test_the_specification_states_the_limit(self):
        spec = doc(SPECIFICATION_MD)
        found, wrong = check_claim(spec, r"`tts\.voicevox\.probe_timeout_seconds` の絶対値が ([\d,]+) 秒を超える",
                                   ("{0:,}".format(configcheck._MAX_TIMEOUT_SECONDS),))
        self.assertEqual((found, wrong), (1, []))
        self.assertInDoc("読み上げエンジンの状態を調べられませんでした",
                         section(spec, "### 4.10 ", "### 4.11 "), SPECIFICATION_MD)
        self.assertIn("読み上げエンジンの状態を調べられませんでした",
                      read_text(os.path.join(REPO_ROOT, "chime", "app.py")))


class WeatherTimeoutInDocsTest(DocTestCase):
    """``weather.timeout_seconds`` がソケットの受けられない値のときは、警告にとどめて置き換えないこと。

    天気予報の取得は例外になるが、放送を組み立てる側が受け止めて、天気予報を飛ばすだけで放送を続ける
    （VOICEVOX ENGINE の待ち時間と違い、起動も放送も止まらない）。
    """

    KEY = "weather.timeout_seconds"

    def levels_for(self, value):
        data = copy.deepcopy(DEFAULT_CONFIG)
        set_at(data, self.KEY, value)
        return [finding.level for finding in configcheck.validate(Config(data, base_dir=BASE_DIR))
                if finding.key == self.KEY]

    def test_a_timeout_beyond_the_socket_limit_is_a_warning_and_the_limit_itself_is_not_reported(self):
        limit = configcheck._MAX_TIMEOUT_SECONDS
        for value, expected in ((9e9, []), (limit, []), (2.5, []),
                                (limit + 1, [configcheck.WARNING]), (1e12, [configcheck.WARNING]),
                                (-1e12, [configcheck.WARNING])):
            with self.subTest(value=value):
                self.assertEqual(self.levels_for(value), expected)

    def test_a_value_that_cannot_be_read_as_a_number_is_still_an_error(self):
        for value in (None, "abc", [1]):
            with self.subTest(value=value):
                self.assertEqual(self.levels_for(value), [configcheck.ERROR])

    def test_the_value_is_kept_as_written(self):
        data = copy.deepcopy(DEFAULT_CONFIG)
        set_at(data, self.KEY, 1e12)
        config = Config(data, base_dir=BASE_DIR)
        fixed, errors = configcheck.sanitized(config)
        self.assertEqual(errors, [])
        self.assertEqual(fixed.data, config.data)

    def test_the_specification_puts_it_in_the_warning_column_with_the_same_limit(self):
        spec = doc(SPECIFICATION_MD)
        row = next(cells for cells in rule_table(spec) if "tts.voicevox.probe_timeout_seconds" in cells[1])
        claim = "`weather.timeout_seconds` の絶対値が"
        self.assertIn(claim, row[2])
        self.assertNotIn(claim, row[1])
        found, wrong = check_claim(spec, r"`weather\.timeout_seconds` の絶対値が ([\d,]+) 秒を超える",
                                   ("{0:,}".format(configcheck._MAX_TIMEOUT_SECONDS),))
        self.assertEqual((found, wrong), (1, []))
        self.assertInDoc("天気予報が流れない", section(spec, "### 3.5", "\n## 4."), SPECIFICATION_MD)

    def test_the_reading_guide_says_so(self):
        guide = section(doc(KNOWLEDGE_BASE_MD), "### 3-6.", "\n---\n")
        warnings = next(line for line in guide.splitlines() if line.startswith("- **警告（置き換えない）の例。**"))
        errors = next(line for line in guide.splitlines() if line.startswith("- **NG（置き換える）になるのは"))
        self.assertIn("weather.timeout_seconds", warnings)
        self.assertNotIn("weather.timeout_seconds", errors)


class CommandsAsOneStringInDocsTest(DocTestCase):
    """``audio.commands`` の項目を 1 つの文字列で書いたときの扱いが、仕様書のとおりであること。"""

    def test_a_string_entry_is_an_error_and_only_that_entry_is_replaced(self):
        data = copy.deepcopy(DEFAULT_CONFIG)
        data["audio"]["commands"] = {".wav": "aplay -q {path}",
                                     ".mp3": ["mpg123", "-q", "{path}"],
                                     ".ogg": "ogg123 {path}"}
        fixed, errors = configcheck.sanitized(Config(data, base_dir=BASE_DIR))
        self.assertEqual([finding.key for finding in errors], ["audio.commands"])
        self.assertEqual(fixed.get("audio.commands"), {
            ".wav": DEFAULT_CONFIG["audio"]["commands"][".wav"],     # 既定の項目に置き換える
            ".mp3": ["mpg123", "-q", "{path}"]})                      # 読める項目はそのまま。.ogg は取り除く

    def test_an_empty_string_and_a_list_of_strings_are_not_errors(self):
        for command in ("", [], ["aplay", "-q", "{path}"]):
            with self.subTest(command=command):
                data = copy.deepcopy(DEFAULT_CONFIG)
                data["audio"]["commands"] = {".wav": command}
                self.assertEqual([finding for finding in configcheck.validate(
                    Config(data, base_dir=BASE_DIR)) if finding.level == configcheck.ERROR], [])

    def commands_findings(self, backend):
        data = copy.deepcopy(DEFAULT_CONFIG)
        data["audio"]["backend"] = backend
        data["audio"]["commands"] = {".wav": "aplay -q {path}"}
        config = Config(data, base_dir=BASE_DIR)
        return config, [finding for finding in configcheck.validate(config) if finding.key == "audio.commands"]

    def test_a_string_entry_is_an_error_only_when_the_table_can_be_read(self):
        # 表を読むのは外部コマンドの再生だけ。auto は pygame が無いときに外部コマンドで再生する
        for backend in ("command", "auto", "aplay", "Command"):
            with self.subTest(backend=backend):
                config, found = self.commands_findings(backend)
                self.assertEqual([finding.level for finding in found], [configcheck.ERROR])
                self.assertNotEqual(configcheck.sanitized(config)[0].data, config.data)

    def test_a_string_entry_is_only_a_warning_when_the_backend_never_reads_the_table(self):
        # 壊れていても、読まない間はランタイムが動く。置き換えず、書いたとおりにする（v6.0.0 と同じ動き）
        for backend in ("mock", "pygame", "MOCK"):
            with self.subTest(backend=backend):
                config, found = self.commands_findings(backend)
                self.assertEqual([finding.level for finding in found], [configcheck.WARNING])
                self.assertIn("mock か pygame", found[0].message)
                fixed, errors = configcheck.sanitized(config)
                self.assertEqual(errors, [])
                self.assertEqual(fixed.data, config.data)

    def test_the_specification_says_what_happens(self):
        text = section(doc(SPECIFICATION_MD), "### 3.5", "\n## 4.")
        self.assertInDoc("1 つの文字列で書いた", text, SPECIFICATION_MD)
        self.assertInDoc("その拡張子の既定の項目に置き換え", text, SPECIFICATION_MD)
        sanitized_row = next(line for line in doc(SPECIFICATION_MD).splitlines()
                             if line.startswith("| `sanitized(config)`"))
        self.assertIn("既定の項目に置き換え", sanitized_row)

    def test_the_specification_says_the_table_is_an_error_only_for_the_backends_that_read_it(self):
        spec = doc(SPECIFICATION_MD)
        row = next(cells for cells in rule_table(spec) if cells[0] == "外部コマンドの表")
        for needle in ("`command`", "`auto`"):
            with self.subTest(column="error", needle=needle):
                self.assertIn(needle, row[1])
        for needle in ("`audio.backend`", "`mock`", "`pygame`", "置き換えない"):
            with self.subTest(column="warning", needle=needle):
                self.assertIn(needle, row[2])
        self.assertNotEqual(row[2], "なし", "再生方式が mock / pygame の間は、警告にとどめる")
        notes = section(spec, "表の補足:", "\n起動時は")
        self.assertInDoc("`audio.commands` も同じ", notes, SPECIFICATION_MD)
        section_row = next(cells for cells in rule_table(spec) if cells[0].startswith("節"))
        self.assertIn("`audio.backend` が `mock` / `pygame` の間", section_row[1])
        failures = next(line for line in spec.splitlines()
                        if line.startswith("| 設定値が、ランタイムが動けない値（error。"))
        self.assertIn("`audio.backend` が `mock` / `pygame` でないとき", failures)

    def test_the_reading_guide_lists_it_among_the_ng_values(self):
        guide = section(doc(KNOWLEDGE_BASE_MD), "### 3-6.", "\n---\n")
        self.assertInDoc("外部コマンド", guide, KNOWLEDGE_BASE_MD)
        errors = next(line for line in guide.splitlines() if line.startswith("- **NG（置き換える）になるのは"))
        warnings = next(line for line in guide.splitlines() if line.startswith("- **警告（置き換えない）の例。**"))
        # 再生方式が mock / pygame の間は表を読まないので、警告にとどまる
        self.assertIn("`audio.commands`", errors)
        self.assertIn("`mock` / `pygame`", errors)
        self.assertIn("`audio.commands`", warnings)
        self.assertIn("今は audio.backend が mock か pygame なので使われませんが", guide)


class CoverageLimitsInDocsTest(DocTestCase):
    """作り置きの数え上げの上限（件数・文字数・書式指定の幅）が、実装の定数と文書で一致すること。"""

    def test_the_limits_in_the_specification_are_the_constants(self):
        spec = doc(SPECIFICATION_MD)
        claims = (
            ("文字数の上限", r"既定は ([\d,]+) 文字（`MAX_COVERAGE_CHARS`）",
             ("{0:,}".format(phrases.MAX_COVERAGE_CHARS),)),
            ("書式指定の幅の上限", r"書式指定の幅や桁数は (\d+)（`MAX_FORMAT_SPEC`）まで",
             (phrases.MAX_FORMAT_SPEC,)),
            ("設定の検査が警告にする幅", r"書式指定の幅や桁数（[^）]*）が (\d+) を超える",
             (configcheck._MAX_FORMAT_SPEC,)),
        )
        for name, pattern, expected in claims:
            with self.subTest(name=name):
                found, wrong = check_claim(spec, pattern, expected)
                self.assertEqual((found, wrong), (1, []))

    def test_the_two_modules_agree_on_the_width(self):
        self.assertEqual(configcheck._MAX_FORMAT_SPEC, phrases.MAX_FORMAT_SPEC)

    def test_a_huge_width_or_label_is_refused_before_it_is_built(self):
        data = copy.deepcopy(DEFAULT_CONFIG)
        data["weather"]["enabled"] = False
        data["weather"]["sentence_weather"] = "{label:>200000000}"
        config = Config(data, base_dir=BASE_DIR)
        with self.assertRaises(phrases.CoverageTooLarge) as caught:
            phrases.coverage(config, lambda text: None)
        self.assertIn("weather.sentence_weather", str(caught.exception))
        data["weather"]["sentence_weather"] = DEFAULT_CONFIG["weather"]["sentence_weather"]
        data["weather"]["open_meteo"]["locations"] = [
            {"label": "あ" * 3_000_000, "latitude": 35, "longitude": 135}]
        with self.assertRaises(phrases.CoverageTooLarge):
            phrases.coverage(Config(data, base_dir=BASE_DIR), lambda text: None)

    def test_the_docs_describe_what_the_tools_show_for_a_refused_count(self):
        # 利用者に例外の型名は見せない（--status）。--check は「数えられません」の NG
        spec = doc(SPECIFICATION_MD)
        self.assertInDoc("数え上げを省", section(spec, "### 4.12 ", "### 4.13 "), SPECIFICATION_MD)
        self.assertInDoc("数えられません", section(spec, "### 4.14 ", "### 4.15 "), SPECIFICATION_MD)
        self.assertInDoc("数えられません", section(spec, "### 4.15 ", "### 4.16 "), SPECIFICATION_MD)


class DegradedBroadcastInDocsTest(DocTestCase):
    """簡易の内容（最小のプラン）で鳴った放送を、``--status`` が成功のまま見逃さないこと。"""

    def test_the_history_line_carries_the_note(self):
        entry = {"kind": "hourly", "result": "ok", "at": "2026-10-09T10:00:00+09:00", "degraded": True}
        line = status.describe_entry(entry, ZONE)
        self.assertTrue(line.endswith(status.DEGRADED_NOTE), line)
        self.assertEqual(status.DEGRADED_NOTE, "簡易の内容で放送")
        entry["degraded"] = False
        self.assertNotIn(status.DEGRADED_NOTE, status.describe_entry(entry, ZONE))

    def test_the_last_broadcast_being_degraded_is_a_reason_to_check(self):
        sample = example_status(Config(DEFAULT_CONFIG, base_dir=BASE_DIR))
        values = dict(vars(sample))
        values["history"] = [{"result": "ok", "degraded": True}]
        reasons = status.attention(status.Status(**values))
        self.assertEqual(len(reasons), 1)
        values["history"] = [{"result": "ok", "degraded": True}, {"result": "ok"}]
        self.assertEqual(len(status.attention(status.Status(**values))), 1)
        values["history"] = [{"result": "ok"}, {"result": "ok", "degraded": True}]
        self.assertEqual(status.attention(status.Status(**values)), [])

    def test_the_docs_explain_the_note_and_the_reason(self):
        for name in (SPECIFICATION_MD, KNOWLEDGE_BASE_MD):
            with self.subTest(doc=name):
                self.assertInDoc(status.DEGRADED_NOTE, doc(name), name)
        self.assertInDoc("簡易の内容", section(doc(SPECIFICATION_MD), "### 4.15 ", "### 4.16 "), SPECIFICATION_MD)
        self.assertInDoc("簡易の内容", section(doc(REQUIREMENTS_MD), "### FR-12", "### FR-13"), REQUIREMENTS_MD)


#: MPEG-1 Layer III・128 kbps・44.1 kHz・パディングなしのフレーム 1 つ（417 バイト）。
MPEG_FRAME = b"\xff\xfb\x90\x00" + bytes(413)


def id3v2_tag(body: int) -> bytes:
    """中身が ``body`` バイト（0 埋め）の ID3v2.3 タグ（ヘッダー 10 バイトを含む）。"""
    size = bytes([(body >> 21) & 0x7F, (body >> 14) & 0x7F, (body >> 7) & 0x7F, body & 0x7F])
    return b"ID3\x03\x00\x00" + size + bytes(body)


def id3v2_total_length(data: bytes) -> int:
    """``data`` の先頭にある ID3v2 タグの全長（ヘッダー 10 バイトを含む）。"""
    sizes = data[6:10]
    return 10 + ((sizes[0] << 21) | (sizes[1] << 14) | (sizes[2] << 7) | sizes[3])


class Mp3AndStickyChecksInDocsTest(DocTestCase):
    """``--check`` の MP3 の確かめ方と、sticky ビットのフォルダの扱いが、文書のとおりであること。"""

    def test_a_cut_hotaru_is_ng_and_the_whole_file_is_not(self):
        source = os.path.join(REPO_ROOT, "assets", "hotaru.mp3")
        self.assertIsNone(check._sound_problem(source))
        with open(source, "rb") as handle:
            data = handle.read()
        self.assertGreater(len(data), 100_000)
        with tempfile.TemporaryDirectory() as directory:
            cut = os.path.join(directory, "hotaru.mp3")
            for size in (check.MIN_MP3_BYTES, 50_000, len(data) // 2, len(data) - 1):
                with self.subTest(size=size):
                    with open(cut, "wb") as handle:
                        handle.write(data[:size])
                    self.assertIsNotNone(check._sound_problem(cut))

    def test_the_trailing_data_the_docs_allow_is_accepted(self):
        # 同梱の蛍の光は、末尾に ID3v1 タグ（最後の 128 バイト）が付いている。それを外した本体で確かめる
        source = os.path.join(REPO_ROOT, "assets", "hotaru.mp3")
        with open(source, "rb") as handle:
            data = handle.read()
        self.assertEqual(data[-128:-125], b"TAG")
        body = data[:-128]
        id3v1 = b"TAG" + bytes(125)
        padding = bytes(check._MP3_MAX_PADDING)
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "hotaru.mp3")
            for name, content, ok in (("タグなし", body, True), ("ID3v1", body + id3v1, True),
                                      ("0 埋め", body + padding, True),
                                      ("0 埋めと ID3v1", body + padding + id3v1, True),
                                      ("0 埋めが長すぎる", body + padding + bytes(1), False),
                                      ("フレームでないデータ", body + b"XYZ" * 10, False)):
                with self.subTest(tail=name):
                    with open(path, "wb") as handle:
                        handle.write(content)
                    problem = check._sound_problem(path)
                    self.assertEqual(problem is None, ok, problem)

    def test_a_tag_with_no_frames_behind_it_is_ng(self):
        # 電源断で、大きさは記録されたのに、先頭のブロック（ID3 タグ）しかディスクに届かなかったファイル。
        # ファイルの先頭は ID3 で、大きさも足りているので、先頭と大きさの確かめだけでは通ってしまう
        source = os.path.join(REPO_ROOT, "assets", "hotaru.mp3")
        with open(source, "rb") as handle:
            data = handle.read()
        tag_end = id3v2_total_length(data)
        self.assertEqual(data[tag_end], 0xFF, "同梱の蛍の光は、ID3 タグの直後からフレームが始まる")
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "hotaru.mp3")
            for name, content in (
                    ("先頭の 4096 バイトだけ", data[:4096] + bytes(len(data) - 4096)),
                    ("先頭の 8192 バイトだけ", data[:8192] + bytes(len(data) - 8192)),
                    ("ID3 タグの終わりまで", data[:tag_end] + bytes(len(data) - tag_end)),
                    ("ID3 タグだけ", data[:tag_end]),
                    ("関係のないデータ", data[:tag_end] + b"XYZ" * 10000)):
                with self.subTest(written=name):
                    with open(path, "wb") as handle:
                        handle.write(content)
                    problem = check._sound_problem(path)
                    self.assertIsNotNone(problem)
                    self.assertIn("途中で切れているか壊れています", problem)

    def test_the_frames_may_start_later_than_the_tag_end_only_within_the_search_range(self):
        # タグの大きさに数えられていない 0 埋めが挟まる MP3 もある。仕様書の範囲の内なら正常、外なら NG
        frames = MPEG_FRAME * 12
        near, far = check._MP3_FRAME_SEARCH_BYTES - len(frames), check._MP3_FRAME_SEARCH_BYTES + 1
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "x.mp3")
            for gap, ok in ((0, True), (5000, True), (near, True), (far, False)):
                with self.subTest(gap=gap):
                    with open(path, "wb") as handle:
                        handle.write(id3v2_tag(1000) + bytes(gap) + frames)
                    problem = check._sound_problem(path)
                    self.assertEqual(problem is None, ok, problem)

    def test_stacked_id3v2_tags_are_skipped_up_to_the_documented_number(self):
        frames = MPEG_FRAME * 12
        cut = frames[:-5]
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "x.mp3")
            for count in range(1, check._ID3V2_MAX_TAGS + 1):
                for name, body, ok in (("すべて書けた", frames, True), ("最後が切れた", cut, False)):
                    with self.subTest(tags=count, written=name):
                        with open(path, "wb") as handle:
                            handle.write(id3v2_tag(20) * count + body)
                        problem = check._sound_problem(path)
                        self.assertEqual(problem is None, ok, problem)

    def test_the_specification_describes_the_walk_and_its_limits(self):
        spec = section(doc(SPECIFICATION_MD), "### 4.14 ", "### 4.15 ")
        for needle in ("フレームをファイルの終わりまで", "ID3v1", "APEv2", "ID3 タグのあとにフレームが無い"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, spec, SPECIFICATION_MD)
        claims = (
            ("0 埋めの上限", r"(\d+) バイトまでの 0 埋め", (check._MP3_MAX_PADDING,)),
            ("タグのあとにフレームを探す範囲", r"タグの直後から ([\d,]+) バイトの範囲",
             ("{0:,}".format(check._MP3_FRAME_SEARCH_BYTES),)),
            ("読み飛ばす ID3v2 タグの数", r"重なっていても (\d+) つまで", (check._ID3V2_MAX_TAGS,)),
        )
        for name, pattern, expected in claims:
            with self.subTest(claim=name):
                found, wrong = check_claim(spec, pattern, expected)
                self.assertEqual((found, wrong), (1, []))

    def test_the_other_docs_no_longer_promise_more_than_they_check(self):
        # 先頭だけ・大きさだけを見ると書いても、ファイルの終わりまでたどると書いても、実装と食い違う。
        # フレームをたどること、タグのあとにフレームが無いものも見つけることを、どの文書も書く
        for name, start, end in ((SETUP_MD, "### 6-2.", "### 6-3."),
                                 (REQUIREMENTS_MD, "### FR-11", "### FR-12"),
                                 (KNOWLEDGE_BASE_MD, "### 3-6.", "\n---\n")):
            with self.subTest(doc=name):
                self.assertInDoc("フレーム", section(doc(name), start, end), name)
                self.assertInDoc("ID3 タグのあとにフレームが無い", section(doc(name), start, end), name)

    def test_the_test_table_says_what_the_check_tests_cover(self):
        row = next(line for line in doc(SPECIFICATION_MD).splitlines() if line.startswith("| `tests/test_check.py` |"))
        self.assertIn("MP3 は先頭・大きさ・フレームをファイルの終わりまでたどること", row)
        self.assertIn("ID3 タグのあとにフレームが無い", row)
        self.assertNotIn("MP3 の先頭と大きさ）", row, "先頭と大きさしか確かめない、という古い書き方が残っている")

    def test_a_sticky_directory_with_someone_elses_state_file_is_ng(self):
        with tempfile.TemporaryDirectory() as directory:
            os.chmod(directory, 0o1777)
            state = os.path.join(directory, "state.json")
            with open(state, "w", encoding="utf-8") as handle:
                handle.write("{}")
            data = copy.deepcopy(DEFAULT_CONFIG)
            data["state"]["file"] = state
            config = Config(data, base_dir=directory)
            with mock.patch.object(check, "_uid_of", return_value=0):   # 持ち主は、自分ではない
                result = check._sticky_problem(config, state, "pi:pi", 1000)
                self.assertIsNotNone(result)
                self.assertEqual(result.level, check.NG)
                self.assertIsNone(check._sticky_problem(config, state, "pi:pi", 0))   # root には当てはまらない
            with mock.patch.object(check, "_uid_of", return_value=1000):
                self.assertIsNone(check._sticky_problem(config, state, "pi:pi", 1000))
            os.chmod(directory, 0o755)
            with mock.patch.object(check, "_uid_of", return_value=0):
                self.assertIsNone(check._sticky_problem(config, state, "pi:pi", 1000))

    def test_the_docs_name_the_exception_to_the_root_owned_file_rule(self):
        for name, start, end in ((SPECIFICATION_MD, "### 4.14 ", "### 4.15 "),
                                 (KNOWLEDGE_BASE_MD, "### 3-6.", "\n---\n")):
            with self.subTest(doc=name):
                self.assertInDoc("sticky ビット", section(doc(name), start, end), name)


# -- 休館日・休止・音量・停止の文書 ---------------------------------------------------

#: 休館日と休止の出力例の「いま」（金曜 12:30）。SETUP.md 6-3・7 章と KNOWLEDGE_BASE.md の例は、この時刻の出力。
EXAMPLE_NOW = datetime(2026, 10, 30, 12, 30, tzinfo=ZONE)

#: SETUP.md 7 章の、休館日と音量の例の見出し（太字）。
CLOSURES_HEADING = "休館日を決める（学園祭・年末年始など）"
VOLUME_HEADING = "音量を絞る"


@contextlib.contextmanager
def example_clock(now: datetime = EXAMPLE_NOW):
    """``ChimeApp.now()`` を ``now`` に固定する（この間に作ったアプリの予定の計算も追従する）。"""
    with mock.patch.object(ChimeApp, "now", lambda app: now):
        yield


def printing(function, *args):
    """``function(*args)`` の ``(戻り値, 標準出力, 標準エラー出力)``。"""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        result = function(*args)
    return result, out.getvalue(), err.getvalue()


def setup_example(heading: str) -> dict:
    """SETUP.md 7 章の、太字の見出し ``heading`` の下にある JSON の例（設定の上書き）。"""
    chapter = section(doc(SETUP_MD), "## 7. 設定を変える", "\n## 8.")
    body = section(chapter, "**{0}**".format(heading), "\n**")
    blocks = [block for block in fenced_blocks(body) if block.lstrip().startswith("{")]
    assert blocks, "SETUP.md 7 章に「{0}」の JSON の例がありません".format(heading)
    return json.loads(blocks[0])


def unit_directives(text: str) -> List[str]:
    """systemd ユニットの、コメントと空行を除いた行。"""
    return [line.strip() for line in text.splitlines()
            if line.strip() and not line.strip().startswith("#")]


class ClosureAndPauseExamplesInDocsTest(DocTestCase):
    """休館日・休止の設定の例と出力の例が、実装の動きと同じであること。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = tmp.name
        clock = example_clock()
        clock.__enter__()
        self.addCleanup(clock.__exit__, None, None, None)
        self.setup = doc(SETUP_MD)
        self.knowledge_base = doc(KNOWLEDGE_BASE_MD)

    def app(self) -> ChimeApp:
        """SETUP.md 7 章の休館日の例を設定にした、一時フォルダの中だけに書くアプリ。"""
        return _app_in(self.directory, **setup_example(CLOSURES_HEADING))

    def pause(self, app: ChimeApp, *argv: str) -> str:
        """休止のコマンドを実行して、標準出力を返す（成功するはず）。"""
        args = cli.build_parser().parse_args(list(argv))
        code, out, err = printing(cli.run_pause, app, args)
        self.assertEqual((code, err), (0, ""), argv)
        return out

    def assertBlockInDoc(self, expected: str, text: str, name: str) -> None:
        blocks = [block.rstrip("\n") for block in fenced_blocks(text)]
        if expected.rstrip("\n") not in blocks:
            self.fail("{0} に、実装の出力と同じコードブロックがありません:\n{1}".format(
                name, expected.rstrip("\n")))

    # -- 設定の例 ----------------------------------------------------------------
    def test_the_closure_example_in_setup_is_read_without_a_problem_and_closes_the_days(self):
        example = setup_example(CLOSURES_HEADING)
        app = _app_in(self.directory, **example)
        self.assertEqual(app.scheduler.closures.problems, [])
        self.assertEqual(configcheck.validate(app.config), [])
        closures = example["schedule"]["closures"]
        self.assertTrue(closures["dates"] and closures["ranges"], "1 日ずつと期間の両方の例が要る")
        named = []
        for entry in closures["dates"]:
            day, name = (entry, "") if isinstance(entry, str) else (entry["date"], entry.get("name", ""))
            named.append((date.fromisoformat(day), name))
        for entry in closures["ranges"]:
            named.append((date.fromisoformat(entry["from"]), entry.get("name", "")))
            named.append((date.fromisoformat(entry["to"]), entry.get("name", "")))
        for day, name in named:
            with self.subTest(day=day.isoformat()):
                self.assertEqual(app.scheduler.events_for_date(day), [])
                self.assertEqual(app.scheduler.closures.closed_reason(day),
                                 "休館: " + name if name else "休館")

    def test_the_volume_example_in_setup_sets_every_kind_and_is_read_as_written(self):
        example = setup_example(VOLUME_HEADING)
        app = _app_in(self.directory, **example)
        self.assertEqual(configcheck.validate(app.config), [])
        volumes = example["audio"]["volume"]
        self.assertEqual(sorted(volumes), sorted(audio.SEGMENT_KINDS))
        for kind, value in volumes.items():
            with self.subTest(kind=kind):
                self.assertEqual(
                    audio.volume_for(Segment("x.wav", kind=kind), app.config.section("audio")), value)

    # -- 出力の例 ----------------------------------------------------------------
    def test_the_pause_until_and_pause_off_outputs_in_setup_are_what_the_commands_print(self):
        app = self.app()
        until = self.pause(app, "--pause-until", "2026-11-05", "--reason", "設備点検")
        self.assertBlockInDoc(until, self.setup, SETUP_MD)
        code, lifted, err = printing(cli.pause_off, app)
        self.assertEqual((code, err), (0, ""))
        self.assertBlockInDoc(lifted, self.setup, SETUP_MD)

    def test_the_pause_off_output_with_a_catch_up_in_setup_is_what_the_command_prints(self):
        # 12 時の時報（再生開始 11:59:57）の 23 秒後に戻すと、その回をサービスが追いかけて鳴らす。
        self.pause(self.app(), "--pause-until", "2026-11-05", "--reason", "設備点検")
        with example_clock(datetime(2026, 10, 30, 12, 0, 20, tzinfo=ZONE)):
            code, lifted, err = printing(cli.pause_off, self.app())
        self.assertEqual((code, err), (0, ""))
        self.assertIn("追いかけて鳴らします", lifted)
        self.assertBlockInDoc(lifted, self.setup, SETUP_MD)

    def test_the_pause_off_output_with_a_maybe_catch_up_in_setup_is_what_the_command_prints(self):
        # 12 時の時報（再生開始 11:59:57）の 108 秒後に戻す。サービスが解除に気づくまで最大 30 秒かかり、猶予（120 秒）を
        # 過ぎるかもしれないので、鳴ると約束せず「間に合えば」と言う。
        self.pause(self.app(), "--pause-until", "2026-11-05", "--reason", "設備点検")
        with example_clock(datetime(2026, 10, 30, 12, 1, 45, tzinfo=ZONE)):
            code, lifted, err = printing(cli.pause_off, self.app())
        self.assertEqual((code, err), (0, ""))
        self.assertIn("間に合えば追いかけて鳴ります", lifted)
        self.assertNotIn("サービスが追いかけて鳴らします", lifted)
        self.assertBlockInDoc(lifted, self.setup, SETUP_MD)

    def test_the_settings_examples_say_nothing_to_the_check_not_even_that_a_value_is_the_default(self):
        # 写して使う例で、既定値と同じ値を書かせない（--check が「書かなくても同じ動作です」と情報を出すため）
        examples = [("SETUP.md 休館日", setup_example(CLOSURES_HEADING)),
                    ("SETUP.md 音量", setup_example(VOLUME_HEADING))]
        advice = section(self.knowledge_base, "### 3-5.", "### 3-6.")
        blocks = [block for block in fenced_blocks(advice) if block.lstrip().startswith("{")]
        self.assertTrue(blocks, "KNOWLEDGE_BASE.md 3-5 に音量の JSON の例がありません")
        examples.append(("KNOWLEDGE_BASE.md 音量", json.loads(blocks[0])))
        for label, example in examples:
            with self.subTest(example=label), tempfile.TemporaryDirectory() as directory:
                config = pi_like_install(directory, example)
                self.assertEqual([(f.level, f.key, f.message) for f in configcheck.check_config(config)], [])
        self.assertEqual(examples[1][1], examples[2][1], "音量の例は、SETUP.md と KNOWLEDGE_BASE.md で同じ")

    def test_a_record_that_cannot_be_written_or_cleared_points_to_check_or_to_the_folder(self):
        # 文書: 書けない・消せないときは終了コード 1。場所がフォルダなら手で移す・消す案内、それ以外は --check の案内
        app = self.app()
        args = cli.build_parser().parse_args(["--pause-today"])
        with mock.patch.object(PauseStore, "set", side_effect=PermissionError(13, "Permission denied")):
            code, out, err = printing(cli.run_pause, app, args)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("休止の記録を書けませんでした", err)
        self.assertIn("--check", err)
        os.mkdir(app.pause.path)
        code, out, err = printing(cli.pause_off, app)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("休止の記録を消せませんでした", err)
        self.assertIn("フォルダ", err)
        self.assertIn("--pause-off でも消せません", err)
        for name in (SETUP_MD, KNOWLEDGE_BASE_MD):
            with self.subTest(doc=name):
                text = doc(name)
                self.assertInDoc("終了コード 1", text, name)
                self.assertInDoc("`python3 campus_chime.py --check`", text, name)
                self.assertInDoc("手で移すか消す", text, name)
        self.assertInDoc("`--check` の「書き込み」で直し方を確かめる", doc(README_MD), README_MD)

    def test_the_closure_rows_of_schedule_start_with_closed_and_no_document_calls_them_paused(self):
        # 休館日の行の頭は「休館」。「休止」は --pause-* で止めたほうの言い方で、行の頭には付けない
        code, out, err = printing(cli.show_schedule, self.app(), 8)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual([line for line in out.splitlines() if "学園祭" in line], ["  休館 2026-11-02（月） 学園祭"])
        self.assertFalse([line for line in out.splitlines() if line.lstrip().startswith("休止")], out)
        for path in current_doc_paths():
            text = read_text(path)
            with self.subTest(doc=os.path.relpath(path, REPO_ROOT)):
                self.assertIsNone(re.search(r"^ +休止 \d{4}-\d\d-\d\d|「休止 (…|日付)", text, re.MULTILINE))

    def test_the_pause_today_output_in_the_knowledge_base_is_what_the_command_prints(self):
        today = self.pause(self.app(), "--pause-today", "--reason", "点検")
        self.assertBlockInDoc(today, self.knowledge_base, KNOWLEDGE_BASE_MD)

    def test_the_schedule_with_a_pause_and_a_closure_in_setup_is_what_schedule_prints(self):
        app = self.app()
        self.pause(app, "--pause-today", "--reason", "点検")
        code, out, err = printing(cli.show_schedule, app, 5)
        self.assertEqual((code, err), (0, ""))
        self.assertBlockInDoc(out, self.setup, SETUP_MD)

    def test_the_status_while_paused_in_the_knowledge_base_is_what_status_prints(self):
        app = self.app()
        self.pause(app, "--pause-today", "--reason", "点検")

        def no_command(*args, **kwargs):
            raise FileNotFoundError("timedatectl / systemctl は使わない")

        collected = status.collect_status(app, run=no_command, production=True)
        paused = dataclasses.replace(
            collected, version="campus-chime 6.1.0 (a1b2c3d)", ntp=True, active="active",
            enabled="enabled", backend="pygame")
        self.assertEqual(status.attention(paused), [])
        self.assertBlockInDoc("\n".join(status.render_status(paused, [])), self.knowledge_base,
                              KNOWLEDGE_BASE_MD)

    def test_the_pause_line_of_check_is_what_check_prints(self):
        # KNOWLEDGE_BASE.md 3-6 の表が引く、止めているときの情報の行（書き込みの節）
        with tempfile.TemporaryDirectory() as directory:
            config = pi_like_install(directory)
            app = ChimeApp(config, backend="mock")
            # 点検は「今日」を自分で数える（アプリの時計を使わない）ので、そちらも例の日付に固定する
            # （固定しないと、例の日付を過ぎた日にテストが落ちる）
            with example_clock(), mock.patch.object(check, "_today", lambda config: EXAMPLE_NOW.date()):
                app.pause.set(date(2026, 10, 30), "点検", now=EXAMPLE_NOW)
                printed = check_output(config)
        line = next(line for line in printed if "cache/pause.json" in line)
        self.assertTrue(line.startswith("  情報  cache/pause.json"), line)
        self.assertIn("止めています: 10/30（点検）", line)
        self.assertIn("python3 campus_chime.py --pause-off", line)
        self.assertInDoc("cache/pause.json", self.knowledge_base, KNOWLEDGE_BASE_MD)


class ClosureAndPauseRulesInDocsTest(DocTestCase):
    """休館日・休止・音量・停止について、文書が実装の決まりと同じことを言っていること。"""

    #: 実装の動きと食い違うので、どの文書にも残してはいけない書き方（v6.1.0 までの記述）。
    STALE = ("再生中は止まらず", "再生中は止まらない", "約 90 秒後", "今後の版で改善予定",
             "祝日判定は未対応", "祝日・休講日の判定")

    def test_no_document_still_says_that_a_playing_broadcast_cannot_be_stopped(self):
        for path in current_doc_paths():
            text = read_text(path)
            for phrase in self.STALE:
                with self.subTest(doc=os.path.relpath(path, REPO_ROOT), phrase=phrase):
                    self.assertNotInDoc(phrase, text, os.path.relpath(path, REPO_ROOT))

    def test_the_docs_say_that_a_stop_request_stops_the_playback(self):
        # 実装: 0.05 秒ごとに確かめ、300 ミリ秒でフェードアウトして止める（1 秒に収まる）
        self.assertLess(audio.POLL_SECONDS + audio.STOP_FADEOUT_MS / 1000.0, 1.0)
        for name in (README_MD, KNOWLEDGE_BASE_MD):
            with self.subTest(doc=name):
                self.assertInDoc("1 秒ほどで止ま", doc(name), name)
        spec = doc(SPECIFICATION_MD)
        self.assertInDoc("PlaybackInterrupted", section(spec, "### 4.3", "### 4.4"), SPECIFICATION_MD)
        self.assertInDoc("`interrupted`", section(spec, "### 4.16", "### 4.17"), SPECIFICATION_MD)

    def test_every_document_says_that_public_holidays_are_not_closed_automatically(self):
        for name in (README_MD, SETUP_MD, KNOWLEDGE_BASE_MD, SPECIFICATION_MD, REQUIREMENTS_MD):
            with self.subTest(doc=name):
                self.assertInDoc("祝日は自動では休", doc(name), name)

    #: 実装より言い過ぎな書き方（止めた回は、どれも履歴に「止めていた」と残る、という約束）。実際に残るのは、
    #: 準備に入っていた回を止めたときだけで、先に止めた日の回は予定の選び直しで外すだけ。
    OVERCLAIMS = (
        "（`cache/history.jsonl` には「止めていた」と残ります）",
        "止めているあいだの放送は、`--status` の「直近の放送」に「止めていた」と残ります",
        "再生済みの記録も付けない。履歴には「止めていた」と残る。",
        "止めた回は再生済みにしない（履歴は「止めていた」）",
        "**再生済みの記録を付けず**、履歴に「止めていた」と残すこと（",
        "次の正時は鳴らず、`--status` の「直近の放送」に「止めていた」と残る",
        "「今日だけ止める」で止めた日。意図した動き。履歴には",
        "`--pause-*` で止めていた日。意図した動き",
    )

    def test_no_document_says_that_every_paused_broadcast_leaves_a_history_row(self):
        for path in current_doc_paths():
            text = read_text(path)
            for phrase in self.OVERCLAIMS:
                with self.subTest(doc=os.path.relpath(path, REPO_ROOT), phrase=phrase):
                    self.assertNotInDoc(phrase, text, os.path.relpath(path, REPO_ROOT))

    #: 「履歴に『止めていた』と残る」という書き方（残るのは、準備に入っていた回を止めたときだけ）。
    HISTORY_ROW_CLAIM = re.compile("「止めていた」(と残|の行が付)")
    PREPARING = re.compile("準備に入っていた回|再生開始の 45 秒前")

    def test_every_claim_of_a_paused_row_in_the_history_names_the_chime_being_prepared(self):
        # 言い回しを変えても、「止めていた」と残る回を、準備に入っていた回に限って書かせる
        # （先に止めた日の回は、履歴にも回ごとのログにも残らない）。限定は、同じ行の前か、同じ文の中に要る。
        seen = 0
        for name in FACT_DOCS:
            for line in doc(name).splitlines():
                for match in self.HISTORY_ROW_CLAIM.finditer(line):
                    seen += 1
                    start = line.rfind("。", 0, match.start()) + 1
                    end = line.find("。", match.end())
                    sentence = line[start:end if end >= 0 else len(line)]
                    with self.subTest(doc=name, line=line[:60]):
                        self.assertTrue(self.PREPARING.search(line[:match.start()]) or self.PREPARING.search(sentence),
                                        "{0}: 準備に入っていた回に限る書き方になっていません: {1}".format(name, sentence))
        self.assertGreaterEqual(seen, 6, "「止めていた」と残る、という記述が文書から消えています（言い換えたなら正規表現を直す）")

    def test_the_acceptance_check_of_pausing_expects_a_row_only_when_the_pause_came_late(self):
        row = next(line for line in doc(SPECIFICATION_MD).splitlines() if line.startswith("| T-18 "))
        for needle in ("先に止めたので", "「放送の休止」", "行は付かない", "再生開始の 45 秒前から"):
            with self.subTest(needle=needle):
                self.assertIn(needle, row)

    def test_every_document_says_that_only_the_broadcast_being_prepared_leaves_a_row(self):
        for name in (README_MD, SETUP_MD, KNOWLEDGE_BASE_MD, SPECIFICATION_MD, REQUIREMENTS_MD):
            with self.subTest(doc=name):
                self.assertInDoc("準備に入っていた回", doc(name), name)
        for name in (README_MD, SETUP_MD, KNOWLEDGE_BASE_MD):
            with self.subTest(doc=name):
                self.assertInDoc("先に止めた日の回は", doc(name), name)

    def test_the_docs_say_that_a_folder_in_place_of_the_record_cannot_be_cleared_by_pause_off(self):
        for name in (README_MD, SETUP_MD, KNOWLEDGE_BASE_MD):
            with self.subTest(doc=name):
                self.assertInDoc("フォルダになっているときだけは", doc(name), name)
                self.assertInDoc("`--pause-off` でも消せない", doc(name), name)

    def test_the_docs_quote_the_note_that_status_adds_to_a_record_it_cannot_use(self):
        shown = "止めていません" + status.PAUSE_UNUSABLE_NOTE
        for name in (SETUP_MD, KNOWLEDGE_BASE_MD, SPECIFICATION_MD):
            with self.subTest(doc=name):
                self.assertInDoc(shown, doc(name), name)

    def test_no_document_names_the_kind_of_site(self):
        # 設置場所の種類（図書館など）は、依頼にも設定にも書かれていない。祝日の理由は、どの施設でも通る言い方にする。
        for path in current_doc_paths():
            with self.subTest(doc=os.path.relpath(path, REPO_ROOT)):
                self.assertNotInDoc("図書館", read_text(path), os.path.relpath(path, REPO_ROOT))

    def test_the_reason_for_ringing_on_holidays_is_the_operators_decision_not_a_claim_about_the_facility(self):
        # 運用者の判断は「祝日も開館する（鳴らす）」。「祝日も開く施設があるため」のような一般論にしない
        for path in current_doc_paths():
            with self.subTest(doc=os.path.relpath(path, REPO_ROOT)):
                self.assertNotInDoc("開く施設", read_text(path), os.path.relpath(path, REPO_ROOT))
        for name in (README_MD, SETUP_MD, KNOWLEDGE_BASE_MD, SPECIFICATION_MD, REQUIREMENTS_MD):
            with self.subTest(doc=name):
                self.assertInDoc("祝日も開館", doc(name), name)
        self.assertInDoc("運用者（オーナー）の判断", section(doc(REQUIREMENTS_MD), "### FR-05", "### FR-06")
                         + section(doc(REQUIREMENTS_MD), "## 2.7", "\n## 3"), REQUIREMENTS_MD)

    def test_the_docs_say_whether_check_warns_about_a_wait_as_long_as_the_grace_as_it_does(self):
        # schedule.max_sleep_seconds がスケジュールの猶予（catchup_grace_seconds）以上だと、再生開始の直前に
        # 解除した回を取りこぼす。文書は、そうなる前に --check が警告するかどうかを、実装と同じに書く
        # （警告が増えたのに「警告しない」と書いてある、警告が無いのに「警告する」と書いてある、のどちらでも落ちる）
        grace = DEFAULT_CONFIG["schedule"]["catchup_grace_seconds"]
        data = copy.deepcopy(DEFAULT_CONFIG)
        data["schedule"]["max_sleep_seconds"] = grace
        warned = [finding for finding in configcheck.validate(Config(data, base_dir=BASE_DIR))
                  if finding.key == "schedule.max_sleep_seconds" and finding.level == "warning"]
        says_warns, says_silent = "`--check` が警告", "`--check` は警告し"
        for name, marker in ((SETUP_MD, "取りこぼすことがあります"), (KNOWLEDGE_BASE_MD, "取りこぼすことがある")):
            [bullet] = [line for line in doc(name).splitlines() if marker in line and "max_sleep_seconds" in line]
            with self.subTest(doc=name):
                self.assertIn(says_warns if warned else says_silent, bullet,
                              "実装が警告する・しないことを、文書が書いていません: " + bullet)
                self.assertNotIn(says_silent if warned else says_warns, bullet,
                                 "実装が警告する・しないと、文書の書き方が違います: " + bullet)

    def test_every_description_of_status_lists_the_pause_row_and_the_closures(self):
        # 「いまの状態（版・時刻の同期・サービス・…）」と並べる文書の説明は、ヘルプと同じ項目を挙げる。
        for name in (README_MD, KNOWLEDGE_BASE_MD, SPECIFICATION_MD):
            described = re.findall(r"（版・時刻の同期[^）。]*", doc(name))
            with self.subTest(doc=name):
                self.assertTrue(described, "--status の項目の説明がありません")
                for text in described:
                    self.assertIn("放送の休止", text)
                    self.assertIn("休館日", text)

    def test_the_advice_for_silencing_a_day_is_pausing_not_stopping_the_service(self):
        advice = section(doc(KNOWLEDGE_BASE_MD), "### 3-4.", "### 3-5.")
        self.assertTrue(advice)
        for needle in ("--pause-today", "--pause-until", "--pause-off", "schedule.closures"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, advice, KNOWLEDGE_BASE_MD)
        self.assertInDoc("--pause-today", doc(SPECIFICATION_MD), SPECIFICATION_MD)
        operations = section(doc(SPECIFICATION_MD), "## 11. 運用・保守", "\n---\n")
        row = next((line for line in operations.splitlines() if line.startswith("| 放送を止める")), "")
        self.assertIn("--pause-today", row)
        self.assertIn("--pause-off", row)

    def test_the_volume_advice_is_to_fix_alsa_high_and_lower_it_in_the_app(self):
        for name, start, end in ((SETUP_MD, "### 4-2.", "### 4-3."),
                                 (KNOWLEDGE_BASE_MD, "### 3-5.", "### 3-6.")):
            advice = section(doc(name), start, end)
            with self.subTest(doc=name):
                self.assertTrue(advice)
                self.assertInDoc("高め", advice, name)
                self.assertInDoc("audio.volume", advice, name)
        self.assertInDoc("高めに固定", doc(README_MD), README_MD)

    def test_the_docs_say_that_a_command_runs_in_its_own_group_and_the_code_starts_it_so(self):
        # 仕様書: ラッパー（sh -c "aplay …"）が起こした孫の再生も止まるよう、子のグループごと止める
        self.assertIn("start_new_session=True", inspect.getsource(audio.CommandPlayer))
        self.assertIn("killpg", inspect.getsource(audio.CommandPlayer))
        row = next(line for line in doc(SPECIFICATION_MD).splitlines() if line.startswith("| `CommandPlayer`"))
        for needle in ("start_new_session=True", "グループごと", "孫の再生", "SIGKILL"):
            with self.subTest(needle=needle):
                self.assertIn(needle, row)

    def test_the_docs_say_that_the_command_backend_cannot_change_the_volume(self):
        for name in (README_MD, SETUP_MD, SPECIFICATION_MD):
            with self.subTest(doc=name):
                self.assertInDoc("音量を変えられません", doc(name), name)

    #: 文書（仕様書か運用ナレッジ）が引用する、v6.2.0 のログの文面。実装に無い文面を載せない。
    LOG_MESSAGES = (
        "休止中のため鳴らしません",
        "休止の記録があります",
        "休止の記録が変わりました",
        "休止の記録を使えません（放送は通常どおり行います）",
        "休止の記録を確かめられませんでした（放送は通常どおり行います）",
        "休館日の設定に使えない項目があります",
        "予定されたイベントがありません。",
        "分ごとに再確認します",
        "停止要求のため再生を中断しました",
        "音を出す前に停止要求を受けたため、再生済みにしません",
        "停止要求で中断",
        "再生が終わらないため打ち切りました（上限",
        "音声デバイスの初期化に失敗しました",
        "音声デバイスを初期化できませんでした",
        "command 方式では音量を変えられません",
    )

    def test_the_log_messages_the_docs_quote_exist_in_the_code(self):
        source = message_source()
        quoted = doc(SPECIFICATION_MD) + doc(KNOWLEDGE_BASE_MD)
        for message in self.LOG_MESSAGES:
            with self.subTest(message=message):
                self.assertIn(message, source, "実装にありません")
                self.assertIn(message, quoted, "仕様書にも運用ナレッジにも載っていません")

    def test_the_unit_in_the_specification_is_the_unit_file(self):
        unit = block_starting_with(section(doc(SPECIFICATION_MD), "## 6. systemd", "### 6.1"), "[Unit]")
        self.assertTrue(unit)
        service = read_text(os.path.join(REPO_ROOT, "campus_chime.service"))
        self.assertEqual(unit_directives(unit), unit_directives(service))

    def test_every_result_of_a_history_line_is_in_the_specification_table(self):
        table = section(doc(SPECIFICATION_MD), "### 4.16", "### 4.17")
        for result in RESULTS:
            with self.subTest(result=result):
                self.assertInDoc("`{0}`".format(result), table, SPECIFICATION_MD)

    def test_the_new_options_are_rows_of_the_specification_and_the_requirements_tables(self):
        options = ("--pause-today", "--pause-until", "--pause-off", "--reason")
        table = section(doc(SPECIFICATION_MD), "### 4.11", "### 4.12")
        requirements = section(doc(REQUIREMENTS_MD), "### FR-09", "### FR-10")
        for option in options:
            with self.subTest(option=option):
                self.assertInDoc("| `{0}".format(option), table, SPECIFICATION_MD)
                self.assertInDoc("| `{0}".format(option), requirements, REQUIREMENTS_MD)

    def test_the_closure_and_pause_backlog_items_are_marked_done(self):
        backlog = section(doc(REQUIREMENTS_MD), "## 10. 将来課題", "\n---\n")
        rows = {split_cells(line)[1]: line for line in backlog.splitlines()
                if line.startswith("| ") and line[2:3].isdigit()}
        for item in ("祝日・休講日判定", "音量の設定ファイル化"):
            with self.subTest(item=item):
                self.assertIn(item, rows)
                self.assertIn("6.2.0", rows[item])
                self.assertIn("対応済み", rows[item])

    def test_the_settings_added_in_6_2_0_are_listed_as_warnings_not_as_replaced_values(self):
        added = {"schedule.closures", "schedule.closures.dates", "schedule.closures.ranges",
                 "audio.volume", "audio.volume.time_signal", "audio.volume.voice",
                 "audio.volume.music", "audio.max_segment_seconds", "state.pause_file"}
        rows = rule_table(doc(SPECIFICATION_MD))
        warned = set()
        for row in rows:
            warned |= keys_in(row[2])
        errors, warnings = probed_levels()
        self.assertEqual(sorted(added - warned), [], "仕様書 3.5 章の表の warning の欄に載っていません")
        self.assertEqual(sorted(added & errors), [], "error にならないはずの設定です")
        self.assertEqual(sorted(added - warnings), [], "warning になりうる設定のはずです")


class PausedBroadcastRecordInDocsTest(app_tests.PauseTestCase):
    """文書が言う「履歴に『止めていた』と残るのは、準備に入っていた回だけ」が、実装の動きであること。

    文書は、先に止めた日の回は履歴にも回ごとのログにも残らず、準備に入っていた回を止めたときだけ
    ``skipped`` の行とログが残る、と言う。実装がそう動くかを、本物の ``ChimeApp`` の常駐ループで確かめる。
    待機は偽物に差し替え、呼び出しを数えて、止まらないループは打ち切る。
    """

    def test_a_pause_written_before_the_chime_is_prepared_leaves_no_row_and_no_log(self):
        self.set_pause(date(2026, 10, 14), "試験")   # 止めた日は 2026-10-14（その日の 10 時の時報も外れる）

        def pass_the_chime_time_then_stop(target, interrupt):
            self.app.stop_event.set()
            return False

        self.install_sleeper(pass_the_chime_time_then_stop)
        with logs_enabled(), self.assertLogs("chime.app", level="INFO") as captured:
            self.app.run_forever()
        self.assertEqual(self.entries(), [])
        self.assertEqual([record.getMessage() for record in captured.records
                          if "休止中のため鳴らしません" in record.getMessage()], [])

    def test_the_chime_being_prepared_when_the_pause_is_written_leaves_a_skipped_row_and_a_log(self):
        event = self.scheduled()
        self.install_sleeper()
        self.set_pause(date(2026, 10, 14), "試験")
        with logs_enabled(), self.assertLogs("chime.app", level="INFO") as captured:
            self.app.run_event(event)
        entry = self.skipped_entry()
        self.assertEqual((entry["key"], entry["reason"]), (event.key, "休止: 試験"))
        self.assertTrue([record for record in captured.records
                         if "休止中のため鳴らしません" in record.getMessage()])

    def test_the_startup_list_of_upcoming_chimes_leaves_out_the_paused_days_as_the_specification_says(self):
        self.set_pause(date(2026, 10, 14), "試験")
        with logs_enabled(), self.assertLogs("chime.app", level="INFO") as captured:
            self.app._log_upcoming()
        text = "\n".join(record.getMessage() for record in captured.records)
        heading = "次回以降の予定（休止のあいだは省いています）:"
        self.assertIn(heading, text)
        self.assertNotIn("2026-10-14 10:00:00", text)
        self.assertIn(heading, doc(SPECIFICATION_MD))

    def midnight_scheduler(self, **closures) -> Scheduler:
        """0 時の時報だけを毎日鳴らす予定（0 時の時報は、前の日の 23:59:57 に鳴り始める）。"""
        settings = copy.deepcopy(DEFAULT_CONFIG["schedule"])
        settings["hourly"].update(start_hour=0, end_hour=0, weekdays=[0, 1, 2, 3, 4, 5, 6])
        settings["closing"]["enabled"] = False
        settings["closures"] = closures
        return Scheduler(settings, self.app.tzinfo, 3.0, clock=self.app.now)

    def test_a_midnight_chime_belongs_to_the_day_it_sounds_for_when_pausing(self):
        event = self.midnight_scheduler().events_for_date(date(2026, 10, 15))[0]
        self.assertEqual((event.at.date(), event.play_at.date()), (date(2026, 10, 15), date(2026, 10, 14)))
        self.set_pause(date(2026, 10, 14))     # 前の日だけを止めても、翌日の 0 時の時報は止まらない
        self.assertIsNone(self.app._pause_covering(event))
        self.set_pause(date(2026, 10, 15))     # 翌日を止めれば止まる
        self.assertIsNotNone(self.app._pause_covering(event))

    def test_a_midnight_chime_belongs_to_the_day_it_sounds_for_when_closing(self):
        day = date(2026, 10, 15)
        self.assertEqual(len(self.midnight_scheduler(dates=["2026-10-14"]).events_for_date(day)), 1)
        self.assertEqual(self.midnight_scheduler(dates=["2026-10-15"]).events_for_date(day), [])
        self.assertEqual(self.midnight_scheduler(dates=["2026-10-15"]).events_for_date(date(2026, 10, 14))[0].at.date(),
                         date(2026, 10, 14))
        for name in (SETUP_MD, KNOWLEDGE_BASE_MD, SPECIFICATION_MD):
            with self.subTest(doc=name):
                text = doc(name)
                for needle in ("23:59:57", "翌日の放送として扱"):
                    self.assertIn(needle, text, "{0} に次の記述がありません: {1}".format(name, needle))
                self.assertRegex(text, "前(の日|日)だけ", name)

    def test_the_prepare_time_the_docs_state_is_the_default_of_the_scheduler(self):
        event = self.scheduled()
        self.assertEqual((event.play_at - event.prepare_at).total_seconds(),
                         DEFAULT_CONFIG["schedule"]["prepare_lead_seconds"])


#: 文書の数を拾うときに数えない文書（変更履歴・開発履歴）。
FACT_DOCS = (README_MD, SETUP_MD, KNOWLEDGE_BASE_MD, SPECIFICATION_MD, REQUIREMENTS_MD)


def stated_numbers(pattern: str, *names: str) -> dict:
    """文書 ``names`` から ``pattern`` の最初の捕獲群を全部集める（``{文書: [数の文字列, …]}``。無い文書は入れない）。"""
    found = {}
    for name in names:
        values = re.findall(pattern, doc(name))
        if values:
            found[name] = values
    return found


def mp3_seconds(path: str) -> float:
    """MPEG-1 Layer III のフレームをたどった長さ（秒）。ID3 タグは読み飛ばす。"""
    with open(path, "rb") as handle:
        data = handle.read()
    index = 0
    if data[:3] == b"ID3":
        index = 10 + ((data[6] & 0x7F) << 21 | (data[7] & 0x7F) << 14 | (data[8] & 0x7F) << 7 | (data[9] & 0x7F))
    bitrates = {1: 32, 2: 40, 3: 48, 4: 56, 5: 64, 6: 80, 7: 96, 8: 112, 9: 128, 10: 160, 11: 192,
                12: 224, 13: 256, 14: 320}
    rates = [44100, 48000, 32000]
    total = 0.0
    while index + 4 <= len(data):
        header = int.from_bytes(data[index:index + 4], "big")
        if (header >> 21) & 0x7FF != 0x7FF:
            index += 1
            continue
        version, layer, bitrate, rate = (header >> 19) & 3, (header >> 17) & 3, (header >> 12) & 15, (header >> 10) & 3
        if version != 3 or layer != 1 or bitrate in (0, 15) or rate == 3:
            index += 1
            continue
        length = 144 * bitrates[bitrate] * 1000 // rates[rate] + ((header >> 9) & 1)
        total += 1152 / rates[rate]
        index += length
    return total


class DocumentedFactsInDocsTest(DocTestCase):
    """文書の文中に書いた数（分・回・秒）が、実装の定数・既定の設定・同梱の音源と同じであること。

    ``Claim`` は文書ごとに 1 か所の書き方を決めて数えるが、ここは書き方が文書ごとに違う数を、
    見つかった文書すべてについて確かめる（1 つの文書にも無ければ、記述が消えたとして落とす）。
    """

    def assertAllStated(self, found: dict, expected, what: str) -> None:
        self.assertTrue(found, "文書に {0} の記述が見つかりません（言い換えたなら正規表現を直す）".format(what))
        for name, values in found.items():
            for value in values:
                self.assertEqual(float(value), float(expected), "{0} の {1}".format(name, what))

    def test_the_minutes_between_rechecks_when_nothing_is_scheduled(self):
        self.assertAllStated(stated_numbers(r"(\d+) 分ごとに再確認", *FACT_DOCS),
                             NO_EVENTS_RECHECK_SECONDS // 60, "予定が無いときの再確認の間隔（分）")

    def test_the_attempts_to_open_the_audio_device_and_their_interval(self):
        self.assertAllStated(stated_numbers(r"(\d+) 回まで試す", KNOWLEDGE_BASE_MD),
                             audio.MIXER_INIT_ATTEMPTS, "音声デバイスの初期化を試す回数")
        self.assertAllStated(stated_numbers(r"(\d+) 回試しました", *FACT_DOCS),
                             audio.MIXER_INIT_ATTEMPTS, "音声デバイスの初期化を試した回数")
        self.assertAllStated(stated_numbers(r"(\d+) 秒おきに \d+ 回まで試す", KNOWLEDGE_BASE_MD),
                             audio.MIXER_INIT_RETRY_SECONDS, "初期化をやり直す間隔（秒）")

    def test_the_days_the_scheduler_looks_ahead(self):
        self.assertAllStated(stated_numbers(r"(\d+) 日先まで", *FACT_DOCS),
                             MAX_LOOKAHEAD_DAYS, "予定を探す日数")

    def test_the_seconds_after_the_start_a_late_chime_is_still_played(self):
        grace = DEFAULT_CONFIG["schedule"]["catchup_grace_seconds"]
        self.assertAllStated(stated_numbers(r"開始から (\d+) 秒以内", *FACT_DOCS), grace, "追いかけ再生の猶予（秒）")

    def test_the_seconds_after_the_start_a_chime_is_sure_to_be_caught_up_after_pause_off(self):
        # 休止を解いたとき、確実に鳴るのは、開始からの経過が「猶予 − 解除に気づくまでの長さ」に満たない回だけ。
        # それ以降の回は、サービスが気づくのが猶予に間に合えば鳴る（間に合わなければ鳴らない）
        schedule = DEFAULT_CONFIG["schedule"]
        grace, noticing = schedule["catchup_grace_seconds"], schedule["max_sleep_seconds"]
        docs = (README_MD, SETUP_MD, KNOWLEDGE_BASE_MD)
        self.assertAllStated(stated_numbers(r"開始から (\d+) 秒未満", *docs), grace - noticing, "確実に鳴る回の経過（秒）")
        self.assertAllStated(stated_numbers(r"開始から (\d+) 秒以上たった", *docs), grace - noticing,
                             "間に合えば鳴る回の経過（秒）")
        self.assertAllStated(stated_numbers(r"最大 (\d+) 秒かか", *docs), noticing, "解除に気づくまでの長さ（秒）")
        self.assertAllStated(stated_numbers(r"(\d+) 秒を過ぎ", *docs), grace, "追いかけ再生の猶予（秒）")

    def test_the_margin_added_to_a_wav_before_it_is_cut_off(self):
        margin = audio.WAV_TIMEOUT_MARGIN_SECONDS
        self.assertAllStated(stated_numbers(r"音の長さ ＋ (\d+) 秒", *FACT_DOCS), margin, "WAV の打ち切りに足す秒数")
        self.assertAllStated(stated_numbers(r"音の長さに (\d+) 秒を足した", *FACT_DOCS), margin, "WAV の打ち切りに足す秒数")

    def test_a_stop_request_stops_the_playback_in_about_one_second(self):
        for name in (README_MD, SETUP_MD, KNOWLEDGE_BASE_MD):
            self.assertInDoc("1 秒ほど", doc(name), name)
        self.assertAllStated(stated_numbers(r"(\d+) 秒ほどで止ま", *FACT_DOCS), 1, "停止にかかる秒数")
        self.assertLessEqual(audio.STOP_FADEOUT_MS / 1000.0 + audio.POLL_SECONDS, 1.0)

    def test_the_wait_for_the_service_to_stop_is_the_one_of_the_unit_file(self):
        unit = service_value("TimeoutStopSec")
        self.assertAllStated(stated_numbers(r"停止の待ち時間は (\d+) 秒", *FACT_DOCS), unit, "停止の待ち時間")
        self.assertAllStated(stated_numbers(r"TimeoutStopSec=(\d+)", *FACT_DOCS), unit, "TimeoutStopSec")

    def test_the_length_of_hotaru_is_the_length_of_the_file(self):
        seconds = mp3_seconds(os.path.join(REPO_ROOT, "assets", "hotaru.mp3"))
        stated = stated_numbers(r"約 (\d+) 秒", SETUP_MD, KNOWLEDGE_BASE_MD)
        long_ones = [(name, value) for name, values in stated.items() for value in values if int(value) > 100]
        self.assertTrue(long_ones, "蛍の光が鳴り終わる長さ（約 N 秒）の記述がありません")
        for name, value in long_ones:   # 「約 139 秒」のような、蛍の光の長さだけを対象にする
            self.assertAlmostEqual(float(value), seconds, delta=1.0, msg=name)

    def test_the_default_of_max_segment_seconds(self):
        default = DEFAULT_CONFIG["audio"]["max_segment_seconds"]
        self.assertAllStated(stated_numbers(r"max_segment_seconds`（既定 (\d+) 秒）", SETUP_MD), default,
                             "max_segment_seconds の既定")
        self.assertAllStated(stated_numbers(r"既定の (\d+) 秒として扱う", KNOWLEDGE_BASE_MD), default,
                             "max_segment_seconds の既定")

    def test_the_default_of_the_time_signal_volume(self):
        default = DEFAULT_CONFIG["time_signal"]["volume"]
        self.assertAllStated(stated_numbers(r"time_signal\.volume`?（既定 ([\d.]+)）", *FACT_DOCS), default,
                             "time_signal.volume の既定")

    def test_the_pause_commands_are_never_documented_with_sudo(self):
        for name in (README_MD, SETUP_MD, KNOWLEDGE_BASE_MD):
            text = doc(name)
            self.assertInDoc("`sudo` を付けずに", text, name)
            self.assertNotRegex(text, r"(?<!ずに)`sudo` を付けて(?!ずに)[^。\n]*(--pause|休止)", name)
            self.assertNotRegex(text, r"sudo python3 campus_chime\.py --pause", name)

    def test_the_mp3_length_reader_counts_frames(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tone.mp3")
            frame = bytes([0xFF, 0xFB, 0x90, 0x00]) + bytes(417 - 4)   # MPEG-1 Layer III、128 kbps、44.1 kHz
            with open(path, "wb") as handle:
                handle.write(frame * 10)
            self.assertAlmostEqual(mp3_seconds(path), 10 * 1152 / 44100.0, places=6)


# -- 文書ではなく、ソースの書き方 ---------------------------------------------------------

def python_sources() -> List[str]:
    """リポジトリの Python のソース（``campus_chime.py``・``chime/``・``scripts/``・``tests/``）。"""
    paths = [os.path.join(REPO_ROOT, "campus_chime.py")]
    for directory in ("chime", "scripts", "tests"):
        paths.extend(sorted(glob.glob(os.path.join(REPO_ROOT, directory, "*.py"))))
    return [path for path in paths if os.path.isfile(path)]


def compile_warnings(source: str, name: str) -> List[str]:
    """``source`` をコンパイルして出る警告（無効なエスケープなど）を文字列にして返す。"""
    import warnings
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        compile(source, name, "exec", dont_inherit=True)
    return ["{0}:{1}: {2}: {3}".format(name, warning.lineno, warning.category.__name__, warning.message)
            for warning in caught]


class CompileWarningDetectionTest(unittest.TestCase):
    """検査そのものが、無効なエスケープを見つけ、raw 文字列と二重のバックスラッシュは通すこと。"""

    def test_an_invalid_escape_in_a_docstring_is_found(self):
        found = compile_warnings('def f():\n    """表の区切り（``\\|``）。"""\n', "x.py")
        self.assertEqual(len(found), 1)
        self.assertIn("x.py:2:", found[0])
        self.assertIn("invalid escape sequence", found[0])

    def test_a_raw_string_and_a_doubled_backslash_are_accepted(self):
        self.assertEqual(compile_warnings('def f():\n    r"""``\\|``"""\n', "x.py"), [])
        self.assertEqual(compile_warnings('def f():\n    """``\\\\|``"""\n', "x.py"), [])


class SourcesCompileWithoutWarningsTest(unittest.TestCase):
    """どのソースも、コンパイルで警告を出さないこと（3.12 以降の ``SyntaxWarning``、将来の ``SyntaxError``）。"""

    def test_no_source_file_warns_when_compiled(self):
        sources = python_sources()
        self.assertGreater(len(sources), 40)
        problems = []
        for path in sources:
            problems.extend(compile_warnings(read_text(path), os.path.relpath(path, REPO_ROOT)))
        self.assertEqual(problems, [], "raw 文字列（r\"\"\"…\"\"\"）にするか、バックスラッシュを二重にする")


# -- KNOWLEDGE_BASE の引用 ---------------------------------------------------------

def message_source() -> str:
    """画面やログに出す文面を持つファイル（``chime/*.py`` と ``scripts/*.sh``）の中身。"""
    paths = sorted(glob.glob(os.path.join(REPO_ROOT, "chime", "*.py"))
                   + glob.glob(os.path.join(REPO_ROOT, "scripts", "*.sh")))
    return "\n".join(read_text(path) for path in paths)


_PLACEHOLDER_WORD = re.compile(r"\b[NM]\b|…|\.\.\.")


def quoted_chunks(text: str) -> List[Tuple[str, str]]:
    """「…」で引用した文面を、``(引用, 実装に無ければならない一続きの文字列)`` に分ける。

    引用の中の ``…``・``N``・``M`` は、実際の値に置き換わる箇所なので、そこで区切る。
    4 文字に満たない断片は、偶然どこにでもあるので調べない。
    """
    found = []
    for quote in re.findall(r"「([^」\n]+)」", text):
        for chunk in _PLACEHOLDER_WORD.split(quote):
            chunk = chunk.strip(" ：:。、（）()")
            if len(chunk) >= 4:
                found.append((quote, chunk))
    return found


class QuotedChunkTest(unittest.TestCase):
    """検査そのものが、置き換わる箇所で区切り、短い断片は調べないこと。"""

    def test_placeholders_split_a_quote(self):
        self.assertEqual(quoted_chunks("「N 件中 M 件の声がありません」"),
                         [("N 件中 M 件の声がありません", "件の声がありません")])
        self.assertEqual(quoted_chunks("「… がまだありません（放送のときに自動で作ります）」"),
                         [("… がまだありません（放送のときに自動で作ります）",
                           "がまだありません（放送のときに自動で作ります")])

    def test_short_quotes_are_not_checked(self):
        self.assertEqual(quoted_chunks("「設定」と「NG」"), [])


class KnowledgeBaseQuotesTest(DocTestCase):
    """3-6 章で「こう表示される」と引用した文面が、実装に実在すること（実装に無い文面を例にしない）。"""

    def test_every_quoted_message_in_the_reading_guide_exists_in_the_code(self):
        source = message_source()
        # コードブロックの出力例は、実装に放送させた行と比べる別のテストがある（引用符の中に
        # 値が入る文は、文面が一続きでは実装に無い）
        guide = without_fenced_blocks(section(doc(KNOWLEDGE_BASE_MD), "### 3-6.", "\n---\n"))
        self.assertTrue(guide)
        invented = ["「{0}」の「{1}」".format(quote, chunk) for quote, chunk in quoted_chunks(guide)
                    if chunk not in source]
        self.assertEqual(invented, [], "実装に無い文面が引用されています（表示される文面に直す）")


# -- セキュリティの点検と強化（scripts/security_check.sh・scripts/harden.sh）の文書 -------------------

HARDEN_SH = os.path.join(REPO_ROOT, "scripts", "harden.sh")

#: harden.sh が引数を読む ``case`` の、手順の名前を並べた行。
_HARDEN_STEP_CASE = re.compile(r'^\s+(ssh(?: \| [a-z]+)+)\) STEPS\+=\("\$\{arg\}"\)', re.MULTILINE)

#: 文書に ``harden.sh ssh`` のように書かれた手順の名前（小文字で始まる語だけ。``STEP`` のような記号や、
#: ``harden.sh --rollback`` のようなオプションは拾わない）。
_HARDEN_WORD = re.compile(r"harden\.sh[ \t]+([a-z][a-z-]*)")


def harden_steps() -> List[str]:
    """harden.sh が受け付ける手順の名前（``recommended`` を除く）。"""
    match = _HARDEN_STEP_CASE.search(read_text(HARDEN_SH))
    assert match, "harden.sh の、手順の名前を読む case の行が見つかりません"
    return match.group(1).split(" | ")


def script_constant(script: str, name: str) -> str:
    """シェルスクリプトの ``NAME=値`` の行の値（クォートの無い 1 語のもの）。"""
    text = read_text(os.path.join(REPO_ROOT, "scripts", script))
    match = re.search(r"^{0}=(\S+)$".format(name), text, re.MULTILINE)
    assert match, "{0} に {1}= の行がありません".format(script, name)
    return match.group(1)


def subsections(text: str, prefix: str) -> dict:
    """見出し ``### <prefix>N `名前` …`` ごとの本文（名前 → 次の見出しの手前まで）。"""
    found = {}
    pattern = re.compile(r"^### {0}\d+ `(\w+)`[^\n]*\n(.*?)(?=^#{{2,3}} |\Z)".format(re.escape(prefix)),
                         re.MULTILINE | re.DOTALL)
    for match in pattern.finditer(text):
        found[match.group(1)] = match.group(2)
    return found


class HardenWordExtractionTest(unittest.TestCase):
    """検査そのものが、``harden.sh`` に続く手順の名前だけを拾うこと。"""

    def test_only_a_lowercase_word_right_after_the_script_name_is_read(self):
        text = ("sudo bash scripts/harden.sh ssh\n`harden.sh firewall` と harden.sh --rollback ssh と\n"
                "harden.sh STEP と harden.sh の説明、harden.sh\n")
        self.assertEqual(_HARDEN_WORD.findall(text), ["ssh", "firewall"])

    def test_the_steps_are_read_from_the_case_line_of_the_script(self):
        self.assertEqual(sorted(harden_steps()),
                         sorted(["ssh", "firewall", "sudo", "services", "journal", "updates", "service", "ntp"]))

    def test_the_steps_are_the_ones_the_script_lists_and_recommended_is_accepted(self):
        script = read_text(HARDEN_SH)
        listed = re.search(r"^ALL_STEPS=\(([^)]*)\)", script, re.MULTILINE)
        self.assertEqual(sorted(listed.group(1).split()), sorted(harden_steps()))
        self.assertIsNotNone(re.search(r"^\s+recommended\) STEPS\+=", script, re.MULTILINE))

    def test_subsections_are_split_at_their_headings(self):
        text = "## 5. 手順\n\n### 5.1 `ssh` — 鍵\n本文 1\n\n### 5.2 `firewall` — 防火壁\n本文 2\n\n## 6. 次\n"
        self.assertEqual(subsections(text, "5."), {"ssh": "本文 1\n\n", "firewall": "本文 2\n\n"})


class HardenStepsInDocsTest(DocTestCase):
    """文書に書いた ``harden.sh`` の手順とオプションが、スクリプトにあること。"""

    def test_every_word_written_after_harden_sh_is_a_step(self):
        valid = set(harden_steps()) | {"recommended"}
        unknown = []
        for path in current_doc_paths():
            for number, line in enumerate(read_text(path).splitlines(), start=1):
                unknown.extend("{0}:{1}: harden.sh {2}".format(os.path.relpath(path, REPO_ROOT), number, word)
                               for word in _HARDEN_WORD.findall(line) if word not in valid)
        self.assertEqual(unknown, [], "存在しない手順が書かれています（綴りの違い、または廃止）")

    def test_the_security_guide_names_every_step_with_its_command_and_a_heading(self):
        text = doc(SECURITY_MD)
        for step in harden_steps():
            with self.subTest(step=step):
                self.assertIsNotNone(re.search(r"scripts/harden\.sh[ \t]+{0}\b".format(step), text),
                                     "SECURITY.md に scripts/harden.sh {0} がありません".format(step))
                self.assertIsNotNone(re.search(r"^### \d+\.\d+ `{0}` ".format(step), text, re.MULTILINE),
                                     "SECURITY.md に手順 {0} の見出しがありません".format(step))
        self.assertIsNotNone(re.search(r"scripts/harden\.sh[ \t]+recommended\b", text))

    def test_every_step_is_explained_by_what_it_changes_its_effect_how_to_check_and_how_to_undo(self):
        steps = subsections(doc(SECURITY_MD), "5.")
        self.assertEqual(sorted(steps), sorted(harden_steps()))
        for step, body in sorted(steps.items()):
            for label in ("変えること", "放送への影響", "確かめ方", "元に戻す"):
                with self.subTest(step=step, label=label):
                    self.assertInDoc("**{0}".format(label), body, "{0} の手順 {1}".format(SECURITY_MD, step))
            with self.subTest(step=step, what="rollback"):
                self.assertInDoc("--rollback {0}".format(step), body, "{0} の手順 {1}".format(SECURITY_MD, step))

    def test_the_security_guide_names_every_option_of_the_two_scripts(self):
        text = doc(SECURITY_MD)
        for script in ("security_check.sh", "harden.sh"):
            for option in sorted(shell_options(script) - {"--help"}):
                with self.subTest(script=script, option=option):
                    self.assertInDoc(option, text, SECURITY_MD)

    def test_the_specification_rows_of_the_scripts_name_every_option(self):
        scripts = section(doc(SPECIFICATION_MD), "### 4.19", "### 4.20")
        for script in ("security_check.sh", "harden.sh"):
            row = next((line for line in scripts.splitlines() if line.startswith("| `{0}` |".format(script))), "")
            self.assertTrue(row, "SPECIFICATION.md 4.19 章に {0} の行がありません".format(script))
            for option in sorted(shell_options(script)):
                with self.subTest(script=script, option=option):
                    self.assertIn(option, row)
            self.assertIn("docs/SECURITY.md", row)

    def test_the_files_the_script_writes_are_named_in_the_security_guide(self):
        text = doc(SECURITY_MD)
        for name in ("STATE_REAL", "SSHD_DROPIN", "FW_NFT_FILE", "FW_UNIT", "REVERT_SERVICE", "REVERT_TIMER",
                     "JOURNAL_DROPIN", "APT_UPGRADES_CONF", "SERVICE_DROPIN", "CHRONY_SOURCES"):
            with self.subTest(name=name):
                self.assertInDoc(script_constant("harden.sh", name), text, SECURITY_MD)

    def test_the_revert_window_of_the_guide_is_the_default_and_the_limit_of_the_script(self):
        script = read_text(HARDEN_SH)
        default = script_constant("harden.sh", "REVERT_AFTER")
        text = doc(SECURITY_MD)
        self.assertInDoc("既定は {0}".format(default), text, SECURITY_MD)
        self.assertInDoc("{0} 分".format(default), text, SECURITY_MD)
        self.assertInDoc("{0} 分".format(default), section(doc(KNOWLEDGE_BASE_MD), "### 4-10.", "### 4-11."),
                         KNOWLEDGE_BASE_MD)
        self.assertIn('-gt 60', script)
        self.assertInDoc("1〜60", text, SECURITY_MD)


#: ``[SECURITY_REVIEW.md](SECURITY_REVIEW.md) 7.1 節``・``SETUP.md の 1 節`` のように、文書の名前に続けて書いた節の番号。
_FOREIGN_SECTION = re.compile(
    r"[A-Z_]+\.md(?:\]\([^)]*\)|[`\])])*[ \t]*(?:の[ \t]*)?\d+(?:\.\d+)?[ \t]*節")


def strip_foreign_section_references(text: str) -> str:
    return _FOREIGN_SECTION.sub(" ", text)


class ForeignSectionReferenceTest(unittest.TestCase):
    """検査そのものが、別の文書の節を、この文書の節と取り違えないこと。"""

    def test_a_section_after_another_documents_name_is_removed(self):
        for text in ("[SECURITY_REVIEW.md](SECURITY_REVIEW.md) 7.1 節", "SECURITY_REVIEW.md の 7.1 節",
                     "`SECURITY.md` 3.2 節"):
            with self.subTest(text=text):
                self.assertEqual(re.findall(r"\d+(?:\.\d+)?[ \t]*節", strip_foreign_section_references(text)), [])

    def test_a_section_of_this_document_is_kept(self):
        self.assertEqual(re.findall(r"(\d+(?:\.\d+)?)[ \t]*節",
                                    strip_foreign_section_references("3.2 節と SETUP.md 1 節と 7 節")), ["3.2", "7"])


class SecurityGuideContentTest(DocTestCase):
    """docs/SECURITY.md が、決めた内容（報告の窓口・前提・進め方・確定の仕組み・復旧・毎月の点検・GitHub・事故）を持つこと。"""

    def setUp(self):
        self.text = doc(SECURITY_MD)

    def test_the_vulnerability_reporting_comes_first_and_says_privately_and_the_scope(self):
        reporting = section(self.text, "## 1. ", "\n## 2. ")
        self.assertTrue(reporting)
        for needle in ("公開の Issue", "非公開", "Report a vulnerability", "Private vulnerability reporting",
                       "Settings > Security", "対象にするもの", "対象にしないもの"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, reporting, SECURITY_MD)

    def test_the_premise_and_the_way_to_test_from_outside_the_campus_are_written(self):
        premise = section(self.text, "## 2. ", "\n## 3. ")
        for needle in ("グローバルアドレス", "クラス B", "security_check.sh", "テザリング", "nc -vz"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, premise, SECURITY_MD)

    def test_the_recommended_order_is_check_then_ssh_then_firewall_then_sudo_then_services(self):
        order = section(self.text, "## 3. ", "\n## 4. ")
        marks = ("scripts/security_check.sh", "scripts/harden.sh ssh", "scripts/harden.sh firewall --ssh-from",
                 "scripts/harden.sh sudo", "scripts/harden.sh services journal", "`ntp`", "`service`")
        positions = [order.find(mark) for mark in marks]
        self.assertNotIn(-1, positions, dict(zip(marks, positions)))
        self.assertEqual(positions, sorted(positions))
        for needle in ("--dry-run", "ssh-keygen -t ed25519", "ssh-copy-id"):
            self.assertInDoc(needle, order, SECURITY_MD)

    def test_the_confirm_flow_says_why_the_terminal_must_be_new(self):
        flow = section(self.text, "## 4. ", "\n## 5. ")
        for needle in ("新しい端末", "--confirm", "--rollback-pending", "--force", "tmux",
                       "Permission denied (publickey)", "閉じないでください", "再起動"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, flow, SECURITY_MD)

    def test_the_lockout_recovery_waits_then_uses_the_console(self):
        lockout = section(self.text, "## 7. ", "\n## 8. ")
        for needle in ("まず待つ", "HDMI", "USB キーボード", "sudo bash scripts/harden.sh --rollback ssh"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, lockout, SECURITY_MD)
        self.assertLess(lockout.find("まず待つ"), lockout.find("HDMI"))

    def test_the_monthly_routine_updates_and_reboots_outside_the_broadcast_hours(self):
        monthly = section(self.text, "## 6. ", "\n## 7. ")
        for needle in ("bash scripts/security_check.sh", "sudo apt update && sudo apt full-upgrade", "sudo reboot",
                       "9:55〜17:05", "python3 campus_chime.py --status"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, monthly, SECURITY_MD)

    def test_the_github_protection_is_written(self):
        github = section(self.text, "## 8. ", "\n## 9. ")
        for needle in ("二要素認証", "パスキー", "ハードウェアセキュリティキー", "リカバリーコード", "オフライン", "Rulesets",
                       "Require a pull request before merging", "Block force pushes", "Restrict deletions",
                       "マージの前", "main"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, github, SECURITY_MD)

    def test_the_pc_side_voicevox_listens_on_loopback(self):
        pc = section(self.text, "## 9. ", "\n## 10. ")
        self.assertInDoc("-p 127.0.0.1:50021:50021", pc, SECURITY_MD)
        self.assertInDoc("SETUP.md", pc, SECURITY_MD)

    def test_the_incident_runbook_has_its_steps(self):
        incident = section(self.text, "## 10. ", "\n## 11. ")
        for needle in ("電源を抜く", "SETUP.md", "Wi-Fi のパスフレーズ", "パスワード", "Security log", "取り消"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, incident, SECURITY_MD)

    def test_the_section_numbers_written_in_the_guide_exist(self):
        headings = heading_numbers(self.text)
        self.assertTrue({"1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11"} <= headings)
        # ほかの文書の節（``SECURITY_REVIEW.md 7.1 節``）は、この文書の見出しとは照らさない（別のテストが照らす）
        cited = re.findall(r"(\d+(?:\.\d+)?)[ \t]*節", strip_foreign_section_references(self.text))
        self.assertTrue(cited)
        self.assertEqual(sorted(set(cited) - headings), [])

    def test_the_guide_describes_the_defence_and_not_how_to_attack(self):
        # 公開リポジトリの運用者向けの手引き。攻撃のやり方（偽装の手順・エクスプロイト）は書かない
        for word in ("なりすま", "偽装", "spoof", "Spoof", "exploit", "Exploit", "PoC", "CVE-"):
            with self.subTest(word=word):
                self.assertNotInDoc(word, self.text, SECURITY_MD)


class SecurityGuideLinksTest(DocTestCase):
    """README・仕様書・要件定義書が、新しい文書とスクリプトを載せていること。"""

    def test_the_readme_points_at_the_guide_from_the_features_the_setup_and_the_document_list(self):
        readme = doc(README_MD)
        for start, end in (("## 3. できること", "## 4."), ("## 6. セットアップ", "## 7."),
                           ("## 11. ドキュメント", "## 12.")):
            with self.subTest(start=start):
                self.assertInDoc("docs/SECURITY.md", section(readme, start, end), README_MD)

    def test_the_readme_document_list_has_every_file_of_docs(self):
        table = section(doc(README_MD), "## 11. ドキュメント", "## 12.")
        self.assertEqual(sorted(re.findall(r"\[docs/(\w+\.md)\]\(docs/\1\)", table)),
                         listed_files("docs", (".md",)))

    def test_the_readme_tree_lists_every_file_of_docs(self):
        tree = section(doc(README_MD), "└── docs/", "```")
        self.assertEqual(sorted(re.findall(r"[├└]── (\w+\.md)", tree)), listed_files("docs", (".md",)))

    def test_the_setup_and_the_knowledge_base_point_at_the_guide(self):
        for name in (SETUP_MD, KNOWLEDGE_BASE_MD):
            with self.subTest(doc=name):
                self.assertInDoc("SECURITY.md", doc(name), name)
        self.assertInDoc("SECURITY.md", section(doc(SETUP_MD), "## 13. ", "\n## 14."), SETUP_MD)

    def test_the_specification_change_table_records_the_new_files(self):
        table = section(doc(SPECIFICATION_MD), "### 2.1", "\n---\n")
        for name in ("scripts/security_check.sh", "scripts/harden.sh", "docs/SECURITY.md", "docs/SECURITY_REVIEW.md",
                     "tests/test_security_check.py", "tests/test_harden_script.py"):
            with self.subTest(name=name):
                self.assertInDoc("`{0}`".format(name), table, SPECIFICATION_MD)
                row = next(line for line in table.splitlines() if "`{0}`".format(name) in line)
                self.assertIn("v6.2.0", row)

    def test_the_620_rows_mention_the_security_tools(self):
        readme_row = re.search(r"^\|\s*(?:\*\*)?v6\.2\.0(?:\*\*)?\s*\|.*$", doc(README_MD), re.MULTILINE)
        requirements_row = re.search(r"^\|\s*v6\.2\.0\s*\|.*$", doc(REQUIREMENTS_MD), re.MULTILINE)
        for name, row in ((README_MD, readme_row), (REQUIREMENTS_MD, requirements_row)):
            self.assertIsNotNone(row, "{0} に v6.2.0 の行がありません".format(name))
            for needle in ("security_check.sh", "harden.sh", "docs/SECURITY.md"):
                with self.subTest(doc=name, needle=needle):
                    self.assertInDoc(needle, row.group(0), name)
        for name in (SPECIFICATION_MD, REQUIREMENTS_MD):
            header = doc(name).split("---", 1)[0]
            with self.subTest(doc=name):
                self.assertInDoc("安全面の点検と強化", header, name)

    def test_the_requirements_have_the_security_requirement_and_an_acceptance_condition(self):
        requirements = doc(REQUIREMENTS_MD)
        nfr = section(requirements, "### NFR-08", "\n---\n")
        for needle in ("scripts/security_check.sh", "scripts/harden.sh", "docs/SECURITY.md", "--rollback"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, nfr, REQUIREMENTS_MD)
        row = next((line for line in requirements.splitlines() if line.startswith("| A-20 |")), "")
        self.assertIn("security_check.sh", row)
        self.assertIn("--confirm", row)

    def test_the_requirements_revision_date_is_not_before_the_release_date_in_the_changelog(self):
        revised = re.search(r"\*\*改訂日:\*\*\s*(\d{4})/(\d\d)/(\d\d)", doc(REQUIREMENTS_MD))
        released = re.search(r"^## \[{0}\] - (\d{{4}})-(\d\d)-(\d\d)".format(re.escape(__version__)),
                             read_text(CHANGELOG_PATH), re.MULTILINE)
        self.assertIsNotNone(revised, "REQUIREMENTS.md のヘッダに改訂日がありません")
        self.assertIsNotNone(released, "CHANGELOG.md に現行版の見出しがありません")
        self.assertGreaterEqual(date(*map(int, revised.groups())), date(*map(int, released.groups())))


class ServiceDropInInDocsTest(DocTestCase):
    """放送サービスの保護は追加設定（drop-in）で足し、ユニット本体の文面は変えないこと。"""

    def setUp(self):
        self.spec = doc(SPECIFICATION_MD)
        self.chapter = section(self.spec, "### 6.3", "\n---\n")

    def test_the_specification_has_the_chapter_and_says_the_unit_itself_is_not_changed(self):
        self.assertTrue(self.chapter, "SPECIFICATION.md に 6.3 章がありません")
        self.assertInDoc(script_constant("harden.sh", "SERVICE_DROPIN"), self.chapter, SPECIFICATION_MD)
        self.assertInDoc("ユニット本体", self.chapter, SPECIFICATION_MD)
        self.assertInDoc("変えない", self.chapter, SPECIFICATION_MD)

    def test_the_unit_file_of_the_repository_has_no_sandbox_of_its_own(self):
        unit = read_text(os.path.join(REPO_ROOT, "campus_chime.service"))
        for key in ("ProtectSystem", "ReadWritePaths", "SystemCallFilter", "CapabilityBoundingSet"):
            with self.subTest(key=key):
                self.assertNotIn(key, unit)

    def test_the_options_of_the_chapter_are_the_ones_the_script_writes(self):
        script = read_text(HARDEN_SH)
        block = section(script, "  SANDBOX_PROPS=(\n", "\n  )\n")
        keys = re.findall(r'^\s+"?([A-Za-z]+)=', block, re.MULTILINE)
        self.assertGreater(len(keys), 15)
        missing = [key for key in keys if key not in self.chapter]
        self.assertEqual(missing, [], "SPECIFICATION.md 6.3 章に載っていない保護の項目があります")
        for key in ("PrivateDevices", "DeviceAllow", "DevicePolicy", "ProtectClock", "MemoryDenyWriteExecute",
                    "ProcSubset", "RemoveIPC", "PrivateUsers"):
            with self.subTest(unused=key):
                self.assertNotIn(key, keys)
                self.assertInDoc(key, self.chapter, SPECIFICATION_MD)


class SecurityInSetupAndKnowledgeBaseTest(DocTestCase):
    """SETUP.md と KNOWLEDGE_BASE.md の、安全面に関わる手順と対処。"""

    def test_the_imager_step_recommends_a_public_key_and_a_random_password(self):
        step = section(doc(SETUP_MD), "### 1-4.", "\n## 2.")
        self.assertTrue(step)
        for needle in ("公開鍵認証のみ許可する", "ssh-keygen -t ed25519", "id_ed25519.pub", "秘密鍵",
                       "sudo bash scripts/harden.sh ssh", "パスワード管理ソフト", "ランダム"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, step, SETUP_MD)
        self.assertNotInDoc("忘れないもの", step, SETUP_MD)

    def test_the_last_step_runs_the_check_and_points_at_the_guide(self):
        checklist = section(doc(SETUP_MD), "## 12. ", "\n## 13.")
        self.assertInDoc("bash scripts/security_check.sh", checklist, SETUP_MD)
        self.assertInDoc("SECURITY.md", checklist, SETUP_MD)

    def test_voicevox_listens_on_loopback_except_in_the_documented_wsl2_workaround(self):
        runs = []
        for path in current_doc_paths():
            runs.extend((os.path.relpath(path, REPO_ROOT), line) for line in read_text(path).splitlines()
                        if "docker run" in line and "50021:50021" in line)
        self.assertTrue(runs)
        self.assertIn("-p 127.0.0.1:50021:50021", runs[0][1])
        for name, line in runs:
            if "-p 127.0.0.1:50021:50021" not in line:
                # 全部のインターフェースで待ち受ける書き方は、注意と一緒にだけ
                self.assertIn("学内のほかの人にも届く", line, name)
        setup = doc(SETUP_MD)
        self.assertInDoc("--base-url http://<ホストのIP>:50021", setup, SETUP_MD)
        self.assertInDoc("docker stop voicevox", section(setup, "WSL2 側から", "生成した音声を WSL2"), SETUP_MD)

    def test_the_update_procedure_tells_that_sudo_may_ask_for_the_password(self):
        procedure = section(doc(SETUP_MD), "### A. Pi 側で反映する", "### B.")
        self.assertInDoc("harden.sh sudo", procedure, SETUP_MD)
        self.assertInDoc("パスワードを聞かれる", procedure, SETUP_MD)

    def test_the_chrony_restart_is_written_next_to_the_timesyncd_restart(self):
        blocks = [block for block in fenced_blocks(doc(KNOWLEDGE_BASE_MD))
                  if "systemctl restart systemd-timesyncd" in block]
        self.assertEqual(len(blocks), 1)
        self.assertIn("systemctl restart chrony", blocks[0])
        self.assertInDoc("chronyc tracking", section(doc(KNOWLEDGE_BASE_MD), "### 4-5.", "### 4-6."),
                         KNOWLEDGE_BASE_MD)

    def test_the_monthly_routine_is_a_full_upgrade_and_a_reboot_outside_the_broadcast_hours(self):
        table = section(doc(KNOWLEDGE_BASE_MD), "## 5. 定期点検の目安", "\n---\n")
        row = next((line for line in table.splitlines() if "full-upgrade" in line), "")
        self.assertTrue(row.startswith("| 毎月"), "毎月の行に apt full-upgrade がありません")
        for needle in ("security_check.sh", "9:55〜17:05", "再起動", "--status", "SECURITY.md"):
            with self.subTest(needle=needle):
                self.assertIn(needle, row)
        self.assertNotInDoc("学期ごと", table, KNOWLEDGE_BASE_MD)

    def test_no_document_tells_the_reader_to_run_a_plain_apt_upgrade(self):
        for name in (README_MD, SETUP_MD, KNOWLEDGE_BASE_MD, SPECIFICATION_MD, REQUIREMENTS_MD, SECURITY_MD):
            with self.subTest(doc=name):
                self.assertIsNone(re.search(r"\bapt(?:-get)? upgrade\b", doc(name)),
                                  "apt upgrade ではなく apt full-upgrade を書く")

    def test_the_troubleshooting_has_an_entry_for_each_consequence_of_a_step(self):
        chapter = section(doc(KNOWLEDGE_BASE_MD), "## 4. トラブル対処", "\n## 5.")

        def entry(fragment: str) -> str:
            match = re.search(r"^### 4-\d+\. [^\n]*{0}[^\n]*\n(.*?)(?=^### |\Z)".format(re.escape(fragment)),
                              chapter, re.MULTILINE | re.DOTALL)
            self.assertIsNotNone(match, "KNOWLEDGE_BASE.md 4 章に「{0}」の項目がありません".format(fragment))
            return match.group(1)

        ssh = entry("SSH で入れない")
        for needle in ("--rollback ssh", "--rollback firewall", "HDMI", "--rollback-pending"):
            with self.subTest(entry="ssh", needle=needle):
                self.assertIn(needle, ssh)
        password = entry("パスワードを聞くようになった")
        for needle in ("update.sh", "setup.sh", "--rollback sudo", "harden.sh sudo"):
            with self.subTest(entry="sudo", needle=needle):
                self.assertIn(needle, password)
        sound = entry("harden.sh service")
        for needle in ("--rollback service", "--test-sound"):
            with self.subTest(entry="service", needle=needle):
                self.assertIn(needle, sound)



# -- 修正ラウンドで直した、セキュリティの文書の言い過ぎ・言い落とし -----------------------------------

SECURITY_CHECK_SH = os.path.join(REPO_ROOT, "scripts", "security_check.sh")
DEVELOPMENT_LOG_MD = "docs/DEVELOPMENT_LOG.md"

#: 運用者向けの文書（点検の画面に出る名前で書く文書）。開発の記録と仕様書は含めない。
OPERATOR_DOCS = (README_MD, SETUP_MD, KNOWLEDGE_BASE_MD, SECURITY_MD, SECURITY_REVIEW_MD)

#: 実機で試しておらず、強制終了などでは戻らないのに、言い切ってはいけない書き方。
OVERPROMISES = ("締め出されない", "どれも元に戻せ", "どの手順も元に戻せ", "いつでも戻せる", "必ず戻せ", "確実に戻")

#: その言い切りを否定する文（「…という保証ではありません」）は書いてよい。
DENIAL_MARKS = ("保証", "わけではありません")


def overpromising_lines(text: str) -> List[Tuple[int, str]]:
    return [(number, line.strip()[:60]) for number, line in enumerate(text.splitlines(), start=1)
            if any(promise in line for promise in OVERPROMISES) and not any(mark in line for mark in DENIAL_MARKS)]


def script_item_ids() -> List[str]:
    """security_check.sh のコメントにある項目の ID（``# NET-ADDR4``・``# SSH-PASSWORD / SSH-ROOT``）。"""
    ids = []
    for match in re.finditer(r"^[ \t]*# ((?:[A-Z]+-[A-Z0-9]+)(?: / [A-Z]+-[A-Z0-9]+)*)[ \t]*$",
                             read_text(SECURITY_CHECK_SH), re.MULTILINE):
        ids.extend(match.group(1).split(" / "))
    return ids


def script_categories() -> List[str]:
    """security_check.sh が画面に出す分類の名前（``category="…"`` と ``emit ラベル "…"``）。"""
    text = read_text(SECURITY_CHECK_SH)
    names = re.findall(r'\b[a-z_]*category="([^"$]+)"', text)
    names += re.findall(r'\bemit (?:OK|情報|注意|要対応|不明) "([^"$]+)"', text)
    return sorted(set(names))


def row_naming(text: str, needle: str) -> str:
    return next((line for line in text.splitlines() if needle in line), "")


class OverpromiseDetectionTest(unittest.TestCase):
    """検査そのものが、言い切りだけを拾い、それを否定する文は拾わないこと。"""

    def test_a_flat_promise_is_found(self):
        self.assertEqual(len(overpromising_lines("確定しなければ自動で元に戻るので、締め出されない。\n")), 1)
        self.assertEqual(len(overpromising_lines("どれも元に戻せる。\n")), 1)

    def test_a_denial_is_not_found(self):
        self.assertEqual(overpromising_lines("「締め出されない」という保証ではありません。\n"), [])
        self.assertEqual(overpromising_lines("必ず戻せるわけではありません。\n"), [])

    def test_the_item_ids_are_read_from_the_comments(self):
        ids = script_item_ids()
        for item in ("NET-ADDR4", "SSH-PASSWORD", "SSH-ROOT", "OS-KERNEL", "SVC-RPICONNECT", "HARDEN-PENDING"):
            self.assertIn(item, ids)

    def test_the_categories_are_read_from_the_script(self):
        names = script_categories()
        for name in ("IPv4 アドレス", "SSH パスワードログイン", "カーネルの新しさ", "Bluetooth", "pip の pygame"):
            self.assertIn(name, names)


class BeforeYouStartInDocsTest(DocTestCase):
    """運用の手引きは、適用の前に読むべき注意を、手順より前に置くこと（実機では未試験、コンソール、放送のない時間）。"""

    def setUp(self):
        self.text = doc(SECURITY_MD)
        self.order = section(self.text, "## 3. ", "\n## 4. ")
        match = re.search(r"(?:^>.*\n?)+", self.order, re.MULTILINE)
        self.box = match.group(0) if match else ""

    def test_the_order_opens_with_a_box_before_the_table(self):
        self.assertTrue(self.box, "SECURITY.md 3 節に「始める前に」の箱（引用）がありません")
        self.assertLess(self.order.find(self.box), self.order.find("| 順 |"))
        for needle in ("始める前に", "一度も動かしていません", "--dry-run", "1 手順ずつ", "HDMI", "USB キーボード", "パスワード",
                       "9:55〜17:05", "SECURITY_REVIEW.md"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, self.box, SECURITY_MD)

    def test_the_box_names_the_steps_that_touch_the_broadcast(self):
        for needle in ("service", "updates", "ntp", "--test-sound"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, self.box, SECURITY_MD)

    def test_the_top_of_the_guide_points_at_the_box_and_says_where_a_new_terminal_starts(self):
        top = self.text.split("\n---\n", 1)[0]
        self.assertInDoc("3 節の「始める前に」", top, SECURITY_MD)
        self.assertInDoc("ホームのフォルダから始まります", top, SECURITY_MD)
        self.assertInDoc("sudo bash /home/pi/campus-chime/scripts/harden.sh", top, SECURITY_MD)

    def test_the_documents_that_cite_the_advice_point_at_the_box(self):
        for name in (DEVELOPMENT_LOG_MD, SECURITY_REVIEW_MD):
            with self.subTest(doc=name):
                self.assertInDoc("SECURITY.md 3 節の「始める前に」", doc(name), name)
                self.assertNotInDoc("1 手順ずつ、HDMI とキーボードをつないだ状態で行う（SECURITY.md 7 節）", doc(name), name)

    def test_the_order_starts_with_the_check_then_the_os_update_and_then_the_keys(self):
        rows = [line for line in self.order.splitlines() if re.match(r"\| \d+ \|", line)]
        self.assertGreaterEqual(len(rows), 10)
        self.assertIn("security_check.sh", rows[0])
        self.assertIn("full-upgrade", rows[1])
        self.assertIn("3.1 節", rows[2])
        self.assertIn("harden.sh ssh", rows[3])

    def test_the_guide_says_which_os_it_works_on_and_that_apt_is_refreshed(self):
        script = read_text(HARDEN_SH)
        self.assertIn("bookworm | trixie)", script)
        self.assertIn("sys apt-get update", script)
        for needle in ("bookworm", "trixie", "apt-get update", "--force"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, self.order, SECURITY_MD)


class LimitsOfTheSafetyNetsInDocsTest(DocTestCase):
    """元に戻す仕組みが何を守り、何を守れないかを書き、言い切らないこと。"""

    def test_no_document_promises_that_nobody_is_locked_out_or_that_everything_can_be_undone(self):
        problems = []
        for path in current_doc_paths() + [CHANGELOG_PATH]:
            problems.extend("{0}:{1}: {2}".format(os.path.relpath(path, REPO_ROOT), number, line)
                            for number, line in overpromising_lines(read_text(path)))
        self.assertEqual(problems, [], "言い切りが残っています。守るものと、守れないものを書く")

    def test_the_guide_lists_what_each_safety_net_does(self):
        chapter = section(doc(SECURITY_MD), "### 3.2 ", "\n## 4. ")
        self.assertTrue(chapter, "SECURITY.md に 3.2 節がありません")
        for needle in ("Ctrl-C", "SIGHUP", "SIGTERM", "130・129・143", "最後に確定した設定", "5 分", "10 分"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, chapter, SECURITY_MD)

    def test_the_guide_lists_what_the_safety_nets_cannot_do(self):
        chapter = section(doc(SECURITY_MD), "### 3.2 ", "\n## 4. ")
        for needle in ("限界", "kill -9", "電源断", "OS が起動しない", "元に戻せませんでした", "実機", "未確認"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, chapter, SECURITY_MD)

    def test_the_exit_codes_of_the_signals_are_the_ones_of_the_script(self):
        script = read_text(HARDEN_SH)
        for name, code in (("INT", 130), ("TERM", 143), ("HUP", 129)):
            with self.subTest(signal=name):
                self.assertIn("'on_signal {0} {1}'".format(name, code), script)

    def test_the_sudo_step_is_described_with_its_window_and_its_limit(self):
        window = script_constant("harden.sh", "SUDO_WINDOW")
        body = subsections(doc(SECURITY_MD), "5.")["sudo"]
        for needle in ("{0} 分の安全網".format(window), "Ctrl-C", "強制終了", "--confirm", "パスワードが分からない",
                       "適用の前に"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, body, SECURITY_MD)
        self.assertIn('arm_for sudo "${SUDO_WINDOW}"', read_text(HARDEN_SH))
        self.assertEqual(sorted(set(re.findall(r"(\d+) 分の安全網", doc(SECURITY_MD)))), [window])
        self.assertEqual(sorted(set(re.findall(r"SUDO_WINDOW`?（(\d+) 分）", doc(SPECIFICATION_MD)))), [window])
        self.assertInDoc("{0} 分".format(window), section(doc(KNOWLEDGE_BASE_MD), "### 4-10.", "### 4-11."),
                         KNOWLEDGE_BASE_MD)

    def test_a_late_confirm_is_described_as_the_script_reports_it(self):
        script = read_text(HARDEN_SH)
        text = doc(SECURITY_MD)
        for message in ("確定する変更はありません。ただし、これは確定できたからではありません。", "自動で元に戻された変更があります"):
            with self.subTest(message=message):
                self.assertIn(message, script)
                self.assertInDoc(message, text, SECURITY_MD)
        self.assertInDoc("終了コード 1", section(text, "### 4.3 ", "### 4.4 "), SECURITY_MD)
        self.assertIn("確定する変更はありません。ただし、これは確定できたからではありません。",
                      section(doc(KNOWLEDGE_BASE_MD), "### 4-10.", "### 4-11."))

    def test_the_messages_the_guide_quotes_from_the_scripts_exist(self):
        scripts = read_text(HARDEN_SH) + read_text(SECURITY_CHECK_SH)
        text = doc(SECURITY_MD)
        for message in ("この画面は、変更の前に開いたものです", "元に戻せませんでした", "点検は完全ではありません",
                        "すでに適用済みです", "更新したカーネルがまだ使われていません"):
            with self.subTest(message=message):
                self.assertIn(message, scripts)
                self.assertInDoc(message, text, SECURITY_MD)

    def test_the_reapplication_goes_back_to_the_last_confirmed_setting(self):
        for name in (SECURITY_MD, SPECIFICATION_MD, REQUIREMENTS_MD):
            with self.subTest(doc=name):
                self.assertInDoc("最後に確定した設定", doc(name), name)
        self.assertIn("confirmed/", read_text(HARDEN_SH))


class CheckWithSudoInDocsTest(DocTestCase):
    """確認の手順は、sudo を付けた点検で行う（付けないと root が要る項目が [不明] になり、「要対応 0 件」が合格にならない）。"""

    def test_no_document_writes_the_check_without_sudo(self):
        bare = []
        for path in current_doc_paths() + [CHANGELOG_PATH]:
            for number, line in enumerate(read_text(path).splitlines(), start=1):
                if re.search(r"(?<!sudo )bash scripts/security_check\.sh", line):
                    bare.append("{0}:{1}".format(os.path.relpath(path, REPO_ROOT), number))
        self.assertEqual(bare, [], "sudo を付けない点検のコマンドが残っています")

    def test_every_acceptance_check_says_that_unknown_items_must_be_gone_too(self):
        for name, where in ((SECURITY_MD, section(doc(SECURITY_MD), "## 3. ", "\n## 4. ")),
                            (SECURITY_MD, section(doc(SECURITY_MD), "## 6. ", "\n## 7. ")),
                            (SETUP_MD, section(doc(SETUP_MD), "## 12. ", "\n## 13.")),
                            (KNOWLEDGE_BASE_MD, row_naming(doc(KNOWLEDGE_BASE_MD), "| 毎月（放送のない時間に）")),
                            (SECURITY_REVIEW_MD, row_naming(doc(SECURITY_REVIEW_MD), "| 10 | 最後の確認"))):
            with self.subTest(doc=name, where=where[:20]):
                self.assertTrue(where)
                self.assertInDoc("[不明]", where, name)

    def test_the_guide_explains_what_unknown_means(self):
        text = doc(SECURITY_MD)
        for needle in ("調べられなかった", "点検は完全ではありません", "安全と確かめられたことにはなりません"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, text, SECURITY_MD)

    def test_the_script_says_so_when_unknown_items_remain(self):
        script = read_text(SECURITY_CHECK_SH)
        self.assertIn("点検は完全ではありません", script)
        self.assertIn("この結果は、確認の合格には使えません", script)
        self.assertIn("sudo bash scripts/security_check.sh", script)

    def test_the_documents_say_the_check_does_not_rebuild_the_apt_index(self):
        script = read_text(SECURITY_CHECK_SH)
        self.assertIn("-o Dir::Cache::pkgcache= -o Dir::Cache::srcpkgcache=", script)
        self.assertIn("pkgcache.bin", script)
        self.assertIn("pkgcache.bin", doc(SPECIFICATION_MD))


class CategoryNamesInDocsTest(DocTestCase):
    """運用の手順は、点検の画面に出る分類の名前で書く（項目の ID は、スクリプトのコメントにしかない）。"""

    @staticmethod
    def without_developer_reference(name: str) -> str:
        text = doc(name)
        if name == SECURITY_REVIEW_MD:
            text = text.split("### 8.4 ", 1)[0]
        return text

    def test_the_item_ids_are_not_written_in_the_operators_documents(self):
        ids = script_item_ids()
        self.assertGreaterEqual(len(ids), 30)
        found = []
        for name in OPERATOR_DOCS:
            text = self.without_developer_reference(name)
            found.extend("{0}: {1}".format(name, item) for item in ids
                         if re.search(r"(?<![A-Z-]){0}(?![A-Z0-9-])".format(item), text))
        self.assertEqual(found, [], "画面に出ない項目の ID が書かれています（画面に出る分類の名前に直す）")

    def test_every_category_of_the_script_is_in_the_reference_table(self):
        reference = doc(SECURITY_REVIEW_MD).split("### 8.4 ", 1)[1]
        missing = [name for name in script_categories() if "「{0}」".format(name) not in reference]
        self.assertEqual(missing, [], "SECURITY_REVIEW.md 8.4 節の対応表に無い分類があります")

    def test_every_item_id_of_the_script_is_in_the_reference_table(self):
        reference = doc(SECURITY_REVIEW_MD).split("### 8.4 ", 1)[1]
        missing = [item for item in script_item_ids() if "`{0}`".format(item) not in reference]
        self.assertEqual(missing, [], "SECURITY_REVIEW.md 8.4 節の対応表に無い項目の ID があります")

    def test_the_names_the_documents_give_for_a_line_are_the_names_the_script_prints(self):
        script = read_text(SECURITY_CHECK_SH)
        wrong = []
        # 点検の行の名前を書くのは、手引きとレビューの記録だけ（ほかの文書の「…の行」は、別の道具の出力）
        for name in (SECURITY_MD, SECURITY_REVIEW_MD):
            text = self.without_developer_reference(name)
            for run in re.findall(r"((?:「[^」\n]+」[・、]?)+)の行", text):
                wrong.extend("{0}: {1}".format(name, quoted) for quoted in re.findall(r"「([^」]+)」", run)
                             if quoted not in script)
        self.assertEqual(wrong, [], "点検の画面に出ない名前を、点検の行の名前として書いています")

    def test_the_review_names_the_lines_of_the_check_it_relies_on(self):
        review = self.without_developer_reference(SECURITY_REVIEW_MD)
        for needle in ("「カーネルの新しさ」", "「再起動の要否」", "「IPv4 アドレス」", "「リポジトリの取得元」", "「pip の pygame」"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, review, SECURITY_REVIEW_MD)


class CommandPathsInDocsTest(DocTestCase):
    """新しい SSH の画面はホームのフォルダから始まる。そこで打つ確定のコマンドは、場所を全部書く。"""

    ABSOLUTE = "/home/pi/campus-chime/scripts/harden.sh"

    def test_every_confirm_command_in_the_docs_names_the_whole_path(self):
        bare = []
        for path in current_doc_paths() + [CHANGELOG_PATH]:
            for number, line in enumerate(read_text(path).splitlines(), start=1):
                for match in re.finditer(r"harden\.sh --confirm", line):
                    if not line[:match.end()].endswith(self.ABSOLUTE + " --confirm"):
                        bare.append("{0}:{1}".format(os.path.relpath(path, REPO_ROOT), number))
        self.assertEqual(bare, [], "場所を書かない確定のコマンドが残っています（新しい端末ではホームから始まる）")

    def test_the_confirm_steps_of_the_guide_are_in_blocks_that_can_be_copied(self):
        flow = section(doc(SECURITY_MD), "### 4.1 ", "### 4.2 ")
        blocks = [textwrap.dedent(block).strip() for block in
                  re.findall(r"^[ \t]*```[^\n]*\n(.*?)^[ \t]*```", flow, re.MULTILINE | re.DOTALL)]
        self.assertIn("sudo bash {0} --confirm".format(self.ABSOLUTE), blocks)
        self.assertIn("cd /home/pi/campus-chime\npython3 campus_chime.py --status", blocks)
        self.assertInDoc("sudo bash {0} --rollback-pending".format(self.ABSOLUTE), flow, SECURITY_MD)

    def test_the_review_table_writes_the_confirm_of_the_new_terminal_in_full(self):
        rows = section(doc(SECURITY_REVIEW_MD), "## 4. ", "\n## 5. ")
        for number in ("5", "6"):
            with self.subTest(row=number):
                row = row_naming(rows, "| {0} |".format(number))
                self.assertInDoc("sudo bash {0} --confirm".format(self.ABSOLUTE), row, SECURITY_REVIEW_MD)
        self.assertInDoc("cd /home/pi/campus-chime", rows, SECURITY_REVIEW_MD)

    def test_the_script_writes_the_commands_it_prints_with_its_own_absolute_path(self):
        script = read_text(HARDEN_SH)
        self.assertIn("harden_cmd() { printf 'sudo bash %q' \"${SCRIPT_PATH}\"; }", script)


class KnowledgeBaseSoundTestInDocsTest(DocTestCase):
    """4-12 は、保護を戻した直後に、保護が無いと断られる ``--test-sound`` を勧めない。"""

    def test_the_retry_after_the_rollback_names_the_step_together_with_the_test(self):
        entry = section(doc(KNOWLEDGE_BASE_MD), "### 4-12.", "\n---\n")
        self.assertInDoc("sudo bash scripts/harden.sh service --test-sound", entry, KNOWLEDGE_BASE_MD)
        self.assertIsNone(re.search(r"scripts/harden\.sh --test-sound", entry),
                          "戻したあとは保護の設定が無く、--test-sound だけは断られる")

    def test_the_script_refuses_a_bare_test_sound_without_the_dropin(self):
        script = read_text(HARDEN_SH)
        self.assertIn("先に $(harden_cmd) service を実行するか、service と一緒に --test-sound を付けてください", script)


class PinnedFactsOfTheSecurityGuideTest(DocTestCase):
    """手引きに書いた時刻・秒数・上限・分数が、スクリプトの値と同じであること（書き換えると落ちる）。"""

    def setUp(self):
        self.script = read_text(HARDEN_SH)
        self.guide = doc(SECURITY_MD)
        self.steps = subsections(self.guide, "5.")

    def test_the_apt_timers_are_the_ones_the_script_installs(self):
        found = {}
        for drop_in, clock, spread in re.findall(
                r'put_file updates "\$\{(APT_DAILY_DROPIN|APT_UPGRADE_DROPIN)\}" 644 '
                r'"\$\(updates_timer_content (\d\d:\d\d) (\d+)min\)"', self.script):
            found[drop_in] = (clock, spread)
        self.assertEqual(sorted(found), ["APT_DAILY_DROPIN", "APT_UPGRADE_DROPIN"])
        for unit, drop_in in (("apt-daily.timer", "APT_DAILY_DROPIN"), ("apt-daily-upgrade.timer", "APT_UPGRADE_DROPIN")):
            with self.subTest(unit=unit):
                self.assertInDoc("`{0}` は {1}（ばらつき最大 {2} 分）".format(unit, *found[drop_in]),
                                 self.steps["updates"], SECURITY_MD)

    def test_the_hours_the_updates_come_are_the_ones_the_script_reports(self):
        reported = re.search(r"毎朝 (\d+:\d\d〜\d+:\d\d) ごろ", self.script)
        self.assertIsNotNone(reported)
        self.assertInDoc("毎朝 {0} ごろ".format(reported.group(1)), self.steps["updates"], SECURITY_MD)
        for path in current_doc_paths():
            for number, line in enumerate(read_text(path).splitlines(), start=1):
                for hours in re.findall(r"毎朝 (\d+:\d\d〜\d+:\d\d) ごろ", line):
                    self.assertEqual(hours, reported.group(1), "{0}:{1}".format(os.path.relpath(path, REPO_ROOT), number))

    def test_the_hours_around_the_timers_are_the_ones_the_script_checks(self):
        self.assertIn("low, high = 4 * 60 + 30, 6 * 60 + 30", self.script)
        self.assertInDoc("4:30〜6:30", self.steps["updates"], SECURITY_MD)
        self.assertInDoc("4:30〜6:30", doc(SECURITY_REVIEW_MD), SECURITY_REVIEW_MD)

    def test_the_wait_for_the_time_sync_is_the_one_of_the_script(self):
        match = re.search(r"for \(\(i = 0; i < (\d+); i\+\+\)\); do\s+if \[ \"\$\(timedatectl show -p NTPSynchronized"
                          r".*?sleep (\d+)", self.script, re.DOTALL)
        self.assertIsNotNone(match)
        seconds = int(match.group(1)) * int(match.group(2))
        self.assertIn("{0} 秒待っても".format(seconds), self.script)
        self.assertInDoc("最大 {0} 秒".format(seconds), self.steps["ntp"], SECURITY_MD)

    def test_the_journal_limit_is_the_one_of_the_script(self):
        limit = re.search(r"'SystemMaxUse=(\w+)'", self.script).group(1)
        self.assertInDoc("上限 {0}".format(limit), self.steps["journal"], SECURITY_MD)
        self.assertInDoc("上限 {0}".format(limit), doc(SPECIFICATION_MD), SPECIFICATION_MD)

    def test_the_look_ahead_is_the_one_of_the_script(self):
        minutes = script_constant("harden.sh", "LOOKAHEAD_MINUTES")
        for step in ("firewall", "updates", "ntp"):
            with self.subTest(step=step):
                self.assertInDoc("{0} 分以上".format(minutes), self.steps[step], SECURITY_MD)
        self.assertInDoc("{0} 分以上".format(minutes), doc(SPECIFICATION_MD), SPECIFICATION_MD)

    def test_the_waits_of_the_automatic_revert_are_the_ones_of_the_script(self):
        self.assertIn("acquire_lock 1800", self.script)
        self.assertIn("RestartSec=60", self.script)
        chapter = section(self.guide, "### 4.4 ", "\n---\n")
        self.assertInDoc("最大 30 分", chapter, SECURITY_MD)
        self.assertInDoc("60 秒後", chapter, SECURITY_MD)

    def test_the_documented_rollbacks_name_a_step(self):
        steps = set(harden_steps())
        wrong = []
        for path in current_doc_paths() + [CHANGELOG_PATH]:
            for number, line in enumerate(read_text(path).splitlines(), start=1):
                wrong.extend("{0}:{1}: --rollback {2}".format(os.path.relpath(path, REPO_ROOT), number, word)
                             for word in re.findall(r"--rollback[ \t]+([a-z][a-z-]*)", line) if word not in steps)
        self.assertEqual(wrong, [], "--rollback に続く手順の名前が違います")

    def test_every_long_option_of_the_guide_is_an_option_of_a_script_or_a_known_command(self):
        known = shell_options("harden.sh") | shell_options("security_check.sh") | cli_options()
        known |= {"--name", "--base-url", "--list-boots", "--no-pager"}
        unknown = sorted(set(_OPTION.findall(self.guide)) - known)
        self.assertEqual(unknown, [], "手引きに、スクリプトにも既知のコマンドにも無いオプションがあります（綴りの違い）")

    def test_the_public_review_does_not_name_the_flag_and_the_file_of_an_unfixed_deletion_problem(self):
        text = doc(SECURITY_REVIEW_MD)
        self.assertNotInDoc("--prune", text, SECURITY_REVIEW_MD)
        self.assertNotInDoc("manifest.json", text, SECURITY_REVIEW_MD)

    def test_the_chrony_sources_file_is_also_written_when_the_servers_are_carried_over(self):
        row = row_naming(self.guide, "/etc/chrony/sources.d/campus-chime-harden.sources")
        for needle in ("--ntp-server", "引き継"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, row, SECURITY_MD)
        self.assertIn('NTP_SERVERS_EFFECTIVE+=("${host}")', self.script)
        self.assertIn("timesyncd に設定されていた NTP サーバーを引き継ぎます", self.script)

    def test_the_review_does_not_say_the_old_procedure_had_no_reboot(self):
        review = doc(SECURITY_REVIEW_MD)
        self.assertNotInDoc("再起動の決まりもなかった", review, SECURITY_REVIEW_MD)
        row = row_naming(review, "| 4 | 条件つきで中")
        self.assertInDoc("毎月", row, SECURITY_REVIEW_MD)
        self.assertInDoc("学期ごとの更新と再起動", row, SECURITY_REVIEW_MD)

    def test_the_guide_describes_the_port_detection_and_the_force_limit(self):
        step = self.steps["firewall"]
        for needle in ("sshd -T", "ssh.socket", "22 とは限りません", "`--force` を付けても止まります", "22 だけを開けます"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, step, SECURITY_MD)
        self.assertIn("tcp dport", self.script)
        self.assertIn("--force でも止めます", self.script)

    def test_the_timing_checks_of_the_updates_step_are_the_ones_of_the_script(self):
        step = self.steps["updates"]
        for needle in ("timedatectl set-timezone", "UTC", "--force"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, step, SECURITY_MD)
        self.assertIn("timedatectl set-timezone", self.script)

    def test_the_service_step_describes_the_checks_before_the_change(self):
        step = self.steps["service"]
        for needle in ("WorkingDirectory", "ExecStart", "`~`", "sudo mkdir -p", "sudo chown", "`$`"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, step, SECURITY_MD)
        self.assertIn("runuser", self.script)
        self.assertIn("sudo mkdir -p", self.script)


def shell_function(text: str, name: str) -> str:
    """シェルスクリプトの関数 ``name() { … }`` の本体（閉じ括弧だけの行の手前まで）。"""
    match = re.search(r"^{0}\(\) \{{\n(.*?)^\}}$".format(re.escape(name)), text, re.MULTILINE | re.DOTALL)
    assert match, "関数 {0} が見つかりません".format(name)
    return match.group(1)


class ServiceDirsInDocsTest(DocTestCase):
    """``setup.sh`` が再起動の前に作るフォルダ（保護の下のサービスが書き込む場所）の記述が、スクリプトと同じであること。"""

    def script_dirs(self) -> List[str]:
        match = re.search(r"^SERVICE_WRITE_DIRS=\(([^)\n]*)\)", read_text(SETUP_SH), re.MULTILINE)
        self.assertIsNotNone(match, "setup.sh に SERVICE_WRITE_DIRS の行がありません")
        return match.group(1).split()

    def documents(self) -> List[Tuple[str, str]]:
        changelog = section(read_text(CHANGELOG_PATH), "## [6.2.0]", "\n## [6.1.0]")
        return [(SPECIFICATION_MD, row_naming(section(doc(SPECIFICATION_MD), "### 4.19", "\n---\n"), "| `setup.sh` |")),
                (SETUP_MD, section(doc(SETUP_MD), "## 5. 本体を導入する", "## 6.")),
                (SECURITY_MD, subsections(doc(SECURITY_MD), "5.")["service"]),
                (CHANGELOG_PATH, changelog)]

    def test_the_script_makes_the_two_fixed_folders(self):
        self.assertEqual(self.script_dirs(), ["cache", "assets/generated"])

    def test_the_folders_are_made_just_before_the_restart_and_only_there(self):
        script = read_text(SETUP_SH)
        calls = [match.start() for match in re.finditer(r"^[ \t]+prepare_service_dirs$", script, re.MULTILINE)]
        self.assertEqual(len(calls), 1, "prepare_service_dirs は、再起動する分岐の 1 か所でだけ呼ぶ")
        restart = script.index('sudo systemctl restart "${SERVICE_NAME}"')
        self.assertEqual(script[calls[0]:restart].split(), ["prepare_service_dirs"])
        self.assertLess(script.index("restart_withheld=1"), calls[0])

    def test_making_them_does_not_use_sudo(self):
        body = shell_function(read_text(SETUP_SH), "prepare_service_dirs")
        code = [line for line in body.splitlines() if not line.lstrip().startswith("#")]
        self.assertFalse([line for line in code if "sudo" in line], "フォルダは実行している利用者で作る（sudo を使わない）")
        self.assertIn('mkdir -p "${REPO_DIR}/${rel}"', body)

    def test_the_header_that_help_shows_names_both_folders(self):
        header = []
        for line in read_text(SETUP_SH).splitlines()[1:]:
            if not line.startswith("#"):
                break
            header.append(line)
        text = "\n".join(header)
        for rel in self.script_dirs():
            with self.subTest(folder=rel):
                self.assertIn("{0}/".format(rel), text)

    def test_the_documents_name_the_folders_the_script_makes(self):
        for name, text in self.documents():
            for rel in self.script_dirs():
                with self.subTest(doc=name, folder=rel):
                    self.assertTrue(text, "{0} に該当する節がありません".format(name))
                    self.assertInDoc("`{0}/`".format(rel), text, name)

    def test_the_specification_row_says_what_the_script_does_not_do(self):
        row = row_naming(section(doc(SPECIFICATION_MD), "### 4.19", "\n---\n"), "| `setup.sh` |")
        for needle in ("prepare_service_dirs", "`config.json` からは読まない", "root で実行したときは何も作らず", "`sudo` は使わない",
                       "`--no-service`", "警告だけで導入は止めず"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, row, SPECIFICATION_MD)

    def test_a_folder_moved_by_the_config_is_left_to_the_service_step_in_the_guide_and_the_specification(self):
        self.assertInDoc("`config.json` で場所を変えているときは、この手順が求めた場所を作ります",
                         subsections(doc(SECURITY_MD), "5.")["service"], SECURITY_MD)
        self.assertInDoc("`setup.sh` も、サービスを再起動する前に", section(doc(SPECIFICATION_MD), "### 6.3", "\n---\n"), SPECIFICATION_MD)

    def test_the_guide_does_not_tell_to_make_them_as_root(self):
        step = subsections(doc(SECURITY_MD), "5.")["service"]
        self.assertInDoc("root で実行したときは作らず", step, SECURITY_MD)
        self.assertIn("root で実行しているため", read_text(SETUP_SH))


class HardenPendingItemInDocsTest(DocTestCase):
    """点検の「harden.sh の保留」の項目（``check_harden_pending``）の記述が、スクリプトと同じであること。"""

    def setUp(self):
        self.script = read_text(SECURITY_CHECK_SH)
        self.body = shell_function(self.script, "check_harden_pending")
        self.spec_row = row_naming(section(doc(SPECIFICATION_MD), "### 4.19", "\n---\n"), "| `security_check.sh` |")

    def sudo_only_branch(self) -> str:
        return self.body.rsplit("\n  else\n", 1)[1]

    def test_the_record_lines_are_the_ones_harden_sh_writes(self):
        harden = read_text(HARDEN_SH)
        self.assertIn('meta_set "${PENDING_FILE}" window', harden)
        self.assertIn('meta_set "${PENDING_FILE}" "$1" "${NOW}"', harden)
        for key in ("ssh", "firewall", "sudo", "window"):
            with self.subTest(key=key):
                self.assertIn("{0}=*)".format(key), self.body)
                self.assertInDoc("`{0}=".format(key), self.spec_row, SPECIFICATION_MD)

    def test_the_window_that_is_assumed_when_it_cannot_be_read_is_the_one_of_harden_sh(self):
        match = re.search(r"\*\) window=(\d+) ;; esac", self.body)
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), script_constant("harden.sh", "REVERT_AFTER"))
        self.assertInDoc("既定（`REVERT_AFTER`）と同じ {0} 分".format(match.group(1)), self.spec_row, SPECIFICATION_MD)

    def test_a_stuck_sudo_step_alone_is_not_told_to_be_confirmed(self):
        branch = self.sudo_only_branch()
        self.assertIn("sudo の手順が途中で止まりました。数分で自動で元に戻ります", branch)
        self.assertIn("確定の操作は要りません", branch)
        self.assertNotIn("--confirm", branch)
        self.assertIn("--confirm", self.body.split("\n  else\n")[0])
        self.assertInDoc("この項目に `--confirm` は書かない", self.spec_row, SPECIFICATION_MD)

    def test_the_guide_says_the_same_for_a_stuck_sudo_step(self):
        steps = subsections(doc(SECURITY_MD), "5.")
        sudo = steps["sudo"]
        self.assertInDoc("sudo の手順が途中で止まりました", sudo, SECURITY_MD)
        confirms = [line for line in sudo.splitlines() if "--confirm" in line]
        self.assertTrue(confirms)
        self.assertEqual([line for line in confirms if "要りません" not in line], [],
                         "sudo の手順の節は、--confirm が要らないとだけ書く")
        confirming = section(doc(SECURITY_MD), "## 4. ", "### 4.1 ")
        self.assertInDoc("「harden.sh の保留」の行", confirming, SECURITY_MD)
        self.assertInDoc("確定の操作は要らない（できない）", confirming, SECURITY_MD)

    def test_the_messages_the_documents_quote_are_the_ones_the_script_prints(self):
        for needle in ("確定していません（手順: ", "確定しないと ${window} 分で自動で元に戻ります", "数分で自動で元に戻ります（パスワードなしの sudo が戻る）"):
            with self.subTest(needle=needle):
                self.assertIn(needle, self.body)
        for needle in ("数分で自動で元に戻ります", "確定しないと N 分で自動で元に戻ります"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, self.spec_row, SPECIFICATION_MD)

    def test_the_fix_line_names_the_repository_by_its_absolute_quoted_path(self):
        self.assertIn("printf '%q' \"${REPO_DIR}/scripts/harden.sh\"", self.body)
        self.assertInDoc("`printf %q` で引用する", self.spec_row, SPECIFICATION_MD)
        self.assertInDoc("sudo bash /home/pi/campus-chime/scripts/harden.sh --confirm", self.spec_row, SPECIFICATION_MD)

    def test_what_counts_as_nothing_pending_is_the_same_in_the_script_and_the_specification(self):
        self.assertIn('[ "${has_ssh}${has_firewall}${has_sudo}" = 000 ]', self.body)
        self.assertIn("[ -f \"${pending_file}\" ]", self.body)
        self.assertInDoc("手順の行が 1 つも無い記録（`window` だけ・空・手順でない行）と、普通のファイルでない記録は、確定待ちなしの `[OK]`",
                         self.spec_row, SPECIFICATION_MD)

    def test_a_run_with_unknown_items_says_so_as_root_too(self):
        self.assertIn("理由は上の各行にあります", self.script)
        self.assertInDoc("すでに `sudo` を付けているのに出るときは、道具が無い・ファイルを読めない、などが理由です（各行に書いてあります）",
                         doc(SECURITY_MD), SECURITY_MD)

    def test_the_documents_say_the_check_writes_nothing_even_as_root(self):
        self.assertIn("apt_read() {", self.script)
        self.assertInDoc("root で実行しても、apt の索引の写しは作り直しません", doc(SECURITY_MD), SECURITY_MD)
        self.assertInDoc("root で実行しても、apt の索引の写し（`/var/cache/apt`）を作り直さない",
                         section(read_text(CHANGELOG_PATH), "## [6.2.0]", "\n## [6.1.0]"), "CHANGELOG.md")
        self.assertInDoc("root で実行しても `/var/cache/apt` に何も書かない", self.spec_row, SPECIFICATION_MD)


class SecuritySectionReferencesInDocsTest(unittest.TestCase):
    """``SECURITY.md 3.2 節``・``SECURITY_REVIEW.md 7.1 節`` のように、ほかの文書が指す節が実在すること。"""

    REFERENCE = re.compile(r"(SECURITY|SECURITY_REVIEW)\.md(?:\]\([^)]*\)|[`\])])*[ \t]*(?:の[ \t]*)?(\d+(?:\.\d+)?)[ \t]*[節章]")

    def test_the_reference_pattern_reads_the_written_styles(self):
        for text, target, number in (("SECURITY.md 3.2 節", "SECURITY", "3.2"),
                                     ("[SECURITY_REVIEW.md](SECURITY_REVIEW.md) 7.1 節", "SECURITY_REVIEW", "7.1"),
                                     ("`SECURITY.md` の 8 節", "SECURITY", "8")):
            with self.subTest(text=text):
                self.assertEqual(self.REFERENCE.findall(text), [(target, number)])

    def test_every_referenced_section_exists(self):
        headings = {"SECURITY": heading_numbers(doc(SECURITY_MD)),
                    "SECURITY_REVIEW": heading_numbers(doc(SECURITY_REVIEW_MD))}
        problems = []
        for path in doc_paths() + [CHANGELOG_PATH]:
            for target, number in self.REFERENCE.findall(read_text(path)):
                if number not in headings[target]:
                    problems.append("{0}: {1}.md の {2}".format(os.path.relpath(path, REPO_ROOT), target, number))
        self.assertEqual(problems, [], "実在しない節を指しています（見出しを変えたら参照も直す）")


# -- 導入手順（書き込む OS の版・git・音の出力先・時報の時間帯・休館日の確かめ方） ------------

#: この手順書が書き込ませる OS の版（``/etc/os-release`` の ``VERSION_CODENAME``）。
TARGET_CODENAME = "bookworm"


class OsImageInDocsTest(DocTestCase):
    """標準の版が新しくなったあとも、手順書が Bookworm を選ばせ、書き込んだあとに確かめさせること。"""

    def test_setup_picks_the_bookworm_image_although_the_default_is_newer(self):
        step = section(doc(SETUP_MD), "### 1-2.", "### 1-3.")
        for needle in ("Trixie", TARGET_CODENAME.capitalize(), "Legacy"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, step, SETUP_MD)
        # 「Legacy」の付かない名前をそのまま選ばせると、Trixie が書き込まれる
        self.assertNotInDoc("**`Raspberry Pi OS Lite (32-bit)`**", step, SETUP_MD)

    def test_setup_confirms_the_written_version_before_installing(self):
        before_install = section(doc(SETUP_MD), "## 2.", "## 5.")
        self.assertInDoc("grep VERSION_CODENAME /etc/os-release",
                         "".join(fenced_blocks(before_install)), SETUP_MD)
        self.assertInDoc("`VERSION_CODENAME={0}`".format(TARGET_CODENAME), before_install, SETUP_MD)

    def test_the_summaries_say_which_version_to_write(self):
        self.assertInDoc("Trixie", section(doc(README_MD), "## 5.", "## 6."), README_MD)
        self.assertInDoc(TARGET_CODENAME.capitalize(),
                         section(doc(KNOWLEDGE_BASE_MD), "## 1.", "## 2."), KNOWLEDGE_BASE_MD)


_APT_GIT = re.compile(r"^(?:sudo )?apt(?:-get)? [^\n#]*\binstall\b[^\n#]* git(?![\w.-])", re.MULTILINE)


class CloneInDocsTest(DocTestCase):
    """git の入っていない OS でも、書かれた順に実行すれば clone できること。"""

    def test_git_is_installed_before_the_clone(self):
        for name in (README_MD, SETUP_MD):
            with self.subTest(doc=name):
                commands = "".join(fenced_blocks(doc(name)))
                clone = commands.find("git clone ")
                self.assertGreaterEqual(clone, 0, "{0} に git clone の例がありません".format(name))
                self.assertRegex(commands[:clone], _APT_GIT,
                                 "{0}: git clone の前に git を入れる手順がありません".format(name))


#: サウンドのカードの番号を、決め打ちで書いたコマンド（番号は機器の構成で変わる）。
_FIXED_CARD = re.compile(r"do_audio[ \t]+\d|defaults\.(?:pcm|ctl)\.card[ \t]+\d|^card=\d", re.MULTILINE)


class SoundOutputInDocsTest(DocTestCase):
    """音の出力先は ``aplay -l`` で調べた番号で指定させ、鳴らないときは指定を確かめさせること。"""

    def test_no_command_chooses_a_card_by_a_fixed_number(self):
        for name in (README_MD, SETUP_MD, KNOWLEDGE_BASE_MD):
            with self.subTest(doc=name):
                found = _FIXED_CARD.findall("".join(fenced_blocks(doc(name))))
                self.assertEqual(found, [], "カードの番号は aplay -l で調べてから指定させる")

    def test_the_output_is_chosen_after_listing_the_cards(self):
        step = section(doc(SETUP_MD), "### 4-1.", "### 4-2.")
        self.assertInDoc("bcm2835 Headphones", step, SETUP_MD)
        commands = "".join(fenced_blocks(step))
        self.assertInDoc("aplay -l", commands, SETUP_MD)
        self.assertInDoc("/etc/asound.conf", commands, SETUP_MD)
        self.assertLess(commands.index("aplay -l"), commands.index("/etc/asound.conf"))

    def test_the_no_sound_steps_look_at_the_settings_that_choose_the_output(self):
        for name, start, end in ((SETUP_MD, "### 10-1.", "### 10-2."),
                                 (KNOWLEDGE_BASE_MD, "### 4-2.", "### 4-3.")):
            with self.subTest(doc=name):
                commands = "".join(fenced_blocks(section(doc(name), start, end)))
                self.assertInDoc("~/.asoundrc", commands, name)
                self.assertInDoc("/etc/asound.conf", commands, name)


def voiced_hours() -> List[int]:
    """既定の言い回しで、時刻アナウンスの作り置きの声がある時刻。"""
    voices = load_manifest()
    settings = DEFAULT_CONFIG["time_signal"]
    return [hour for hour in range(24)
            if normalize_phrase(timesignal.announce_text(hour, settings)) in voices]


def unvoiced_announcements(overrides: dict) -> List[str]:
    """設定の例 ``overrides`` を既定値に重ねたとき、作り置きの声が無い時刻アナウンス。"""
    data = copy.deepcopy(DEFAULT_CONFIG)
    _merge(data, overrides)
    voices = load_manifest()
    return [phrase for phrase in announcement_phrases(Config(data, base_dir=BASE_DIR))
            if normalize_phrase(phrase) not in voices]


class HourRangeExamplesInDocsTest(DocTestCase):
    """時報の時間帯の例をそのまま写しても無音にならず、広げるときに要る作業が書いてあること。"""

    def setUp(self):
        hours = voiced_hours()
        self.assertEqual(hours, list(range(hours[0], hours[-1] + 1)))
        self.voiced = "{0}〜{1} 時".format(hours[0], hours[-1])

    def test_every_config_example_that_changes_the_hours_has_all_its_voices(self):
        checked = []
        for path in current_doc_paths():
            name = os.path.relpath(path, REPO_ROOT)
            for block in fenced_blocks(read_text(path)):
                if block.lstrip().startswith("{") and re.search(r'"(?:start_hour|end_hour)"', block):
                    checked.append(name)
                    with self.subTest(doc=name, example=block.strip()):
                        self.assertEqual(unvoiced_announcements(json.loads(block)), [],
                                         "例のとおりに設定すると、この文言が無音になります")
        self.assertIn(os.path.join("docs", "SETUP.md"), checked, "例が 1 つも拾えていません")

    def test_widening_the_hours_leaves_the_new_hours_without_a_voice(self):
        # 文書の「範囲の外に広げると無音」という説明の裏づけ
        settings = DEFAULT_CONFIG["time_signal"]
        hours = voiced_hours()
        widened = {"schedule": {"hourly": {"start_hour": hours[0] - 1, "end_hour": hours[-1] + 1}}}
        self.assertEqual(unvoiced_announcements(widened),
                         [timesignal.announce_text(hour, settings)
                          for hour in (hours[0] - 1, hours[-1] + 1)])

    def test_setup_says_what_widening_the_hours_needs(self):
        chapter = section(doc(SETUP_MD), "## 7. 設定を変える", "\n## 8.")
        part = section(chapter, "**時報の時間帯を変える", "\n**お昼")
        for needle in (self.voiced, "無音", "--config", "8 章"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, part, SETUP_MD)
        self.assertNotInDoc("対策済み", part, SETUP_MD)
        update = section(doc(SETUP_MD), "## 9. 更新のしかた", "### A.")
        self.assertInDoc("`schedule.hourly.start_hour` / `end_hour`", update, SETUP_MD)

    def test_the_readme_row_for_the_hours_says_what_widening_needs(self):
        row = next(line for line in doc(README_MD).splitlines()
                   if line.startswith("| 時報の時間帯を変える |"))
        self.assertIn(self.voiced, row)
        self.assertIn("音声", row)

    def test_the_closing_time_is_documented_with_the_recording_that_names_it(self):
        chapter = section(doc(SETUP_MD), "## 7. 設定を変える", "\n## 8.")
        part = section(chapter, "**閉館放送の時刻を変える", "\n**土曜日")
        self.assertInDoc("announce.wav", part, SETUP_MD)
        row = next(line for line in doc(README_MD).splitlines()
                   if line.startswith("| 閉館放送の時刻を変える |"))
        self.assertIn("announce.wav", row)


#: 休館日を確かめるのに足りる ``--schedule`` の件数。平日は 1 日 8 件なので、件数なし（10 件）では
#: 1 日あまりしか出ず、先の休館日の行が現れない。
CLOSURE_SCHEDULE_ROWS = 100


class ClosureConfirmationInDocsTest(DocTestCase):
    """休館日が効いたかの確かめ方どおりにすると、本当にその行が出ること。"""

    #: 金曜の昼。休館日の例（11/02 の月曜）の 10 日前。
    NOW = datetime(2026, 10, 23, 12, 30, tzinfo=ZONE)
    CLOSED_LINE = "休館 2026-11-02（月） 学園祭"

    def test_the_command_setup_gives_for_confirming_a_closure_really_shows_it(self):
        chapter = section(doc(SETUP_MD), "## 7. 設定を変える", "\n## 8.")
        part = section(chapter, "**{0}**".format(CLOSURES_HEADING), "\n**今日だけ")
        advice = next((line for line in part.splitlines() if "反映されたか" in line), "")
        counts = [int(number) for number in re.findall(r"--schedule (\d+)", advice)]
        self.assertTrue(counts, "SETUP.md: 件数を付けた --schedule を案内していません: " + advice)
        self.assertInDoc("--status", advice, SETUP_MD)
        with tempfile.TemporaryDirectory() as directory, example_clock(self.NOW):
            app = _app_in(directory, **setup_example(CLOSURES_HEADING))
            for count in counts:
                with self.subTest(count=count):
                    self.assertIn(self.CLOSED_LINE, printing(cli.show_schedule, app, count)[1])
            # 件数なしでは出ないこと（案内を件数なしに戻してはいけない理由）
            default = cli.build_parser().parse_args(["--schedule"]).schedule
            self.assertNotIn(self.CLOSED_LINE, printing(cli.show_schedule, app, default)[1])

            def no_command(*args, **kwargs):
                raise FileNotFoundError("timedatectl / systemctl は使わない")

            collected = status.collect_status(app, run=no_command, production=True)
            self.assertIn(date(2026, 11, 2), [day for day, _ in collected.closures])

    def test_no_document_looks_for_a_closure_with_schedule_without_a_count(self):
        status_part = "休館日（今後 {0} 日）".format(status.CLOSURE_DAYS)
        problems = []
        for name in (README_MD, SETUP_MD, KNOWLEDGE_BASE_MD):
            for sentence in re.split(r"[。\n]", doc(name)):
                if "休館" not in sentence or not re.search(r"--schedule(?![ \t]*\d)", sentence):
                    continue
                counts = [int(number) for number in re.findall(r"--schedule (\d+)", sentence)]
                if status_part not in sentence and max(counts, default=0) < CLOSURE_SCHEDULE_ROWS:
                    problems.append("{0}: {1}".format(name, sentence.strip()))
        self.assertEqual(problems, [], "件数なしの --schedule は 10 件だけで、休館の行が出ないことがあります")

    def test_the_command_list_of_the_knowledge_base_shows_how_to_see_closures(self):
        commands = "".join(fenced_blocks(section(doc(KNOWLEDGE_BASE_MD), "## 2.", "## 3.")))
        self.assertInDoc("--schedule {0}".format(CLOSURE_SCHEDULE_ROWS), commands, KNOWLEDGE_BASE_MD)


# -- 時計が飛んだとき（見送り・選び直し）と、壊れた音源を飛ばすこと ------------------------------

#: 再生の直前の遅れが、これより大きい回は鳴らさない（既定の設定）。
LATE_LIMIT_SECONDS = int(DEFAULT_CONFIG["schedule"]["catchup_grace_seconds"]) + LATE_MARGIN_SECONDS


def table_row(text: str, start: str) -> str:
    """``text`` の中の、``start`` で始まる表の行（無ければ空文字列）。"""
    return next((line for line in text.splitlines() if line.startswith(start)), "")


def _quiet_app(directory: str) -> ChimeApp:
    """``_app_in`` の、時報音もリポジトリではなく ``directory`` に作るもの。"""
    return _app_in(directory, time_signal={"output_file": os.path.join(directory, "time_signal.wav")})


def _only_history_entry(directory: str) -> dict:
    entries = History(os.path.join(directory, "history.jsonl")).recent(status.HISTORY_LIMIT)
    assert len(entries) == 1, entries
    return entries[0]


class ClockJumpInDocsTest(DocTestCase):
    """時計が飛んだときに画面・ログ・履歴に出るものと、残る限界が、運用の手引きに書いてあること。"""

    def reading_guide(self) -> str:
        return section(doc(KNOWLEDGE_BASE_MD), "### 3-6.", "\n---\n")

    def troubleshooting(self) -> str:
        return section(doc(KNOWLEDGE_BASE_MD), "### 4-1.", "### 4-2.")

    def clock_section(self) -> str:
        return section(doc(KNOWLEDGE_BASE_MD), "### 4-5.", "### 4-6.")

    def test_a_late_broadcast_is_explained_as_the_code_records_it(self):
        with tempfile.TemporaryDirectory() as directory, logs_enabled():
            app = _quiet_app(directory)
            event = _event(app, date(2026, 10, 14), "hourly:11")
            moment = [event.play_at - timedelta(seconds=30)]
            build = app.builder.build

            def build_while_the_clock_jumps(chosen):
                plan = build(chosen)
                moment[0] = event.play_at + timedelta(seconds=LATE_LIMIT_SECONDS + 30)
                return plan

            with mock.patch.object(app.scheduler, "now", lambda: moment[0]), \
                    mock.patch.object(app.scheduler, "sleep_until", return_value=True), \
                    mock.patch.object(app.builder, "build", build_while_the_clock_jumps), \
                    self.assertLogs("chime.app", level="WARNING") as captured:
                app.run_event(event)
            entry = _only_history_entry(directory)

        line = status.describe_entry(entry, ZONE)
        label = line.split()[3]
        self.assertEqual(label, "見送り", line)
        reading = self.reading_guide()
        row = table_row(reading, "| {0} |".format(label))
        self.assertIn("予定の時刻を約 N 分過ぎたため", row)
        self.assertIn("`late_seconds`", row)
        self.assertIn("要確認", row)
        [reason] = [reason for reason in status.attention(status.Status(
            version="x", now=moment[0], ntp=True, active="active", enabled="enabled",
            backend="pygame", production=True, history=[entry], upcoming=[],
            coverage=phrases.Coverage(total=1, missing=[], by_kind={}), zone=ZONE))]
        self.assertInDoc("| {0} |".format(reason.split("（")[0]), reading, KNOWLEDGE_BASE_MD)
        [message] = [record.getMessage() for record in captured.records]
        before, after = message.split(" {0} ".format(LATE_LIMIT_SECONDS + 30))
        troubleshooting = self.troubleshooting()
        self.assertInDoc("{0} … {1}".format(before, after.split(": ")[0]), troubleshooting, KNOWLEDGE_BASE_MD)
        self.assertTrue(table_row(troubleshooting, "| {0}（".format(label)), "4-1 の履歴の表に行がありません")
        self.assertIn("・{0}・".format(label), table_row(doc(README_MD), "| 放送の履歴 |"))

    def test_a_clock_set_back_is_explained_with_the_message_the_code_logs(self):
        moment = [datetime(2026, 10, 14, 12, 0, tzinfo=ZONE)]
        scheduler = Scheduler(DEFAULT_CONFIG["schedule"], ZONE, 3.0, clock=lambda: moment[0])
        self.assertTrue(scheduler.sleep_until(moment[0]))
        moment[0] -= timedelta(hours=1)
        with logs_enabled(), self.assertLogs("chime.scheduler", level="WARNING") as captured:
            self.assertFalse(scheduler.sleep_until(moment[0]))
        [message] = [record.getMessage() for record in captured.records]
        self.assertInDoc(message.replace("3600", "…"), self.troubleshooting(), KNOWLEDGE_BASE_MD)

    def test_the_thresholds_are_the_ones_the_code_uses(self):
        part = self.clock_section()
        for needle in ("{0} 秒".format(LATE_LIMIT_SECONDS), "＋ {0} 秒".format(LATE_MARGIN_SECONDS),
                       "{0:g} 秒より大きく戻".format(CLOCK_BACK_SECONDS)):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, part, KNOWLEDGE_BASE_MD)
        self.assertInDoc("{0} 秒".format(LATE_LIMIT_SECONDS),
                         table_row(doc(README_MD), "| 時計が飛んだとき |"), README_MD)

    def test_the_limits_that_remain_are_written_as_the_code_behaves(self):
        # 限界の裏づけ: 違う時刻に鳴らした回はその日は選ばれず、1 日戻すとまた選ばれる
        moment = [datetime(2026, 10, 14, 11, 59, tzinfo=ZONE)]
        scheduler = Scheduler(DEFAULT_CONFIG["schedule"], ZONE, 3.0, clock=lambda: moment[0])
        with tempfile.TemporaryDirectory() as directory:
            app = _quiet_app(directory)
            app.state.mark_fired("hourly:12", "2026-10-14")

            def next_chosen():
                return scheduler.next_event(is_fired=lambda event: app.state.is_fired(event.key, event.day))

            self.assertEqual(next_chosen().key, "hourly:13")
            moment[0] -= timedelta(days=1)
            self.assertEqual((next_chosen().key, next_chosen().day), ("hourly:12", "2026-10-13"))
        part = self.clock_section()
        for needle in ("再生済み", "--test-hourly 12", "1 日以上", "時刻の同期"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, part, KNOWLEDGE_BASE_MD)
        self.assertInDoc("4-5", section(doc(KNOWLEDGE_BASE_MD), "### 4-6.", "### 4-7."), KNOWLEDGE_BASE_MD)


class BrokenSoundInDocsTest(DocTestCase):
    """壊れた音源があるときの動き（飛ばす・打ち切る・作り直す）が、文書に書いてあること。"""

    def play_two(self, failure: Exception):
        """1 つ目の音源が ``failure`` で失敗する 2 つの部品を放送し、``(鳴った部品, 履歴, ログ)`` を返す。"""
        with tempfile.TemporaryDirectory() as directory, logs_enabled():
            app = _quiet_app(directory)
            event = _event(app, date(2026, 10, 14), "hourly:10")
            sound = os.path.join(directory, "sound.wav")
            with open(sound, "wb") as handle:
                handle.write(b"x")
            played = []

            def play_one(segment):
                if segment.label == "壊れた部品":
                    raise failure
                played.append(segment.label)

            plan = PlaybackPlan(event=event, segments=[Segment(sound, label="壊れた部品"),
                                                       Segment(sound, label="残りの部品")])
            with mock.patch.object(app.player, "play_one", play_one), \
                    self.assertLogs("chime", level="ERROR") as captured:
                _broadcast(app, event, plan)
            return played, _only_history_entry(directory), [r.getMessage() for r in captured.records]

    def test_a_skipped_sound_is_explained_with_the_note_status_prints(self):
        played, entry, messages = self.play_two(audio.PlaybackError("壊れている"))
        self.assertEqual(played, ["残りの部品"])
        line = status.describe_entry(entry, ZONE)
        self.assertTrue(line.endswith("一部のみ  1/2 件を再生"), line)
        note = "N/M 件を再生"
        message = next(text for text in messages if "飛ばします" in text).split(": ")[0]
        reading = section(doc(KNOWLEDGE_BASE_MD), "### 3-6.", "\n---\n")
        row = table_row(reading, "| 一部のみ |")
        for needle in (note, message, "要確認"):
            self.assertIn(needle, row)
        [reason] = [reason for reason in status.attention(status.Status(
            version="x", now=datetime(2026, 10, 14, 10, 1, tzinfo=ZONE), ntp=True, active="active",
            enabled="enabled", backend="pygame", production=True, history=[entry], upcoming=[],
            coverage=phrases.Coverage(total=1, missing=[], by_kind={}), zone=ZONE))]
        self.assertInDoc("| {0} |".format(reason.split("（")[0]), reading, KNOWLEDGE_BASE_MD)
        troubleshooting = section(doc(KNOWLEDGE_BASE_MD), "### 4-1.", "### 4-2.")
        self.assertInDoc("`{0}: …`".format(message), troubleshooting, KNOWLEDGE_BASE_MD)
        self.assertTrue(table_row(troubleshooting, "| 一部のみ（行末に「{0}」）".format(note)),
                        "4-1 の履歴の表に行がありません")
        self.assertIn("飛ばして", table_row(doc(README_MD), "| 壊れた音源 |"))

    def test_a_cut_off_sound_ends_that_broadcast_and_the_documents_say_so(self):
        played, entry, _ = self.play_two(audio.PlayerFailure("再生が終わらないため打ち切りました"))
        self.assertEqual((played, entry["result"]), ([], "error"))
        rows = {
            KNOWLEDGE_BASE_MD: table_row(doc(KNOWLEDGE_BASE_MD), "| `再生が終わらないため打ち切りました"),
            SETUP_MD: table_row(section(doc(SETUP_MD), "### 10-8.", "## 11."), "「エラー」で"),
        }
        for name, row in rows.items():
            with self.subTest(doc=name):
                self.assertIn("残りは鳴ら", row)
                self.assertNotIn("次へ進", row)

    def test_a_broken_time_signal_is_rebuilt_and_the_guide_says_so(self):
        with tempfile.TemporaryDirectory() as directory, logs_enabled():
            path = os.path.join(directory, "time_signal.wav")
            open(path, "wb").close()
            with self.assertLogs("chime.timesignal", level="WARNING") as captured:
                timesignal.ensure_time_signal(path, DEFAULT_CONFIG["time_signal"],
                                              DEFAULT_CONFIG["audio"]["mixer"])
            self.assertGreater(os.path.getsize(path), 0)
        message = captured.records[0].getMessage().split(": ")[0]
        for part, row_start in ((("### 3-6.", "\n---\n"), "| 音源 NG（時報音）"),
                                (("### 4-1.", "### 4-2."), "| `{0}".format(message))):
            with self.subTest(part=part[0]):
                row = table_row(section(doc(KNOWLEDGE_BASE_MD), *part), row_start)
                self.assertInDoc("作り直", row, KNOWLEDGE_BASE_MD)


class ClockAndSoundInTheSpecificationTest(DocTestCase):
    """仕様書と要件定義書が、時計が飛んだときと壊れた音源の扱いを、実装の値で書いていること。"""

    def part(self, name: str, start: str, end: str) -> str:
        return section(doc(name), start, end)

    def test_the_specification_states_the_thresholds_the_code_uses(self):
        loop = self.part(SPECIFICATION_MD, "### 4.10 ", "### 4.11 ")
        wait = self.part(SPECIFICATION_MD, "### 4.8 ", "### 4.9 ")
        requirement = self.part(REQUIREMENTS_MD, "### FR-07", "### FR-08")
        for name, text in ((SPECIFICATION_MD, loop), (REQUIREMENTS_MD, requirement)):
            for needle in ("{0} 秒".format(LATE_MARGIN_SECONDS), "{0} 秒".format(LATE_LIMIT_SECONDS),
                           "{0:g} 秒より大きく".format(CLOCK_BACK_SECONDS), "見送り", "選び直"):
                with self.subTest(doc=name, needle=needle):
                    self.assertInDoc(needle, text, name)
        self.assertInDoc("{0:g} 秒（`CLOCK_BACK_SECONDS`）".format(CLOCK_BACK_SECONDS), wait, SPECIFICATION_MD)

    def test_the_specification_no_longer_says_the_time_signal_is_only_made_when_missing(self):
        spec = doc(SPECIFICATION_MD)
        self.assertNotInDoc("合成は時報音が無いときだけ", spec, SPECIFICATION_MD)
        row = table_row(self.part(SPECIFICATION_MD, "### 4.2 ", "### 4.3 "), "| `ensure_time_signal")
        self.assertIn("壊れて", row)

    def test_the_specification_says_which_failures_are_skipped(self):
        player = self.part(SPECIFICATION_MD, "### 4.3 ", "### 4.4 ")
        for needle in ("再生できない音源を飛ばします", "`PlayerFailure`"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, player, SPECIFICATION_MD)
        screen = self.part(SPECIFICATION_MD, "### 4.15 ", "### 4.16 ")
        for needle in ("見送り", "N/M 件を再生"):
            with self.subTest(needle=needle):
                self.assertInDoc(needle, screen, SPECIFICATION_MD)


if __name__ == "__main__":
    unittest.main()
