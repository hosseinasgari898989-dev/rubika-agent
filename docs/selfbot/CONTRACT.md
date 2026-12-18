# SelfBot contract (design only, no code yet)

Status: draft. The owner approved the outline on 2026-12-18 in the builder conversation (owner report, not recorded elsewhere). If this file disagrees with live main or CENTER/CURRENT.md, live main wins.

## 1. Scope
- SelfBot = a USER account driven by the maxrubika library, class Messenger. It is a BACKUP of the main Bot API bot, switched on by the owner in the web console ("Activate bot": bot_kind api | self). Default stays api.
- v1 runs on the owner's phone (Termux, Iran IP) next to the phone bridge. A direct no-phone mode is built later and cannot be live-tested until Rubika accepts foreign IPs (probe PR #336, run 50185916359: GitHub Actions and the Worker could not reach getdcmess.iranlms.ir; source: CENTER/CURRENT.md entry of 2026-12-18).
- The account is a dedicated SPARE account, not the owner's main account. The account must be a member of the main group.
- The session (string session or session file) is a full-access secret: never in chat, repo, logs or screenshots. v1 keeps it only inside Termux (file permission 600). A future Actions mode would use a GitHub Secret only, with a separate owner approval.

## 2. Verified facts about maxrubika 1.22.1 (read from the source ZIP)
- Messenger.get_updates() opens a WebSocket, sends a handShake with the auth, and dispatches every update with asyncio.create_task: no ordering guarantee, no offset, no replay. Messages that arrive while the process is stopped may be lost: TEST it, do not assume.
- On connection errors it reconnects after 3 seconds; a keep-alive task runs every 10 seconds and calls get_chats_updates.
- Handlers: @app.on_message(*filters).
- send_message(chat, text, reply_to_message_id, ...): text max 4096 characters and 128 lines. The library creates its own random rnd per send, so a failed send cannot be retried idempotently.
- Also available: send_file, upload_file, delete_messages. The "about 100 MB upload" claim is owner-reported and UNVERIFIED.
- Messenger accepts proxy= (not needed on the phone).

## 3. Inbound (SelfBot to Worker)
- The SelfBot converts each received message to the same NewMessage shape that normalize() in src/owner_panel.js already accepts and POSTs it to the existing secret-protected Worker route /bridge/in. Dedup reuses the existing firstSeen keys in panel_events, so a double delivery is harmless.
- Route facts (checked against main by the reviewer): /bridge/in lives in src/worker_entry.js and requires the header x-relay-secret (the same PHONE_RELAY_SECRET, at least 32 characters). Without bridge_on=true and a valid bridge_url it answers 403 bridge_off. So SelfBot inbound v1 works only while the Bridge is ON. Any separate gate for bot_kind=self must be proposed in S1 and approved by the owner.
- Required fields from the adapter: chat_id, chat_type (needed so private chats are recognised: isPrivateChat treats only ids starting with b0 or an explicit chat_type as private, and SelfBot chat ids start with u0), sender_id, message_id, reply_to_message_id and time. The adapter must NEVER set is_me, is_self or sender_type=bot on an incoming message, because such events are ignored.
- Dedup limit: firstSeen only stops a repeated delivery of the SAME update from the same source. The same message seen by the Bot API path and by the SelfBot may carry different ids and could be processed twice (unverified). The "one owner per chat" rule below is what prevents double answers.
- On start, ignore everything older than the process start time (no history replay).
- GUID mapping (user guid vs bot ids for owner, group, members) is UNKNOWN: test with a read-only probe first. Never change owner, group id, gates or wrangler.jsonc without explicit owner permission.
- One owner per chat: while bot_kind=self the Bot API path must not answer the same chats, and the reverse. Both answering the same message is a bug.

## 4. Outbound (Worker to SelfBot)
- Replies must leave from the SelfBot account, so the Worker needs a transport choice per bot_kind. Recommended design: an outbox. Worker writes outgoing messages (text only, never media) to a D1 outbox table WITH an index and TTL cleanup; the SelfBot polls with the existing agent token, sends, and reports the result.
- Statuses live in ONE constant; every status counts in active, dedup and cleanup; every item reaches a terminal state with an expiry.
- Unknown result (timeout, network error) = status uncertain, NEVER resend. Retry only after an explicit Rubika rejection, with a small cap.
- Polling must be adaptive (fast when busy, slow when idle) and measured against Workers 100k requests/day and D1 100k writes/day before it is enabled.
- This table is the only new D1 table and needs its own approved plan in the implementation PR.

## 5. Features in v1
- Group main: commands "/ <link>" and "// <link>" and the numbered quality questions; owner PV commands.
- No inline (glass) buttons: every menu is a text list with numbered replies. The existing dl_pending text replies are reused.
- Files: v1 sends TEXT and MEGA links only. File upload by the SelfBot comes later, after a real upload test; any new limit goes into LIMITS.md in the same PR. For bot_kind=self the downloader workflow cannot send files itself (the Python sendFile path in Actions uses the Bot API, not the SelfBot session), so in v1 the downloader sends only the MEGA link text through the outbox, or stays off. The exact choice is made in S2/S4 with the owner.

## 6. Safety
- Low rate (at most 1 message per second per chat, with backoff), no spam, no bulk actions, because automating a user account can be restricted by Rubika.
- Pin maxrubika==1.22.1 exactly (lock file and any workflow install; the repo has tests against unpinned installs). First check in Termux that pip install works (pycryptodome may need compiling).
- JS and Python validation must stay identical (parity tests).

## 7. Planned PRs (each small, each reviewed in a separate conversation)
- S0 read-only Termux probe (login, receive one message, print only the shape and GUID kinds, never secrets).
- S1 inbound adapter and Worker mapping, with tests (dedup, history skip, default unchanged).
- S2 outbox and outbound sender (statuses constant, index, TTL, uncertain never resent).
- S3 console switch (enable the "self" option) and OWNER_HELP and LIMITS.md.
- S4 files (only after a real upload test).

## 8. Open questions for the owner
- Which spare account (number/ID)? Is it already a member of the main group?
- Does the spare account need admin rights in any chat?
- Is the Termux phone allowed to run both the bridge and the SelfBot at the same time (battery and data)?
