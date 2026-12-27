# SmokeBot message trigger, regex (?i)^!logcode(?:\s+.+)?\s*$
# Support threads are handled separately by SupportBot.
async def main():
    if message.webhook_id:
        return
    try:
        text = await diagnostic_request()
    except Exception:
        text = "I couldn't create the Discord request. Check the request syntax and Manage Messages permission, then try again."
    await reply(text)


__script_async_entry__ = main()
