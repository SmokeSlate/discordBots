"""Optional MBF helpers for guild scripts and the support chat gateway."""
import os

import discord

if __package__ == "script_extensions":  # python main.py
    import support_bridge as bridge
    import support_commands as commands
else:
    from .. import support_bridge as bridge
    from .. import support_commands as commands


def register_routes(app, bot):
    async def relay(request):
        return await bridge.relay_message(request, bot, gateway=True)

    app.router.add_post("/api/support-chat/messages", relay)
    app.router.add_put("/api/support-chat/messages", relay)
    commands.discord_logs.register(app, bot)


skip_message = bridge.delegated_channel


async def before_snippets(message, snippets):
    if isinstance(message.channel, discord.Thread) and bridge.is_support_reply(message, bridge.channel_id()):
        return await bridge.relay_reply(message, snippets)
    return False


async def mbf_request(message, action="diagnostic", args=None):
    if not message.guild or str(message.guild.id) != os.getenv("SUPPORT_GUILD_ID"):
        raise ValueError("Requests are disabled in this server")
    if action == "diagnostic" and args is None:
        return await commands.request_text(action, message.channel, support=False, source=message.id, dedicated=False)
    if not message.channel.permissions_for(message.author).manage_messages:
        raise ValueError("Requires Manage Messages")
    if not hasattr(commands, "library_request"):
        raise ValueError("This support service only accepts diagnostics")
    step = commands.message_step(action, args)
    return await commands.library_request(step, message.channel, support=False, source=message.id, dedicated=False)


# Previously saved diagnostic scripts call diagnostic_request() with no arguments.
message_helpers = {"mbf_request": mbf_request, "diagnostic_request": mbf_request}
