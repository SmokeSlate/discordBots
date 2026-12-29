"""Reviewable Quest requests and app version checks for MBF Tools."""
import asyncio
import hmac
import json
import logging
import re
import sqlite3
import time

import discord
from aiohttp import ClientError, ClientSession, ClientTimeout
from discord import app_commands

if __package__:
    from . import discord_logs
    from . import support_bridge as bridge
else:
    import discord_logs
    import support_bridge as bridge

log = logging.getLogger("support")
STAFF = "https://staff.mbf.tools"
LATEST = "https://api.github.com/repos/SmokeSlate/MBF-Tools/releases/latest"
VERSION = re.compile(r"\d{1,5}(?:\.\d{1,5}){1,3}(?:-[a-zA-Z0-9.-]{1,24})?")
LOG_CODE = re.compile(r"(?:^|\s)(?:MBF log code:\s*|!s\s+|https://logs\.mbf\.tools/)([a-z0-9]{5})(?![\w-])", re.I)
REQUESTS = {
    "diagnostic": ("diagnostic", "Ask the player to review and share a diagnostic log",
                   "Review the destination on your Quest. **Accept and send to Discord** lets MBF Tools post "
                   "the log link there. Anyone with the link can read it for 30 days. "
                   "Older app showing a draft? Tap **Send** in support chat instead."),
    "screenshot": ("screenshot", "Ask the player for a screenshot",
                   "Could you share a screenshot of the issue? Check for private details first. "
                   "You can also use **Attach** to send an image."),
    "recording": ("video", "Ask the player for a 15-second recording",
                  "Could you record 15 seconds showing the issue? Check for private details first. "
                  "You can also use **Attach** to send a video."),
}


def version_status(current, latest):
    if not current:
        return "App version unknown."
    label = f"MBF Tools {current}"
    if not latest:
        return label + " · Could not check the latest release."
    def parts(value):
        numbers = list(map(int, value.split("-")[0].split(".")))
        return numbers + [0] * (4 - len(numbers))
    if parts(current) < parts(latest):
        return label + f" · Update available ({latest})."
    if parts(current) > parts(latest):
        return label + f" · Newer than stable ({latest})."
    if current.endswith("-studio"):
        return label + f" · Studio build, matches stable version {latest}."
    if "-" in current and current != latest:
        return label + f" · Custom or preview build. Stable is {latest}."
    return label + " · Up to date."


async def get_json(url, limit):
    async with ClientSession(timeout=ClientTimeout(total=5)) as session:
        async with session.get(url, allow_redirects=False) as response:
            if response.status != 200:
                return {}
            # Only the version field is used. Never log or save a diagnostic.
            data = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                data.extend(chunk)
                if len(data) > limit:
                    return {}
            item = json.loads(data)
            return item if isinstance(item, dict) else {}


LIBRARY = ("game-versions", "game-switch", "game-unmod", "song-list", "playlist-list", "config-list", "config-read", "config-edit",
           "song-info", "playlist-read", "song-add", "playlist-add", "song-remove", "playlist-remove")


