# SmokeBot Script Trigger AI Reference

This document is for AIs that need to generate valid SmokeBot script triggers for `SmokeBot/main.py`.

## Goal

Generate Python code that runs inside SmokeBot's hosted script trigger runtime, plus the trigger metadata needed to save it.

Source of truth:

- Trigger defaults and validation live in `ensure_script_trigger_defaults()`.
- Trigger execution lives in `run_script_trigger()`.
- The built-in `/script docs` command lists the main helper functions.

## Trigger Object Shape

Each saved trigger is a dictionary with these fields:

```json
{
  "event": "message",
  "pattern": "!hello",
  "match_type": "exact",
  "channel_ids": [123456789012345678],
  "code": "async def main():\n    await reply('hi')\n\n__script_async_entry__ = main()",
  "enabled": true
}
```

Field rules:

- `event`: one of `message`, `message_all`, `reply`, `reaction_add`, `reaction_remove`, `member_join`, `member_leave`
- `pattern`: used for `message`, `reply`, `reaction_add`, and `reaction_remove`
- `match_type`: one of `contains`, `exact`, `regex`
- `channel_ids`: list of integer channel IDs; leave empty for all channels
- `code`: Python source code executed by the bot
- `enabled`: boolean

Defaults if omitted:

- `event = "message"`
- `pattern = ""`
- `match_type = "contains"`
- `channel_ids = []`
- `code = ""`
- `enabled = true`

## What An AI Should Output

When generating a script body:

- Prefer an `async def main(): ...` entrypoint.
- End with `__script_async_entry__ = main()`.
- `await` helper calls when order matters.
- Use SmokeBot helpers instead of direct Discord API access.
- Do not use imports unless you know the trusted-user override applies.
- Do not assume full Python builtins are available.

Recommended code template:

```python
async def main():
    await reply("Hello from SmokeBot.")


__script_async_entry__ = main()
```

## Event Semantics

### `message`

- Runs only when the message text matches `pattern` according to `match_type`.

### `message_all`

- Runs for every non-self message in an allowed guild.
- `pattern` is ignored.

### `reply`

- Runs only if the new message is a reply and the new message text matches `pattern`.
- `referenced_message` is populated when the replied-to message can be resolved.

### `reaction_add` and `reaction_remove`

- Pattern matching is applied to `str(reaction.emoji)`.

### `member_join` and `member_leave`

- Member lifecycle events.
- `pattern` is not used.
- `member` and `user` are the main actor objects.

## Context Variables

These names are injected into the script runtime:

- `message`: the trigger message when applicable
- `referenced_message`: the replied-to message for `reply` events when available
- `author`: the message author, or the event user when applicable
- `channel`: the source channel when applicable
- `guild`: the guild object
- `content`: the trigger message content, or `""` for non-message events
- `reaction`: the reaction object for reaction events
- `user`: the event user for reaction/member events
- `member`: the member for join/leave events
- `event`: the current event name string
- `match`: the regex/search match object for matched events, else `None`
- `random`, `re`, `asyncio`: utility modules

## Helper API

All helpers below return an `asyncio.Task` because the runtime wraps them with `asyncio.create_task(...)`. In normal generated scripts, `await` them.

### Message helpers

- `send(content, channel_id=None)`: send a message
- `reply(content)`: reply to the trigger message
- `react(emoji)`: add a reaction to the trigger message
- `remove_reaction(emoji, user_id=None)`: remove a reaction
- `send_embed(title=None, description=None, color=None, channel_id=None, fields=None, footer=None)`: send an embed
- `dm(user_id, content)`: send a DM
- `edit_message(message_id, content=None)`: edit a message in the source channel
- `delete_message(message_id=None)`: delete a message; defaults to the trigger message
- `pin_message(message_id=None)`: pin a message; defaults to the trigger message
- `unpin_message(message_id=None)`: unpin a message; defaults to the trigger message
- `search_messages(query=None, limit=50, from_user_id=None, include_bots=True, attachments_only=False)`: search recent source-channel history
- `http_request(url, method='GET', headers=None, body=None, json_body=None, timeout=15)`: make an HTTP request

