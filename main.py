"""MkDocs マクロ定義

YouTube や X(Twitter) の埋め込みを簡単に記述するためのマクロを提供する。
"""

import calendar
import datetime
import html as html_lib
import json
import logging
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

CACHE_FILE = Path("twitter_embeds.json")

log = logging.getLogger("mkdocs.macros.stream_calendar")


def _load_cache() -> dict:
    """Twitter埋め込みキャッシュを読み込む"""
    if CACHE_FILE.exists():
        return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    return {}


def _save_cache(cache: dict) -> None:
    """Twitter埋め込みキャッシュを保存する"""
    CACHE_FILE.write_text(
        json.dumps(cache, ensure_ascii=False, indent=2),
        encoding="utf-8",
        newline="\n",
    )


def _fallback_html(tweet_url: str, entry: dict | None = None) -> str:
    """センシティブコンテンツ等で oEmbed が使えないツイート用のカスタム HTML

    Args:
        tweet_url: ツイートの URL
        entry: キャッシュエントリ（text, date があれば表示に使う）
    """
    if entry and entry.get("text"):
        text_html = entry["text"].replace("\n", "<br>")
        date = entry.get("date", "")
        return (
            '<div class="tweet-fallback">'
            f'<a href="{tweet_url}" target="_blank"'
            ' class="tweet-fallback__overlay"></a>'
            '<div class="tweet-fallback__header">'
            '<div class="tweet-fallback__avatar">'
            '<img src="https://pbs.twimg.com/profile_images/'
            '1995874320061771776/0-Z5U3dj_normal.jpg" alt="">'
            "</div>"
            '<div class="tweet-fallback__author">'
            '<span class="tweet-fallback__name">白玉餅ましろ</span>'
            '<span class="tweet-fallback__handle">@umamochi_shiro</span>'
            "</div>"
            '<div class="tweet-fallback__logo">'
            '<svg viewBox="0 0 24 24" width="20" height="20">'
            '<path d="M18.244 2.25h3.308l-7.227 8.26 8.502 11.24H16.17'
            "l-5.214-6.817L4.99 21.75H1.68l7.73-8.835L1.254 2.25H8.08"
            "l4.713 6.231zm-1.161 17.52h1.833L7.084 4.126H5.117z"
            '"/></svg></div>'
            "</div>"
            f'<div class="tweet-fallback__text">{text_html}</div>'
            '<div class="tweet-fallback__meta">'
            f'<span class="tweet-fallback__date">{date}</span>'
            '<span class="tweet-fallback__note">'
            "※ 埋め込み表示できないポストです</span>"
            "</div>"
            "</div>"
        )
    return (
        f'<p><a href="{tweet_url}" target="_blank">'
        f"🔗 ポストを見る（X）</a>"
        f"<br><small>※ 埋め込み表示できないポストです</small></p>"
    )


def _extract_tweet_id(url: str) -> str:
    """URL からツイート ID を抽出"""
    match = re.search(r"/status/(\d+)", url)
    if match:
        return match.group(1)
    raise ValueError(f"Invalid tweet URL: {url}")


def _extract_video_id(video_id_or_url: str) -> str:
    """VIDEO_ID または URL から VIDEO_ID を抽出"""
    # すでに VIDEO_ID の場合（11文字の英数字・ハイフン・アンダースコア）
    if re.match(r"^[\w-]{11}$", video_id_or_url):
        return video_id_or_url

    # youtube.com/watch?v=VIDEO_ID
    match = re.search(r"[?&]v=([\w-]{11})", video_id_or_url)
    if match:
        return match.group(1)

    # youtu.be/VIDEO_ID
    match = re.search(r"youtu\.be/([\w-]{11})", video_id_or_url)
    if match:
        return match.group(1)

    # youtube.com/embed/VIDEO_ID
    match = re.search(r"embed/([\w-]{11})", video_id_or_url)
    if match:
        return match.group(1)

    raise ValueError(f"Invalid YouTube video ID or URL: {video_id_or_url}")


# 配信カレンダーの分類（CSS クラス名の接尾辞 → 表示名）。凡例もこの順に並ぶ
CALENDAR_CATEGORIES = {
    "talk": "雑談",
    "event": "記念・お知らせ",
    "utawaku": "歌枠",
    "asmr": "ASMR",
    "drawing": "おえかき",
    "game": "ゲーム",
    "collab": "コラボ・案件",
    "song": "楽曲動画",
}

