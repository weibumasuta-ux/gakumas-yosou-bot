# -*- coding: utf-8 -*-
"""
学マス予想ボット（クラウド常駐版 / discord.py）

学園アイドルマスターの「今後の予想」を扱う非公式ボット。
- 誕生日カレンダー（生誕ミニライブ等の恒例行事）
- 周年（5/16）・ハーフアニバーサリー（11/16）
- 季節イベント（バレンタイン、エイプリルフール、ハロウィン、クリスマス、お正月など）
- 初星学園HRの前に「発表されそうなこと」の予想

自動投稿はこのボット自身が1時間ごとのループで行い、投稿先は #学マス予想 チャンネル。
コマンド: /予想（今後の予想一覧）、/誕生日（次の誕生日）。応答は使用者だけに見える。
トークンは環境変数 DISCORD_TOKEN から読む。
"""
import os
import re
import sys
import threading
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import tasks

BASE_DIR = Path(__file__).resolve().parent
GUILD_ID = 1580153237699432450  # サーバー（学マス）
INFO_CHANNEL_ID = 1580153240606216265  # #学マス情報（HRの日程を読むため）
YOSOU_CHANNEL_ID = 1580242738559979540  # #学マス予想（このボットの発言・コマンドはここだけ）
YOSOU_CHANNEL_NAME = "学マス予想"
JST = timezone(timedelta(hours=9))

# ---------------- 予想データ ----------------
# 誕生日（公式プロフィールより）
BIRTHDAYS = [
    ("有村麻央", 1, 18),
    ("秦谷美鈴", 2, 6),
    ("姫崎莉波", 3, 5),
    ("花海佑芽", 4, 1),
    ("花海咲季", 4, 2),
    ("藤田ことね", 4, 29),
    ("雨夜燕", 5, 20),
    ("月村手毬", 6, 3),
    ("葛城リーリヤ", 7, 24),
    ("倉本千奈", 8, 1),
    ("氷渡香名江", 8, 20),
    ("紫雲清夏", 11, 11),
    ("十王星南", 12, 7),
    ("篠澤広", 12, 21),
]

RELEASE_DATE = date(2024, 5, 16)  # 学マス リリース日

# 季節イベント: (月, 日, 名前, 予想本文)
SEASONAL = [
    (1, 1, "お正月・年末年始",
     "年末年始キャンペーンが本番。お正月仕様のログインボーナスや記念ガシャ、晴れ着っぽい新カードの発表がありそう。年末の初星学園HRで予告された内容の実施タイミングにも注目。"),
    (2, 14, "バレンタイン",
     "チョコやスイーツがテーマのイベント・ガシャが来そう。バレンタイン限定のボイスや、プレゼントっぽい演出のキャンペーンも恒例になりつつある。"),
    (3, 14, "ホワイトデー",
     "バレンタインのお返しがテーマ。ホワイトデーの特別ボイスや、連動キャンペーンがありそう。"),
    (4, 1, "エイプリルフール",
     "1日限定のネタ企画がありそう。特別ボイスや、いつもと違うノリのミニイベントに期待。花海佑芽の誕生日と同日なので、そちらも二重で盛り上がるかも。"),
    (7, 7, "七夕",
     "星空や短冊がテーマの季節ネタがありそう。夏本番前の小さなキャンペーンや、浴衣っぽいビジュアルの発表もありうる。"),
    (10, 31, "ハロウィン",
     "仮装がテーマのイベント・ガシャの本命時期。ハロウィン衣装の新カードや、トリック系のミニイベントが来そう。"),
    (12, 25, "クリスマス",
     "クリスマス衣装のガシャ・イベントが本命。年末の初星学園HRと連動した発表や、クリスマス限定ボイスもありそう。"),
]

