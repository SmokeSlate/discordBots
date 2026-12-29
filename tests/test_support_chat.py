from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from SmokeBot.support_chat import deliver_reply, is_support_reply, reply_payload, sync_message, validate_sync


class SupportReplyTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.msg = SimpleNamespace(
            id=44, channel=SimpleNamespace(id=77, parent_id=88), guild=True, webhook_id=None,
            author=SimpleNamespace(id=5, nick="Server Nick", display_name="Profile", bot=False),
            attachments=[SimpleNamespace(url="https://example.test/photo")],
        )

    def test_only_human_support_thread_messages(self):
        self.assertTrue(is_support_reply(self.msg, 88))
        self.assertFalse(is_support_reply(self.msg, 77))
        self.assertFalse(is_support_reply(self.msg, None))
        self.msg.author.bot = True
        self.assertFalse(is_support_reply(self.msg, 88))
        self.msg.author.bot = False
        self.msg.webhook_id = 3
        self.assertFalse(is_support_reply(self.msg, 88))

    def test_thread_id_nickname_and_attachments(self):
        self.assertEqual(reply_payload(self.msg, "Try this\nNext"), {
            "threadId": "77", "messageId": "44", "senderId": "5", "senderName": "Server Nick",
            "text": "Try this\nNext\nhttps://example.test/photo",
        })
        self.msg.author.nick = None
        self.assertEqual(reply_payload(self.msg, "")["senderName"], "Profile")
        self.assertEqual(reply_payload(self.msg, "")["text"], "https://example.test/photo")

    async def test_retries_same_id_only_on_transient_failure(self):
        post = AsyncMock(side_effect=[503, 200, 404])
        body = reply_payload(self.msg, "Rendered snippet")
        with patch("SmokeBot.support_chat.asyncio.sleep", new_callable=AsyncMock):
            self.assertEqual(await deliver_reply(body, post), 200)
            self.assertEqual(await deliver_reply(body, post), 404)
        self.assertEqual(post.await_count, 3)
        self.assertEqual(post.await_args_list[0], post.await_args_list[1])
        self.assertEqual(await deliver_reply({**body, "text": "🎵" * 4001}, post), 400)
        self.assertEqual(post.await_count, 3)


class SupportChatTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = {}
        self.posts = {}
        self.thread = SimpleNamespace(id=123, send=AsyncMock(side_effect=self.send),
                                      get_partial_message=self.posts.__getitem__)
        self.payload = dict(webMessageId="d994f7db-57c6-47df-b36f-2b05a9096c3b",
                            createdAt=100000, revision=100000, chunks=["original"])

    def send(self, content, allowed_mentions):
        self.assertEqual(allowed_mentions, "none")
        message_id = len(self.posts) + 1
        msg = SimpleNamespace(id=message_id, edit=AsyncMock(), delete=AsyncMock())
        self.posts[message_id] = msg
        return msg

    async def sync(self, **updates):
        payload = {**self.payload, **updates}
        validate_sync(payload)
        return await sync_message(self.thread, payload, 42, "none",
                                  lambda key, default: deepcopy(self.db.get(key, default())),
                                  lambda key, value: self.db.update({key: deepcopy(value)}), KeyError)

    async def test_reuses_ids_after_edit_and_preserves_marked_message(self):
        self.assertEqual(await self.sync(), [1])
        self.assertEqual(await self.sync(revision=100001, chunks=["revised", "more"]), [1, 2])
        self.posts[1].edit.assert_awaited_once_with(content="revised", allowed_mentions="none")
        self.assertEqual(await self.sync(revision=100002, chunks=["shorter"]), [1])
        self.posts[2].delete.assert_awaited_once()
        for _ in range(2):
            await self.sync(revision=100003, deleted=True, chunks=["[DELETE] shorter"])
        await self.sync(revision=100001, chunks=["stale"])
        self.posts[1].edit.assert_awaited_with(content="[DELETE] shorter", allowed_mentions="none")
        self.assertEqual(self.posts[1].edit.await_count, 3)
        self.posts[1].delete.assert_not_awaited()
        self.assertEqual(self.thread.send.await_count, 2)

    async def test_legacy_post_must_belong_to_this_bot(self):
        async def history(**kwargs):
            for author in [123, 42]:
                yield SimpleNamespace(id=author, author=SimpleNamespace(id=author),
                                      created_at=datetime.fromtimestamp(100, tz=timezone.utc),
                                      content="original")

        self.thread.history = history
        self.posts[42] = SimpleNamespace(edit=AsyncMock())
        self.assertEqual(await self.sync(originalChunks=["original"], chunks=["updated"]), [42])
        self.posts[42].edit.assert_awaited_once_with(content="updated", allowed_mentions="none")
        self.thread.send.assert_not_awaited()

    async def test_bad_payloads_never_reach_discord(self):
        for fields in ({"chunks": []}, {"chunks": ["x" * 2001]}, {"webMessageId": "../foo"}):
            with self.assertRaises(ValueError):
                await self.sync(**fields)
        self.thread.send.assert_not_awaited()