# カレンダーの元になるページと分類。同じ動画が複数のページにあるときは先のものを使う
CALENDAR_SOURCES = [
    ("collab.md", "collab"),
    ("stream/talk.md", "talk"),
    ("music/utawaku.md", "utawaku"),
    ("stream/asmr.md", "asmr"),
    ("stream/drawing.md", "drawing"),
    ("stream/game.md", "game"),
    ("music/original.md", "song"),
    ("music/cover.md", "song"),
]

# 非公開になった配信（日付, 分類）。本人が下げたものなので、タイトルは載せない
CALENDAR_PRIVATE_STREAMS = [
    ("2025/01/03", "utawaku"),
    ("2025/01/31", "utawaku"),
    ("2025/04/04", "game"),
    ("2025/08/27", "asmr"),
    ("2025/09/04", "game"),
    ("2025/09/16", "game"),
    ("2025/10/02", "game"),
    ("2025/10/07", "game"),
    ("2025/10/15", "utawaku"),
    ("2026/02/11", "asmr"),
    ("2026/02/12", "asmr"),
]

_DATE = r"(\d{4})/(\d{1,2})/(\d{1,2})"
_THUMBNAIL = re.compile(r'youtube_thumbnail\(\s*"([^"]+)"([^)]*)\)')


@dataclass
class _Stream:
    """カレンダーに載せる動画1本分の情報"""

    video_id: str  # 非公開の配信は空文字
    date: datetime.date
    title: str
    category: str


def _to_date(match: re.Match) -> datetime.date:
    """_DATE のマッチを日付に変換"""
    return datetime.date(*map(int, match.groups()))


def _plain_text(text: str) -> str:
    """Markdown のセルや見出しから表示用のテキストだけを取り出す（<br> 以降は捨てる）"""
    text = re.split(r"<br\s*/?>", text)[0]
    text = re.sub(r"\{[^}]*\}", "", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"<[^>]+>", "", text)
    return text.strip()


def _long_video_ids(text: str) -> list[str]:
    """テキスト中の youtube_thumbnail から、ショート動画以外の VIDEO_ID を抽出"""
    return [
        _extract_video_id(m.group(1))
        for m in _THUMBNAIL.finditer(text)
        if "short=True" not in m.group(2)
    ]


def _parse_streams(markdown: str, category: str, source: str) -> list[_Stream]:
    """ページの Markdown から配信の一覧を取り出す

    対象は次の2つの書き方。
    - テーブルの行（日付だけのセルがあるもの）
    - 見出しの下に単独で置いたサムネイル。日付は「配信日: YYYY/MM/DD」の行、
      なければ h2 直下の「- YYYY/MM/DD ～」（シリーズの開始日）を初回の日付とみなす
    """
    streams: list[_Stream] = []
    h2 = h3 = heading = ""
    headers: list[str] = []
    series_start: datetime.date | None = None
    undated: list[str] = []  # 日付の行を待っている単独サムネイル

    def add(video_ids: list[str], date: datetime.date, title: str) -> None:
        is_event = category == "talk" and h2.startswith("記念配信")
        for video_id in video_ids:
            streams.append(
                _Stream(video_id, date, title, "event" if is_event else category)
            )

    def flush() -> None:
        """「配信日:」が見つからなかった単独サムネイルを処理する"""
        nonlocal series_start, undated
        if undated and series_start:
            add(undated, series_start, f"{h2} / {heading}")
            series_start = None
        elif undated:
            log.warning(
                "配信カレンダー: %s の「%s」に配信日がないため載せられません",
                source,
                heading,
            )
        undated = []

    for line in markdown.splitlines():
        line = line.strip()

        if m := re.match(r"(#{2,4})\s+(.+)", line):
            flush()
            heading = _plain_text(m.group(2))
            if len(m.group(1)) == 2:
                h2, h3, series_start = heading, "", None
            elif len(m.group(1)) == 3:
                h3 = heading
            headers = []
        elif line.startswith("|"):
            cells = [c.strip() for c in re.split(r"(?<!\\)\|", line)[1:-1]]
            if not headers:
                headers = cells
                continue
            index, date = next(
                (
                    (i, _to_date(m))
                    for i, c in enumerate(cells)
                    if (m := re.fullmatch(_DATE, c))
                ),
                (0, None),
            )
            video_ids = _long_video_ids(line)
            if date is None or not video_ids:
                continue
            parts = [
                _plain_text(cell)
                for name, cell in zip(headers[index + 1 :], cells[index + 1 :])
                if "リンク" not in name
            ]
            if headers[0] == "#":  # シリーズもの: シリーズ名と回を前に付ける
                number = cells[0] if not cells[0].isdigit() else f"＃{cells[0]}"
                parts.insert(0, f"{h3 or h2} {number}")
            add(video_ids, date, " / ".join(p for p in parts if p))
        elif line.startswith("{{ youtube_thumbnail("):
            if "切り抜き" not in heading:
                undated += _long_video_ids(line)
        elif m := re.match(rf"配信日:\s*{_DATE}", line):
            add(undated, _to_date(m), heading)
            undated = []
        elif series_start is None and (m := re.match(rf"-\s+{_DATE}", line)):
            series_start = _to_date(m)
    flush()
    return streams


