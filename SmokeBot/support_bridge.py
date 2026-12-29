"""Authenticated support relay shared by the Discord client and the legacy API."""
import asyncio
import hmac
import json
import logging
import os
import re
import time
from typing import Optional

import discord
from aiohttp import ClientError, ClientSession, ClientTimeout, web

if __package__:
    from . import support_chat
    from .storage import read_json, write_json
else:
    import support_chat
    from storage import read_json, write_json

logger = logging.getLogger("support")
is_support_reply = support_chat.is_support_reply
OWNER_KEY = "support-bot-owner"
LOCAL_API = "http://127.0.0.1:8081/api/support-chat/messages"


def owner():
    return read_json(OWNER_KEY, dict)


def activate(application_id, legacy_id):
    current = owner()
    if application_id == legacy_id:
        raise ValueError("Support must use a different Discord bot")
    if current:
        if current["id"] != application_id or current["legacy_id"] != legacy_id:
            raise ValueError("A different support identity already owns this bridge")
        return
    write_json(OWNER_KEY, {"id": application_id, "legacy_id": legacy_id,
                           "since": int(time.time() * 1000)})


def configured_ids(key):
    return {int(value.strip()) for value in os.getenv(key, "").split(",") if value.strip().isdecimal()}


def command_channel(channel):
    """Discord-only requests. Never route web support through this branch."""
    if isinstance(channel, discord.Thread):
        parent = channel.parent_id
        if parent in (None, channel_id()):
            return False
        if parent in configured_ids("SUPPORT_TICKET_CHANNEL_IDS"):
            return channel.is_private() and channel.me is not None
        return parent in configured_ids("SUPPORT_COMMAND_CHANNEL_IDS")
    return (isinstance(channel, (discord.TextChannel, discord.VoiceChannel))
            and channel.id != channel_id() and channel.id in configured_ids("SUPPORT_COMMAND_CHANNEL_IDS")
            and channel.id not in configured_ids("SUPPORT_TICKET_CHANNEL_IDS"))


def delegated_channel(message):
    if (message.guild and str(message.guild.id) == os.getenv("SUPPORT_GUILD_ID")
            and re.match(r"^!logcode(?:\s|$)", (message.content or "").strip(), re.I)
            and (configured_ids("SUPPORT_COMMAND_CHANNEL_IDS") or configured_ids("SUPPORT_TICKET_CHANNEL_IDS"))):
        # Once cut over, a saved trigger must never bypass the new channel allowlist.
        return bool(owner())
    parent = channel_id()
    return bool(parent and (message.channel.id == parent or
                            getattr(message.channel, "parent_id", None) == parent) and owner())


def legacy_revision(payload, current):
    # Discord permits only the original author to update an existing post.
    return bool(payload.get("originalChunks") and payload["createdAt"] < current["since"])


async def _forward(request, payload):
    try:
        async with ClientSession(timeout=ClientTimeout(total=25)) as session:
            async with session.request(
                request.method, LOCAL_API, json=payload, allow_redirects=False,
                headers={"Authorization": request.headers["Authorization"]},
            ) as response:
                return web.json_response(await response.json(), status=response.status)
    except (ClientError, asyncio.TimeoutError, ValueError):
        return web.json_response({"error": "Support bot unavailable"}, status=503)


def _support_chat_bridge_key() -> str:
    configured = os.getenv("SUPPORT_CHAT_BRIDGE_KEY", "").strip()
    if configured:
        return configured
    key_path = os.getenv(
        "SUPPORT_CHAT_BRIDGE_KEY_FILE",
        "/home/netherslayer87/support_chat_bridge_key.txt",
    ).strip()
    if not key_path:
        return ""
    try:
        with open(key_path, "r", encoding="utf-8") as key_file:
            return key_file.read().strip()
    except OSError:
        return ""


def channel_id() -> Optional[int]:
    raw = os.getenv("SUPPORT_CHAT_CHANNEL_ID", "").strip()
    try:
        return int(raw) if raw else None
    except ValueError:
        return None


async def _post_support_reply(payload: dict, method="POST") -> int:
    key = _support_chat_bridge_key()
    if not key:
        return 401
    try:
        async with ClientSession(timeout=ClientTimeout(total=15)) as session:
            async with session.request(
                method, "https://bsm-api.sm0ke.org/api/discord/replies",
                headers={"Authorization": f"Bearer {key}"},
                json=payload, allow_redirects=False,
            ) as response:
                if response.status not in (200, 201):
                    return response.status
                data = await response.json()
                return response.status if data.get("ok") and data.get("managed") else 502
    except (ClientError, asyncio.TimeoutError, ValueError):
        return 503


