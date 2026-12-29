"""Run support commands against test interactions, with no outbound messages."""
import os
import tempfile
from pathlib import Path
from importlib.util import find_spec
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import AsyncMock, Mock, patch


@skipUnless(find_spec("discord") and find_spec("aiohttp"), "requires Discord dependencies")
class SupportCommandsTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, SMOKEBOT_DB_PATH=":memory:", SUPPORT_CHAT_CHANNEL_ID="123"))
        from SmokeBot import support_commands, support_bot
        self.mod = support_commands
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(self.mod.discord_logs, "DB", Path(folder) / "requests.db"))
        self.bot = support_bot.SupportBot(10, 11)
        self.bot._connection.user = NS(id=22)
        self.bot.active = True
        self.bot.delivered = Mock()
        self.bot.conversation_for = AsyncMock(return_value="abc123")
        self.enterContext(patch.object(self.mod.bridge, "owner", return_value={"id": 22}))
        self.link = self.enterContext(patch.object(self.mod, "plan_link", AsyncMock(return_value="https://staff.mbf.tools/plan/"+"a"*32)))
        self.post = self.enterContext(patch.object(self.mod.bridge, "_post_support_reply", AsyncMock(return_value=201)))
        self.commands = self.bot.support
        self.thread = Mock(spec=self.mod.discord.Thread, id=456, parent_id=123, owner_id=11, send=AsyncMock())
        self.thread.guild = NS(id=10, name="SmokeServer")
        self.thread.name = "help"
        self.interaction = NS(id=988, channel=self.thread, guild_id=10, user=NS(id=33,display_name="Nick",bot=False),
                              response=NS(defer=AsyncMock(),send_message=AsyncMock()),edit_original_response=AsyncMock())
        self.posts = []

        async def history(limit):
            for item in self.posts:
                yield item
        self.thread.history = history

    async def invoke(self, name):
        cmd = self.commands.tree.get_command(name, guild=self.commands.guild)
        self.assertIsNotNone(cmd)
        self.interaction.command = cmd
        self.assertIs(cmd.binding, self.commands)
        await cmd.callback(cmd.binding, self.interaction)

    async def test_only_managed_threads_can_request_steps(self):
        self.thread.parent_id = 999
        await self.invoke("diagnostic")
        self.interaction.response.send_message.assert_awaited_once()
        self.thread.parent_id = 123
        self.bot.conversation_for.return_value = None
        await self.invoke("recording")
        self.link.assert_not_awaited()
        self.post.assert_not_awaited()

    async def test_requests_use_real_sender_and_deduplicate_by_interaction(self):
        for name, step in [("diagnostic", "diagnostic"), ("recording", "video"), ("screenshot", "screenshot")]:
            await self.invoke(name)
            self.link.assert_awaited_with(step)
            payload = self.post.await_args.args[0]
            self.assertEqual(payload["messageId"], "988")
            self.assertEqual(payload["senderName"], "Nick")
            self.assertEqual(payload["threadId"], "456")
            self.assertIn(self.link.return_value, payload["text"])
            self.assertNotIn("expir", payload["text"].lower())
            self.assertNotIn("expir", self.thread.send.await_args.args[0].lower())
            self.assertNotIn(self.link.return_value, self.thread.send.await_args.args[0])
            self.assertIn("delivered", self.interaction.edit_original_response.await_args.kwargs["content"])
        self.assertEqual(self.bot.delivered.call_count, 3)

    async def test_no_success_on_failed_delivery(self):
        self.post.return_value = 404
        await self.invoke("diagnostic")
        self.thread.send.assert_not_awaited()
        self.bot.delivered.assert_not_called()
        self.assertIn("wasn't confirmed", self.interaction.edit_original_response.await_args.kwargs["content"])

    def log_message(self):
        return NS(id=89, content="!logcode", guild=NS(id=10), channel=self.thread,
                  author=self.interaction.user, webhook_id=None, attachments=[], reference=None,
                  add_reaction=AsyncMock(), reply=AsyncMock())

    async def test_logcode_uses_diagnostic_plan_and_original_message(self):
        msg = self.log_message()
        await self.bot.on_message(msg)
        self.link.assert_awaited_once_with("diagnostic")
        self.post.assert_awaited_once()
        payload = self.post.await_args.args[0]
        self.assertEqual(payload["messageId"], "89")
        self.assertIn("[Review in MBF Tools](" + self.link.return_value + ")", payload["text"])
        self.assertIn("**Accept and send to Discord**", payload["text"])
        self.assertIn("**Send**", payload["text"])
        self.assertNotIn("!logcode", payload["text"])
        self.thread.send.assert_awaited_once()

    async def test_logcode_does_not_forward_a_failed_or_unlinked_request(self):
        msg = self.log_message()
        self.bot.conversation_for.return_value = None
        await self.bot.on_message(msg)
        self.link.assert_not_awaited()
        self.bot.conversation_for.return_value = "abc123"
        self.link.side_effect = ValueError("No link")
        await self.bot.on_message(msg)
        self.assertEqual(msg.add_reaction.await_count, 2)
        self.post.assert_not_awaited()

    def script_host(self):
        with patch("SmokeBot.storage.read_json", side_effect=lambda key, default: default()):
            from SmokeBot import main
        self.enterContext(patch.dict(os.environ, SUPPORT_GUILD_ID="10"))
        self.enterContext(patch.object(main, "extensions", main.ScriptExtensions("mbf")))
        return main

    async def test_logcode_smokebot_script_in_regular_channel(self):
        main = self.script_host()
        script = Path(main.__file__).parent / "scripts" / "logcode.py"
        entry = dict(code=script.read_text(encoding="utf8"), pattern=r"(?i)^!logcode\s*$", match_type="regex")
        msg = self.log_message()
        self.assertFalse(main.trigger_match_text(entry, "!logcode extra"))
        self.assertTrue(main.trigger_match_text(entry, msg.content))
        self.assertTrue(await main.run_script_trigger("logcode", entry, guild=msg.guild, message=msg))
        msg.reply.assert_awaited_once()
        self.link.assert_awaited_once_with("diagnostic")
        with self.mod.discord_logs.connect() as db:
            row = db.execute("SELECT * FROM requests").fetchone()
            self.assertEqual((row["guild"], row["channel"], row["source"]), (10,456,89))
        db.close()
        self.assertRegex(msg.reply.await_args.args[0], r"\[Review in MBF Tools\]\(https://staff\.mbf\.tools/plan/[a-f0-9]{32}\)")
        self.post.assert_not_awaited()

    async def test_versions_from_app_and_shared_log_only(self):
        self.commands.stable = AsyncMock(return_value="3.6.3")
        def player(text, author=22):
            return NS(author=NS(id=author), webhook_id=None, content=text)
        self.posts = [player("**User · Guest · MBF Tools 3.6.3**\nhello", 33),
                      player("[DELETE] **User · Guest · MBF Tools 3.6.3**\nhello")]
        await self.invoke("app-version")
        self.assertIn("unknown", self.interaction.edit_original_response.await_args.kwargs["content"])
        self.posts.append(player("**User · Guest · MBF Tools 3.6.3**\nhello"))
        await self.invoke("app-version")
        self.assertIn("Up to date", self.interaction.edit_original_response.await_args.kwargs["content"])
        self.posts.insert(0,player("**User · Guest**\nhttps://logs.mbf.tools/a1b2c"))
        with patch.object(self.mod,"get_json",AsyncMock(return_value={"payload":{"app":{"versionName":"3.5.9"}}})) as fetch:
            await self.invoke("app-version")
            self.assertEqual(fetch.await_args.args[0],"https://logs.mbf.tools/data/a1b2c")
        self.assertIn("Update available", self.interaction.edit_original_response.await_args.kwargs["content"])
        self.post.assert_not_awaited()
        self.assertIn("Newer",self.mod.version_status("3.10.0","3.9.0"))
        self.assertIn("matches stable",self.mod.version_status("3.6.3-studio","3.6.3"))
        self.assertIn("Could not check",self.mod.version_status("3.6.3",None))

    async def test_library_permission_review_and_bound_destination(self):
        command = self.commands.tree.get_command("library", guild=self.commands.guild)
        self.interaction.command = command
        self.interaction.permissions = NS(manage_messages=False)
        async def run(target):
            await command.callback(command.binding, self.interaction, "config-edit", target, "ShowTrail", "false")
        await run("demo.json")
        self.interaction.permissions.manage_messages = True
        await run("../bad.json")
        self.link.assert_not_awaited()
        await run("demo.json")
        self.link.assert_awaited_once_with("config-edit", {"action": "config-edit", "id": "demo.json",
                                                          "key": "ShowTrail", "value": False})
        self.assertIn(self.link.return_value, self.post.await_args.args[0]["text"])
        db = self.mod.discord_logs.connect()
        self.addCleanup(db.close)
        row = db.execute("SELECT * FROM requests JOIN library_requests USING(token)").fetchone()
        self.assertEqual((row["guild"], row["channel"], row["action"]), (10, 456, "config-edit"))

    async def test_logcode_argument_requires_staff_and_is_not_relayed_as_chat_text(self):
        message = self.log_message()
        message.content = "!logcode config-edit Demo.json Show Trail false"
        self.thread.permissions_for.return_value = NS(manage_messages=False)
        await self.bot.on_message(message)
        self.link.assert_not_awaited()
        self.post.assert_not_awaited()
        self.thread.permissions_for.return_value = NS(manage_messages=True)
        await self.bot.on_message(message)
        self.link.assert_awaited_once_with("config-edit", {"action": "config-edit", "id": "Demo.json",
                                                          "key": "Show Trail", "value": False})
        payload = self.post.await_args.args[0]
        self.assertNotIn("Demo.json", payload["text"])
        self.assertIn(self.link.return_value, payload["text"])

    async def test_saved_diagnostic_script_still_works_under_another_name(self):
        main = self.script_host()
        msg = self.log_message()
        msg.content = "!helpme"
        entry = {"code": "async def run():\n    await reply(await diagnostic_request())\n__script_async_entry__ = run()"}
        self.assertTrue(await main.run_script_trigger("saved", entry, guild=msg.guild, message=msg))
        self.link.assert_awaited_once_with("diagnostic")
        self.assertIn(self.link.return_value, msg.reply.await_args.args[0])

    async def test_helper_enforces_guild_and_permissions_even_without_the_sample_script(self):
        main = self.script_host()
        msg = self.log_message()
        scope = {"__builtins__": {}}
        main.extensions.bind_helpers(scope, msg)
        self.thread.permissions_for.return_value = NS(manage_messages=False)
        with self.assertRaisesRegex(ValueError, "Manage Messages"):
            await scope["mbf_request"]("song-list")
        self.thread.permissions_for.return_value = NS(manage_messages=True)
        with self.assertRaises(ValueError):
            await scope["mbf_request"]("config-read", "../secret")
        with self.assertRaises(TypeError):
            await scope["mbf_request"]("diagnostic", channel=123)
        msg.guild.id = 999
        with self.assertRaisesRegex(ValueError, "disabled"):
            await scope["mbf_request"]()
        self.link.assert_not_awaited()

    async def test_smokebot_channel_request_uses_staff_permission_and_message_reference(self):
        main = self.script_host()
        msg = self.log_message()
        msg.content = "!quest song-list"
        script = Path(main.__file__).parent / "scripts" / "logcode.py"
        entry = dict(code=script.read_text(encoding="utf8"), pattern=r"(?i)^!quest(?:\s+.+)?\s*$", match_type="regex")
        self.assertTrue(main.trigger_match_text(entry, msg.content))
        self.thread.permissions_for.return_value = NS(manage_messages=False)
        self.assertTrue(await main.run_script_trigger("quest", entry, guild=msg.guild, message=msg))
        self.assertIn("Manage Messages", msg.reply.await_args.args[0])
        self.link.assert_not_awaited()
        self.thread.permissions_for.return_value = NS(manage_messages=True)
        self.assertTrue(await main.run_script_trigger("quest", entry, guild=msg.guild, message=msg))
        self.link.assert_awaited_once_with("song-list", {"action": "song-list"})
        db = self.mod.discord_logs.connect()
        self.addCleanup(db.close)
        row = db.execute("SELECT * FROM requests JOIN library_requests USING(token)").fetchone()
        self.assertEqual((row["source"], row["channel"], row["action"]), (89,456,"song-list"))

    async def test_installation_commands_require_moderation_and_bind_the_requested_build(self):
        cmd = self.commands.tree.get_command("library", guild=self.commands.guild)
        self.interaction.command = cmd
        self.interaction.permissions = NS(manage_messages=False)
        await cmd.callback(cmd.binding, self.interaction, "game-unmod")
        self.interaction.permissions.manage_messages = True
        for action, target in [("game-unmod", "other"), ("game-versions", "other"), ("game-switch", None),
                               ("game-switch", "https://example.org"), ("game-switch", "1.40.8;id")]:
            await cmd.callback(cmd.binding, self.interaction, action, target)
        self.link.assert_not_awaited()
        await cmd.callback(cmd.binding, self.interaction, "game-switch", "1.40.8_7379")
        self.link.assert_awaited_once_with("game-switch", {"action": "game-switch", "id": "1.40.8_7379"})
        text = self.post.await_args.args[0]["text"]
        self.assertIn("1.40.8_7379", text)
        self.assertIn("Meta Store", text)
        self.assertIn("lost", text)
        self.assertIn(self.link.return_value, text)

    async def test_game_unmod_from_support_thread_and_versions_from_extension(self):
        msg = self.log_message()
        msg.content = "!logcode game-unmod"
        self.thread.permissions_for.return_value = NS(manage_messages=True)
        await self.bot.on_message(msg)
        self.link.assert_awaited_once_with("game-unmod", {"action": "game-unmod"})
        self.assertIn("unmod Beat Saber", self.post.await_args.args[0]["text"])
        self.assertEqual(self.mod.message_step("game-switch", "1.40.8"), {"action":"game-switch","id":"1.40.8"})
        main = self.script_host()
        scope = {"__builtins__": {}}
        main.extensions.bind_helpers(scope, msg)
        self.link.return_value = "https://staff.mbf.tools/plan/" + "b"*32
        await scope["mbf_request"]("game-versions")
        self.link.assert_awaited_with("game-versions", {"action": "game-versions"})
        db = self.mod.discord_logs.connect()
        self.addCleanup(db.close)
        rows = db.execute("SELECT channel,action FROM requests JOIN library_requests USING(token)").fetchall()
        self.assertEqual({tuple(row) for row in rows}, {(456,"game-unmod"), (456,"game-versions")})