def _collect_streams(docs_dir: Path) -> list[_Stream]:
    """全ページから配信を集め、重複を除いて古い順に並べる"""
    found: dict[str, _Stream] = {}
    for path, category in CALENDAR_SOURCES:
        markdown = (docs_dir / path).read_text(encoding="utf-8")
        for stream in _parse_streams(markdown, category, path):
            found.setdefault(stream.video_id, stream)
    private = [
        _Stream("", _to_date(re.fullmatch(_DATE, date)), "（非公開）", category)
        for date, category in CALENDAR_PRIVATE_STREAMS
    ]
    return sorted([*found.values(), *private], key=lambda s: s.date)


def _calendar_month_html(
    year: int, month: int, by_date: dict[datetime.date, list[_Stream]]
) -> str:
    """1か月分のカレンダーの HTML（月曜始まり）"""
    weekdays = "月火水木金土日"
    weekend = {5: " stream-cal--sat", 6: " stream-cal--sun"}
    out = ['<div class="stream-cal">']
    out += [
        f'<div class="stream-cal__weekday{weekend.get(i, "")}">{w}</div>'
        for i, w in enumerate(weekdays)
    ]
    for day in range(1, calendar.monthrange(year, month)[1] + 1):
        date = datetime.date(year, month, day)
        column = date.weekday()
        streams = by_date.get(date, [])
        empty = "" if streams else " stream-cal__day--empty"
        style = f' style="grid-column-start:{column + 1}"' if day == 1 else ""
        out.append(
            f'<div class="stream-cal__day{empty}{weekend.get(column, "")}"{style}>'
            f'<div class="stream-cal__date">{day}'
            f'<span class="stream-cal__date-weekday">（{weekdays[column]}）</span></div>'
        )
        for s in streams:
            title = html_lib.escape(s.title)
            # 色だけでは種類がわからない人のために、ツールチップと alt にも入れる
            hint = f"【{CALENDAR_CATEGORIES[s.category]}】{title}"
            if not s.video_id:
                out.append(
                    f'<div class="stream-cal__item stream-cal__item--private'
                    f' stream-cat--{s.category}" title="{hint}">'
                    f'<span class="stream-cal__private">{title}</span></div>'
                )
                continue
            out.append(
                f'<a class="stream-cal__item stream-cat--{s.category}"'
                f' href="https://www.youtube.com/watch?v={s.video_id}" title="{hint}">'
                f'<img src="https://img.youtube.com/vi/{s.video_id}/mqdefault.jpg"'
                f' alt="{hint}" width="320" height="180" loading="lazy">'
                f'<span class="stream-cal__title" aria-hidden="true">{title}</span></a>'
            )
        out.append("</div>")
    out.append("</div>")
    return "".join(out)


