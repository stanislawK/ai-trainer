# Field transcripts

Real chats with the app, kept as examples of how athletes actually write. They are the first source of eval cases ([ADR-0034](../../docs/adr/0034-lean-evaluation.md)): synthetic cases come second, for a bug or a safety rule.

## What goes here

- Chats from the owner, and from testers who agreed to share them (ADR-0009 invariant 5).
- One file per chat, `<sport>/<YYYY-MM-DD>-<slug>.md`. A chat about several sports goes under `mixed/`.
- The athlete's messages verbatim, typos included. The app's replies as shown, or a note where they weren't captured.
- A short **Notes** section at the end: what went wrong or what is worth checking.

## What never goes here

- Names, emails, or places other than a gym's name.
- Screenshots or other images. Transcribe them instead.
- Anything a tester didn't agree to share.

## The review inbox

`uv run python scripts/prod/field_export.py --since 7d` writes the owner's own chats to `inbox/<sport>/<YYYY-MM-DD>-<id>.md`, one file per chat ([ADR-0038](../../docs/adr/0038-agent-production-read-access.md)). A chat about several sports goes under `mixed/`, one about none under `general/`. Git ignores the inbox, because this repo is public and nobody has read those files yet.

1. Read the transcript against "What never goes here". Emails, phone numbers and the owner's name are already replaced, but only best effort. Cards aren't exported.
2. Fill in **Notes**.
3. Move the file out of the inbox to `<sport>/<YYYY-MM-DD>-<slug>.md`, and delete the `field-export` comment on its first line. Only the owner does this, never an agent.

Good to know:

- Run it from the main checkout. Each worktree has its own inbox, a run cleans up only its own, and removing the worktree deletes that inbox with any notes in it.
- A chat that has grown since the last run is rewritten, and your edits to its inbox file are lost. The file of an unchanged chat is left alone.
- Every run deletes inbox transcripts whose last message is over 14 days old. A file you moved out is never touched, and neither is an inbox file without its `field-export` comment: keep the comment until you move the file.
- A chat you moved out or renamed comes back on the next run while it is still inside `--since`. Delete that copy.

## From transcript to eval case

1. Pick the messages that show a behaviour worth keeping, or a bug.
2. Add each one as a case in the template's smoke set, `evals/smoke/<template-id>.yaml`, with the expected fields and `metadata.field` set to this file's path.
3. Keep the message as the athlete wrote it. Don't tidy it up: the mess is the point.
