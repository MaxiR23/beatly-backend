# 030. AI runs on the device, and the back only resolves songs and stores feedback

Where the AI that suggests songs runs, what the back does for it, and the
limits and storage that follow (issue 250). It builds on 006 (the cache), 013
(error reports), 024 (the time budget of the external provider's calls) and
on the shape of 029 (one internal-style table, one narrow endpoint).

## Context

The app lets a user ask an AI model (Claude, OpenAI or Gemini, the user's
choice) for a list of songs by mood or description, and turn the result into a
playlist. The model answers with artist and title text, which is not the
catalog: each suggestion has to become a real song of the external provider.
The users bring their own AI keys. The team also wants to know, during the
beta, how good the results are.

The issue tells the reader to follow `AGENTS.md`. That file does not exist in
this repository (the rules are in `CLAUDE.md`), and it is not created here.

## Decision

**The AI runs on the device; the back never sees an AI key and never talks to
an AI.** The device holds the key, calls the model and sends the back only
the artist and title pairs. The back has no AI client, no AI setting and no
AI secret, and nothing about a key is received, stored or logged. The only
AI facts it accepts are labels: the `provider` (`claude`, `openai`, `gemini`)
and the `model` string of a feedback.

**The back only looks songs up.** `POST /ai/resolve-tracks` makes one songs
search per distinct item (`"{artist} {title}"`, filter songs) and never the
three calls of `GET /search`. Only the audio of a song counts: the row must
have `videoType` `MUSIC_VIDEO_TYPE_ATV`, the value the player and the collector
already use for audio, so an official video or an upload is skipped. The
artist must match: after NFKD, removing combining marks, `casefold` and
collapsing spaces, the requested artist equals one of the result's artists, or
one part of the request split on `,`, `&`, `feat.`, `ft.`, `featuring`, `with`
or `x` does. Equality only, never substrings. The title must match too: each
side loses what is between parentheses or brackets and what follows a ` - `
(`(Remastered 2011)`, `[Live]`, ` - Remastered`), is normalized the same way,
and every character that is not a letter or a digit becomes a space; they match
when what is left is equal and not empty (a side that would be left empty is
compared whole). The first row that passes the three rules, in the provider's
order, is the answer. Items equal after the same
normalization are searched once. `found` keeps the requested order and has no
repeated `track_id`.

**A failed search counts as not found (a bounded exception).** One item's
search that fails (a provider error or a timeout) is one item in `not_found`
and a log line with counters only, so a long list does not die for one
bad answer. This is a deliberate exception to "no `except` that returns an
empty value", asked for by the issue, narrow (it catches only the already
translated `UpstreamError` and `UpstreamTimeout`) and visible (a warning). It
never hides a total failure: if no search answered at all (every attempt
failed and the cache gave nothing), the request fails with the contract's error,
504 `upstream_timeout` when every failure was a timeout or the budget ran
out, 502 `upstream_error` otherwise. A failed search is never cached.

**Each search is bounded, and the bound only shortens.** Searches run in a
pool per request, 5 at a time (`AI_RESOLVE_CONCURRENCY`, 1 to 8), each with a
copy of the context so the 12 s budget of 024 applies to every one. Each also
runs under `provider_call_deadline`, the sooner of the request's deadline and
`AI_RESOLVE_SEARCH_TIMEOUT` (4 s by default). `provider_deadline` could not be
nested for this: it sets `now + budget` without looking at the one in force and
would extend the request's budget. The new function only shortens. An item the
budget cut counts as not found while at least one search answered.

**Per-item cache, in batch.** Each item's answer is cached for 1 hour under a
key made of the SHA-256 of the normalized artist and title (`hashed_key` was
not enough: it truncates the text to 200 characters, and artist plus title can
add up to 400). The legitimate "not found" is cached too, as `track: null`;
a failure never. The cache is read with one `MGET` and written with one
pipeline (`cache_get_many`, `cache_set_many`, same fail-open rules as 006)
instead of one call per item: with 50 items and a hanging Redis, per-item
calls would add several seconds of socket timeouts on top of the provider's
budget.

**A per-user limit, in Redis, that fails open (resolve).** 20 requests per
user per fixed window of 1 hour. The key is created with `SET key 0 EX 3600
NX` and then `INCR`, in one `MULTI`, so a Redis failure between the two cannot
leave a counter with no expiry (a separate `INCR` plus `EXPIRE` could, and
`EXPIRE ... NX` needs Redis 7, whose use in production the repo does not
state). The rejected request also counts. It runs after the token and the body
validation (a 422 does not use the allowance) and before the provider. With
Redis down the check is skipped with a warning, as the cache does in 006: the
cost of that is that the limit is gone while Redis is, and the provider is then
protected only by the concurrency and the budget. Resolve is not counted by
rows because it writes none.