### Thread helpers

- `send_in_thread(content, thread_name=None)`: send in a thread for the trigger message
- `send_to_thread(thread_id, content)`: send to an existing thread by ID
- `find_thread_by_name(thread_name)`: return a matching thread if found
- `create_thread(name, message_id=None, archive_minutes=60)`: create a public thread on a message
- `lock_thread(reason='')`: lock the current thread
- `unlock_thread(reason='')`: unlock the current thread
- `archive_thread(reason='')`: archive the current thread
- `add_user_to_thread(user_id)`: add a user to the current thread
- `remove_user_from_thread(user_id)`: remove a user from the current thread
- `rename_thread(new_name)`: rename the current thread

### Channel and member helpers

- `get_channel_info()`: return a dict with channel metadata
- `fetch_member_info(user_id)`: return a dict with member metadata, or `None`
- `set_channel_topic(topic)`: set the current text channel topic
- `resolve_snippet(text)`: resolve snippet content through the bot's snippet system

### Optional message helpers

Run `/script docs` to see which helpers the operator enabled. Any trigger named by the guild can call these helpers on a human `message` event. Bots, webhooks and other event types do not receive them.

To add a helper, install a trusted Python module in `SmokeBot/script_extensions/`. For example, save this as `greeter.py` and set `SMOKEBOT_SCRIPT_EXTENSIONS=greeter` before startup.

```python
async def greet(message, greeting):
    return f"{greeting}, {message.author.display_name}!"

message_helpers = {"greet": greet}
```

A script can now use `await reply(await greet("Hi"))` inside its async entry point. SmokeBot supplies the current Discord message. Keep helper names unique and avoid built-ins and existing globals. To enable multiple modules, separate their names with commas.

Modules run with the bot's privileges. Only install code the host operator trusts. A module can define any of these hooks.

- `register_routes(app, bot)` adds aiohttp routes at startup. Authenticate each callback and validate its input.
- `skip_message(message)` returns true to skip all handling, for example when another client owns a channel.
- `async before_snippets(message, snippets)` runs after trigger dispatch. Return true to consume the message before ordinary snippets run.

With no modules enabled, SmokeBot registers no extension routes or helpers. The script editor cannot select modules. Validate permissions inside each privileged helper, even if the calling script checks them too.

### Moderation helpers

- `kick_member(member_id, reason='No reason provided')`
- `ban_member(user_id, reason='No reason provided', delete_message_seconds=0)`
- `unban_user(user_id, reason='No reason provided')`
- `timeout_member(member_id, minutes, reason='No reason provided')`
- `set_slowmode(seconds, reason='No reason provided')`
- `add_role(member_id, role_id, reason='No reason provided')`
- `remove_role(member_id, role_id, reason='No reason provided')`
- `clear_messages(amount, from_user_id=None, contains=None, starts_after=None, ends_before=None, include_bots=True, only_bots=False, attachments_only=False, role_id=None, scan_limit=None)`

## Builtin Constraints

For normal script authors, the runtime only exposes a restricted builtin set. Safe assumptions:

- Basic types and functions like `str`, `int`, `len`, `range`, `min`, `max`, `sum`, `sorted`, `list`, `dict`, `set`, `tuple`, `print`, `enumerate`, `zip`, `map`, `filter`, `abs`, `round`, `any`, `all`
- Common exceptions like `Exception`, `ValueError`, `TypeError`, `KeyError`, `AttributeError`, `IndexError`, `RuntimeError`

Do not assume these are available for non-trusted scripts:

- Arbitrary imports
- File I/O helpers like `open`
- Direct access to `bot`, `discord`, `os`, `datetime`, `timedelta`

## Trusted User Override

One trusted user ID gets a wider runtime:

- Full Python builtins
- Extra globals: `bot`, `discord`, `os`, `datetime`, `timedelta`

Unless explicitly told the script runs as that trusted user, generate for the restricted runtime.

## AI Generation Rules

