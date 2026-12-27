"""Relay support replies and keep Discord posts in sync with web message edits."""
import asyncio
import re
import time
from datetime import datetime, timezone
from weakref import WeakValueDictionary

_locks = WeakValueDictionary()


def is_support_reply(message, parent_id):
    return bool(parent_id and message.guild and not message.author.bot
                and not message.webhook_id and getattr(message.channel, "parent_id", None) == parent_id)


def reply_payload(message, content):
    author = message.author
    parts = [content.strip()] + [str(a.url) for a in message.attachments if a.url]
    return {
        "threadId": str(message.channel.id),
        "messageId": str(message.id),
        "senderId": str(author.id),
        "senderName": getattr(author, "nick", None) or author.display_name,
        "text": "\n".join(filter(None, parts)),
    }


async def deliver_reply(payload, post, *, deleting=False):
    # The Worker deduplicates by Discord message ID. Serialize rapid replies
    # because the chat store appends via a read followed by a write.
    if not deleting and (not payload["text"] or len(payload["text"].encode("utf-16-le")) > 16000):
        return 400
    lock = _locks.setdefault(("reply", payload["threadId"]), asyncio.Lock())
    async with lock:
        for attempt in range(3):
            status = await post(payload)
            if (status < 500 and status != 409) or attempt == 2:
                return status
            await asyncio.sleep(0.5 * (2 ** attempt))


def validate_sync(payload):
    if not re.fullmatch(r"[0-9a-f-]{36}", str(payload.get("webMessageId", ""))):
        raise ValueError("Invalid webMessageId")
    for field in ("createdAt", "revision"):
        if not isinstance(payload.get(field), int) or not 0 < payload[field] < 10**13:
            raise ValueError("Invalid " + field)
    for field in ("chunks", "originalChunks"):
        chunks = payload.get(field)
        if field == "originalChunks" and chunks is None:
            continue
        if not isinstance(chunks, list) or not 1 <= len(chunks) <= 8:
            raise ValueError("Invalid " + field)
        if any(not isinstance(s, str) or not s.strip() or len(s) > 2000 for s in chunks):
            raise ValueError("Invalid Discord message")


async def _legacy_ids(thread, bot_id, created_at, original):
    """Only adopt a unique matching sequence sent by this bot near the original timestamp."""
    when = datetime.fromtimestamp(created_at / 1000, tz=timezone.utc)
    posts = [post async for post in thread.history(limit=100, around=when, oldest_first=True)
             if post.author.id == bot_id and abs((post.created_at - when).total_seconds()) <= 120]
    matches = []
    for index in range(len(posts) - len(original) + 1):
        group = posts[index:index + len(original)]
        if [post.content for post in group] == original:
            matches.append([post.id for post in group])
    if not matches and time.time() * 1000 - created_at < 15000:
        # The initial POST can still be in flight when a visitor edits immediately.
        raise LookupError("Original message is not visible yet")
    return matches[0] if len(matches) == 1 else []


async def sync_message(thread, payload, bot_id, mentions, read, write, not_found):
    key = f"support-chat-{thread.id}-{payload['webMessageId']}"
    async with _locks.setdefault(key, asyncio.Lock()):
        state = read(key, dict)
        revision = payload["revision"]
        deleted = payload.get("deleted") is True
        # A delayed create or edit must never restore a deleted message.
        if state.get("deleted") and not deleted:
            return state["ids"]
        if (revision < state.get("revision", 0) and not deleted) or (
            revision == state.get("revision") and state.get("complete")
            and deleted == state.get("deleted")
        ):
            return state["ids"]

        ids = state.get("ids", [])
        if not state and payload.get("originalChunks"):
            ids = await _legacy_ids(thread, bot_id, payload["createdAt"], payload["originalChunks"])
        state = {"revision": revision, "deleted": deleted, "ids": ids, "complete": False}
        write(key, state)
        for i, content in enumerate(payload["chunks"]):
            if i < len(ids):
                try:
                    await thread.get_partial_message(ids[i]).edit(content=content, allowed_mentions=mentions)
                    continue
                except not_found:
                    pass
            sent = await thread.send(content, allowed_mentions=mentions)
            ids[i:i + 1] = [sent.id]
            write(key, state)

        # Shortening an edited message may leave obsolete continuation posts.
        while len(ids) > len(payload["chunks"]):
            try:
                await thread.get_partial_message(ids[-1]).delete()
            except not_found:
                pass
            ids.pop()
            write(key, state)
        state["complete"] = True
        write(key, state)
        return ids
