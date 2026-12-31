import os
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

with patch.dict(os.environ, SMOKEBOT_DB_PATH=":memory:"):
    from SmokeBot import main as bot


class ListTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.guild = NS(id=next(iter(bot.ALLOWED_SCRIPT_GUILDS)))
        self.gid = str(self.guild.id)
        self.response = NS(send_message=AsyncMock(), edit_message=AsyncMock())
        self.interaction = NS(guild=self.guild, response=self.response, channel=NS(id=2))

    async def pages(self, command):
        await command.callback(self.interaction)
        self.response.send_message.assert_awaited_once()
        message = self.response.send_message.call_args.kwargs
        self.assertTrue(message["ephemeral"])
        first = message["embed"]
        pages = []
        for _ in range(100):
            embed = message["embed"]
            self.assertLessEqual(len(embed), 6000)
            self.assertLessEqual(len(embed.fields), 25)
            self.assertLessEqual(len(embed.description or ""), 4096)
            for field in embed.fields:
                self.assertTrue(0 < len(field.name) <= 256)
                self.assertTrue(0 < len(field.value) <= 1024)
            pages.append(embed)
            view = message.get("view")
            if not view:
                return pages
            previous, following = view.children
            self.assertEqual(previous.disabled, len(pages) == 1)
            if following.disabled:
                break
            await following.callback(self.interaction)
            message = self.response.edit_message.call_args.kwargs
        else:
            self.fail("Pagination never ended")
        for _ in pages[1:]:
            await previous.callback(self.interaction)
        self.assertEqual(self.response.edit_message.call_args.kwargs["embed"], first)
        self.assertTrue(previous.disabled)
        return pages

    async def test_snippets(self):
        for count in (25, 26, 51):
            self.response.send_message.reset_mock()
            items = {str(i): {"content": "x", "dynamic": i % 2} for i in range(count)}
            with patch.object(bot, "snippets", {self.gid: items}):
                pages = await self.pages(bot.list_snippets)
            self.assertEqual(len(pages), (count + 24) // 25)
            self.assertEqual([f.name.split()[0] for p in pages for f in p.fields],
                             ["!" + key for key in items])

    async def test_empty_snippets(self):
        with patch.object(bot, "snippets", {}):
            await bot.list_snippets.callback(self.interaction)
        self.response.send_message.assert_awaited_once_with("No snippets found.", ephemeral=True)

    async def test_categories(self):
        with patch.object(bot, "ticket_categories", {str(i): {} for i in range(26)}):
            pages = await self.pages(bot.list_ticket_categories)
        self.assertEqual(sum(len(p.fields) for p in pages), 26)

    async def test_auto_reply_total_length(self):
        items = {str(i): {"pattern": "x" * 890} for i in range(10)}
        with patch.object(bot, "auto_replies", {self.gid: items}):
            pages = await self.pages(bot.list_autoreplies)
        self.assertEqual(sum(len(p.fields) for p in pages), 10)

    async def test_script_field_lengths(self):
        items = {"x" * 300: {"event": "message", "pattern": "x" * 1200}}
        with patch.object(bot, "script_triggers", {self.gid: items}):
            await self.pages(bot.list_script_triggers)

    async def test_pins(self):
        pins = {str(i): {"channel_id": "2"} for i in range(300)}
        with patch.object(bot, "load_pinned_messages", return_value=pins):
            pages = await self.pages(bot.list_pins)
        self.assertEqual(sum(len(p.description.splitlines()) for p in pages), 300)

    async def test_ticket_stats(self):
        tickets = {str(i): {"status": "open", "category": "cat" + str(i)} for i in range(200)}
        with patch.object(bot, "ticket_data", {self.gid: tickets}), \
             patch.object(bot, "has_mod_permissions_or_override", return_value=True):
            pages = await self.pages(bot.ticket_stats)
        self.assertIn("cat199: 1", pages[-1].fields[-1].value)

    async def test_open_tickets_beyond_first_ten(self):
        self.guild.get_thread = lambda tid: NS(mention=f"<#{tid}>")
        tickets = {str(i): {"status": "open", "user_id": "1", "category": "help",
                            "created_at": "2026-01-01T00:00:00"} for i in range(120)}
        with patch.object(bot, "ticket_data", {self.gid: tickets}), \
             patch.object(bot, "has_mod_permissions_or_override", return_value=True):
            pages = await self.pages(bot.list_tickets)
        self.assertEqual(sum(p.description.count("<#") for p in pages), 120)