def define_env(env):
    """MkDocs マクロを定義する"""

    @env.macro
    def thumbnail_notice() -> str:
        """サムネイル画像の説明文

        Returns:
            サムネイル画像についての説明文（admonition付き）
        """
        return """!!! info ""
    サムネイル画像をクリックすると動画ページを開きます。  
    サムネイル画像は img.youtube.com から取得しています。"""

    @env.macro
    def youtube_thumbnail(
        video_id_or_url: str, width: int = 120, *, short: bool = False
    ) -> str:
        """YouTube サムネイル画像リンク

        Args:
            video_id_or_url: YouTube の VIDEO_ID または URL
            width: サムネイル画像の幅（デフォルト: 120）
            short: True の場合 /shorts/ リンクを生成する

        Returns:
            サムネイル画像付きリンクの Markdown
        """
        video_id = _extract_video_id(video_id_or_url)
        if short:
            url = f"https://www.youtube.com/shorts/{video_id}"
        else:
            url = f"https://www.youtube.com/watch?v={video_id}"
        thumb_url = f"https://img.youtube.com/vi/{video_id}/mqdefault.jpg"
        return f"[![]({thumb_url}){{ width={width} }}]({url})"

    @env.macro
    def youtube(video_id_or_url: str, start: int = 0) -> str:
        """YouTube 埋め込み（VIDEO_ID または URL を指定可能）

        Args:
            video_id_or_url: YouTube の VIDEO_ID または URL
            start: 開始位置（秒）

        Returns:
            埋め込み用 HTML
        """
        video_id = _extract_video_id(video_id_or_url)
        src = f"https://www.youtube.com/embed/{video_id}"
        params = []
        if start > 0:
            params.append(f"start={start}")
        if params:
            src += "?" + "&".join(params)

        return f"""<div class="video-wrapper">
<iframe src="{src}" title="YouTube video player" frameborder="0" allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share" referrerpolicy="strict-origin-when-cross-origin" allowfullscreen></iframe>
</div>"""

    # ビルド開始時に一度だけ読み込み
    cache = _load_cache()

    @env.macro
    def twitter(tweet_url: str) -> str:
        """Twitter/X 埋め込み（oEmbed API 経由、キャッシュ付き）

        Args:
            tweet_url: ツイートの URL

        Returns:
            埋め込み用 HTML（script タグは除去済み）
        """
        tweet_id = _extract_tweet_id(tweet_url)

        if tweet_id in cache:
            # フォールバックエントリはカスタム HTML で表示
            if cache[tweet_id].get("fallback"):
                return _fallback_html(tweet_url, cache[tweet_id])
            html = cache[tweet_id]["html"]
        else:
            # キャッシュになければ API を叩く
            api_url = "https://publish.x.com/oembed?" + urllib.parse.urlencode(
                {
                    "url": tweet_url,
                    "lang": "ja",
                }
            )
            try:
                with urllib.request.urlopen(api_url) as res:
                    data = json.loads(res.read())
            except urllib.error.HTTPError:
                # センシティブコンテンツ等で埋め込み不可の場合はリンクで表示
                return _fallback_html(tweet_url)

            cache[tweet_id] = {
                "url": tweet_url,
                "html": data["html"],
            }
            _save_cache(cache)
            html = data["html"]

        # script タグを除去（widgets.js は別途1回だけ読み込む）
        # oEmbed のドメインは twitter.com / x.com どちらの場合もある
        html = re.sub(
            r"<script[^>]*(?:twitter|x)\.com/widgets\.js[^>]*></script>",
            "",
            html,
            flags=re.IGNORECASE,
        )
        return html

    @env.macro
    def stream_calendar(year: int) -> str:
        """1年分の配信カレンダー（各ページの表から自動で組み立てる）

        年ごとのページ（calendar/YYYY.md）に置く。月は古い順に並べる。

        Args:
            year: 表示する年

        Returns:
            年と月へのリンク、凡例、月ごとのカレンダーを並べた Markdown
        """
        docs_dir = Path(env.conf["docs_dir"])
        streams = _collect_streams(docs_dir)
        by_date: dict[datetime.date, list[_Stream]] = {}
        for stream in streams:
            by_date.setdefault(stream.date, []).append(stream)

        # 年が変わったときのページの作り忘れに気づけるようにする
        years = []
        for y in sorted({s.date.year for s in streams}, reverse=True):
            if (docs_dir / f"calendar/{y}.md").exists():
                years.append(y)
            else:
                log.warning("配信カレンダー: calendar/%d.md がありません", y)

        active = [s.date.month for s in streams if s.date.year == year]
        months = range(min(active), max(active) + 1) if active else []

        year_links = " / ".join(
            f"**{y}年**" if y == year else f"[{y}年]({y}.md)" for y in years
        )
        month_links = " ".join(f"[{m}月](#month-{m})" for m in months)
        legend = "".join(
            f'<span class="stream-cal__label stream-cat--{key}">{name}</span>'
            for key, name in CALENDAR_CATEGORIES.items()
        )
        blocks = [
            f"- 年: {year_links}\n- 月: {month_links}",
            f'<div class="stream-cal-legend">{legend}</div>',
        ]
        for month in months:
            blocks.append(f"## {month}月 {{ #month-{month} }}")
            blocks.append(_calendar_month_html(year, month, by_date))
        return "\n\n".join(blocks)
