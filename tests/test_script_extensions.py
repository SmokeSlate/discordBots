"""Run script helpers without a Discord connection or a persistent database."""
import os
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web
from SmokeBot.script_extensions import ScriptExtensions


class ScriptExtensionTests(IsolatedAsyncioTestCase):
    def test_default_has_no_routes_or_helpers_and_rejects_paths(self):
        with patch("SmokeBot.script_extensions.import_module") as load:
            extensions = ScriptExtensions("")
            app = web.Application()
            extensions.register_routes(app, None)
            self.assertFalse(list(app.router.routes()))
            self.assertFalse(extensions.helpers)
            for invalid in ("..support_commands", "_private", "a/b", "os.path"):
                with self.assertRaises(ValueError):
                    ScriptExtensions(invalid)
            load.assert_not_called()

    def test_cannot_shadow_other_helpers(self):
        module = NS(message_helpers={"reply": AsyncMock()})
        with patch("SmokeBot.script_extensions.import_module", return_value=module):
            with self.assertRaises(ValueError):
                ScriptExtensions("one,two")
            with self.assertRaises(ValueError):
                ScriptExtensions("one").bind_helpers({"reply": Mock(), "__builtins__": {}}, None)

    async def test_unrelated_extension_gets_the_current_human_message_only(self):
        with patch.dict(os.environ, SMOKEBOT_DB_PATH=":memory:"), \
                patch("SmokeBot.storage.read_json", side_effect=lambda key, default: default()):
            from SmokeBot import main
        lookup = AsyncMock(return_value="available")
        module = NS(message_helpers={"check_stock": lookup})
        with patch("SmokeBot.script_extensions.import_module", return_value=module) as load:
            extensions = ScriptExtensions(" inventory, inventory ")
            load.assert_called_once_with(".inventory", "SmokeBot.script_extensions")
        self.enterContext(patch.object(main, "extensions", extensions))
        msg = NS(id=14, channel=NS(id=6), author=NS(id=23, bot=False), guild=NS(id=12),
                 content="!stock", webhook_id=None, reference=None, reply=AsyncMock())
        entry = {"code": """async def run():
    try:
        await reply(await check_stock("bread"))
    except NameError:
        await reply("unavailable")
__script_async_entry__ = run()"""}
        for event, webhook, bot in [("message", None, False), ("message", 42, False),
                                    ("message", None, True), ("reply", None, False)]:
            msg.webhook_id, msg.author.bot = webhook, bot
            self.assertTrue(await main.run_script_trigger("test", entry, guild=msg.guild,
                                                          message=msg, event_name=event))
        lookup.assert_awaited_once_with(msg, "bread")
        self.assertEqual([call.args[0] for call in msg.reply.await_args_list],
                         ["available", "unavailable", "unavailable", "unavailable"])

    async def test_opt_in_routes_and_support_handoff(self):
        with patch.dict(os.environ, SUPPORT_CHAT_CHANNEL_ID="123", SMOKEBOT_DB_PATH=":memory:"):
            extensions = ScriptExtensions("mbf")
            from SmokeBot.script_extensions import mbf
            app = web.Application()
            extensions.register_routes(app, None)
            self.assertEqual({(r.method, r.resource.canonical) for r in app.router.routes()}, {
                ("POST", "/api/support-chat/messages"), ("PUT", "/api/support-chat/messages"),
                ("GET", "/api/discord-logs/{token}"), ("POST", "/api/discord-logs/{token}"),
            })
            msg = NS(channel=Mock(spec=mbf.discord.Thread, id=456, parent_id=123),
                     guild=NS(id=10), author=NS(bot=False), webhook_id=None, content="hello")
            with patch.object(mbf.bridge, "owner", return_value={"id": 22}):
                self.assertTrue(extensions.skip_message(msg))
            with patch.object(mbf.bridge, "owner", return_value={}), \
                    patch.object(mbf.bridge, "relay_reply", AsyncMock(return_value=True)) as relay:
                self.assertFalse(extensions.skip_message(msg))
                self.assertTrue(await extensions.before_snippets(msg, {}))
                relay.assert_awaited_once_with(msg, {})
