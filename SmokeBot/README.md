# SmokeBot maintenance

Ticket categories are stored in a version 2 document with a preserved legacy default template and separate guild maps. Existing shared categories are copied when each guild is first accessed. A guild's edits then affect only that guild. Back up the SQLite database before rollout. Existing ticket menus resolve selections against the interacting guild's current configuration; staff should re-post menus after category changes. Empty configurations cannot post a menu, and category creation enforces Discord's option limits.

New timestamps use aware UTC. Previously stored naive ISO timestamps are interpreted as UTC when read, matching the old writer's UTC convention. Existing records are not destructively rewritten.

Persistent reaction roles use raw gateway events and fetch missing members. Reaction scripts fetch message context only when configured. Deleted ticket threads are reconciled only after Discord returns NotFound; permission and transient failures keep the ticket open and block duplicate creation.

See [isolated tests](../tests/README.md) for the dependency and build commands.

## Release checklist

- [ ] Pin the bot modules and script manager assets to the same reviewed revision. Keep automatic updates disabled during the rollout. Pause edits until both components are updated. The editor now sends the previous script name to the API so it can rename a trigger in one write.
- [ ] Verify `TRUSTED_SCRIPT_USER_ID` and `ALLOWED_SCRIPT_GUILDS` in `main.py`. They are source constants. The OAuth operator needs Manage Server or Administrator. Leave `SCRIPT_MANAGER_API_KEY` unset unless a host operator needs it. Rotate any key previously shared with guild managers. Approved Python has full host access.
- [ ] Set an explicit `SCRIPT_MANAGER_ORIGIN` and `SCRIPT_MANAGER_SITE_ORIGIN` for the editor. Verify the HTTPS `SCRIPT_MANAGER_PUBLIC_BASE`, Discord client ID and secret, and registered redirect ending in `/api/script-auth/callback`. Check the secure cookie through a browser on an authorized test installation.
- [ ] Stop writes. Save the previous code, configuration and a consistent SQLite backup using SQLite's backup API. Verify the backup opens and passes `PRAGMA integrity_check`. Preserve any legacy JSON inputs. Confirm one process owns the database and verify the PID before using the updater.
- [ ] Check each guild's categories and open tickets after migration. Repost outdated menus. Check archived ticket access, reaction roles and command permissions in a test guild. Verify gateway readiness separately from process liveness.
- [ ] Review scripts individually before saving them again. The first load copies legacy `script_triggers.json` into the SQLite key `script_triggers_v2.json` without approval fields. Subsequent saves use only the new key. Confirm unreviewed scripts stay inactive and review channel IDs against the intended guild.

## Rollback

The updater restores code files only. If a restore fails, keep the bot stopped and recover the remaining files from the backup directory printed by the updater. For a downgrade, preserve a snapshot of post-release writes for reconciliation. Restore the matching code, configuration and pre-release database together while stopped. Old code expects flat ticket categories and can run legacy scripts without the new approval checks. Disable or review those scripts before restarting. Verify database integrity, ticket counts and permissions before resuming writes.
