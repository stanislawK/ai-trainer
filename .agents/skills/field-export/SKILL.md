---
name: field-export
description: Export the owner's own chats from the app to the git-ignored review inbox with the read-only scripts/prod/field_export.py, and report file names and counts. Use when asked to export, fetch or refresh field transcripts or recent chats for evals.
---

# Field export (ADR-0038, ADR-0034)

Writes the token owner's own chats as Markdown transcripts to the git-ignored `inbox/` folder under `evals/field/`, one file per chat. The repo is public and the export's scrub is best effort, so the owner's reading is the gate.

## Command

Run only this command, from the main checkout: each worktree has its own inbox, and a run cleans up only its own. Change `--since` (`Nd` or `YYYY-MM-DD`) when the owner asks for another window, and add `--url` when they name another app:

```bash
uv run python scripts/prod/field_export.py --since 7d
```

A chat that has grown is rewritten, and an unchanged one is left alone. Every run also deletes inbox transcripts whose last message is over 14 days old.

## How to report

- **Exit code 0:** the file names and counts the script printed (expired, new, rewritten, unchanged, skipped), and that the export was truncated if it said so. Then point the owner to the review steps in `evals/field/README.md`.
- **Exit code 3:** the token is missing. Point to `/admin/tokens` to create one with the `field:read` scope, then stop. Do not retry.
- **Any other error:** the script's error line, then stop. Do not retry.
- A transcript the owner already moved out comes back while its chat is still in the window. Say so if they ask about a duplicate; deleting it is theirs to do.

## Rules

- Never move, copy, rename, stage or commit an inbox file, and never force one past the ignore rule. Only the owner moves a file out of the inbox, after reading it.
- Never open or quote an inbox file unless the owner asks for that file in this session. Never put its text in an issue, a pull request, a commit or an eval case before the owner has moved it out.
- Never print a token, secret or environment variable, and never write to the Keychain.
