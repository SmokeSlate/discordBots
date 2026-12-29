# SmokeBot message trigger, regex (?i)^!logcode(?:\s+.+)?\s*$
# Support threads are handled separately by SupportBot.
async def main():
    if message.webhook_id or author.bot:
        return
    parts = content.strip().split(maxsplit=2)
    action = parts[1].lower() if len(parts) > 1 else "diagnostic"
    args = parts[2] if len(parts) > 2 else None
    if action != "diagnostic" and not channel.permissions_for(author).manage_messages:
        await reply("You need Manage Messages to request files or changes.")
        return
    try:
        text = await mbf_request(action, args)
    except NameError:
        text = "The MBF script extension is disabled."
    except Exception:
        text = "I couldn't create the request. Check the action and arguments, then try again."
    await reply(text)


__script_async_entry__ = main()
