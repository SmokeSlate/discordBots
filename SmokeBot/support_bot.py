"""Dedicated Discord client for MBF support. Only support threads and review requests."""
import asyncio
import hmac
import logging
import os
import re
from contextlib import suppress
from pathlib import Path

import discord
from aiohttp import ClientError, ClientSession, WSMsgType, web

if __package__:
    from . import discord_logs, support_bridge as bridge
    from .storage import read_json
    from .support_commands import SupportCommands, LOG_CODE, request_text, library_request, message_step
else:
    import discord_logs
    import support_bridge as bridge
    from storage import read_json
    from support_commands import SupportCommands, LOG_CODE, request_text, library_request, message_step

log = logging.getLogger("support")
REQUIRED = ("view_channel", "send_messages", "create_public_threads",
            "send_messages_in_threads", "read_message_history", "add_reactions")


class SupportBot(discord.Client):
    def __init__(self, guild_id, legacy_id):
        intents = discord.Intents.none()
        intents.guilds = intents.guild_messages = intents.message_content = intents.guild_typing = True
        super().__init__(intents=intents, allowed_mentions=discord.AllowedMentions.none())
        self.guild_id = guild_id
        self.legacy_id = legacy_id
        self.active = False
        self.activity_socket = None
        self.conversations = {}
        self.support = SupportCommands(self)
        self.registered = False
        self.reason = "waiting for Discord"

    async def setup_hook(self):
        if self.user.id != int(os.environ["SUPPORT_BOT_ID"]):
            raise ValueError("Discord account does not match SUPPORT_BOT_ID")
        if self.user.id == self.legacy_id:
            raise ValueError("The dedicated support bot needs its own identity")

    def check_access(self):
        channel = self.get_channel(bridge.channel_id())
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != self.guild_id:
            return "waiting for the configured support channel"
        if not channel.guild.me:
            return "waiting for guild membership"
        permissions = channel.permissions_for(channel.guild.me)
        missing = [name for name in REQUIRED if not getattr(permissions, name)]
        if missing:
            return "missing permissions: " + ", ".join(missing)
        if not bridge._support_chat_bridge_key():
            return "missing bridge key"
        return None

    def refresh_access(self):
        reason = self.check_access()
        if reason is None:
            bridge.activate(self.user.id, self.legacy_id)
        self.active = reason is None
        if reason != self.reason:
            log.info("Support bot %s: %s", self.user.id, reason or "active")
        self.reason = reason

    async def on_ready(self):
        self.refresh_access()
        if not self.registered:
            await self.support.register()
            self.registered = True

    async def on_message(self, message):
        if not self.active or not message.guild or message.guild.id != self.guild_id:
            return
        if bridge.command_channel(message.channel):
            if (not message.author.bot and not message.webhook_id
                    and re.match(r"^!logcode(?:\s|$)", message.content.strip(), re.I)):
                await self.discord_logcode(message)
            return
        if not isinstance(message.channel, discord.Thread):
            return
        if message.channel.parent_id != bridge.channel_id():
            return
        if message.author.id == self.user.id and self.support.player_post(message):
            code = LOG_CODE.search(message.content.partition("\n")[2])
            if code and await self.conversation_for(message.channel):
                status = await self.support.from_log(code[1])
                if status:
                    await message.reply("-# " + status, mention_author=False, silent=True,
                                        allowed_mentions=discord.AllowedMentions.none())
            return
        if not bridge.is_support_reply(message, bridge.channel_id()):
            return
        if bridge.owner().get("id") != self.user.id:
            return
        await self.relay_staff_message(message)

    async def discord_logcode(self, message):
        channel = message.channel
        parts = message.content.strip().split(maxsplit=2)
        try:
            if (not channel.permissions_for(message.author).manage_messages
                    or not await self.support.can_deliver(channel, len(parts) > 1)):
                raise ValueError("Check support permissions")
            step = message_step(parts[1].lower(), parts[2] if len(parts) == 3 else None) if len(parts) > 1 else None
            await self.support.discord_request(channel, "diagnostic", step, message.id)
        except (ClientError, OSError, asyncio.TimeoutError, ValueError, discord.HTTPException):
            with suppress(discord.HTTPException):
                await message.add_reaction("⚠️")

    async def relay_staff_message(self, message, *, editing=False):
        raw = (message.content or "").strip()
        parts = raw.split(maxsplit=2)
        if parts and parts[0].lower() == "!logcode":
            # SmokeBot delegates these threads before running message scripts.
            # Keep the source ID for chat edits, deletes and delivery retries.
            try:
                if not await self.conversation_for(message.channel):
                    raise ValueError("Unlinked support thread")
                if not self.support.can_post(message.channel, len(parts) > 1):
                    raise ValueError("Check support permissions")
                if len(parts) > 1:
                    if not message.channel.permissions_for(message.author).manage_messages:
                        raise ValueError("Requires Manage Messages")
                    step = message_step(parts[1].lower(), parts[2] if len(parts) == 3 else None)
                    text = await library_request(step, message.channel)
                else:
                    text = await request_text("diagnostic", message.channel)
            except (ClientError, OSError, asyncio.TimeoutError, ValueError, discord.HTTPException):
                await message.add_reaction("⚠️")
                return
            snippets = {parts[0][1:]: {"content": text}}
        else:
            snippets = read_json("snippets.json", dict).get(str(self.guild_id), {})
        await bridge.relay_reply(message, snippets, delivered=self.delivered, editing=editing)

    def delivered(self, channel):
        self.dispatch("support_delivered", channel)

    def revision_thread(self, payload):
        if not self.active or payload.guild_id != self.guild_id:
            return None
        thread = self.get_channel(payload.channel_id)
        if (isinstance(thread, discord.Thread) and thread.parent_id == bridge.channel_id()
                and thread.owner_id in {self.user.id, self.legacy_id}
                and bridge.owner().get("id") == self.user.id):
            return thread

    async def on_raw_message_edit(self, payload):
        thread = self.revision_thread(payload)
        if not thread or not {"content", "attachments"}.intersection(payload.data):
            return
        if payload.data.get("author", {}).get("bot"):
            return
        # A raw update may be partial. Always use Discord's current text and files.
        try:
            message = await thread.fetch_message(payload.message_id)
        except discord.NotFound:
            return
        if not bridge.is_support_reply(message, bridge.channel_id()):
            return
        await self.relay_staff_message(message, editing=True)

    async def on_raw_message_delete(self, payload):
        thread = self.revision_thread(payload)
        if not thread or (payload.cached_message and payload.cached_message.author.bot):
            return
        await self.retract(thread, payload.message_id)

    async def on_raw_bulk_message_delete(self, payload):
        thread = self.revision_thread(payload)
        if thread:
            ignored = {m.id for m in payload.cached_messages if m.author.bot}
            for message_id in payload.message_ids - ignored:
                await self.retract(thread, message_id)

    async def retract(self, thread, message_id):
        # The Worker resolves the original by thread and Discord ID. No cache needed.
        body = {"threadId": str(thread.id), "messageId": str(message_id)}
        status = await bridge.support_chat.deliver_reply(
            body, lambda data: bridge._post_support_reply(data, "DELETE"), deleting=True)
        if status == 200:
            self.delivered(thread)
        elif status != 404:
            log.warning("Could not retract Discord reply %s, HTTP %s", message_id, status)

    async def on_support_delivered(self, channel):
        await self.notify_web(channel, "reply")

    async def on_typing(self, channel, user, when):
        if not user.bot:
            await self.notify_web(channel, "typing")

    async def conversation_for(self, thread):
        if (thread.guild.id != self.guild_id or thread.parent_id != bridge.channel_id()
                or thread.owner_id not in {self.user.id, self.legacy_id}):
            return None
        conversation = self.conversations.get(thread.id)
        if not conversation:
            # A thread name is editable. Trust only a bot-authored starter.
            parent = self.get_channel(thread.parent_id)
            if not parent:
                return
            starter = await parent.fetch_message(thread.id)
            match = re.search(r"^Chat ID: `([A-Za-z0-9-]{6,36})`$", starter.content, re.M)
            if starter.author.id != thread.owner_id or not match:
                return
            conversation = match[1]
            key = "support-thread-" + conversation
            known = read_json(key, dict).get("id")
            if known and known != thread.id:
                return
            if not known:
                bridge.write_json(key, {"id": thread.id})
            if len(self.conversations) >= 2048:
                self.conversations.pop(next(iter(self.conversations)))
            self.conversations[thread.id] = conversation
        return conversation

    async def notify_web(self, thread, event):
        ws = self.activity_socket
        if (not self.active or not ws or ws.closed or not isinstance(thread, discord.Thread)
                or thread.guild.id != self.guild_id or thread.parent_id != bridge.channel_id()
                or thread.owner_id not in {self.user.id, self.legacy_id}):
            return
        try:
            conversation = await self.conversation_for(thread)
            if not conversation:
                return
            await ws.send_json({"event": event, "conversationId": conversation})
        except (discord.HTTPException, ClientError, ConnectionError, asyncio.TimeoutError):
            log.debug("Skipped activity notification for thread %s", thread.id)

    async def visitor_typing(self, data):
        if not self.active or not self.is_ready() or not isinstance(data, dict):
            return
        conversation = data.get("conversationId")
        if (data.get("event") != "typing" or not isinstance(conversation, str)
                or not re.fullmatch(r"[A-Za-z0-9-]{6,36}", conversation)):
            return
        parent = bridge.channel_id()
        thread_id = await bridge._find_support_thread(self, parent, conversation, active_only=True)
        thread = self.get_channel(thread_id) if thread_id else None
        if (isinstance(thread, discord.Thread) and thread.parent_id == parent
                and thread.guild.id == self.guild_id and not thread.archived and not thread.locked):
            await thread.typing()

    async def activity_loop(self):
        # This socket carries disposable hints only. Never queue stale events
        # or block the Discord message relay when the chat host is offline.
        async with ClientSession() as session:
            while True:
                try:
                    key = bridge._support_chat_bridge_key()
                    if not key or not self.active:
                        await asyncio.sleep(5)
                        continue
                    revision = hmac.digest(key.encode(), b"bss-visitor-revisions-v1", "sha256").hex()
                    token = hmac.digest(revision.encode(), b"mbf-chat-activity-v1", "sha256").hex()
                    async with session.ws_connect(
                        "wss://chat.mbf.tools/api/discord/activity", heartbeat=25, max_msg_size=512,
                        headers={"Authorization": "Bearer " + token},
                    ) as ws:
                        self.activity_socket = ws
                        async for message in ws:
                            if message.type != WSMsgType.TEXT:
                                break
                            try:
                                await asyncio.wait_for(self.visitor_typing(message.json()), timeout=3)
                            except (ValueError, discord.HTTPException, asyncio.TimeoutError):
                                log.debug("Skipped visitor typing event")
                except (ClientError, OSError, asyncio.TimeoutError) as exc:
                    log.warning("Activity link unavailable (%s)", type(exc).__name__)
                finally:
                    self.activity_socket = None
                await asyncio.sleep(5)

    async def relay(self, request):
        if not self.active:
            return web.json_response({"error": "Support bot is not ready"}, status=503)
        return await bridge.relay_message(request, self)

    async def health(self, request):
        ready = self.is_ready() and self.active
        return web.json_response({"ready": ready, "botId": str(self.user.id) if self.user else None,
                                  "activity": self.activity_socket is not None and not self.activity_socket.closed,
                                  "reason": self.reason}, status=200 if ready else 503)


async def run():
    if not bridge.channel_id():
        raise ValueError("Set SUPPORT_CHAT_CHANNEL_ID")
    token_file = Path(os.environ["CREDENTIALS_DIRECTORY"]) / "support-token"
    token = token_file.read_text().strip()
    if not token:
        raise ValueError("Empty support bot credential")
    client = SupportBot(int(os.environ["SUPPORT_GUILD_ID"]), int(os.environ["LEGACY_BOT_ID"]))
    app = web.Application(client_max_size=128 * 1024)
    discord_logs.register(app, client, dedicated=True)
    app.router.add_get("/healthz", client.health)
    app.router.add_post("/api/support-chat/messages", client.relay)
    app.router.add_put("/api/support-chat/messages", client.relay)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 8081).start()
        async with client:
            # Recheck if the bot was installed or granted channel access after login.
            connection = asyncio.create_task(client.start(token))
            activity = asyncio.create_task(client.activity_loop())
            try:
                while not connection.done():
                    await asyncio.wait([connection], timeout=15)
                    if client.is_ready():
                        client.refresh_access()
                await connection
            finally:
                activity.cancel()
                with suppress(asyncio.CancelledError):
                    await activity
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run())
