"""Exercise the dedicated client's handoff without Discord or a real database."""
import os
import hmac
from importlib.util import find_spec
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import AsyncMock, Mock, patch


@skipUnless(find_spec("discord") and find_spec("aiohttp"), "requires Discord dependencies")
class HandoffTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, SMOKEBOT_DB_PATH=":memory:",
                                     SUPPORT_CHAT_BRIDGE_KEY="test-key",
                                     SUPPORT_CHAT_CHANNEL_ID="123", SUPPORT_BOT_ID="22"))
        from SmokeBot import support_bot
        self.module = support_bot
        self.bridge = support_bot.bridge
        self.data = {}
        self.enterContext(patch.object(self.bridge, "read_json",
                                       lambda k, default: self.data.get(k, default())))
        self.enterContext(patch.object(self.bridge, "write_json", self.data.__setitem__))
        self.client = support_bot.SupportBot(10, 11)
        self.client._connection.user = SimpleNamespace(id=22)
        self.message = SimpleNamespace(guild=SimpleNamespace(id=10), content="!test",
                                       channel=Mock(spec=support_bot.discord.Thread, id=456, parent_id=123),
                                       author=SimpleNamespace(bot=False, id=33), webhook_id=None)

    async def test_only_handoff_once_channel_permissions_are_ready(self):
        await self.client.setup_hook()
        channel = Mock(spec=self.module.discord.TextChannel, guild=SimpleNamespace(id=10, me=object()))
        self.client.get_channel = Mock(return_value=channel)
        permissions = SimpleNamespace(**dict.fromkeys(self.module.REQUIRED, True))
        channel.permissions_for.return_value = permissions
        permissions.send_messages_in_threads = False
        self.client.refresh_access()
        self.assertFalse(self.client.active)
        self.assertFalse(self.bridge.delegated_channel(self.message))
        permissions.send_messages_in_threads = True
        self.client.refresh_access()
        self.assertTrue(self.client.active)
        self.assertTrue(self.bridge.delegated_channel(self.message))
        with patch.object(self.bridge.time, "time", return_value=1):
            self.client.refresh_access()
        self.assertGreater(self.bridge.owner()["since"], 1000)
        self.message.channel.parent_id = 999
        self.assertFalse(self.bridge.delegated_channel(self.message))
        self.client._connection.user.id = 33
        with self.assertRaises(ValueError):
            await self.client.setup_hook()

    async def test_only_the_dedicated_bot_relays_human_support_replies(self):
        with patch.object(self.bridge, "relay_reply", AsyncMock()) as relay, \
                patch.object(self.module, "read_json", return_value={"10": {"test": {}}}):
            await self.client.on_message(self.message)
            relay.assert_not_awaited()
            self.bridge.activate(22, 11)
            self.client.active = True
            await self.client.on_message(self.message)
            self.message.author.bot = True
            await self.client.on_message(self.message)
            self.message.author.bot = False
            self.message.channel.parent_id = 999
            await self.client.on_message(self.message)
            relay.assert_awaited_once_with(self.message, {"test": {}}, delivered=self.client.delivered, editing=False)

    async def test_activity_never_forwards_drafts_or_loops_back_to_discord(self):
        self.client.active = True
        self.client.is_ready = Mock(return_value=True)
        self.client.activity_socket = SimpleNamespace(closed=False, send_json=AsyncMock())
        thread = self.message.channel
        thread.guild = self.message.guild
        thread.owner_id = 11
        thread.archived = thread.locked = False
        thread.typing = AsyncMock()
        starter = SimpleNamespace(author=SimpleNamespace(id=11), content="Chat ID: `abc123`")
        parent = Mock(fetch_message=AsyncMock(return_value=starter))
        self.client.get_channel = lambda id: {123: parent, 456: thread}.get(id)
        with patch.object(self.module, "read_json", self.bridge.read_json):
            await self.client.on_typing(thread, SimpleNamespace(bot=True), None)
            starter.author.id = 42
            await self.client.on_typing(thread, self.message.author, None)
            self.client.activity_socket.send_json.assert_not_awaited()
            starter.author.id = 11
            await self.client.on_typing(thread, self.message.author, None)
            event = {"event": "typing", "conversationId": "abc123"}
            self.client.activity_socket.send_json.assert_awaited_once_with(event)
            await self.client.on_support_delivered(thread)
            self.client.activity_socket.send_json.assert_awaited_with(dict(event, event="reply"))
            await self.client.visitor_typing(event)
            thread.archived = True
            await self.client.visitor_typing(event)
            thread.archived = False
            thread.parent_id = 999
            await self.client.visitor_typing(event)
            thread.typing.assert_awaited_once()

    async def test_routes_to_original_author_and_rejects_bad_credentials(self):
        self.bridge.activate(22, 11)
        cutoff = self.bridge.owner()["since"]
        payload = {"webMessageId": "a"*36, "createdAt": cutoff-1, "revision": cutoff+20,
                   "chunks": ["[DELETE] text"], "deleted": True, "originalChunks": ["text"],
                   "threadId": "456"}
        request = SimpleNamespace(headers={}, method="PUT", json=AsyncMock(return_value=payload))
        legacy = Mock(user=SimpleNamespace(id=11))
        legacy.get_channel.return_value = self.message.channel
        with patch.object(self.bridge, "_forward", AsyncMock()) as forward, \
                patch.object(self.bridge.support_chat, "sync_message", AsyncMock(return_value=[999])) as sync:
            result = await self.bridge.relay_message(request, legacy, gateway=True)
            self.assertEqual(result.status, 401)
            request.headers["Authorization"] = "Bearer test-key"
            result = await self.bridge.relay_message(request, legacy, gateway=True)
            self.assertEqual(result.status, 200)
            forward.assert_not_awaited()
            self.assertEqual(sync.await_args.args[2], 11)
            payload["createdAt"] = cutoff
            await self.bridge.relay_message(request, legacy, gateway=True)
            forward.assert_awaited_once_with(request, payload)
            sync.assert_awaited_once()
            request.method = "POST"
            await self.bridge.relay_message(request, legacy, gateway=True)
            self.assertEqual(forward.await_count, 2)

    async def test_uncached_discord_changes_only_revise_human_support_replies(self):
        self.bridge.activate(22, 11)
        self.client.active = True
        self.client.delivered = Mock()
        thread = self.message.channel
        thread.owner_id = 11
        thread.fetch_message = AsyncMock(return_value=self.message)
        self.client.get_channel = Mock(return_value=thread)
        self.message.id = 987
        self.message.content = "changed"
        self.message.author.display_name = "Staff"
        self.message.attachments = []
        event = SimpleNamespace(guild_id=10, channel_id=456, message_id=987,
                                data={"content":"changed"}, cached_message=None)
        with patch.object(self.module, "read_json", return_value={}), \
                patch.object(self.bridge, "_post_support_reply", AsyncMock(return_value=200)) as post:
            await self.client.on_raw_message_edit(event)
            self.assertEqual(post.await_args.args[1], "PATCH")
            self.assertEqual(post.await_args.args[0]["text"], "changed")
            await self.client.on_raw_message_delete(event)
            post.assert_awaited_with({"threadId":"456","messageId":"987"}, "DELETE")
            event.cached_message = SimpleNamespace(author=SimpleNamespace(bot=True))
            await self.client.on_raw_message_delete(event)
            thread.parent_id = 444
            await self.client.on_raw_message_edit(event)
            self.assertEqual(post.await_count, 2)
            self.assertEqual(self.client.delivered.call_count, 2)

    async def test_staff_revision_key_is_limited_to_support_threads(self):
        self.bridge.activate(22, 11)
        rev = hmac.digest(b"test-key", b"bss-visitor-revisions-v1", "sha256").hex()
        staff = hmac.digest(rev.encode(), b"mbf-staff-revisions-v1", "sha256").hex()
        payload = {"conversationId": "abc123", "webMessageId": "a" * 36,
                   "createdAt": self.bridge.owner()["since"], "revision": self.bridge.owner()["since"] + 1,
                   "chunks": ["**Support · Staff**\nupdated"], "originalChunks": ["**Support · Staff**\nfirst"]}
        request = SimpleNamespace(method="PUT", headers={"Authorization": "Bearer " + rev},
                                  json=AsyncMock(return_value=payload))
        self.client.is_ready = Mock(return_value=True)
        self.client.get_channel = Mock(return_value=self.message.channel)
        with patch.object(self.bridge, "_find_support_thread", AsyncMock(return_value=456)), \
             patch.object(self.bridge.support_chat, "sync_message", AsyncMock(return_value=[900])) as sync:
            async def status():
                return (await self.bridge.relay_message(request, self.client)).status
            self.assertEqual(await status(), 400)
            request.headers["Authorization"] = "Bearer " + staff
            self.assertEqual(await status(), 200)
            payload["threadId"] = "123"
            self.assertEqual(await status(), 400)
            del payload["threadId"]
            del payload["originalChunks"]
            payload["chunks"] = ["[EDIT] **Support · Staff**\ncorrection"]
            self.assertEqual(await status(), 200)
            request.method = "POST"
            self.assertEqual(await status(), 401)
            self.assertEqual(sync.await_count, 2)