def library_step(action, target=None, setting=None, value=None):
    no_target = action.endswith("-list") or action in ("game-versions", "game-unmod")
    if action == "game-switch" and not re.fullmatch(r"[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}(?:_[0-9]{1,15})?", target or ""):
        raise ValueError("Use a version like 1.40.8 or an exact build like 1.40.8_7379")
    if action not in LIBRARY or bool(target) == no_target:
        raise ValueError("Check the target")
    step = {"action": action}
    if target:
        if (not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_ ()+.,-]{0,119}", target)
                or ".." in target or target.endswith((".", " "))):
            raise ValueError("Use a single name")
        if action == "song-add" and not re.fullmatch("[0-9a-f]{1,12}", target):
            raise ValueError("Use a lowercase BeatSaver map ID")
        if action == "playlist-add" and not re.fullmatch("[1-9][0-9]{0,8}", target):
            raise ValueError("Use a numeric BeatSaver playlist ID")
        if action in ("playlist-read", "playlist-remove") and not target.lower().endswith((".json", ".bplist")):
            raise ValueError("Use a .json or .bplist playlist filename")
        if action.startswith("config-") and not re.fullmatch(r"[\w.-]+\.json", target, re.I):
            raise ValueError("Use a JSON config filename")
        step["id"] = target
    if action == "config-edit":
        if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9 _-]{0,47}", setting or ""):
            raise ValueError("Check the setting")
        if not re.fullmatch(r"true|false|-?(?:0|[1-9][0-9]{0,4})", value or ""):
            raise ValueError("Use true, false or a small integer")
        number = json.loads(value)
        if abs(number) > 10000:
            raise ValueError("Value out of range")
        step.update(key=setting, value=number)
    elif setting is not None or value is not None:
        raise ValueError("Unexpected setting")
    return step


def message_step(action, args=None):
    if action == "config-edit":
        if not args or len(args.split()) < 3:
            raise ValueError("Use a filename, setting and value")
        target, rest = args.split(maxsplit=1)
        setting, value = rest.rsplit(maxsplit=1)
        return library_step(action, target, setting, value)
    return library_step(action, args)


class UnsupportedRequest(ValueError):
    """A newer command reached an older staff service."""


async def plan_link(action, step=None):
    key = bridge._support_chat_bridge_key()
    if not key:
        raise ValueError("No bridge key")
    revision = hmac.digest(key.encode(), b"bss-visitor-revisions-v1", "sha256").hex()
    auth = hmac.digest(revision.encode(), b"mbf-discord-plan-v1", "sha256").hex()
    async with ClientSession(timeout=ClientTimeout(total=8)) as session:
        async with session.post(STAFF + "/api/discord/plan", allow_redirects=False, json=step,
                                headers={"Authorization": "Bearer " + auth, "X-Support-Action": action}) as r:
            if step and r.status == 400 and (await r.json()).get("error") == "Unknown request.":
                raise UnsupportedRequest(action)
            if r.status != 201:
                raise ValueError("Plan service unavailable")
            code = (await r.json()).get("code")
            if not isinstance(code, str) or not re.fullmatch("[0-9a-f]{32}", code):
                raise ValueError("Invalid request code")
            return STAFF + "/plan/" + code


async def library_request(step, channel, *, support=True, source=None, dedicated=True):
    url = await plan_link(step["action"], step)
    return library_text(url, step, channel, support=support, source=source, dedicated=dedicated)


def library_text(url, step, channel, *, support, source, dedicated):
    try:
        discord_logs.bind(url, channel, support=support, source=source, action=step["action"], dedicated=dedicated)
    except sqlite3.Error as exc:
        raise ValueError("Cannot register request") from exc
    if step["action"] in ("game-unmod", "game-switch"):
        change = "unmod Beat Saber" if step["action"] == "game-unmod" else "switch modded Beat Saber to " + step["id"]
        return (f"Support suggests you **{change}**. [Review in MBF Tools]({url}) on Quest. "
                "Changing a modded install requires uninstalling and reinstalling from the Meta Store. "
                "The app backs up shared saves. Private data and music packs can be lost. "
                "You choose whether to proceed and whether to share the result.")
    return (f"Support requested **{step['action']}**. [Review in MBF Tools]({url}) on Quest. "
            "Check the destination before sharing. You can decline or keep the result on your headset.")


async def request_text(name, channel, *, support=True, source=None, dedicated=True):
    url = await plan_link(REQUESTS[name][0])
    return capture_text(url, name, channel, support=support, source=source, dedicated=dedicated)


