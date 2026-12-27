"""Exercise the Discord adapter without connecting to Discord or writing to a chat."""
import os
from importlib.util import find_spec
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import AsyncMock, Mock, patch


@skipUnless(find_spec("discord") and find_spec("aiohttp"), "requires SmokeBot runtime dependencies")
class SupportRelayTests(IsolatedAsyncioTestCase):
    def setUp(self):
        with patch.dict(os.environ, SMOKEBOT_DB_PATH=":memory:"):
            from SmokeBot import support_bridge
        self.bot = support_bridge
        self.msg = SimpleNamespace(
            id=55, channel=SimpleNamespace(id=879, send=AsyncMock()),
            author=SimpleNamespace(id=987, nick="My Nick", display_name="Profile"),
            content="!help 1.40.8", attachments=[], reference=None,
            delete=AsyncMock(), add_reaction=AsyncMock(), reply=AsyncMock(),
        )
        self.snippets = {"help": {"content": "{ping} Try {1}", "dynamic": True}}

    async def test_snippet_expands_once_and_credits_member(self):
        with patch.object(self.bot, "_post_support_reply", AsyncMock(return_value=201)) as post:
            self.assertTrue(await self.bot.relay_reply(self.msg, self.snippets))
        post.assert_awaited_once()
        body = post.await_args.args[0]
        self.assertEqual(body["senderName"], "My Nick")
        self.assertEqual(body["text"], "Try 1.40.8")
        self.assertEqual(self.msg.channel.send.await_args.args[0], "**My Nick**\nTry 1.40.8")
        self.msg.delete.assert_not_awaited()

    async def test_failed_snippet_keeps_command_for_retry(self):
        delivered = Mock()
        with patch.object(self.bot, "_post_support_reply", AsyncMock(return_value=404)):
            self.assertTrue(await self.bot.relay_reply(self.msg, self.snippets, delivered=delivered))
        delivered.assert_not_called()
        self.msg.reply.assert_not_awaited()
        self.msg.channel.send.assert_not_awaited()
        self.msg.delete.assert_not_awaited()
        self.msg.add_reaction.assert_awaited_once_with("⚠️")

    async def test_plain_receipt_is_quiet_and_temporary(self):
        delivered = Mock()
        self.msg.content = "Try again"
        with patch.object(self.bot, "_post_support_reply", AsyncMock(return_value=201)):
            await self.bot.relay_reply(self.msg, self.snippets, delivered=delivered)
        delivered.assert_called_once_with(self.msg.channel)
        self.msg.add_reaction.assert_not_awaited()
        self.msg.reply.assert_awaited_once()
        options = self.msg.reply.await_args.kwargs
        self.assertTrue(options["silent"])
        self.assertFalse(options["mention_author"])
        self.assertEqual(options["delete_after"], 5)
