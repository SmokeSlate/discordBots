# Update and concurrency behavior

The shell updater downloads all required modules into a temporary directory and validates Python syntax before stopping the tracked PID or replacing files. It keeps backups and restores them on replacement or startup failure. It no longer stops unrelated processes through a broad `pkill` pattern. The startup check only verifies one second of process liveness; it does not prove a successful Discord connection. Prefer a commit-pinned `SMOKEBOT_UPDATE_BASE` for coordinated releases. `SMOKEBOT_BOT_DIR` can select an alternate installation directory.

If startup is interrupted, the updater stops the new process before restoring files. If that process does not stop, the updater keeps the backups and refuses to start a second bot. Confirm which process is running before recovering the files manually.

Automatic Git checks distinguish equal, ahead, behind and diverged history. They only fast-forward a behind branch and restart after HEAD actually changes. Ahead/diverged installations require operator review rather than a restart loop.

Giveaway completion and pin storage updates are serialized within one bot process. Reconnects reuse outstanding giveaway timers. An ended giveaway persists its winner selection before announcement, so another task cannot redraw or announce it again. This does not promise exactly-once network delivery across crashes or Discord failures. Run only one bot process per database.

Auto replies reserve pending cooldown buckets before sending. Failed delivery releases the reservation; successful delivery starts the cooldown. Primary-role buckets use the member's highest role rather than the shared default role. Invalid option edits leave the previous configuration intact, and duration strings must match the complete supported grammar.

See the [release and rollback checklist](README.md) and [isolated tests](../tests/README.md). The Git history tests use a disposable local remote. The shell tests mock downloads and process launches.