**A per-user limit, counted on rows (feedback).** `POST /ai/feedback` allows 30
stored rows per user in the last hour, counted on `ai_feedback`, as
`error_logs` does (013), with the service-role client and the server's clock.
The race of two simultaneous requests passing the cap by a few rows is
accepted, as in 013. With the database down the endpoint fails anyway, so
there is no fail-open question.

**An AI playlist is a playlist with a `source` and a cover.** `playlists` gets
`source` (`user` or `ai`) and, for an AI playlist, a cover the app draws: a
family (one of eight moods) and a hue between -30 and 30 (migration `054`).
`source` and the cover are immutable: they are set on creation and `PATCH`
ignores them. An AI playlist requires a cover and a user playlist cannot have
one; the model enforces it (422) and CHECKs back it up. `library_entries`
carries the cover so `GET /library` can draw it; its own `source` column keeps
its older meaning (own vs saved). The public share does not change.

**Creating a playlist with tracks compensates, it does not use an RPC.**
`POST /playlists` accepts the first tracks. It creates the playlist and loads
them through the existing bulk path; if the load fails, it deletes the
playlist it just created and re-raises the original error. If the deletion
also fails, it is logged with the playlist id and the original error still
reaches the client. An RPC that creates and loads in one transaction would
need a second copy of the ordering and dedup rules that `add_tracks` already
has.

**The feedback stores the prompt during the beta.** The row keeps the prompt
(up to 500 characters) next to the vote or mood, the provider, the model and the
counts of tracks asked for and found, because without it a bad result cannot
be read. It is stored only for the beta and removed or reduced when the beta
ends; it is never logged and never returned. The table has RLS and no policy,
and `anon` and `authenticated` have no privilege on it: only the backend
writes, as with `error_logs`. There is no read endpoint; the team reads the
table in Supabase. `user_id` follows the user on delete; `playlist_id` becomes
null when the playlist is deleted and the row stays.

## Alternatives rejected

- **A proxy that holds the AI keys in the back.** It would make the back a
  custodian of secrets and a paid dependency, with costs and abuse to limit,
  for no gain: the device can call the model itself.
- **Reuse `search()` for each item.** It always makes three provider calls
  (songs, albums, artists) and a list of 50 would make 150.
- **A limiter that fails closed.** A Redis outage would take the endpoint
  down, against the rule 006 sets for the cache. The cost of failing open is
  written above.
- **An RPC that creates the playlist and loads its tracks.** See above: it
  would duplicate the rules of the bulk add, and compensation keeps one path.
- **Extract the thread pool helper of recommendations and onboarding to
  `core/`.** `docs/api/onboarding.md` already leaves that for its own issue,
  because it would change both services and the targets their tests patch.
  `core/parallel.py` has the same semantics and only this endpoint uses it.
- **Match the artist by substring.** `Beyonce` would match `Beyonce Knowles`
  and any title that contains the name; a wrong song in a playlist is worse than
  a missing one.
- **Count the feedback limit in Redis too.** The rows are there to count, and
  the count survives a Redis restart.

## Consequences

- Applying `054` and then `055` has to come before deploying the code:
  without `054`, `/playlists`, `/library` and the playlist share answer 502;
  without `055`, `POST /ai/feedback` does. The migrations alone break nothing.
- With Redis down, `POST /ai/resolve-tracks` pays up to three socket timeouts
  (limit, read, write), one more than 006 accepts for the cached endpoints, and
  has no limit.
- The artist is matched by the parts of the credit, so a request for `Earth,
  Wind & Fire` can be answered by a result whose artist is `Fire`. Known limit,
  accepted: the title must match as well, which keeps the risk low.
- A search the rules reject (no audio row of that artist) is cached as not
  found for an hour: a change in the provider's ranking takes up to an hour to
  show.
- `LibraryEntry.source` and `Playlist.source` share a name and mean different
  things; the two API pages say so.
- The prompt in `ai_feedback` is personal data of the beta; deciding when it
  goes is a task of the end of the beta.
- The shape of the query (`"{artist} {title}"`) is validated only with real
  data, not by the tests.