# 特定のHRにだけ足す予想メモ（日付 -> 追記行リスト）
HR_SPECIAL_NOTES = {
    "2026-12-21": [
        "年末年始のゲーム情報は予告済み → 詳細（キャンペーンやガシャの中身）が発表されそう",
        "佑芽・ことね・清夏・麻央の「ガラクタロード」続報",
        "3rdライブの続報（日程やチケット情報）",
        "当日は篠澤広の誕生日 → 生誕ミニライブは0:00から。HRでも広の話題が出るかも",
        "「標」ガシャが12/15で終了済み → 次の新ガシャの発表がありそう",
    ],
}

FALLBACK_HR_DATES = [date(2026, 12, 21)]  # #学マス情報 から読めなかった場合の予備


def load_token() -> str:
    env = os.environ.get("DISCORD_TOKEN", "").strip()
    if env:
        token = env
    else:
        token_file = BASE_DIR / "token.txt"
        if not token_file.exists():
            print("DISCORD_TOKEN が未設定で token.txt もありません。")
            sys.exit(1)
        token = token_file.read_text(encoding="utf-8").strip()
    if token.startswith("Bot "):
        token = token[4:].strip()
    return token


def next_occurrence(month: int, day: int, today: date) -> date:
    d = date(today.year, month, day)
    if d < today:
        d = date(today.year + 1, month, day)
    return d


def build_predictions(today: date, hr_dates: list[date]) -> list[dict]:
    """今日から先の予想イベント一覧（自動投稿の判定にも使う）。"""
    items: list[dict] = []
    # 誕生日は予想には含めない（/誕生日 コマンド専用の情報のため）
    occ = next_occurrence(RELEASE_DATE.month, RELEASE_DATE.day, today)
    years = occ.year - RELEASE_DATE.year
    items.append({
        "date": occ, "kind": "anniversary", "key": "anniversary",
        "title": f"学マス{years}周年（リリース記念日）",
        "body": (f"5月16日は学マスのリリース記念日で、{years}周年。周年イベントや大型ガシャ、記念ログインボーナス、"
                 "周年合わせの初星学園HRなど、一年で一番大きい発表の山場になりそう。"),
    })
    occ = next_occurrence(11, 16, today)
    half_label = f"{occ.year - RELEASE_DATE.year}.5"
    items.append({
        "date": occ, "kind": "half", "key": "half-anniversary",
        "title": f"ハーフアニバーサリー（{half_label}周年）",
        "body": ("11月16日はハーフアニバーサリー。2026年は氷渡香名江の実装とHR特別回があった節目。"
                 "次回も新アイドルや大型アップデート級の発表がありそう。"),
    })
    for m, d, name, body in SEASONAL:
        occ = next_occurrence(m, d, today)
        items.append({
            "date": occ, "kind": "seasonal", "key": f"seasonal-{name}",
            "title": name,
            "body": body,
        })
    for hr in hr_dates:
        if hr < today:
            continue
        lines = [
            "次の新ガシャ（開催中ガシャの終了タイミングと重なることが多い）",
            "次のイベントの詳細発表",
            "近い季節イベントやキャンペーンの情報",
        ]
        extra = HR_SPECIAL_NOTES.get(hr.isoformat())
        if extra:
            extra_text = "".join(extra)
            generic = []
            for l in lines:
                if "新ガシャ" in l and "新ガシャ" in extra_text:
                    continue
                if "イベントの詳細" in l and "年末年始" in extra_text:
                    continue
                generic.append(l)
            lines = extra + generic
        items.append({
            "date": hr, "kind": "hr", "key": f"hr-{hr.isoformat()}",
            "title": f"初星学園HR（{hr.month}月{hr.day}日）",
            "body": "今回のHRで発表されそうなこと:\n" + "\n".join(f"・{l}" for l in lines),
        })
    items.sort(key=lambda x: x["date"])
    return items


# 自動投稿は週1回（月曜19時台）。予想の内容が前回投稿から変わっていない週は投稿しない
WEEKLY_WEEKDAY = 0  # 月曜
WEEKLY_HOUR = 19

# 誕生日に紐づく予想（あるアイドルだけ /誕生日 で誕生日の下に付け加える）
BIRTHDAY_NOTES = {
    "篠澤広": "当日0:00から生誕記念ミニライブ（3D）の配信がありそう。同日は初星学園HRもあるので、そちらでも触れられるかも",
    "花海佑芽": "エイプリルフールと同日。生誕ミニライブに加えて、当日のネタ企画と重なって盛り上がるかも",
}


