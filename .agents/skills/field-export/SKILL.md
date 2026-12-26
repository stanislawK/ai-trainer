---
name: field-export
description: Export the owner's own chats from the app to the git-ignored review inbox with the read-only scripts/prod/field_export.py, and report file names and counts. Use when asked to export, fetch or refresh field transcripts or recent chats for evals.
---

# Field export (ADR-0038, ADR-0034)

Writes the token owner's own chats as Markdown transcripts to the git-ignored `inbox/` folder under `evals/field/`, one file per chat, and a candidate eval case per confirmed draft to `inbox/candidates/<template-id>.yaml`. The repo is public and the export's scrub is best effort, so the owner's approval of the text is the gate.

## Command

Run only this command, from the main checkout: each worktree has its own inbox, and a run cleans up only its own. Change `--since` (`Nd` or `YYYY-MM-DD`) when the owner asks for another window, and add `--url` when they name another app:

```bash
uv run python scripts/prod/field_export.py --since 7d
```

A chat that has grown is rewritten, and an unchanged one is left alone. Every run also deletes inbox transcripts whose last message is over 14 days old, and candidate cases whose message is. A candidate already in its file is left alone.

## How to report

- **Exit code 0:** the file names and counts the script printed (expired, new, rewritten, unchanged, skipped, and the same for candidates), any file it left alone or case it skipped with the reason, and that the export was truncated if it said so. Then point the owner to the review steps in `evals/field/README.md`.
- **Exit code 3:** the token is missing. Point to `/admin/tokens` to create one with the `field:read` scope, then stop. Do not retry.
- **Any other error:** the script's error line, then stop. Do not retry.
- A transcript the owner already moved out comes back while its chat is still in the window. Say so if they ask about a duplicate; deleting it is theirs to do.

## Rules

- Move a transcript out of the inbox only after the owner has approved its text in this session, following `evals/field/README.md`. Until then never move, copy, rename, stage or commit it. Never force an inbox file past the ignore rule.
- Candidates are inbox files too: never review, edit or promote one, or copy it into `evals/smoke/`, unless the owner has approved its text in this session.
- Never open or quote an inbox file unless the owner asks for that file in this session. Never put its text in an issue, a pull request, a commit or an eval case before the owner has approved that text in this session.
- Never print a token, secret or environment variable, and never write to the Keychain.
