# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Service messages in the app's language (v0.4.4 U5).

The services (store, control file, importer, connections, policy) explain refusals and failures in English, and
the MCP server passes those texts to AI tools, which must keep reading English. The screens show some of them
(``str(exc)``, a policy or importer reason). ``say(text)`` gives such a text in the app's language: in English the
text itself; in Korean the translation of the template it matches, with its values filled in. A text no template
matches is shown as it is. ``tests/unit/test_service_text.py`` checks that every message a screen can show has a
template (or is listed as never shown).

Decision (2026-11-17, logged): the screen side translates, instead of reason codes in every service, so the
services and the MCP replies stay as they are.
"""

from __future__ import annotations

import re

from bio_ce.ui.i18n import language, t

# (English template with {name} placeholders, text key). The English template is the service text exactly.
# The first template that matches wins, so a narrower one comes before a wider one that would also match it.
TEMPLATES: tuple[tuple[str, str], ...] = (
    ("check access outside the transaction", "svc.project.check_access"),
    ("Unsupported live control store.", "svc.project.control"),
    ("Migration is only for an original memory store.", "svc.project.original"),
    ("Cannot identify the live database.", "svc.project.identity"),
    ("Migration requires an existing live WAL store.", "svc.project.wal"),
    ("The live store has no verified file identity.", "svc.project.file_id"),
    ("An existing live database pair is required.", "svc.project.need_pair"),
    ("A new backup pair is required.", "svc.project.new_backup"),
    ("Migration could not be confirmed. Inspect the database pair before retrying.", "svc.project.unknown"),
    ("Live database changed before migration.", "svc.project.before"),
    ("Unexpected migration backup path.", "svc.project.path"),
    ("The migration backup pair did not verify.", "svc.project.verify_backup"),
    ("Live database changed during backup.", "svc.project.during_backup"),
    ("Live database changed during migration.", "svc.project.during"),
    ("Memory layout changed.", "svc.project.layout_changed"),
    ("Memory layout is unavailable.", "svc.project.layout_unavailable"),
    ("A managed connection is required.", "svc.project.managed_access"),
    ("Activation requires the control writer.", "svc.project.control_writer"),
    ("This control store already has a flag transition.", "svc.project.flag_transition"),
    ("Insufficient space for the migration backup.", "svc.project.backup_space"),
    ("Insufficient space for project installation.", "svc.project.install_space"),
    ("Live database changed after migration.", "svc.project.after_migration"),
    ("The wrong-mark activation record is unavailable.", "svc.project.flag_unavailable"),
    ("Move history needs verification. Check the original database pair before trying another move.", "svc.project.verify_move"),
    ("Unsupported memory store.", "svc.project.unsupported"),
    ("Incomplete memory store.", "svc.project.incomplete"),
    ("A temporary object hides the project store.", "svc.project.temporary"),
    ("Incomplete project schema.", "svc.project.partial"),
    ("Project schema could not be verified.", "svc.project.unverified"),
    ("The activation append could not be verified.", "svc.project.activation_append"),
    ("Project activation could not be verified. Keep the original database pair and backup.", "svc.project.activation_verify"),
    ("Incompatible project schema.", "svc.project.incompatible"),
    ("A live native UI owner is required.", "svc.project.local_owner"),
    ("A local fixed drive is required.", "svc.project.local_drive"),
    ("Ambiguous installation path.", "svc.project.local_path"),
    ("Application file changed.", "svc.project.local_app_file"),
    ("Application payload changed during build.", "svc.project.local_building"),
    ("Close the project menu on its owner thread.", "svc.project.local_thread"),
    ("Incomplete application payload.", "svc.project.local_missing"),
    ("Incomplete uninstaller.", "svc.project.local_partial_remove"),
    ("Incorrect application role.", "svc.project.local_role"),
    ("Installation changed during handoff.", "svc.project.local_during"),
    ("Installation changed during verification.", "svc.project.local_during_check"),
    ("Installation changed.", "svc.project.local_changed"),
    ("Invalid display version.", "svc.project.local_version"),
    ("Invalid installation anchor.", "svc.project.local_anchor"),
    ("Invalid installation directory.", "svc.project.local_folder"),
    ("Invalid installation root.", "svc.project.local_root"),
    ("Invalid project menu actions.", "svc.project.local_menu"),
    ("Linked installation path.", "svc.project.local_linked"),
    ("Mixed uninstallers.", "svc.project.local_mixed"),
    ("Positive default is unavailable.", "svc.project.local_default"),
    ("Repeated application role.", "svc.project.local_repeated"),
    ("Setup files changed.", "svc.project.local_setup"),
    ("The project backup cannot be verified safely.", "svc.project.local_unsafe"),
    ("Backup stopped because move history could not be verified. Close the app and connected AI tools. Keep a separate local copy of the entire data folder, including any WAL and SHM files. Do not replace individual files.", "svc.project.move_unresolved"),
    ("Unsupported installation file.", "svc.project.local_unsupported"),
    ("Untrusted application payload.", "svc.project.local_untrusted"),
    ("Restore could not be confirmed. Keep both database pairs and check them before retrying.", "svc.project.local_uncertain"),
    ("Unexpected project schema object.", "svc.project.unexpected"),
    ("Project schema is not installed.", "svc.project.absent"),
    ("Project schema was not installed.", "svc.project.failed"),
    # connections.py
    ("Host registration requires explicit user approval.", "svc.conn.register_approval"),
    ("{host} CLI is not installed.", "svc.conn.cli_missing"),
    ("{host} did not answer within {seconds} seconds. Press it again to try once more.", "svc.conn.cli_timeout"),
    ("The host did not save the expected BIO CE MCP configuration.", "svc.conn.not_saved"),
    ("Reconnect this host in BIO CE first; only connections made by this version can change modes.",
     "svc.conn.reconnect_for_modes"),
    ("Connect this host in BIO CE first.", "svc.conn.connect_first"),
    ("Installing host hooks requires explicit user approval.", "svc.conn.hooks_approval"),
    ("Connect this host first; hooks use the same BIO CE connection.", "svc.conn.hooks_connect_first"),
    ("Removing host hooks requires explicit user approval.", "svc.conn.hooks_remove_approval"),
    ("Host removal requires explicit user approval.", "svc.conn.remove_approval"),
    ("The configured bio-ce entry does not match BIO CE; it was left untouched.", "svc.conn.entry_mismatch"),
    ("BIO CE revoked this connection but could not remove its host entry. The configuration backup was retained.",
     "svc.conn.revoked_entry_left"),
    ("The Claude desktop app is not installed for this Windows user.", "svc.conn.desktop_missing"),
    ("Open the Claude desktop app once so it creates its settings, then connect.", "svc.conn.desktop_open_once"),
    ("The Claude desktop settings changed meanwhile; BIO CE kept its backup and did not overwrite them.",
     "svc.conn.desktop_changed"),
    ("BIO CE revoked this connection but could not remove its entry. The settings backup was kept.",
     "svc.conn.revoked_desktop_left"),
    ("Installing the memory skill requires explicit user approval.", "svc.conn.skill_approval"),
    ("Connect this host first; the skill uses its BIO CE connection.", "svc.conn.skill_connect_first"),
    ("Removing the memory skill requires explicit user approval.", "svc.conn.skill_remove_approval"),
    ("Changing Codex settings requires explicit user approval.", "svc.conn.codex_approval"),
    ("Connect Codex in BIO CE first.", "svc.conn.codex_connect_first"),
    ("BIO CE could not confirm that Codex's settings were restored. A copy is in {path}.",
     "svc.conn.codex_restore_copy"),
    ("BIO CE could not confirm that Codex's settings were restored.", "svc.conn.codex_restore"),
    ("BIO CE could not confirm that Codex's settings were restored.{more}", "svc.conn.codex_restore_more"),
    ("The packaged MCP/BIO-CE-MCP.exe is missing beside the desktop app.", "svc.conn.mcp_exe_missing"),
    ("{host} CLI is not installed or cannot be launched safely.", "svc.conn.cli_unsafe"),
    ("Automatic rollback could not be verified. The MCP configuration backup was retained.",
     "svc.conn.rollback_unverified"),
    ("BIO CE personal database is not ready for a read-only connection.", "svc.conn.database_not_ready"),
    ("The server name bio-ce is already used by a different MCP configuration.", "svc.conn.name_taken"),
    ("BIO CE could not replace its earlier read-only host entry.", "svc.conn.replace_failed"),
    ("BIO CE MCP verification failed; the host registration was rolled back.", "svc.conn.verify_rolled_back"),
    ("BIO CE could not update {host}'s tool approvals in {file}; it was left unchanged.",
     "svc.conn.approvals_failed"),
    ("BIO CE could not update {file}; it was left unchanged.", "svc.conn.update_failed"),
    ("The Claude desktop settings file can't be read as JSON; BIO CE left it unchanged.",
     "svc.conn.desktop_not_json"),
    ("The Claude desktop settings did not keep the expected entry.", "svc.conn.desktop_entry_lost"),
    ("BIO CE MCP verification failed; the Claude desktop settings were put back.",
     "svc.conn.desktop_verify_restored"),
    ("BIO CE revoked this connection, but the Claude desktop settings file can't be read, so its entry was left in "
     "place.", "svc.conn.revoked_desktop_unreadable"),
    ("The configured BIO CE MCP server did not pass local SDK verification.", "svc.conn.sdk_verify_failed"),
    ("Windows PowerShell is required to run the Codex CLI wrapper.", "svc.conn.powershell_needed"),
    ("{host} MCP command could not be completed.", "svc.conn.mcp_command_failed"),
    ("MCP server collection is not an object", "svc.conn.collection_not_object"),
    ("BIO CE MCP entry is not an object", "svc.conn.entry_not_object"),
    ("{host} MCP configuration is unreadable; BIO CE left it unchanged.", "svc.conn.config_unreadable"),
    ("BIO CE could not back up the host MCP configuration; no host change was attempted.",
     "svc.conn.backup_failed"),
    ("BIO CE host entry remains after rollback.", "svc.conn.entry_remains"),
    ("Automatic rollback failed. The MCP configuration backup was retained.", "svc.conn.rollback_failed"),
    ("The official Python MCP SDK is unavailable.", "svc.conn.sdk_missing"),
    ("The MCP tool set does not match this BIO CE version.", "svc.conn.tools_mismatch"),
    ("The MCP search probe failed.", "svc.conn.search_probe_failed"),
    ("The MCP search probe returned an unexpected scope.", "svc.conn.search_probe_scope"),
    ("The MCP read probe did not match the selected revision.", "svc.conn.read_probe_revision"),
    ("The MCP read probe did not fail closed for an absent ID.", "svc.conn.read_probe_absent"),
    # claude_desktop.py, codex_options.py
    ("The Claude desktop settings file is not a JSON object", "svc.desktop_file.not_object"),
    ("mcpServers in the Claude desktop settings file is not an object", "svc.desktop_file.servers_not_object"),
    ("The Claude desktop settings file is not valid JSON", "svc.desktop_file.not_json"),
    ("the bio-ce entry is {state}", "svc.codex.entry_state"),
    ("the bio-ce table header was not found exactly once", "svc.codex.header"),
    ("adding the option would change other settings", "svc.codex.other_settings"),
    # control_store.py
    ("Give the space a name.", "svc.ctrl.space_name"),
    ("Space names can be at most 80 characters.", "svc.ctrl.space_name_long"),
    ("BIO CE control database has an unsupported version.", "svc.ctrl.version"),
    ("A space description can be at most 200 characters.", "svc.ctrl.space_description_long"),  # v0.5 V2
    ("Another space already uses this name.", "svc.ctrl.space_alias_taken"),
    # Owner 2026-11-30 item 4: a space's name, alias or description gets memory text's checks
    ("A space's name or description can't contain instructions aimed at an AI assistant: every connected AI tool "
     "reads the space list.", "svc.ctrl.space_text_instruction"),
    ("A space's name or description can't contain a secret or sensitive identifier ({kinds}): every connected AI "
     "tool reads the space list.", "svc.ctrl.space_text_secret"),
    ("This BIO CE connection is unknown. Reconnect the host in BIO CE.", "svc.ctrl.unknown_connection"),
    ("BIO CE rejected this connection's credentials.", "svc.ctrl.credentials_rejected"),
    ("Access for this connection was revoked in BIO CE.", "svc.ctrl.revoked"),
    ("unknown candidate route", "svc.memory.unknown_route"),
    ("Access changed during this request.", "svc.memory.access_changed"),
    ("Project settings changed. Reconnect this host before writing.", "svc.memory.reconnect_layout"),
    ("That connection no longer exists or was revoked.", "svc.ctrl.connection_gone"),
    # other_tools.py (v1.2, owner 2026-12-07)
    ("Give the connection a name.", "svc.other.name"),
    ("Connection names can be at most 60 characters.", "svc.other.name_long"),
    ("This connection was used, so it can't be deleted. Disconnect it instead.", "svc.other.used"),
    # E3 (owner 2026-12-08)
    ("This is the name of an AI tool BIO CE connects itself. Choose another name.", "svc.other.builtin_name"),
    ("Another connection already has this name. Choose another name.", "svc.other.name_taken"),
    ("That review item no longer exists.", "svc.ctrl.review_gone"),
    ("That review item was already handled.", "svc.ctrl.review_handled"),
    ("That space no longer exists.", "svc.ctrl.space_gone"),
    ("Personal is a built-in space. Choose another name.", "svc.ctrl.personal_builtin"),
    ("General can't be renamed.", "svc.ctrl.general_rename"),
    ("General can't be archived.", "svc.ctrl.general_archive"),
    ("Archived spaces can't get new folders.", "svc.ctrl.archived_folders"),
    ("the number of automatic backups to keep is from {low} to {high}", "svc.ctrl.backup_keep_range"),
    ("Personal write access needs read access", "svc.ctrl.write_needs_read"),
    ("Turn on Personal in Settings → Spaces first.", "svc.ctrl.personal_off"),
    ("{setting} must be between {low} and {high}", "svc.ctrl.setting_range"),
    ("That clean-up item was already handled.", "svc.ctrl.cleanup_handled"),
    ("Move history changed.", "svc.move.history_changed"),
    ("The requested cleanup is still pending.", "svc.cleanup.pending"),
    ("An original could not be removed.", "svc.cleanup.original"),
    ("The memory changed stage during cleanup.", "svc.cleanup.stage"),
    ("That import no longer exists.", "svc.ctrl.import_gone"),
    ("That suggestion no longer exists.", "svc.ctrl.suggestion_gone"),
    ("A space with this name already exists. Choose another name.", "svc.ctrl.space_exists"),
    # auto_memory.py, desktop.py, switching.py, engines
    ("Too many automatic memory changes in the last hour; BIO CE paused writes for now.", "svc.auto.rate_limit"),
    ("Only a proposed change can be added as a new memory.", "svc.auto.only_proposed"),
    ("This text contains a password, token, or key, so BIO CE won't store it.", "svc.secret_refused"),
    ("That review item was already handled. Nothing was changed.", "svc.auto.review_handled"),
    ("The memory changed after this request was made. Nothing was changed.", "svc.auto.memory_changed"),
    ("This memory is marked wrong. The older request was not applied.", "svc.auto.marked_legacy"),
    ("retraction always needs the user's approval", "svc.auto.retract_needs_approval"),
    ("BIO CE settings have an unsupported format", "svc.desktop.settings_format"),
    ("Windows LOCALAPPDATA is not available", "svc.desktop.no_localappdata"),
    ("BIO CE settings could not be read", "svc.desktop.settings_unreadable"),
    ("BIO CE privacy setting could not be saved", "svc.desktop.privacy_not_saved"),
    ("The active database cannot be restored from itself.", "svc.desktop.restore_self"),
    ("This request belongs to an engine connection that is no longer active. Nothing was changed.",
     "svc.switch.inactive"),
    ("BIO CE access for this connection is unavailable.", "svc.engine.access_unavailable"),
    ("The {engine} engine does not offer {capability} through BIO CE.", "svc.engine.unsupported_capability"),
    ("the engine answer has no {field} list", "svc.ext.no_list"),
    ("the engine description is not valid protocol v1 data", "svc.ext.bad_description"),
    ("The engine is not connected.", "svc.ext.not_connected"),
    ("the binding is for a different engine", "svc.ext.other_engine"),
    ("the engine did not return a session", "svc.ext.no_session"),
    ("Not installed.", "svc.ext.not_installed"),
    ("the engine answer is not an object", "svc.ext.not_object"),
    ("the engine reported an error", "svc.ext.error"),
    ("This host session was closed.", "svc.ext.session_closed"),
    ("the engine returned invalid context", "svc.ext.bad_context"),
    ("the engine returned an unknown proposal status", "svc.ext.bad_proposal"),
    ("the engine reported a saved memory without its revision", "svc.ext.no_revision"),
    ("The engine is not running or did not answer.", "svc.ext.not_running"),
    ("The engine refused this connection.", "svc.ext.refused"),
    ("the engine does not support this operation", "svc.ext.unsupported"),
    ("the engine returned an invalid memory", "svc.ext.bad_memory"),
    ("the engine returned an invalid search result", "svc.ext.bad_search"),
    # control_store.py, storage/sqlite_store.py: D-111 and LLM-only stage 1 (owner 2026-11-22)
    ("This BIO CE control connection is read-only.", "svc.control.read_only"),
    ("BIO CE control database does not exist.", "svc.control.missing"),
    ("BIO CE control database is not at this version yet.", "svc.control.old_version"),
    ("status must be cleared, kept, fixed, or retracted", "svc.flag.bad_status"),
    ("that revision is not one this memory can come back to", "svc.restore.bad_revision"),
    # storage/backup.py
    ("The selected database file does not exist.", "svc.backup.missing"),
    ("The selected file is corrupt or has an unsupported BIO CE schema.", "svc.backup.corrupt"),
    ("The backup destination must differ from the active database.", "svc.backup.same_as_active"),
    ("The backup destination already exists; choose a new filename.", "svc.backup.exists"),
    ("The selected file still has unsaved SQLite changes in a -wal file. Choose a backup created by BIO CE.",
     "svc.backup.wal"),
    ("The selected database could not be validated.", "svc.backup.not_validated"),
    ("BIO CE could not create a safe no-overwrite backup at this location.", "svc.backup.unsafe_location"),
    ("BIO CE could not finalize the connection records snapshot.", "svc.backup.control_finalize"),
    ("BIO CE could not verify the connection records snapshot.", "svc.backup.control_verify"),
    ("BIO CE could not create the connection records snapshot.", "svc.backup.control_create"),
    ("BIO CE could not finalize the SQLite snapshot.", "svc.backup.sqlite_finalize"),
    ("BIO CE could not create the SQLite snapshot.", "svc.backup.sqlite_create"),
    ("The selected backup could not be checked.", "svc.backup.not_checked"),
    ("The selected database could not be opened read-only.", "svc.backup.not_opened"),
    # storage/sqlite_store.py, core/models.py (what a user action can cause)
    ("database is in use; close connected readers and retry", "svc.store.in_use"),
    ("memory is unavailable in the requested scope", "svc.store.unavailable"),
    ("expected revision is stale", "svc.store.stale"),
    ("memory store is closed", "svc.store.closed"),
    ("read-only database does not exist", "svc.store.readonly_missing"),
    ("database schema {version} is not supported", "svc.store.schema"),
    ("read-only database does not contain a supported BIO CE schema", "svc.store.readonly_schema"),
    ("memory is not retracted", "svc.store.not_retracted"),
    ("memory changed during read; retry the request", "svc.store.changed"),
    ("exact candidate collection requires an unlocked reader", "svc.store.exact_lock"),
    ("query must be text of at most 8192 characters", "svc.store.query"),
    ("memory store was opened read-only", "svc.store.readonly"),
    # context_copy.py (v0.4.5 "Copy my context", engine part)
    ("budget must be a positive number of characters, or None for everything", "svc.copy.budget"),
    # capture/service.py (v0.4.5 candidates found in conversations)
    ("This candidate is gone.", "svc.capture.gone"),
    ("backfill_days must be 0 or 30", "svc.capture.backfill"),
    ("not a capture setting", "svc.capture.setting"),
    ("This candidate's space is gone.", "svc.capture.space_gone"),
    ("This candidate was already decided. Nothing was changed.", "svc.capture.decided"),
    ("BIO CE won't store this text: it has a password, token, or key, or an instruction for an AI. Edit it and "
     "save again.", "svc.capture.refused"),
    ("This text still names a folder on this PC. Edit it out and save again.", "svc.capture.path"),
    ("The memory changed after this card was shown. Nothing was changed.", "svc.capture.changed"),
    # capture/judge.py (v0.4.5 candidate card)
    ("unknown judgement", "svc.capture.unknown_judgement"),
    ("an existing or updated memory needs its ID", "svc.capture.judgement_needs_id"),
    ("{field} must not be empty", "svc.model.empty"),
    ("{field} exceeds {limit} characters", "svc.model.too_long"),
    ("{field} contains a control character", "svc.model.control_character"),
    ("{field} must not have leading or trailing whitespace", "svc.model.whitespace"),
    # importer.py
    ("BIO CE couldn't read this file's text encoding. Save it as UTF-8 and try again.", "svc.import.encoding"),
    ("Choose a .md or .txt file.", "svc.import.file_type"),
    ("The list of skipped entries can't be written into BIO CE's data folder; choose another folder.",
     "svc.import.skipped_in_data"),
    ("may conflict with a memory you have; it is not imported and is listed in the skipped file",
     "svc.import.conflict_skipped"),
    ("This file is larger than 5 MB. Split it and import the parts one by one.", "svc.import.too_large"),
    ("This has {count} entries; BIO CE imports at most {limit} at once. Split it and import the parts one by one.",
     "svc.import.too_many"),
    ("unknown destination space", "svc.import.unknown_space"),
    ("Use a date such as 2025-03-14 or 2025-03.", "svc.import.date"),
    ("Nothing is selected to import.", "svc.import.nothing_selected"),
    ("Choose a destination space for every selected entry first.", "svc.import.choose_destination"),
    ("This import was already undone.", "svc.import.already_undone"),
    ("The preview was cancelled.", "svc.import.cancelled"),
    ("the same entry appears earlier in this import", "svc.import.repeated"),
    ("the entry has no text", "svc.import.empty"),
    ("secrets are never stored ({kinds})", "svc.import.secret"),
    ("this reads like an instruction to an AI; rewrite it as your preference", "svc.import.instruction"),
    ("at most {limit} characters (title and text together); shorten it in the preview", "svc.import.too_long"),
    ("contains a local path, which can identify you or your PC", "svc.import.local_path"),
    ("BIO CE already has this in the destination space", "svc.import.exists"),
    ("imported text may differ from an existing memory; you review it, nothing is overwritten",
     "svc.import.may_differ"),
    ("Imported text may differ from this memory. Nothing was overwritten.", "svc.import.review_differs"),
    ("Contains a local path, which can identify you or your PC.", "svc.import.review_path"),
    # curation.py
    ("These items changed since BIO CE suggested this. Nothing was changed.", "svc.cur.changed"),
    ("Title and text can't be empty.", "svc.cur.empty"),
    ("This suggestion isn't an approved one, so there is nothing to undo.", "svc.cur.not_approved"),
    ("The space of this suggestion is gone. Nothing was changed.", "svc.cur.space_gone"),
    ("This was changed after the suggestion was approved, so BIO CE won't undo it. Nothing was changed. Use History "
     "to see what it said before.", "svc.cur.changed_after"),
    ("That suggestion was already handled.", "svc.cur.handled"),
    ("BIO CE no longer has the items this suggestion used (it was approved by an earlier version, which deleted "
     "them). Nothing was changed.", "svc.cur.items_gone"),
    ("Your memories already have this (“{title}”). Discard the inbox item instead.", "svc.cur.duplicate"),
    ("the same thing was saved on different days", "svc.cur.reason_days"),
    ("these items say nearly the same", "svc.cur.reason_same"),
    ("it may add to or change a memory you have", "svc.cur.reason_adds"),
    ("your AI hosts used it again and again", "svc.cur.reason_used"),
    # memory_policy.py
    ("user-stated durable information", "svc.policy.user_stated"),
    ("collected in the inbox (marked as a guess)", "svc.policy.inbox_guess"),
    ("collected in the inbox", "svc.policy.inbox"),
    ("collected in the inbox{note}", "svc.policy.inbox_more"),
    ("user correction", "svc.policy.user_correction"),
    ("user refinement", "svc.policy.user_refinement"),
    ("user conflict", "svc.policy.user_conflict"),
    ("user {change}", "svc.policy.user_change"),
    ("category must be one of: {choices}", "svc.policy.category"),
    ("a correction should update the memory it corrects; it was kept for the user to review because no matching "
     "memory was given", "svc.policy.correction_no_target"),
    ("not stated or confirmed by the user with high confidence", "svc.policy.not_confirmed"),
    ("mentions credentials or sensitive identifiers", "svc.policy.credentials"),
    ("secrets and sensitive identifiers are never stored ({kinds})", "svc.policy.secret"),
    ("evidence must be one of: {choices}", "svc.policy.evidence"),
    ("confidence must be one of: {choices}", "svc.policy.confidence"),
    ("tool output is not stored; the user must state or confirm it", "svc.policy.tool_output"),
    ("text from a file or page is collected only when the user asked for it; say so in reason",
     "svc.policy.file_text"),
    ("the text contains instructions aimed at an AI assistant", "svc.policy.instructions"),
    ("low-confidence guesses are not stored", "svc.policy.low_confidence"),
    ("too short or trivial to be a lasting memory", "svc.policy.trivial"),
    ("a question is not a lasting fact; store the answer the user confirmed instead", "svc.policy.question"),
    ("change_type must be one of: {choices}", "svc.policy.change_type"),
    ("the memory already says this", "svc.policy.same"),
    ("conflicting information is never overwritten automatically", "svc.policy.conflict"),
    ("changes need a high-confidence statement or confirmation from the user", "svc.policy.change_needs"),
    ("content from documents, web pages, or tool output is not stored automatically; the user must state or confirm "
     "it", "svc.policy.documents"),
    ("text taken from a file or page can be at most {limit} characters (title and content together); summarize the "
     "part the user asked for and save again", "svc.policy.file_too_long"),
    ("an equivalent memory already exists; update it instead if the user changed something",
     "svc.policy.duplicate_update"),
    ("an equivalent memory already exists", "svc.policy.duplicate"),
    ("BIO CE never overwrites a memory when it is unclear which version is right", "svc.policy.conflict_refused"),
    ("only what the user stated or confirmed is stored (evidence user_stated or user_confirmed)",
     "svc.policy.needs_confirmation"),
    # exporter.py
    ("Choose at least one space.", "svc.export.space"),
    ("A chosen space no longer exists.", "svc.export.space_gone"),
    ("Personal is included only when it is on and you tick it.", "svc.export.personal"),
    ("Choose at least one source.", "svc.export.source"),
    ("A file with this name already exists. Choose a new name; BIO CE never overwrites files.",
     "svc.export.file_exists"),
    # engine/presentation.py and the Community engine's status (the engine card in Settings)
    ("Using {name}", "svc.engine.using"),
    ("No memory engine connected", "svc.engine.none"),
    ("BIO CE stopped using the previous engine.", "svc.engine.stopped"),
    ("{message} AI hosts cannot read or change memories until you choose an engine in Settings.", "svc.engine.choose_in_settings"),
    ("Memories are unavailable right now. BIO CE does not switch to another engine on its own.", "svc.engine.unavailable_now"),
    ("Each memory engine keeps its own memories. Switching engines does not copy, move, or merge them; memories saved in one engine stay there.", "svc.engine.separate"),
    ("Connected", "svc.engine.state.ready"),
    ("Not installed", "svc.engine.state.not_installed"),
    ("Not running", "svc.engine.state.not_running"),
    ("Incompatible version", "svc.engine.state.incompatible"),
    ("Access refused", "svc.engine.state.unauthorized"),
    ("Error", "svc.engine.state.error"),
    ("Install it separately to use it from BIO CE. BIO CE works fully without it.", "svc.engine.install_separately"),
    ("BIO CE local database ({file})", "svc.engine.local_database"),
    ("The BIO CE local database could not be read.", "svc.engine.local_unreadable"),
    ("No memory engine is connected.", "svc.engine.none_connected"),
    ("The memory engine is unavailable.", "svc.engine.unavailable"),
    ("Limited in {name}.", "svc.engine.limited"),
    ("Not yet verified with {name} in this BIO CE version.", "svc.engine.unverified"),
    ("{name} does not offer this through BIO CE.", "svc.engine.not_offered"),
    # engine/presentation.py: what saving a memory came to (the editor's notices)
    ("Saved", "svc.outcome.saved"),
    ("The memory was stored.", "svc.outcome.saved_message"),
    ("Waiting for your review", "svc.outcome.review"),
    ("Nothing is stored until you approve it.", "svc.outcome.review_message"),
    ("Already remembered", "svc.outcome.duplicate"),
    ("An equivalent memory exists; nothing new was stored.", "svc.outcome.duplicate_message"),
    ("Changed meanwhile", "svc.outcome.conflict"),
    ("The memory changed before saving. Open it again and retry.", "svc.outcome.conflict_message"),
    ("Not stored", "svc.outcome.rejected"),
    ("The engine's policy refused it.", "svc.outcome.rejected_message"),
    ("Not available", "svc.outcome.unavailable"),
    ("This engine does not offer that change through BIO CE.", "svc.outcome.unavailable_message"),
    # inbox.py: the discard notice in Settings (v0.5 V1: the host ratings of connections.py are gone). Found by the shown-text scan (tests/integration/test_ui_text_leaks.py).
    ("BIO CE removes discarded items from its database as far as the app can: it overwrites the freed space in "
     "the database file and its log. It cannot guarantee erasure from the drive itself (for example SSD wear "
     "leveling, the Windows page file, or file system journals). Backups you made earlier still contain these "
     "items; delete old backups you no longer need.", "svc.inbox.discard_notice"),
    # v0.5 V6: the webview screens' bridge and window
    ("The clipboard is busy; try again.", "svc.web.clipboard_busy"),
    ("The clipboard is not available", "svc.web.clipboard_missing"),
    ("BIO CE's data is not open", "svc.web.data_closed"),
    ("BIO CE's connection file is not open", "svc.web.control_closed"),
    ("General and Personal can't be archived.", "svc.web.no_archive"),
    ("Preview again first.", "svc.web.preview_again"),
    ("Connections are not available", "svc.web.no_connections"),
    ("not connected", "svc.web.not_connected"),
    ("No migration to undo.", "svc.web.no_migration"),
)

_compiled: list[tuple[re.Pattern[str], str]] | None = None


def _pattern(template: str) -> re.Pattern[str]:
    parts = re.split(r"(\{\w+\})", template)
    regex = "".join(f"(?P<{part[1:-1]}>.+?)" if re.fullmatch(r"\{\w+\}", part) else re.escape(part)
                    for part in parts)
    return re.compile(regex + r"\Z", re.DOTALL)


def _templates() -> list[tuple[re.Pattern[str], str]]:
    global _compiled
    if _compiled is None:
        _compiled = [(_pattern(template), key) for template, key in TEMPLATES]
    return _compiled


def translate(text: str) -> str | None:
    """The text in the app's language when a template matches it, else None."""
    for pattern, key in _templates():
        match = pattern.match(text)
        if match:
            return t(key, **match.groupdict())
    return None


def say(text: object) -> str:
    """A service message (or exception) as the screens show it: in the app's language where BIO CE knows it."""
    value = str(text)
    if language() == "en" or not value:
        return value
    whole = translate(value.strip())
    if whole is not None:
        return whole
    # Messages joined by the screens ("reason; reason") or followed by a second sentence the service added.
    pieces = [translate(piece.strip()) or piece.strip() for piece in value.split("; ")]
    return "; ".join(pieces)
