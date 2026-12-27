"""Exercise the same HTTP handlers used by the APK. Never contact Discord."""
import asyncio
import tempfile
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

import discord
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from SmokeBot import discord_logs as logs
from SmokeBot.script_extensions import ScriptExtensions


class LogRequests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(logs, "DB", Path(folder) / "requests.db"))
        self.channel = Mock(spec=discord.TextChannel, guild=NS(id=10,name="SmokeServer"),
                            id=45, send=AsyncMock())
        self.channel.name = "help"
        self.bot = NS(is_ready=lambda: True, get_channel=Mock(return_value=self.channel))
        self.token = "a"*32
        self.path = "/api/discord-logs/" + self.token
        self.body = {"code":"5test","attempt":"11111111-1111-1111-1111-111111111111"}
        self.url = logs.PREFIX + self.token
        logs.bind(self.url, self.channel, support=False, source=89)
        app = web.Application()
        ScriptExtensions("mbf").register_routes(app, self.bot)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_review_then_send_to_bound_channel_only(self):
        info = await (await self.client.get(self.path)).json()
        self.assertEqual(info, {"destination":"SmokeServer / #help","state":"open"})
        self.channel.send.assert_not_awaited()
        result = await self.client.post(self.path,json=self.body)
        self.assertEqual(result.status,204)
        self.bot.get_channel.assert_called_once_with(45)
        self.channel.send.assert_awaited_once()
        call = self.channel.send.await_args
        self.assertEqual(call.args[0],"MBF Tools diagnostic · https://logs.mbf.tools/5test")
        self.assertEqual(call.kwargs["reference"].message_id,89)
        self.assertTrue(call.kwargs["suppress_embeds"])
        self.assertEqual(call.kwargs["allowed_mentions"].to_dict()["parse"],[])
        info = await (await self.client.get(self.path)).json()
        self.assertEqual(info, {"destination":"SmokeServer / #help","state":"sent"})
        retry = await self.client.post(self.path,json=self.body)
        self.assertEqual(retry.status,204)
        other = await self.client.post(self.path,json={**self.body,"attempt":self.body["attempt"].replace("1","2")})
        self.assertEqual(other.status,409)
        self.channel.send.assert_awaited_once()

    async def test_wrong_request_or_target_never_posts(self):
        other = self.path[:-1]+"b"
        self.assertEqual(await (await self.client.get(other)).json(),{"state":"manual"})
        self.assertEqual((await self.client.post(other,json=self.body)).status,404)
        for changes in [{"channel":987}, {"code":"https://site.test"}, {"code":"123456"},
                        {"code":"@here"}, {"attempt":None}, {"code":"A"*300}]:
            self.assertEqual((await self.client.post(self.path,json={**self.body,**changes})).status,400)
        self.channel.guild.id = 999
        self.assertEqual((await self.client.post(self.path,json=self.body)).status,403)
        self.channel.send.assert_not_awaited()

    async def test_concurrent_acceptance_and_uncertain_send(self):
        started = asyncio.Event()
        resume = asyncio.Event()
        async def pause(*args, **kwargs):
            started.set()
            await resume.wait()
            raise TimeoutError()
        self.channel.send.side_effect = pause
        first = asyncio.create_task(self.client.post(self.path,json=self.body))
        await asyncio.wait_for(started.wait(),2)
        self.assertEqual((await self.client.post(self.path,json=self.body)).status,409)
        resume.set()
        self.assertEqual((await first).status,502)
        self.assertEqual((await self.client.post(self.path,json=self.body)).status,409)
        self.channel.send.assert_awaited_once()

    async def test_private_thread_hides_player_name(self):
        thread = Mock(spec=discord.Thread,id=87,guild=self.channel.guild,send=AsyncMock())
        thread.name = "Chat with guest"
        logs.bind(logs.PREFIX+"b"*32,thread,support=True)
        self.bot.get_channel.return_value=thread
        path = self.path.replace(self.token, "b"*32)
        info = await (await self.client.get(path)).json()
        self.assertEqual(info["destination"],"SmokeServer / support thread 87")
        self.assertEqual((await self.client.post(path,json=self.body)).status,204)
        thread.send.assert_awaited_once()
        self.assertIsNone(thread.send.await_args.kwargs["reference"])

    async def test_result_is_bound_to_one_action_channel_and_attempt(self):
        path = self.path.replace(self.token, "c"*32)
        logs.bind(logs.PREFIX+"c"*32, self.channel, support=False, action="song-list", source=89)
        info = await (await self.client.get(path)).json()
        self.assertEqual(info["action"], "song-list")
        body = {"attempt": self.body["attempt"], "result": "Songs\n@everyone"}
        for invalid in (self.body, {**body, "channel": 1}, {**body, "result": "x"*12001}):
            self.assertEqual((await self.client.post(path, json=invalid)).status, 400)
        self.channel.send.assert_not_awaited()
        for _ in range(2):
            self.assertEqual((await self.client.post(path, json=body)).status, 204)
        self.channel.send.assert_awaited_once()
        call = self.channel.send.await_args
        self.assertNotIn("@everyone", call.args[0])
        self.assertEqual(call.kwargs["file"].fp.read(), body["result"].encode())
        self.assertEqual(call.kwargs["reference"].message_id, 89)
        self.assertNotIn(body["result"].encode(), logs.DB.read_bytes())
        with patch("SmokeBot.discord_logs.time.time", return_value=9999999999):
            self.assertEqual((await self.client.get(path)).status, 410)