Use these rules when producing scripts:

- Prefer helper calls over raw object methods.
- Guard against missing context on non-message events.
- Use integer Discord IDs, not mentions, inside code.
- Keep scripts self-contained.
- Handle failures with simple `if result is None` checks.
- For regex triggers, use `match.group(...)` only after verifying `match` exists.
- For `message_all`, avoid loops or replies that can create spam.

## Minimal Examples

### Reply trigger

Trigger metadata:

- `event: message`
- `pattern: !ping`
- `match_type: exact`

Code:

```python
async def main():
    await reply("pong")


__script_async_entry__ = main()
```

### Welcome on member join

Trigger metadata:

- `event: member_join`

Code:

```python
async def main():
    if member is None:
        return
    await send(f"Welcome {member.mention}!")


__script_async_entry__ = main()
```

### MBF Tools support commands

Use the dedicated MBF Tools bot for player requests. It registers slash commands in the support server. No message script is needed.

| Command | What staff can request |
| --- | --- |
| `/diagnostic`, `/screenshot`, `/recording` | A diagnostic log, screenshot or 15-second recording |
| `/app-version` | A private version check. Supply a five-character log code outside linked web chats. |
| `/songs` | List songs, read map info, add a BeatSaver map by ID or remove a folder |
| `/playlists` | List playlists, read tracks, add a BeatSaver playlist by ID or remove a file |
| `/config` | List configs, read settings or edit an existing switch or small integer |
| `/versions`, `/switch-version`, `/unmod` | Check or change the Beat Saber installation |

Staff need Manage Messages for every command outside linked web chats and for all game and library requests. The bot also accepts `/library` and `!logcode` for compatibility. A shared channel exposes the request link and any posted response to everyone who can read it. Use an invited private ticket for sensitive issues.

Set the following environment variables on both processes. Use numeric IDs separated by commas. Empty lists disable Discord-only requests.

- `SUPPORT_GUILD_ID` selects one server.
- `SUPPORT_CHAT_CHANNEL_ID` points to the private web chat parent. Only verified player threads relay messages to the website.
- `SUPPORT_COMMAND_CHANNEL_IDS` lists help channels. Public threads and the text chat of a voice channel are supported.
- `SUPPORT_TICKET_CHANNEL_IDS` lists ticket parents. Invite MBF Tools to the individual private thread. Requests in the parent are blocked.

Grant MBF Tools View Channel, Read Message History, Attach Files and the relevant Send Messages or Send Messages in Threads permissions. The bot needs no voice access or Manage Threads. Keep the existing web bridge permissions.

Upgrade the gateway first. Keep `SMOKEBOT_SCRIPT_EXTENSIONS=mbf` on SmokeBot and share the private directory for `discord_logs.sqlite3` with MBF Tools. The gateway sends new submissions to the dedicated client's loopback endpoint. Old links retain their original sender. Do not expose that endpoint publicly. Pending deliveries stay claimed after timeouts. SQLite stores the routing information and delivery state without the player's response text.

The extension skips the saved `!logcode` trigger across the support server once the channel lists and dedicated owner are configured. Other servers can keep their scripts. On legacy installations, the optional helpers `await diagnostic_request()` and `await mbf_request("config-read", "Demo.json")` still work with the support guild configured. Never paste file contents or credentials into a request.

The sample service expects SUPPORT_BOT_ID, SUPPORT_GUILD_ID, SUPPORT_CHAT_CHANNEL_ID and LEGACY_BOT_ID in /etc/mbf-support/ids. Set its user and working directory to match the bot installation. Keep local IDs and credentials out of Git.

### Beat Saber installation requests

- `/versions` asks for the installed build and available versions.
- `/switch-version version:1.40.8` requests a supported version. Use a full build like `1.40.8_7379` to resolve ambiguity.
- `/unmod` asks the player to return to the official game.

The player must confirm removal and reinstall the official game from the Meta Store. Setup for a different modded build requires another confirmation and a supported installation path. The player can check the same link again after reinstalling and choose when to send one reviewed status update.