async def relay_reply(message: discord.Message, guild_snippets: dict, *, delivered=None, editing=False) -> bool:
    """Return true when this message should skip ordinary snippet dispatch."""
    raw = (message.content or "").strip()
    parts = raw.split()
    trigger = parts[0][1:] if raw.startswith("!") else ""
    entry = guild_snippets.get(trigger) if trigger else None
    content = raw
    if entry:
        # The player is already in a private chat. Discord ping IDs don't belong there.
        content = entry["content"].replace("{ping}", "")
        if entry.get("dynamic"):
            for i, value in enumerate(parts[1:], start=1):
                content = content.replace(f"{{{i}}}", value)
            content = re.sub(r"\{\d+\}", "", content)
        content = content.strip()
    payload = support_chat.reply_payload(message, content)
    post = (lambda data: _post_support_reply(data, "PATCH")) if editing else _post_support_reply
    status = await support_chat.deliver_reply(payload, post)
    if status not in (200, 201):
        logger.warning("Support reply failed for message %s, HTTP %s", message.id, status)
        try:
            await message.add_reaction("⚠️")
        except discord.HTTPException:
            pass
        return True
    if delivered:
        delivered(message.channel)
    if editing:
        return True
    if entry:
        label = discord.utils.escape_markdown(discord.utils.escape_mentions(payload["senderName"]))
        copy = f"**{label}**\n{content}"
        # Leave the original command intact if the local copy cannot be posted.
        if len(copy.encode("utf-16-le")) <= 4000:
            try:
                await message.channel.send(
                    copy, reference=message.reference, mention_author=False,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except discord.HTTPException:
                logger.warning("Failed to echo delivered support snippet %s", message.id)
                return True
            # Keep the source command. Removing it would now retract the web reply.
            return True
    try:
        await message.reply(
            "-# Delivered to web chat", silent=True, delete_after=5,
            mention_author=False, allowed_mentions=discord.AllowedMentions.none(),
        )
    except discord.HTTPException:
        pass
    return bool(entry)


def _support_chat_authorized(request: web.Request) -> bool:
    configured = _support_chat_bridge_key()
    authorization = request.headers.get("Authorization", "").strip()
    provided = authorization[7:].strip() if authorization.lower().startswith("bearer ") else ""
    return bool(configured and provided and hmac.compare_digest(provided, configured))


def _revision_authorized(request: web.Request, *, staff=False) -> bool:
    # The visitor gateway cannot create threads or choose Discord IDs.
    secret = _support_chat_bridge_key()
    if not secret:
        return False
    derived = hmac.digest(secret.encode(), b"bss-visitor-revisions-v1", "sha256").hex()
    if staff:
        derived = hmac.digest(derived.encode(), b"mbf-staff-revisions-v1", "sha256").hex()
    return hmac.compare_digest(request.headers.get("Authorization", ""), "Bearer " + derived)


async def _find_support_thread(bot, parent_id: int, conversation_id: str, *, active_only=False) -> Optional[int]:
    key = "support-thread-" + conversation_id
    known = read_json(key, dict).get("id")
    if known:
        return known
    # Older threads predate the lookup table. Verify the bot-authored starter
    # instead of relying on the (editable) thread name alone.
    parent = bot.get_channel(parent_id) or await bot.fetch_channel(parent_id)
    if not isinstance(parent, discord.TextChannel):
        return None

    async def matches(thread):
        if thread.owner_id not in {bot.user.id, owner().get("legacy_id")} or not thread.name.endswith("-" + conversation_id[-8:]):
            return False
        try:
            starter = await parent.fetch_message(thread.id)
        except discord.NotFound:
            return False
        return (starter.author.id == thread.owner_id and
                f"Chat ID: `{conversation_id}`" in starter.content.splitlines())

    for thread in parent.threads:
        if await matches(thread):
            write_json(key, {"id": thread.id})
            return thread.id
    if active_only:
        return None
    async for thread in parent.archived_threads(limit=100):
        if await matches(thread):
            write_json(key, {"id": thread.id})
            return thread.id
    return None


async def relay_message(request: web.Request, bot, *, gateway=False) -> web.Response:
    visitor_update = request.method == "PUT" and _revision_authorized(request)
    staff_update = request.method == "PUT" and _revision_authorized(request, staff=True)
    if not visitor_update and not staff_update and not _support_chat_authorized(request):
        return web.json_response({"error": "Unauthorized"}, status=401)
    try:
        payload = await request.json()
    except (json.JSONDecodeError, ValueError):
        return web.json_response({"error": "Invalid JSON"}, status=400)

    if not isinstance(payload, dict):
        return web.json_response({"error": "JSON object required"}, status=400)
    configured_channel_id = channel_id()
    if not configured_channel_id:
        return web.json_response({"error": "Support channel is not configured"}, status=503)
    thread_id = str(payload.get("threadId") or "").strip()
    content = str(payload.get("content") or "").strip()
    starter_content = str(payload.get("starterContent") or "").strip()
    thread_name = str(payload.get("threadName") or "").strip()

    if len(content) > 2000 or len(starter_content) > 2000:
        return web.json_response({"error": "Discord messages cannot exceed 2000 characters"}, status=400)

    if request.method == "PUT":
        try:
            support_chat.validate_sync(payload)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        if visitor_update or staff_update:
            conversation_id = payload.get("conversationId")
            if (thread_id or not isinstance(conversation_id, str)
                    or not re.fullmatch(r"[A-Za-z0-9-]{6,36}", conversation_id)):
                return web.json_response({"error": "A web conversation is required"}, status=400)
            original = payload.get("originalChunks")
            first = payload["chunks"][0]
            deleted = payload.get("deleted") is True
            if original:
                role = "**User · " if original[0].startswith("**User · ") else "**Support · "
                allowed = (role == "**User · " and (visitor_update or deleted)) or (role == "**Support · " and staff_update)
                allowed = allowed and original[0].startswith(role) and first.startswith(("[DELETE] " if deleted else "") + role)
            else:
                allowed = staff_update and first.startswith(("[DELETE] " if deleted else "[EDIT] ") + "**Support · ")
            if not allowed:
                return web.json_response({"error": "Invalid revision scope"}, status=400)

    current = owner()
    if gateway and current and not (request.method == "PUT" and legacy_revision(payload, current)):
        return await _forward(request, payload)
    if not bot.is_ready() or (not gateway and current.get("id") != bot.user.id):
        return web.json_response({"error": "Support bot is not ready"}, status=503)
    if request.method == "PUT":
        if visitor_update or staff_update:
            thread_id = await _find_support_thread(bot, configured_channel_id, conversation_id)
        if not thread_id:
            return web.json_response({"error": "Support thread not found"}, status=404)

    thread: Optional[discord.Thread] = None
    starter_message_id: Optional[int] = None
    if thread_id:
        try:
            resolved = bot.get_channel(int(thread_id)) or await bot.fetch_channel(int(thread_id))
        except (ValueError, discord.NotFound, discord.Forbidden, discord.HTTPException):
            return web.json_response({"error": "Thread not found"}, status=404)
        if not isinstance(resolved, discord.Thread):
            return web.json_response({"error": "Channel is not a thread"}, status=400)
        if resolved.parent_id != configured_channel_id:
            return web.json_response({"error": "Thread is outside the support channel"}, status=403)
        thread = resolved
    else:
        if not starter_content or not thread_name:
            return web.json_response({"error": "starterContent and threadName are required"}, status=400)
        try:
            parent = bot.get_channel(configured_channel_id) or await bot.fetch_channel(configured_channel_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return web.json_response({"error": "Support channel not found"}, status=404)
        if not isinstance(parent, discord.TextChannel):
            return web.json_response({"error": "Support channel must be a text channel"}, status=400)
        try:
            starter = await parent.send(
                starter_content,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            thread = await starter.create_thread(
                name=thread_name[:100],
                auto_archive_duration=1440,
            )
            starter_message_id = starter.id
            match = re.search(r"^Chat ID: `([A-Za-z0-9-]{6,36})`$", starter_content, re.MULTILINE)
            if match:
                write_json("support-thread-" + match.group(1), {"id": thread.id})
        except discord.Forbidden:
            return web.json_response({"error": "Support bot is missing channel or thread permissions"}, status=403)
        except discord.HTTPException as exc:
            logger.exception("Support bot could not create a support-chat thread")
            return web.json_response({"error": f"Discord rejected the thread request: {exc}"}, status=502)

    if request.method == "PUT":
        try:
            ids = await support_chat.sync_message(
                thread, payload, bot.user.id, discord.AllowedMentions.none(),
                read_json, write_json, discord.NotFound,
            )
        except LookupError:
            return web.json_response({"error": "Original message pending"}, status=409)
        except discord.Forbidden:
            return web.json_response({"error": "Cannot update this support thread"}, status=403)
        except discord.HTTPException:
            logger.exception("Could not sync a support-chat message")
            return web.json_response({"error": "Discord update failed"}, status=502)
        return web.json_response({"ok": True, "messageIds": [str(item) for item in ids]})

    if content:
        try:
            await thread.send(content, allowed_mentions=discord.AllowedMentions.none())
        except discord.Forbidden:
            return web.json_response({"error": "Support bot cannot send messages in this thread"}, status=403)
        except discord.HTTPException as exc:
            logger.exception("Support bot could not relay a support-chat message")
            return web.json_response({"error": f"Discord rejected the message: {exc}"}, status=502)

    return web.json_response(
        {
            "ok": True,
            "threadId": str(thread.id),
            "starterMessageId": str(starter_message_id or ""),
        }
    )