def capture_text(url, name, channel, *, support, source, dedicated):
    action, _, instruction = REQUESTS[name]
    if action == "diagnostic":
        try:
            discord_logs.bind(url, channel, support=support, source=source, dedicated=dedicated)
        except sqlite3.Error as error:
            raise ValueError("Could not register the Discord request") from error
        if not support:
            instruction = ("On Quest, choose **Accept and send to Discord** to post your log "
                           "in this channel. Anyone with the link can read it for 30 days. "
                           "On older versions, share the five-character code from your draft with support.")
    return f"{instruction}\n\n[Review in MBF Tools]({url})\n\nYou choose what to share."


class SupportCommands:
    def __init__(self, client):
        self.bot = client
        self.guild = discord.Object(id=client.guild_id)
        self.tree = app_commands.CommandTree(client)
        self.latest = None
        self.refresh_at = 0
        for name, (_, description, _) in REQUESTS.items():
            self.tree.command(name=name, description=description, guild=self.guild)(self.run)
        self.tree.command(name="library", description="Check versions or request Beat Saber installation and file changes",
                          guild=self.guild)(self.library)
        for name, description, callback in (
            ("versions", "Check installed and supported Beat Saber versions", self.versions),
            ("switch-version", "Ask the player to switch to a supported Beat Saber build", self.switch),
            ("unmod", "Ask the player to reinstall official Beat Saber through the Meta Store", self.unmod),
            ("songs", "List songs, check map metadata, add or remove a song", self.songs),
            ("playlists", "List, read, add or remove a playlist", self.playlists),
            ("config", "List, read or edit a mod config", self.config),
        ):
            self.tree.command(name=name, description=description, guild=self.guild)(callback)
        self.tree.command(name="app-version", description="Check the player's reported MBF Tools version",
                          guild=self.guild)(self.app_version)

    async def register(self):
        try:
            existing = await self.tree.fetch_commands(guild=self.guild)
            owned = {cmd.name for cmd in self.tree.get_commands(guild=self.guild)}
            if any(cmd.name not in owned or cmd.type != discord.AppCommandType.chat_input for cmd in existing):
                log.warning("Skipping sync to preserve other guild commands")
                return
            await self.tree.sync(guild=self.guild)
        except discord.HTTPException as exc:
            log.error("Could not register support commands (HTTP %s)", exc.status)

    async def stable(self):
        if time.monotonic() >= self.refresh_at:
            self.refresh_at = time.monotonic() + 60
            self.latest = None
            try:
                info = await get_json(LATEST, 512000)
                tag = str(info.get("tag_name", "")).lstrip("v")
                if VERSION.fullmatch(tag) and any(str(a.get("name", "")).endswith(".apk") for a in info.get("assets", [])):
                    self.latest = tag
                    self.refresh_at = time.monotonic() + 900
            except (ClientError, OSError, asyncio.TimeoutError, ValueError):
                pass
        return self.latest

    async def from_log(self, code):
        try:
            record = await get_json("https://logs.mbf.tools/data/" + code.lower(), 12 * 1024 * 1024)
            payload = record.get("payload")
            app = payload.get("app") if isinstance(payload, dict) else None
            version = app.get("versionName") if isinstance(app, dict) else None
            if isinstance(version, str) and VERSION.fullmatch(version):
                return version_status(version, await self.stable()) + " From the shared diagnostic."
        except (ClientError, OSError, asyncio.TimeoutError, ValueError, RecursionError):
            pass
        return None

    def player_post(self, message):
        return (message.author.id in {self.bot.user.id, self.bot.legacy_id}
                and message.content.startswith("**User · ") and not message.webhook_id)

    async def status(self, thread):
        studio = False
        checked_log = False
        async for msg in thread.history(limit=100):
            if not self.player_post(msg):
                continue
            header, _, body = msg.content.partition("\n")
            version = re.search(r" · MBF Tools ([\w.-]+)\*\*$", header)
            if version and VERSION.fullmatch(version[1]):
                return version_status(version[1], await self.stable()) + " Reported by in-app chat."
            studio |= header.endswith(" · MBF Tools Studio**")
            code = LOG_CODE.search(body)
            if code and not checked_log:
                checked_log = True
                status = await self.from_log(code[1])
                if status:
                    return status
        return ("Studio chat detected. " if studio else "") + "App version unknown."

    async def versions(self, interaction: discord.Interaction):
        await self.library(interaction, "game-versions")

    @app_commands.describe(version="Beat Saber version or exact build, for example 1.40.8 or 1.40.8_7379")
    async def switch(self, interaction: discord.Interaction, version: str):
        await self.library(interaction, "game-switch", version)

    async def unmod(self, interaction: discord.Interaction):
        await self.library(interaction, "game-unmod")

    @app_commands.choices(action=[app_commands.Choice(name=a, value=a) for a in ("list", "info", "add", "remove")])
    @app_commands.describe(target="BeatSaver map ID to add, or song folder for info and remove")
    async def songs(self, interaction: discord.Interaction, action: str, target: str = None):
        await self.library(interaction, "song-" + action, target)

    @app_commands.choices(action=[app_commands.Choice(name=a, value=a) for a in ("list", "read", "add", "remove")])
    @app_commands.describe(target="BeatSaver playlist ID to add, or playlist filename for read and remove")
    async def playlists(self, interaction: discord.Interaction, action: str, target: str = None):
        await self.library(interaction, "playlist-" + action, target)

    @app_commands.choices(action=[app_commands.Choice(name=a, value=a) for a in ("list", "read", "edit")])
    @app_commands.describe(filename="Mod config JSON filename", setting="Existing setting to edit",
                           value="true, false or an integer between -10000 and 10000")
    async def config(self, interaction: discord.Interaction, action: str, filename: str = None,
                     setting: str = None, value: str = None):
        await self.library(interaction, "config-" + action, filename, setting, value)

    @app_commands.describe(code="Five-character log code. Required outside a linked player chat.")
    async def app_version(self, interaction: discord.Interaction, code: str = None):
        if code is not None and not re.fullmatch("[a-zA-Z0-9]{5}", code):
            await interaction.response.send_message("Enter a five-character log code.", ephemeral=True)
            return
        await self.dispatch_request(interaction, code=code)

    @app_commands.choices(action=[app_commands.Choice(name=s, value=s) for s in LIBRARY])
    @app_commands.describe(target="Version, filename, song folder or BeatSaver ID. Omit for lists and unmod.",
                           setting="Existing config setting", value="true, false or integer between -10000 and 10000")
    async def library(self, interaction: discord.Interaction, action: str, target: str = None,
                      setting: str = None, value: str = None):
        if not interaction.permissions.manage_messages:
            await interaction.response.send_message("Requires Manage Messages.", ephemeral=True)
            return
        try:
            step = library_step(action, target, setting, value)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await self.dispatch_request(interaction, step)

    async def run(self, interaction: discord.Interaction):
        await self.dispatch_request(interaction)

    def linked_thread(self, channel):
        return (isinstance(channel, discord.Thread) and channel.parent_id == bridge.channel_id()
                and channel.owner_id in {self.bot.user.id, self.bot.legacy_id})

    async def can_deliver(self, channel, attachment):
        if (not self.bot.active or channel.guild.id != self.bot.guild_id
                or bridge.owner().get("id") != self.bot.user.id):
            return False
        if self.linked_thread(channel):
            if not await self.bot.conversation_for(channel):
                return False
        elif not bridge.command_channel(channel):
            return False
        return self.can_post(channel, attachment)

    @staticmethod
    def can_post(channel, attachment):
        permissions = channel.permissions_for(channel.guild.me)
        send = permissions.send_messages
        if isinstance(channel, discord.Thread):
            send = permissions.send_messages_in_threads and not channel.locked and not channel.archived
        return permissions.view_channel and permissions.read_message_history and send and (not attachment or permissions.attach_files)

    async def dispatch_request(self, interaction, step=None, code=None):
        channel = interaction.channel
        linked = self.linked_thread(channel)
        if (not self.bot.active or interaction.guild_id != self.bot.guild_id or interaction.user.bot
                or bridge.owner().get("id") != self.bot.user.id or not (linked or bridge.command_channel(channel))):
            await interaction.response.send_message("Use this in a support channel or linked player thread.", ephemeral=True)
            return
        if not linked and not interaction.permissions.manage_messages:
            await interaction.response.send_message("Requires Manage Messages.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            name = interaction.command.name
            if linked and not await self.bot.conversation_for(channel):
                result = "This thread isn't linked to a player chat."
            elif name == "app-version":
                if code:
                    result = await self.from_log(code) or "No version found for that log code."
                elif linked:
                    result = await self.status(channel)
                    if result.endswith("App version unknown."):
                        result += " Use /diagnostic to request a log."
                else:
                    result = "Supply the player's five-character log code or use /diagnostic."
            elif not self.can_post(channel, bool(step)):
                result = "Check MBF Tools channel permissions and thread status. File requests need Attach Files."
            elif linked:
                result = await self.request(interaction, channel, name, step)
            else:
                await self.discord_request(channel, name, step, requester=interaction.user)
                result = "Request posted here. The player decides what to share."
        except UnsupportedRequest:
            result = "This action needs the next staff service and MBF Tools updates. No request was sent."
        except (ClientError, OSError, discord.HTTPException, asyncio.TimeoutError, ValueError) as exc:
            log.warning("Support command failed (%s)", type(exc).__name__)
            result = "Couldn't complete the command. Check the channel before retrying."
        await interaction.edit_original_response(content=result, allowed_mentions=discord.AllowedMentions.none())

    async def discord_request(self, channel, name, step=None, source=None, requester=None):
        if step:
            url = await plan_link(step["action"], step)
            text = library_text(url, step, channel, support=False, source=source, dedicated=True)
        else:
            url = await plan_link(REQUESTS[name][0])
            text = capture_text(url, name, channel, support=False, source=source, dedicated=True)
        if step or name == "diagnostic":
            text += "\nAnyone who can read this channel or thread can see a response you send here."
        if requester:
            label = discord.utils.escape_markdown(discord.utils.escape_mentions(requester.display_name))
            text = f"**{label}** sent this request through MBF Tools.\n{text}"
        reference = discord.MessageReference(message_id=source, channel_id=channel.id) if source else None
        post = await channel.send(text, allowed_mentions=discord.AllowedMentions.none(), suppress_embeds=True,
                                  reference=reference, mention_author=False)
        if source is None and (step or name == "diagnostic"):
            # Reply to the specific slash request when several players share a channel.
            token = url.removeprefix(discord_logs.PREFIX)
            try:
                discord_logs.reference_post(token, channel.id, post.id)
            except sqlite3.Error:
                log.warning("Could not attach a reply reference in channel %s", channel.id)

    async def request(self, interaction, thread, name, step=None):
        text = await library_request(step, thread) if step else await request_text(name, thread)
        if step:
            name = step["action"]
        user = interaction.user
        payload = {"threadId": str(thread.id), "messageId": str(interaction.id),
                   "senderId": str(user.id), "senderName": user.display_name, "text": text}
        status = await bridge.support_chat.deliver_reply(payload, bridge._post_support_reply)
        if status not in (200, 201):
            return "Delivery wasn't confirmed. Check the chat before retrying."
        self.bot.delivered(thread)
        label = discord.utils.escape_markdown(user.display_name)
        try:
            await thread.send(f"**{label}** requested a {name}.",
                              silent=True, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            log.warning("Could not display request confirmation in thread %s", thread.id)
        try:
            return "Request delivered. " + await self.status(thread)
        except discord.HTTPException:
            return "Request delivered. App version unknown."
