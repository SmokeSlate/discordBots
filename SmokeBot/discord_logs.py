"""One Discord delivery per staff diagnostic plan. No player files or log codes in storage."""
import io
import json
import time
import unicodedata
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

import discord
from aiohttp import ClientError, ClientSession, ClientTimeout, web

LOCAL = "http://127.0.0.1:8081/api/discord-logs/"

DB = Path(os.environ.get("SMOKEBOT_DB_PATH", "smokebot_data.sqlite3")).with_name("discord_logs.sqlite3")
PREFIX = "https://staff.mbf.tools/plan/"


def connect():
    if not DB.exists():
        DB.touch(mode=0o600, exist_ok=True)
    db = sqlite3.connect(DB, timeout=2)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS requests (
        token TEXT PRIMARY KEY, guild INTEGER NOT NULL, channel INTEGER NOT NULL,
        source INTEGER, destination TEXT NOT NULL, attempt TEXT, sent INTEGER NOT NULL DEFAULT 0
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS library_requests (
        token TEXT PRIMARY KEY, action TEXT NOT NULL, expires INTEGER NOT NULL
    )""")
    db.execute("CREATE TABLE IF NOT EXISTS mbf_requests (token TEXT PRIMARY KEY)")
    return db


def label(value):
    return "".join(c for c in str(value) if c.isprintable() and unicodedata.category(c) != "Cf").strip()[:64]


def bind(url, channel, *, support, source=None, action=None, dedicated=False):
    token = url.removeprefix(PREFIX)
    if not url.startswith(PREFIX) or not re.fullmatch("[0-9a-f]{32}", token):
        raise ValueError("Invalid plan link")
    target = f"support thread {channel.id}" if support else "#" + label(channel.name)
    if not support and isinstance(channel, discord.Thread):
        target = f"Discord thread {channel.id} in #{label(channel.parent.name)}"
    destination = f"{label(channel.guild.name)} / {target}"
    with closing(connect()) as db, db:
        db.execute("INSERT INTO requests(token,guild,channel,source,destination) VALUES (?,?,?,?,?)",
                   (token, channel.guild.id, channel.id, source, destination))
        if dedicated:
            db.execute("INSERT INTO mbf_requests VALUES (?)", (token,))
        if action:
            db.execute("INSERT INTO library_requests VALUES (?,?,?)", (token, action, int(time.time()) + 604800))


def reference_post(token, channel_id, message_id):
    with closing(connect()) as db, db:
        db.execute("""UPDATE requests SET source=? WHERE token=? AND channel=?
                      AND source IS NULL AND attempt IS NULL""", (message_id, token, channel_id))


def result(data=None, status=200):
    headers = {"Cache-Control": "private, no-store"}
    if data is None:
        return web.Response(status=status, headers=headers)
    return web.json_response(data, status=status, headers=headers)


def register(app, bot, *, dedicated=False):
    async def route(request):
        return await handle(request, bot, dedicated=dedicated)

    path = r"/api/discord-logs/{token:[0-9a-f]{32}}"
    if not dedicated:
        app.router.add_get(path, route, allow_head=False)
    app.router.add_post(path, route)


async def forward(token, body):
    # The gateway cannot send with the legacy bot on timeout. The dedicated
    # process owns the delivery claim and can confirm a retry after a restart.
    try:
        async with ClientSession(timeout=ClientTimeout(total=22)) as session:
            payload = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
            async with session.post(LOCAL + token, data=payload, headers={"Content-Type": "application/json"},
                                    allow_redirects=False) as response:
                return result(status=response.status)
    except (ClientError, OSError, TimeoutError):
        return result(status=503)


async def handle(request, bot, *, dedicated=False):
    token = request.match_info["token"]
    with closing(connect()) as db:
        row = db.execute("SELECT * FROM requests WHERE token=?", (token,)).fetchone()
        library = db.execute("SELECT * FROM library_requests WHERE token=?", (token,)).fetchone()
        mbf = db.execute("SELECT 1 FROM mbf_requests WHERE token=?", (token,)).fetchone()
    if dedicated and not mbf:
        return result(status=404)
    if library and library["expires"] <= time.time():
        return result(status=410)
    if request.method == "GET":
        if not row:
            return result({"state": "manual"})
        state = "sent" if row["sent"] else "pending" if row["attempt"] else "open"
        return result({"destination": row["destination"], "state": state,
                       **({"action": library["action"]} if library else {})})
    if not row:
        return result(status=404)
    if ("Origin" in request.headers or request.content_type != "application/json"
            or not 0 < (request.content_length or 0) <= (64000 if library else 256) or request.headers.get("Content-Encoding")):
        return result(status=400)
    try:
        body = await request.json()
    except (ValueError, LookupError, RecursionError):
        return result(status=400)
    field = "result" if library else "code"
    if not isinstance(body, dict) or set(body) != {field, "attempt"}:
        return result(status=400)
    value, attempt = body[field], body["attempt"]
    if not (isinstance(value, str) and isinstance(attempt, str)
            and re.fullmatch("[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", attempt)):
        return result(status=400)
    if library:
        if not value.strip() or len(value) > 12000 or re.search(r"[\x00-\x08\x0b-\x1f\ud800-\udfff]", value):
            return result(status=400)
    elif not re.fullmatch("[a-z0-9]{5}", value):
        return result(status=400)
    if row["sent"]:
        return result(status=204 if row["attempt"] == attempt else 409)
    if row["attempt"]:
        return result(status=409)
    if mbf and not dedicated:
        return await forward(token, body)
    if not bot.is_ready():
        return result(status=503)
    try:
        channel = bot.get_channel(row["channel"]) or await bot.fetch_channel(row["channel"])
    except discord.HTTPException:
        return result(status=503)
    if (not isinstance(channel, (discord.TextChannel, discord.Thread, discord.VoiceChannel))
            or channel.guild.id != row["guild"] or channel.id != row["channel"]):
        return result(status=403)
    if dedicated and not await bot.support.can_deliver(channel, bool(library)):
        return result(status=403)
    # Claim before the network call, even across overlapping workers or a restart.
    with closing(connect()) as db, db:
        if not db.execute("UPDATE requests SET attempt=? WHERE token=? AND attempt IS NULL",
                          (attempt, token)).rowcount:
            return result(status=409)
    reference = discord.MessageReference(message_id=row["source"], channel_id=channel.id,
        guild_id=channel.guild.id, fail_if_not_exists=False) if row["source"] else None
    try:
        # A text attachment keeps untrusted filenames out of Discord markdown and embeds.
        options = {}
        if library:
            text = "MBF Tools player response · " + library["action"]
            options["file"] = discord.File(io.BytesIO(value.encode()), filename="quest-result.txt")
        else:
            text = f"MBF Tools diagnostic · https://logs.mbf.tools/{value}"
        await channel.send(text, **options,
                           reference=reference, allowed_mentions=discord.AllowedMentions.none(),
                           mention_author=False, suppress_embeds=True)
    except (discord.Forbidden, discord.NotFound):
        # Discord explicitly rejected this post. An ambiguous failure stays claimed.
        with closing(connect()) as db, db:
            db.execute("UPDATE requests SET attempt=NULL WHERE token=?", (token,))
        return result(status=503)
    except (discord.HTTPException, OSError, TimeoutError):
        return result(status=502)
    with closing(connect()) as db, db:
        db.execute("UPDATE requests SET sent=1 WHERE token=?", (token,))
    return result(status=204)
