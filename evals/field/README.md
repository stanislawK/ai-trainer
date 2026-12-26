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
3. Move the file out of the inbox to `<sport>/<YYYY-MM-DD>-<slug>.md`, and delete the `field-export` comment on its first line. The owner does this, or an agent once the owner has approved that text in the session.

Good to know:

- Run it from the main checkout. Each worktree has its own inbox, a run cleans up only its own, and removing the worktree deletes that inbox with any notes in it.
- A chat that has grown since the last run is rewritten, and your edits to its inbox file are lost. The file of an unchanged chat is left alone.
- Every run deletes inbox transcripts whose last message is over 14 days old. A file you moved out is never touched, and neither is an inbox file without its `field-export` comment: keep the comment until you move the file.
- A chat you moved out or renamed comes back on the next run while it is still inside `--since`. Delete that copy.

## Candidate cases

The same run also drafts an eval case for every message whose draft you confirmed, in `inbox/candidates/<template-id>.yaml`. The input is your message with your earlier ones in that chat, and the expected output is the draft as you confirmed it, never the model's proposal. Imported rides and photo messages give none. Each case is `review: pending`, and a test refuses a pending case under `evals/smoke/` or `evals/datasets/`. The owner promotes one, or an agent once the owner has approved that text in the session.

1. Move its transcript out of the inbox first, as above.
2. Check the case. `worth_a_look` marks a draft you edited, a message that also had a draft you discarded, or a case where the export put `[phone]`, `[email]` or `[name]` (`scrubbed`). A set list like "100 100 100" becomes `[phone]`: type back what you wrote, or delete the case.
3. Correct what a confirmed draft can't tell:
   - The timezone is always `Europe/Warsaw`, because the export has none. If you were elsewhere, correct `timezone`, `today` and `now_local`.
   - A time is in seconds and a distance in metres, even if you typed minutes or kilometres. "1 set" looks the same as no set count.
   - A machine you named, your recent sessions and your answer to a question card are missing.
   - A value you added on the card is expected too, though the message doesn't say it. Remove it.
4. Copy the case into `evals/smoke/<template-id>.yaml`. Drop `review`, `sent_at` and `worth_a_look`, and set `metadata.field` to the transcript's new path.
5. Run `uv run ai-trainer-evals smoke <template-id>`. It calls a real model and costs cents.

For every athlete turn with a stored routing decision, the same run also drafts a case in `inbox/candidates/router.yaml` marked `label_source: model` with `expected_output.intents` (`kind` and `sport` only) and optional `next_message` for context. An unconfirmed draft on the same turn does not withdraw its router candidate. When promoting one into `evals/smoke/router.yaml`, drop `review`, `label_source`, `sent_at`, `next_message` and `worth_a_look`, fill in `athlete_sports`, ensure `expected_output.intents` has at least one intent (replacing an empty `intents: []` from a skipped or failed step), and add both `span` and `confidence` to every intent entry (e.g. `span: ''` and `confidence: 0.9`, matching `evals/smoke/router.yaml`), because `RouterOutput` requires both fields.

Good to know:

- A run never changes a case that is already in the file, so your edits stay. It only deletes one: when its message is over 14 days old, or when you have undone its session. A file you left with broken YAML is named on every run, and deleted 14 days after your last change to it. Comments you add are lost when the file is rewritten. Keep each case's `name` and the file's first line.
- A case you delete or promote comes back while its message is still inside `--since`.
- Every run deletes the cases whose message is over 14 days old, by their `sent_at`. A case without one, or a file without its first line, is never cleaned up; the run names it.

## From transcript to eval case

1. Pick the messages that show a behaviour worth keeping, or a bug.
2. Add each one as a case in the template's smoke set, `evals/smoke/<template-id>.yaml`, with the expected fields and `metadata.field` set to this file's path.
3. Keep the message as the athlete wrote it. Don't tidy it up: the mess is the point.