class YosouBot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True  # メンション本文のキーワード判定に必要
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)
        self.hr_dates: list[date] = list(FALLBACK_HR_DATES)

    async def setup_hook(self):
        guild = discord.Object(id=GUILD_ID)
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)

    async def on_ready(self):
        print(f"ログイン完了: {self.user}")
        if not self.hourly_loop.is_running():
            self.hourly_loop.start()

    async def on_message(self, message: discord.Message):
        # メンションされたら返答する（#学マス予想 の中だけ。ボット同士では反応しない）
        if self.user is None or message.author.bot:
            return
        if message.channel.id != YOSOU_CHANNEL_ID:
            return
        if self.user not in message.mentions:
            return
        text = message.content or ""
        if "誕生日" in text:
            await message.reply(embed=birthday_embed(), mention_author=False)
        elif "予想" in text or "教えて" in text:
            await self._refresh_hr_dates()
            await message.reply(embed=upcoming_embed(), mention_author=False)
        else:
            await message.reply(
                "学マス予想部だよ。ここでは今後の予想だけを扱ってるよ（確定情報は #学マス情報 のあさり先生へ）。\n"
                "「予想」「誕生日」って付けてメンションしてくれたら出すね。"
                "スラッシュコマンド /予想 /誕生日 でもOK。",
                mention_author=False,
            )

    def yosou_channel(self):
        guild = self.get_guild(GUILD_ID)
        if guild is None:
            return None
        for ch in guild.text_channels:
            if YOSOU_CHANNEL_NAME in ch.name:
                return ch
        return None

    async def _last_posted_sig(self, ch) -> str | None:
        """直近の自分の投稿フッターから、前回投稿した予想の署名 (sig) を読む。"""
        async for msg in ch.history(limit=60):
            if self.user is None or msg.author.id != self.user.id:
                continue
            for e in msg.embeds:
                if e.footer and e.footer.text and "sig:" in e.footer.text:
                    return e.footer.text.split("sig:")[1].strip()
        return None

    @staticmethod
    def _signature(items: list[dict]) -> str:
        import hashlib
        raw = "|".join(sorted(f"{i['key']}:{i['date'].isoformat()}" for i in items))
        return hashlib.md5(raw.encode("utf-8")).hexdigest()[:12]

    async def _refresh_hr_dates(self):
        """#学マス情報 のHR告知から次回HRの日付を読む。"""
        ch = self.get_channel(INFO_CHANNEL_ID)
        if ch is None:
            return
        found: list[date] = []
        async for msg in ch.history(limit=30):
            text = msg.content or ""
            for e in msg.embeds:
                text += "\n" + (e.title or "") + "\n" + (e.description or "")
            if "初星学園HR" not in text:
                continue
            m = re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})日", text)
            if m:
                found.append(date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
                continue
            m = re.search(r"(\d{1,2})月(\d{1,2})日", text)
            if m:
                today = datetime.now(JST).date()
                d = date(today.year, int(m.group(1)), int(m.group(2)))
                if d < today:
                    d = date(today.year + 1, int(m.group(1)), int(m.group(2)))
                found.append(d)
        if found:
            self.hr_dates = sorted(set(found))

    @tasks.loop(hours=1)
    async def hourly_loop(self):
        await self._refresh_hr_dates()
        now = datetime.now(JST)
        # 自動投稿は週1回だけ（月曜19時台）
        if now.weekday() != WEEKLY_WEEKDAY or now.hour != WEEKLY_HOUR:
            return
        ch = self.yosou_channel()
        if ch is None:
            print("#学マス予想 チャンネルが見つかりません。自動投稿をスキップします。")
            return
        today = now.date()
        items = [i for i in build_predictions(today, self.hr_dates)
                 if 0 <= (i["date"] - today).days <= 60]
        if not items:
            print("今週は予想がないため投稿しません。")
            return
        sig = self._signature(items)
        if sig == await self._last_posted_sig(ch):
            print("予想に変化がないため今週は投稿しません。")
            return
        embed = discord.Embed(
            title="【予想】今後の予想カレンダー",
            description="※これは非公式の予想です。公式情報は #学マス情報 を見てね。",
            color=0x7E57C2,
        )
        for it in items[:10]:
            left = (it["date"] - today).days
            when = "今日！" if left == 0 else f"あと{left}日"
            embed.add_field(
                name=f"{it['title']}（{it['date'].strftime('%m/%d')}・{when}）",
                value=it["body"][:300],
                inline=False,
            )
        embed.set_footer(text=f"sig:{sig}")
        await ch.send(embed=embed)
        print(f"週次の予想を投稿しました: sig={sig}")

    @hourly_loop.before_loop
    async def _before(self):
        await self.wait_until_ready()


bot = YosouBot()


def upcoming_embed(days: int = 60) -> discord.Embed:
    today = datetime.now(JST).date()
    items = [i for i in build_predictions(today, bot.hr_dates) if (i["date"] - today).days <= days]
    embed = discord.Embed(title="学マス 今後の予想カレンダー", color=0x7E57C2)
    for it in items[:10]:
        left = (it["date"] - today).days
        when = "今日" if left == 0 else f"あと{left}日"
        embed.add_field(
            name=f"{it['date'].strftime('%m/%d')}（{when}）{it['title']}",
            value=it["body"][:300],
            inline=False,
        )
    embed.set_footer(text="※予想は非公式です")
    return embed


def birthday_embed() -> discord.Embed:
    today = datetime.now(JST).date()
    rows = []
    for name, m, d in BIRTHDAYS:
        occ = next_occurrence(m, d, today)
        rows.append((occ, name, m, d))
    rows.sort(key=lambda r: r[0])
    lines = []
    for occ, name, m, d in rows:
        left = (occ - today).days
        when = "今日！" if left == 0 else f"あと{left}日"
        lines.append(f"**{name}**：{m}月{d}日（{when}）")
        note = BIRTHDAY_NOTES.get(name)
        if note:
            lines.append(f"　予想：{note}")
    embed = discord.Embed(
        title="アイドルの誕生日一覧",
        description="\n".join(lines),
        color=0x7E57C2,
    )
    embed.set_footer(text="※誕生日当日0:00からの生誕ミニライブ（3D）配信は全員共通の恒例です")
    return embed


@bot.tree.command(name="予想", description="学マスの今後の予想（周年・季節イベント・HR）を表示します")
async def cmd_yosou(interaction: discord.Interaction):
    # コマンドは #学マス予想 チャンネル専用。それ以外のチャンネルでは無効にする
    if interaction.channel_id != YOSOU_CHANNEL_ID:
        await interaction.response.send_message("このコマンドは #学マス予想 で使ってね。", ephemeral=True)
        return
    # 予想は普通の投稿として全員に見える形で出す
    await interaction.response.defer()
    await bot._refresh_hr_dates()
    await interaction.followup.send(embed=upcoming_embed())


@bot.tree.command(name="誕生日", description="全アイドルの誕生日と、誕生日までの日数を表示します")
async def cmd_birthday(interaction: discord.Interaction):
    # コマンドは #学マス予想 チャンネル専用。それ以外のチャンネルでは無効にする
    if interaction.channel_id != YOSOU_CHANNEL_ID:
        await interaction.response.send_message("このコマンドは #学マス予想 で使ってね。", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    await interaction.followup.send(embed=birthday_embed())


class _HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"gakumas yosou bot is running")

    def do_HEAD(self):
        # UptimeRobot (無料プラン) は HEAD で死活確認するため 200 を返す
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()

    def log_message(self, *args):
        pass


def start_health_server():
    port = int(os.environ.get("PORT", "10000"))
    server = HTTPServer(("0.0.0.0", port), _HealthHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"ヘルスチェック用サーバー起動: port {port}")


if __name__ == "__main__":
    start_health_server()
    bot.run(load_token())
