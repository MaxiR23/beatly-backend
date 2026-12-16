# db/migrations

Versioned SQL for the Beatly database. Source of truth for recreating the
new prod database. Two kinds of file live here:

- 001-009 are the baseline: `pg_get_functiondef` and `pg_get_triggerdef`
  exports run on 2026-07-28, verbatim text of what was running in Supabase
  at that point (except 001, which also includes the constraint applied by
  hand on 2026-07-27).
- 010 onwards are forward changes, authored here and applied to Supabase,
  with two exceptions that were never applied to the live database and
  only run when building a new one: 017, a `pg_dump` of the `public`
  schema that a new database starts from, and 024, which declares a
  trigger the live database already has from 009. Their entries below say
  how. Apart from 017, they are not exports, so a later file can supersede
  part of an earlier one — the current state of a function is its last
  file, not its first.

Applied migrations are never edited. A statement in one that a later file
made obsolete is corrected here, not in the file.

A new database is built locally with `db/local/apply_migrations.sh` (#176),
which applies `017` and every later numbered file, in order, as
`supabase_admin` (`017` alters the default privileges of `supabase_admin`,
which `postgres` is not allowed to do) and drops the `CREATE SCHEMA public;`
line from the stream without editing `017`. The `integration` job of CI runs
it on every pull request, so every new migration has to apply cleanly on a
fresh database after the previous ones.

Generated data backfills that are meant to be regenerated and re-applied
on purpose are not migrations and do not live here: they live in
`db/backfills/`, with their own README. The first one is
`playlist_tracks_order_key.sql`, filled in by `027` below. Since `029`
(#137) that file, its generator and its test no longer exist; see
`db/backfills/README.md`.

## Files

- `001_playlist_tracks_unique_and_add_rpc.sql` — `ux_playlist_track` constraint + `add_playlist_track` RPC (issue #52).
- `002_shared_updated_at.sql` — generic `updated_at` helpers (duplicates of each other, see note inside). Since `026`, only `update_updated_at()` is live: `update_updated_at_column()` was dropped and the "candidates for unification" note inside is resolved.
- `003_profiles_auth.sql` — `handle_new_user`, role helpers, `prevent_role_self_update`.
- `004_playlists.sql` — live playlists-domain functions (`move_playlist_track`, `get_owned_playlists_with_track`, thumbnails, `updated_at` bumps, library cleanup).
- `005_playlists_positions.sql` — old position mechanism. `playlist_tracks_reorder` is ACTIVE (see file comment and 009), and this body is the live one again: 013 restored it verbatim after an attempt to lock the parent inside it. The other two, `move_track_position` and `update_positions`, were dead and are dropped in 010 — kept here as history, not as the current schema. CORRECTED 2026-09-23 (#135): `trg_playlist_tracks_reorder` is disabled live (`tgenabled = D`, `017` line 2133, measured again on 2026-09-23, ADR 007) — it is not ACTIVE, and nothing keeps `position` contiguous on delete; see finding 3. Since `029` (#137) `playlist_tracks_reorder` no longer exists.
- `006_genre.sql` — genre thumbnails + `track_count` trigger.
- `007_activity_stats.sql` — weekly aggregation, active-user helpers, `play_events` purge.
- `008_recommendations_feed.sql` — featured, listen again, replay, recommended playlists.
- `009_triggers.sql` — all trigger bindings, verified against the live DB (10 triggers incl. `on_auth_user_created` on `auth.users`; Supabase-internal triggers excluded). `026` repoints `update_genre_playlists_updated_at` (line 38) to `update_updated_at()`; the binding in this file is history. Since `029` (#137) the `trg_playlist_tracks_reorder` binding (line 31) is history too.
- `010_drop_dead_position_helpers.sql` — drops `move_track_position` and `update_positions` (dead code, legacy app retired).
- `011_add_playlist_tracks_bulk.sql` — set-based bulk add RPC: one atomic round trip for N tracks, dedupe + skip-existing + contiguous positions inside (#55). Its header justifies the `ON CONFLICT` as a safety net for "writers that do not take the playlist lock (e.g. the single-add RPC)" — that describes the state before 012. Since 012 every writer takes the parent lock, so the clause is a pure belt-and-braces now, not a live race. The file itself is left verbatim.
- `012_add_playlist_track_lock.sql` — `add_playlist_track` acquires the parent playlist row lock before inserting: consistent lock order with the bulk RPC, fixes a deadlock found in review (#55).
- `013_playlist_write_protocol.sql` — THE write protocol: every `playlist_tracks` writer is an RPC that locks the parent row first. Reverts the trigger-level lock attempt (restoring `playlist_tracks_reorder` to its 005 body), adds the lock to `move_playlist_track`, and adds `remove_playlist_track` to replace the service's direct DELETE (#55 review).
- `014_add_playlist_track_not_found.sql` — add_playlist_track answers playlist_not_found when the playlist vanished mid-request, aligning it with bulk/remove (#63).
- `015_user_likes_updated_at_trigger.sql` — binds the existing `update_updated_at()` function as a BEFORE UPDATE trigger on `user_likes`, so an unlike or a re-like (the ON CONFLICT DO UPDATE path of the upsert) bumps `updated_at` and is picked up by `GET /likes/sync` (#75). Trigger binding only — no schema change.
- `016_library_items_and_bug_reports_updated_at_triggers.sql` — binds the existing function `update_updated_at()` as a trigger BEFORE UPDATE on `library_items` and `bug_reports`, so the idempotent `POST /library` and the `PATCH /bug-reports/{report_id}` move `updated_at` (#85); trigger binding only, no schema change.
- `017_schema_baseline.sql` — full `pg_dump --schema-only` of the `public` schema, taken on 2026-09-04: 19 tables, 38 `CREATE INDEX` plus 2 `CREATE UNIQUE INDEX` and their constraints, 32 RLS policies spread over 16 tables, with `ENABLE ROW LEVEL SECURITY` on all 19 — `error_logs`, `feed_current` and `release_sync_errors` have RLS on and zero policies, which is deny-all for anyone but `service_role`, 28 functions and 12 triggers (#88). Being a dump of the live database, it carries the current state of everything 001-016 left in `public` — the functions and triggers declared in 002, 009, 015 and 016, the `ux_playlist_track` constraint of 001 plus `ux_playlist_pos`, which no file from 001 to 016 ever declared (004 and 013 only `SET CONSTRAINTS` on it) and which 017 versions for the first time, the functions of 003-008 and the RPCs as 011-014 left them, and correctly without the two helpers 010 dropped. Those files stay as the history of how the schema got here; they are not applied again. From 017 on, a new database starts from this baseline instead of walking 001-016 function by function. One exception, and it matters: `on_auth_user_created` (009) sits on `auth.users`, outside the `public` schema, so it is NOT in this dump — a database built from 017 alone creates no `profiles` row on signup. `024` declares that trigger, so a database built from 017 onwards gets it without reaching back to 009. Operational caveats: it is a baseline, not a forward change, so it contains `CREATE SCHEMA public`, which fails against any database where the public schema already exists — including a fresh Supabase project, which already ships one, and any database created from template1, so that statement has to be skipped or adapted at run time; the file is never run against the live database. It also targets a new Supabase project, not a bare Postgres — it references `auth.users`/`auth.uid()`, grants to `anon`/`authenticated`/`service_role`, calls `gen_random_uuid()` with no `CREATE EXTENSION`, and is wrapped in the psql `\restrict`/`\unrestrict` meta-commands, which fail outside psql.
- `018_move_playlist_track_owner_check.sql` — `move_playlist_track` is `SECURITY DEFINER` and so bypasses RLS; 017's `anon` revoke (finding 7) closed that role's hole but left the `GRANT ... TO authenticated` in place, and the function never checked who was calling it. The new body treats `auth.uid() IS NULL` as a trusted caller — this backend only ever calls the RPC with the service-role client, so that is every legitimate call it makes — and only compares against `playlists.owner_id` when there is a real user JWT behind the call, returning `forbidden` on a mismatch. Also adds the `playlist_not_found` branch that `add_playlist_track` (014) and `remove_playlist_track` (013) already had, and adds `SET search_path TO 'public'`, matching `is_admin`, `handle_new_user`, `prevent_role_self_update`, `is_developer_or_higher` and `is_tester_or_higher`. The signature is unchanged, so the `GRANT`/`REVOKE` already applied in 017 keep covering the function without needing to be reapplied (#90). Since `#143`, the backend calls this RPC with the user-scoped client, so the owner check runs on every call from the API. The `auth.uid() IS NULL` branch is reached only by `service_role` and `postgres`: `anon` has no `EXECUTE` on this function (`017`, repeated in `028`).
- `019_get_playlist_duration_total.sql` — `get_playlist_duration_total(p_playlist_id uuid)`, a read-only RPC for `GET /playlists/{playlist_id}`'s `total_duration_seconds`. Sums `tracks.duration_seconds` over the `playlist_tracks JOIN tracks` join, with no `.limit()` — it covers every track in the playlist, not just the up-to-1000 rows `_list_playlist_tracks()` reads. Returns `bigint`, the natural type of `SUM()` over an `integer` column, rather than casting back to `integer` and risking an overflow failure for no benefit. Wraps the sum in `COALESCE(..., 0)` so a playlist with no tracks answers `0`, not `NULL` — `SUM()` over zero rows is `NULL` otherwise. `SECURITY INVOKER` (the default, not declared): the backend calls it with the service-role client, which already bypasses RLS, so there is nothing to elevate, and staying invoker keeps a direct `authenticated` caller bound by the `playlist_tracks` visibility policy. Carries `SET search_path TO 'public'`, the bare form used by the five `017` `SECURITY DEFINER` helpers, not `018`'s `'public', 'pg_temp'` — this function creates no temp table and both relations it touches are schema-qualified (#94). Since `#143`, the authenticated `GET /playlists/{playlist_id}` route calls this RPC with the user-scoped client, not `service_role`; the function stays `SECURITY INVOKER` and returns the same result either way, because `"playlist_tracks readable by playlist visibility"` and the other policies it depends on cover the same rows the RPC's own parameter filter already scoped — only the "service-role" framing in the paragraph above is now historical. `019` itself is not edited.
- `020_get_liked_tracks_duration_total.sql` — `get_liked_tracks_duration_total(p_user_id uuid)`, a read-only RPC for `GET /playlists/liked`'s `total_duration_seconds`. Not a generalization of `019`: that function's join and filter are fixed to `playlist_tracks`/`playlist_id`, an applied migration is never edited, and this domain's shape is different, so it is a new function rather than a shared one. Sums `tracks.duration_seconds` over `user_likes JOIN tracks ON tracks.track_id = user_likes.track_id` — the real foreign key, `user_likes_track_id_fkey`, which is on the provider id, unlike `playlist_tracks.track_id`, which is the catalog uuid — filtering `user_likes.user_id = p_user_id AND user_likes.deleted_at IS NULL` so a soft-deleted (unliked) row does not count. Same `RETURNS bigint` and `COALESCE(..., 0)` reasoning as `019`, same explicit-parameter-over-`auth.uid()` reasoning as `019`/`get_owned_playlists_with_track` (the service-role client makes `auth.uid()` null), same `SECURITY INVOKER` default (the "user_likes readable by owner" policy already scopes a direct `authenticated` caller to their own likes), and the same bare `SET search_path TO 'public'` as `019` (#112). Since `#143`, the authenticated `GET /playlists/liked` route calls this RPC with the user-scoped client, not `service_role`; same note as `019`'s: still `SECURITY INVOKER`, same result, because the `SELECT` policies it depends on cover the same rows its own `p_user_id` parameter already scoped. `020` itself is not edited.
- `021_pin_search_path_security_definer.sql` — adds or replaces `SET search_path TO 'public', 'pg_temp'` on the seven `SECURITY DEFINER` functions of `017` that did not already have it in that exact form: `get_active_users_in_period`, `get_users_with_weekly_stats`, `handle_new_user`, `is_admin`, `is_developer_or_higher`, `is_tester_or_higher`, `prevent_role_self_update`. Bodies, signatures, `RETURNS`, `LANGUAGE`, volatility and `SECURITY DEFINER` are unchanged from `017`; no `GRANT`/`REVOKE` — none of the seven signatures changes, so the privileges `017` already applied, including the `GRANT ... TO anon` still in place on five of them (finding 7(a); untouched here, closed by 025), keep covering the function. A new file, not an edit, because `017` is already applied. `get_active_users_in_period` and `get_users_with_weekly_stats` had no `SET search_path` at all and reference `play_events`/`user_weekly_stats` unqualified, so for those two `pg_temp` last is a real close, the same class of hole `018` closed for `move_playlist_track`; the other five already had `SET search_path TO 'public'` with every relation and function they touch schema-qualified, so for those five it is preventive hardening. `move_playlist_track` does not appear here: `018` already gave it `'public', 'pg_temp'` (#120). Since `031` (#143), the "After applying" query below returns 9 rows, not 8 — see that paragraph. Since `039` (#189), 11 rows. `025`'s own privileges query, which filters the same `pg_proc` rows on `prosecdef`, changes the same way for the same reason; that is noted separately in `025`'s entry.

  Before applying, check for drift: for each of the seven, `select pg_get_functiondef('public.<function>(<args>)'::regprocedure);` against its `017` definition should differ only in header layout (`pg_get_functiondef` renders one clause per line and uses the `$function$` tag) and in `\r` — `017`'s dumped bodies are CRLF, this file's are LF, with no semantic effect since no literal in any of the seven spans more than one line. A mechanical version of the same check:
  `select proname, md5(replace(prosrc, E'\r', '')) from pg_proc where pronamespace = 'public'::regnamespace and proname in ('get_active_users_in_period', 'get_users_with_weekly_stats', 'handle_new_user', 'is_admin', 'is_developer_or_higher', 'is_tester_or_higher', 'prevent_role_self_update') order by proname;`
  should return, in that order: `1b435a88ec06e3ef853e1c754cceb263`, `3c42376281f55fd794f5a0212ffa12a1`, `0116b80787691d27df210124014495f2`, `be12ec6bdb2a29375671edaacfe6623c`, `4d51f3d67931449acd50c3c4c198084b`, `4170498489896f517bd8fa74d3e117d9`, `483f4ab9616aa69dfaf34e6d7c4cf3a1`. Each value is the md5 of that function's `017` body — the exact `prosrc` Postgres stores for it, `\r` stripped — computed with this shell recipe, which mirrors `replace(prosrc, E'\r', '')` on the SQL side. Run from the repo root (macOS ships `md5`; Linux ships `md5sum`, which prints the hash followed by `  -`, so take the first field):

  ```sh
  extract() { awk -v fn="FUNCTION public.$2(" 'index($0, fn) && /^CREATE/ {hit=1; next} hit && /AS \$\$/ {body=1; next} body && /^\$\$;/ {exit} body {print}' "$1"; }
  for f in get_active_users_in_period get_users_with_weekly_stats handle_new_user is_admin is_developer_or_higher is_tester_or_higher prevent_role_self_update; do
    printf '%s  ' "$f"
    { printf '\n'; extract db/migrations/017_schema_baseline.sql "$f" | tr -d '\r'; } | md5 -q   # Linux: | md5sum | cut -d' ' -f1
  done
  ```

  `extract` prints every line strictly between the `AS $$` line and the closing `$$;` line for the named function — `017`'s `prosrc` with the wrapping `$$` markers removed, still carrying the `\r` line endings `017`'s dump has. `tr -d '\r'` is the shell-side match for `replace(prosrc, E'\r', '')`. The `printf '\n'` before it puts back the newline that sits between `AS $$` and the first body line in the live `prosrc` — `extract` consumes that line while matching `AS $$` and never prints it, so the newline has to be added back once, not twice: none of the seven bodies opens with a blank line of its own. Recompute with this recipe rather than trust the values above blindly if `017`'s text ever needs re-reading; they were produced by it. If the live database differs in anything beyond `search_path` and line endings, that is drift to treat as a new finding, not something to apply `021` over.

  After applying, verify with
  `select proname, proconfig from pg_proc where pronamespace = 'public'::regnamespace and prosecdef order by proname;`
  which should return exactly eight rows — the seven above plus `move_playlist_track` — every one with `proconfig = {"search_path=public, pg_temp"}` (`pg_temp` last, none `NULL` or any other value). Since `031` (#143) this returns nine rows, not eight: the eight above plus `cleanup_library_on_playlist_delete`, which `031` makes `SECURITY DEFINER` with the same pinned `search_path` this file gives the other seven. Since `039` (#189) it returns eleven rows: the nine above plus `cleanup_recents_on_playlist_delete` and `sync_recents_on_playlist_rename`, both created `SECURITY DEFINER` with the same pinned `search_path`.
- `022_translate_function_body_comments.sql` — translates the Spanish comments inside the bodies of four functions to English: `add_playlist_track`, `aggregate_user_weekly_stats` and `playlist_tracks_reorder` (current body in `017`), and `move_playlist_track` (current body in `018`; `019`-`021` do not redefine it). 18 comments (19 lines) change from Spanish to English, one comment at a time; everything else — signature, `RETURNS`, `LANGUAGE`, volatility, `SECURITY DEFINER`, `SET search_path` (present only on `move_playlist_track`, unchanged since `018`, `'public', 'pg_temp'`) and logic — stays byte-for-byte the same as the source. A new file, not an edit to `017` or `018`, because both are already applied. No `GRANT`/`REVOKE`: none of the four signatures changes, so the privileges `017` (and, for `move_playlist_track`, `018`) already applied keep covering the function. `aggregate_user_weekly_stats` is the only one of the four whose `017` body is CRLF; `prosrc` moves from `\r\n` to `\n` for it once this is applied, with no semantic effect since no literal in that function spans more than one line, same reasoning as `021` (#56).

  Before applying, check for drift, same pattern as `021`:
  `select proname, md5(replace(prosrc, E'\r', '')) from pg_proc where pronamespace = 'public'::regnamespace and proname in ('add_playlist_track', 'aggregate_user_weekly_stats', 'move_playlist_track', 'playlist_tracks_reorder') order by proname;`
  should return, in that order: `90e78224c697e82d2e1d4160bb856a41`, `7bf973e66731c3872210ef67bc97af6a`, `5575b0ee42545dde87538ad366277789`, `9d0d491876798bf6d90d12093a96d533`. Computed with this recipe, run from the repo root:

  ```sh
  extract() { awk -v fn="FUNCTION public.$2(" 'index($0, fn) && /^CREATE/ {hit=1; next} hit && /AS \$(function)?\$/ {body=1; next} body && /^\$(function)?\$;/ {exit} body {print}' "$1"; }
  printf 'add_playlist_track  '; { printf '\n'; extract db/migrations/017_schema_baseline.sql add_playlist_track | tr -d '\r'; } | md5 -q   # Linux: | md5sum | cut -d' ' -f1
  printf 'aggregate_user_weekly_stats  '; { printf '\n'; extract db/migrations/017_schema_baseline.sql aggregate_user_weekly_stats | tr -d '\r'; } | md5 -q
  printf 'move_playlist_track  '; { printf '\n'; extract db/migrations/018_move_playlist_track_owner_check.sql move_playlist_track | tr -d '\r'; } | md5 -q
  printf 'playlist_tracks_reorder  '; { printf '\n'; extract db/migrations/017_schema_baseline.sql playlist_tracks_reorder | tr -d '\r'; } | md5 -q
  ```

  The only difference from `021`'s recipe: `extract`'s regex accepts both `$$` and `$function$` as the body delimiter, because `move_playlist_track`'s source (`018`) already uses `$function$`, not `017`'s `$$`. The `printf '\n'`, the `tr -d '\r'`, and everything else about what the recipe matches on the SQL side are the same as `021`'s explanation above; not repeated here. If the live database differs in anything beyond line endings, that is drift to treat as a new finding, not something to apply `022` over.

  After applying, verify with the same query pointed at the same four functions; it should return `2e3ddcc187a6ff31763ac29800ca6472`, `276126802a74e6b2f6d83ece0296eb4f`, `9d8cee730a34ea41e5600525a62e6bef`, `43cbfc771352861b14e34d141636f2d3`, in that order — different from the pre-apply values above, because the comments changed — computed with the same recipe pointed at `022` instead of `017`/`018`.

  `select proname, prosecdef, provolatile, proconfig from pg_proc where pronamespace = 'public'::regnamespace and proname in ('add_playlist_track', 'aggregate_user_weekly_stats', 'move_playlist_track', 'playlist_tracks_reorder') order by proname;`
  before and after applying `022` should both return `move_playlist_track` with `prosecdef = true` and `proconfig = {"search_path=public, pg_temp"}`, the other three with `prosecdef = false` and `proconfig` `NULL`, all four with `provolatile = 'v'` — same criterion as the md5 check above: if it does not return that before applying, that is drift, and `022` does not apply over it.

  `select tgenabled from pg_trigger where tgname = 'trg_playlist_tracks_reorder';` before and after applying `022` should return the same value — `CREATE OR REPLACE FUNCTION` does not change a trigger's enabled state. `017`'s dump has this trigger `DISABLE`d (line 2133); this entry does not assert whether that is still the live state.
- `023_align_genre_playlist_thumbnail_filters.sql` — adds
  `AND t.thumbnail_url <> ''` to the `WHERE` of **two** functions that
  build thumbnail mosaics over `genre_playlist_tracks JOIN tracks`:
  `get_playlist_thumbnails` (current body in `017`; `018`-`022` do not
  touch it) and `recommend_playlists_by_history` (current body in `017`,
  identical to `008`'s once `\r` is normalized; `018`-`022` do not touch
  it either). This leaves all three functions in the repo that filter
  `tracks.thumbnail_url` with the same two conditions; the third,
  `get_user_playlist_thumbnails`, already had both since `004` and is not
  touched. Bodies copied verbatim except for that one line and the `\r`,
  normalized to LF same as `021`/`022`, with no semantic effect. A new
  file, not an edit to `006`/`008`/`017`, because all three are already
  applied. No `GRANT`/`REVOKE`: neither signature changes, so the
  privileges `017` already applied (lines 2754-2759 for one, 2874-2876
  for the other) keep covering them. `public.tracks.thumbnail_url` is
  `NOT NULL` (`017` line 1429), so the existing `IS NOT NULL` never
  discarded anything in either function and it is the `<> ''` that closes
  the gap. `recommend_playlists_by_history` has no caller in the backend
  yet: this is a preventive fix. Volatility: `get_playlist_thumbnails`
  stays `STABLE`, `recommend_playlists_by_history` stays `VOLATILE`;
  neither is `SECURITY DEFINER` (#125).

  One migration, two objects: if the drift check below passes for one
  function and fails for the other, `023` does not apply — the file is
  atomic in practice because the owner runs it whole. Applying `023`
  with drift on only one of the two would silently overwrite a hand-made
  change in Supabase on the other.

  Before applying, check for drift, same pattern as `021`/`022`, one
  query for both:

  ```
  select proname, md5(replace(prosrc, E'\r', '')) from pg_proc where pronamespace = 'public'::regnamespace and proname in ('get_playlist_thumbnails', 'recommend_playlists_by_history') order by proname;
  ```

  should return, in that order, `f90575432fc0b2d9e6f7445503fd483b` and
  `17db2963afb70fcf4fb7b446ce937c9e`, the md5 of the `017` bodies without
  `\r`, computed with the same `extract` recipe already written above in
  the `022` entry — referenced the way `022` references `021`'s, not
  repeated in full:

  ```sh
  extract() { awk -v fn="FUNCTION public.$2(" 'index($0, fn) && /^CREATE/ {hit=1; next} hit && /AS \$(function)?\$/ {body=1; next} body && /^\$(function)?\$;/ {exit} body {print}' "$1"; }
  printf 'get_playlist_thumbnails  ';        { printf '\n'; extract db/migrations/017_schema_baseline.sql get_playlist_thumbnails | tr -d '\r'; } | md5 -q   # Linux: | md5sum | cut -d' ' -f1
  printf 'recommend_playlists_by_history  '; { printf '\n'; extract db/migrations/017_schema_baseline.sql recommend_playlists_by_history | tr -d '\r'; } | md5 -q
  ```

  The recipe needs no new variant: `get_playlist_thumbnails` and
  `recommend_playlists_by_history` both use the `$$` delimiter in `017`,
  which `extract` already accepts since `022`.

  And the structural invariant, same idea as `022`'s second query:

  ```
  select proname, prosecdef, provolatile, proconfig from pg_proc where pronamespace = 'public'::regnamespace and proname in ('get_playlist_thumbnails', 'recommend_playlists_by_history') order by proname;
  ```

  before and after should both return the two rows with `prosecdef =
  false` and `proconfig` `NULL`, `get_playlist_thumbnails` with
  `provolatile = 's'` and `recommend_playlists_by_history` with
  `provolatile = 'v'`. If the hash or these values do not match before
  applying, that is drift to report as a new finding, not something to
  apply `023` over.

  After applying, verify with the same md5 query pointed at the same two
  functions: it should now return `6b7744c307095b2c8ba88a945a82ac0d` and
  `dbeded673cccd3c4d3ffa101d6d44127`, in that order (the `replace(prosrc,
  E'\r', '')` is a no-op, because the new bodies are LF), computed with
  the same recipe pointed at `023` instead of `017`. Plus the parity
  check, which reads without computing anything and now covers all three
  functions:

  ```
  select proname,
         prosrc like '%thumbnail_url IS NOT NULL%' as has_null_filter,
         prosrc like '%thumbnail_url <> ''''%'   as has_empty_filter
  from pg_proc
  where pronamespace = 'public'::regnamespace
    and proname in ('get_playlist_thumbnails', 'get_user_playlist_thumbnails', 'recommend_playlists_by_history')
  order by proname;
  ```

  should return three rows, all three with `has_null_filter` and
  `has_empty_filter` `true`.
- `024_on_auth_user_created_trigger.sql` — declares `on_auth_user_created` `AFTER INSERT ON auth.users FOR EACH ROW EXECUTE FUNCTION public.handle_new_user()`, the one binding `017` cannot carry because it dumps only the `public` schema, so a database built from `017` onwards creates the `profiles` row on signup without reaching back to `009` (#127). Trigger binding only — no schema change: `handle_new_user()` is already versioned (`017`, current body in `021`) and is not redefined here; no `GRANT`/`REVOKE`, since a `CREATE TRIGGER` needs none and the function keeps the privileges `017` applied. Same trigger as `009` line 13 and as the definition read from the live database on 2026-09-22 — name, table, event, `FOR EACH ROW` and function; the only textual difference is that the function is schema-qualified here, where `pg_get_triggerdef` rendered it bare, and `017` defines it in `public`. This file was not applied to the live database and is never applied there: the trigger already exists there, it is what `009` exported. It only runs when building a new database from `017` onwards. It is a plain `CREATE TRIGGER`, with no guard and no defensive DDL — no `DROP TRIGGER IF EXISTS`, no `CREATE OR REPLACE` — so if it is ever run against the live database by mistake it fails with `42710` (trigger already exists) and changes nothing; that failure is accepted, on purpose.
- `025_revoke_anon_execute_scope_helper_policies.sql` — revokes `EXECUTE`
  from `PUBLIC` and from `anon` on the five `SECURITY DEFINER` functions
  `017` left open: `handle_new_user`, `prevent_role_self_update`,
  `is_admin`, `is_developer_or_higher`, `is_tester_or_higher` (`017`
  lines 2793, 2811, 2820, 2829, 2856 each carry `GRANT ALL ... TO anon`
  and no `REVOKE ... FROM PUBLIC`). `017` closed the three it closed on
  its own (`move_playlist_track`, `get_active_users_in_period`,
  `get_users_with_weekly_stats`, lines 2721, 2784, 2838) with a single
  `REVOKE ALL ... FROM PUBLIC` line each and no `GRANT ... TO anon`;
  these five do carry that grant, so closing them needs two lines each:
  `FROM PUBLIC` and `FROM anon`. Also scopes to `authenticated`, with `ALTER POLICY
  ... TO authenticated`, the six RLS policies on `bug_reports` and
  `profiles` that call `is_admin()`, `is_developer_or_higher()` or
  `is_tester_or_higher()` (`017` lines 2313-2348) — a policy expression
  runs with the privileges of the role running the query, not the
  policy's own role, so revoking `anon`'s `EXECUTE` without scoping these
  policies would turn a query from `anon` against `profiles`/
  `bug_reports` from an empty result into `permission denied for
  function`. `ALTER POLICY` changes only the policy's `roles`; name,
  command and `USING`/`WITH CHECK` are untouched, so the predicates stay
  identical to `017`. The other three policies on the same two tables
  (`Users can update own profile`, `Users can view own profile`, `Users
  can view own reports`, `017` lines 2355, 2362, 2369) are left without
  `TO` on purpose — they compare `auth.uid()` to the row directly and
  call no helper, so the `REVOKE` does not affect them; uniforming their
  role declaration is a separate, out-of-scope change. The file's order
  is required and has no exception: the six `ALTER POLICY` statements run
  before the ten `REVOKE`, even outside a single run of this file — if
  the sixteen statements are ever executed loose, one by one, reversing
  that order would give `anon` a window of `permission denied` instead of
  an empty result on `profiles`/`bug_reports`, the exact outcome the
  policy scoping exists to avoid. Run as this file, the whole thing is
  also wrapped in `BEGIN`/`COMMIT`. None of `001`-`024` wraps itself in
  a transaction, and none of the ones applied to the live database
  changes permissions: they create or replace functions, triggers,
  tables and indexes, and `017` — the only file with `GRANT`/`REVOKE` —
  is a baseline never run against live. This file is the first to
  change privileges on the live database, in sixteen separate
  statements: with only the fixed order, a failure partway through
  would leave it safe but incomplete, and a batch of permission
  statements applied halfway is tedious to diagnose. The transaction
  makes it all or nothing. No `GRANT`: none of the five
  signatures changes, so the
  grants to `authenticated` and `service_role` `017` already applied keep
  covering them, same reasoning as `018`, `021` and `022`. No `CREATE OR
  REPLACE`: no function body changes. The two triggers bound to
  `handle_new_user()` and `prevent_role_self_update()`
  (`on_auth_user_created`, `enforce_role_change_permission`) are not
  affected: `CREATE TRIGGER` needs `EXECUTE` from whoever declares the
  trigger, not from whoever fires it by doing the `INSERT`/`UPDATE`. If a
  future migration ever does `DROP` + `CREATE FUNCTION` on one of the
  five, `PUBLIC` gets its default `EXECUTE` back and the default
  privileges `017` sets (line 3111, `ALTER DEFAULT PRIVILEGES FOR ROLE
  postgres IN SCHEMA public GRANT ALL ON FUNCTIONS TO anon`) also hand
  `anon` an explicit grant back; these `REVOKE`s need to be repeated to
  close both — `CREATE OR REPLACE FUNCTION` does not reset either.
  This is a normal migration: applied to the live database, and also run
  when building a new database, after `024` (#129). This closes the
  `GRANT ... TO anon` the `021` entry left in place (finding 7(a)).

  Before applying, check for drift. Four queries, since there is no body
  to md5 — no `CREATE OR REPLACE` here.

  Privileges, derived from `017`'s `GRANT`/`REVOKE` rather than compared
  as text, with `has_function_privilege` per role and function:

  ```
  select p.proname,
         has_function_privilege('anon', p.oid, 'EXECUTE') as anon,
         has_function_privilege('authenticated', p.oid, 'EXECUTE') as authenticated,
         has_function_privilege('service_role', p.oid, 'EXECUTE') as service_role
  from pg_proc p
  where p.pronamespace = 'public'::regnamespace and p.prosecdef
  order by p.proname;
  ```

  should return exactly 8 rows:

  | proname | anon | authenticated | service_role |
  |---|---|---|---|
  | get_active_users_in_period | f | t | t |
  | get_users_with_weekly_stats | f | t | t |
  | handle_new_user | t | t | t |
  | is_admin | t | t | t |
  | is_developer_or_higher | t | t | t |
  | is_tester_or_higher | t | t | t |
  | move_playlist_track | f | t | t |
  | prevent_role_self_update | t | t | t |

  `018`-`024` contain no `GRANT`/`REVOKE` (`018`, `021` and `022` use
  `CREATE OR REPLACE`, which preserves the ACL), so `017` is still the
  source of the privileges expected here. Filtering by `prosecdef` makes
  a ninth `SECURITY DEFINER` function or an overload visible as an extra
  row, and matching by `oid` avoids the ambiguity a name match would have
  with an overload. If the query does not return this table, that is
  drift to report as a new finding, and `025` does not apply over it.

  Policies, comparing `pg_policies` against `017` the same way `021`-`023`
  compare function bodies:

  ```
  set search_path to '';
  select tablename, policyname, permissive, roles, cmd, qual, with_check
  from pg_catalog.pg_policies
  where schemaname = 'public' and tablename in ('bug_reports', 'profiles')
  order by tablename, policyname;
  ```

  should return exactly 9 rows, all `permissive = PERMISSIVE` and `roles
  = {public}`:

  | tablename | policyname | cmd | qual | with_check |
  |---|---|---|---|---|
  | bug_reports | Admins can delete reports | DELETE | public.is_admin() | NULL |
  | bug_reports | Developers and admins can update reports | UPDATE | public.is_developer_or_higher() | NULL |
  | bug_reports | Developers and admins can view all reports | SELECT | public.is_developer_or_higher() | NULL |
  | bug_reports | Testers and above can create reports | INSERT | NULL | ((auth.uid() = reporter_id) AND public.is_tester_or_higher()) |
  | bug_reports | Users can view own reports | SELECT | (auth.uid() = reporter_id) | NULL |
  | profiles | Admins can update all profiles | UPDATE | public.is_admin() | NULL |
  | profiles | Developers and admins can view all profiles | SELECT | public.is_developer_or_higher() | NULL |
  | profiles | Users can update own profile | UPDATE | (auth.uid() = id) | (auth.uid() = id) |
  | profiles | Users can view own profile | SELECT | (auth.uid() = id) | NULL |

  This text is comparable with `017`'s `CREATE POLICY` source: `pg_dump`
  writes `USING (<expr>)`/`WITH CHECK (<expr>)` with `pg_get_expr` under
  an empty `search_path` (`017` line 49,
  `set_config('search_path', '', false)`), and `pg_policies` renders
  `qual`/`with_check` with the same `pg_get_expr`; `set search_path to
  ''` in the same session makes them come out qualified the same way. If
  they come out without `public.` (e.g. `is_admin()`), the `set` did not
  take in that session — repeat the two statements together, that is not
  drift on its own. All 9 rows are listed, not only the 6 the `ALTER
  POLICY`s touch, so the after-applying query can show the 3 `Users
  can ...` policies were not touched. If the before-applying values do
  not match, that is drift to report as a new finding, same criterion as
  `021`-`023`, and `025` does not apply over it.

  Callers, because the two queries above only see the six policies this
  file already knows about — they do not rule out some other policy,
  view or function elsewhere in the database also calling one of the
  three `is_*` helpers, which `anon`'s `REVOKE` would turn from an empty
  result into `permission denied for function`. Two more queries, across
  every schema, not only `public`:

  a) Dependencies `pg_catalog.pg_depend` registers for a policy's or a
  view's expression:

  ```
  select d.classid::regclass as catalog,
         pg_catalog.pg_describe_object(d.classid, d.objid, d.objsubid) as dependent,
         d.refobjid::regprocedure as helper
  from pg_catalog.pg_depend d
  where d.refclassid = 'pg_catalog.pg_proc'::regclass
    and d.refobjid in ('public.is_admin()'::regprocedure,
                       'public.is_developer_or_higher()'::regprocedure,
                       'public.is_tester_or_higher()'::regprocedure)
  order by 2;
  ```

  should return exactly 6 rows, all `catalog = pg_policy`, one per
  policy in the table above that calls a helper — the four on
  `bug_reports` and the two on `profiles` (`017` lines 2313-2348). A row
  with another `catalog` (for example `pg_rewrite`, a view) or a policy
  on another table or schema is drift. (`dependent` may render with or
  without the `public.` prefix depending on `search_path`; judge it by
  catalog, policy name and table, not by that text.)

  b) Calls inside function bodies, which `pg_depend` does not register
  for non-atomic `sql`/`plpgsql` bodies:

  ```
  select p.oid::regprocedure as caller, p.prosecdef
  from pg_catalog.pg_proc p
  where p.prosrc ~ '\m(is_admin|is_developer_or_higher|is_tester_or_higher)\s*\('
    and p.oid not in ('public.is_admin()'::regprocedure,
                      'public.is_developer_or_higher()'::regprocedure,
                      'public.is_tester_or_higher()'::regprocedure)
  order by 1;
  ```

  should return exactly 1 row, `public.prevent_role_self_update()` with
  `prosecdef = t` (`017` line 906, current body `021` line 156 — it runs
  as `postgres`, so the `REVOKE`s below do not affect it). An extra row
  that calls `public.is_*` is drift; an extra row that turns out to be
  an unrelated function using its own identifier with that name, not
  `public.is_*`, is worth noting but is not drift.

  If either (a) or (b) does not return exactly what is described above,
  that is drift to report as a new finding, same criterion as
  `021`-`023`, and `025` does not apply over it.

  After applying, verify with the same four queries. Privileges: 8 rows,
  `anon = f` on all 8, `authenticated = t` and `service_role = t` on all
  8 — `anon = f` under `has_function_privilege` also implies `PUBLIC` has
  no `EXECUTE`, because every role inherits `PUBLIC`'s privileges, so
  this single query covers "none of the eight grants `EXECUTE` to
  `PUBLIC` or to `anon`". Policies: the same 9 rows, `qual`/`with_check`/
  `cmd`/`permissive` unchanged, `roles = {authenticated}` on the six that
  call a helper and `roles = {public}` on the three `Users can ...`
  policies. Callers, (a) and (b): the same rows as before applying —
  `ALTER POLICY` changes only a policy's `roles`, not what it depends on
  or any function body, so neither query's result moves.

  Since `030` (#143), the policy `"Testers and above can create
  reports"` no longer exists — `030` drops it and replaces it with
  `"Users can create own reports"`, which does not call
  `is_tester_or_higher()` — so the Policies query above still returns 9
  rows, but one of them changes: the `bug_reports` INSERT row's
  `policyname` reads `Users can create own reports` and its `with_check`
  reads `(auth.uid() = reporter_id)`, dropping the
  `AND public.is_tester_or_higher()` clause; `roles` stays
  `{authenticated}` (set by this file's own `ALTER POLICY`) and `cmd`
  stays `INSERT`. The other 8 rows are unchanged. And query (a) above
  (dependencies on `is_admin`/`is_developer_or_higher`/
  `is_tester_or_higher`) now returns
  5 rows, not 6: the row for that policy is gone, the other 3
  `bug_reports` rows and the 2 `profiles` rows are unchanged. Since `031`
  (#143), the privileges query above (filtered on `prosecdef`) returns 9
  rows, not 8: the ninth is `cleanup_library_on_playlist_delete`, `anon =
  f`, `authenticated = t`, `service_role = t` — `031` makes it `SECURITY
  DEFINER` and revokes `PUBLIC`/`anon` the same way this file did for the
  other five. Since `032` (#146), the privileges query above reads
  `authenticated = f` on the `get_active_users_in_period` and
  `get_users_with_weekly_stats` rows; `anon` and `service_role` are
  unchanged on both. Since `039` (#189), the privileges query above returns 11 rows: `cleanup_recents_on_playlist_delete` and `sync_recents_on_playlist_rename`, both `anon = f`, `authenticated = t`, `service_role = t`.
- `026_unify_updated_at_trigger_functions.sql` — repoints
  `update_genre_playlists_updated_at` to `public.update_updated_at()`
  (same name, table, `BEFORE UPDATE` and `FOR EACH ROW` as `017` line
  2147) and drops `public.update_updated_at_column()`. With this,
  `update_updated_at()` serves all five tables that bump `updated_at`:
  `bug_reports`, `genre_playlists`, `library_items`,
  `upcoming_releases` and `user_likes`. No observable change: `NOW()`
  and `now()` are the same function. A new file, not an edit to `002`,
  `009` or `017`, because all three are already applied. Repoint
  before drop, no `CASCADE`, no guards (`IF EXISTS`, `CREATE OR
  REPLACE TRIGGER`) — same reasoning as the entries above: the trigger
  depends on the function (`DROP FUNCTION` without `CASCADE` would
  fail otherwise), and drift has to fail loudly rather than be masked.
  Wrapped in `BEGIN`/`COMMIT`, the second file to use a transaction
  after `025` — here so a `CREATE TRIGGER` failure right after `DROP
  TRIGGER` cannot leave `genre_playlists` without its `updated_at`
  bump. No `GRANT`/`REVOKE`: `update_updated_at()`'s signature is
  unchanged, so the grants `017` already applied to it (lines
  2901-2903) keep covering it, same reasoning as `018`, `021`, `022`
  and `025`; the grants on `update_updated_at_column()` (`017` lines
  2910-2912) disappear with the `DROP`. `storage.update_updated_at_column`
  is a different, Supabase-managed function of the same name on
  `storage.objects`; it is not touched, and each query below filters
  by schema for that reason — comparing by `proname` alone would make
  it look like a consumer of the function this file drops. This is a
  normal migration: it applies to the live database and also runs
  when building a new database from `017` onwards, after `024` and
  `025` (#131). Closes finding 1.

  Before applying, check for drift. Four queries.

  (1) Current binding, comparable with `017` line 2147:

  ```
  set search_path to '';
  select t.tgname, t.tgenabled, pg_catalog.pg_get_triggerdef(t.oid) as def
  from pg_catalog.pg_trigger t
  join pg_catalog.pg_class c on c.oid = t.tgrelid
  join pg_catalog.pg_namespace n on n.oid = c.relnamespace
  where n.nspname = 'public' and c.relname = 'genre_playlists'
    and not t.tgisinternal
  order by t.tgname;
  ```

  should return exactly 1 row, `update_genre_playlists_updated_at`,
  `tgenabled = O`, `def` = `CREATE TRIGGER
  update_genre_playlists_updated_at BEFORE UPDATE ON
  public.genre_playlists FOR EACH ROW EXECUTE FUNCTION
  public.update_updated_at_column()` (`017` line 2147 without the
  trailing `;`). If it comes back without `public.`, the `set` did not
  take in that session — run the two statements together; that alone
  is not drift, same note as `025`. `017` declares no other
  non-internal trigger on `genre_playlists`
  (`trigger_update_genre_playlist_track_count` is on
  `genre_playlist_tracks`, a different table).

  (2) Every trigger, in any schema, that runs either of the two
  `public` functions:

  ```
  select p.proname, n.nspname as table_schema, c.relname, t.tgname
  from pg_catalog.pg_trigger t
  join pg_catalog.pg_proc p on p.oid = t.tgfoid
  join pg_catalog.pg_namespace pn on pn.oid = p.pronamespace
  join pg_catalog.pg_class c on c.oid = t.tgrelid
  join pg_catalog.pg_namespace n on n.oid = c.relnamespace
  where pn.nspname = 'public'
    and p.proname in ('update_updated_at', 'update_updated_at_column')
    and not t.tgisinternal
  order by p.proname, n.nspname, c.relname;
  ```

  should return exactly 5 rows: `update_updated_at` on `public` /
  `bug_reports` / `bug_reports_updated_at`, `public` / `library_items`
  / `library_items_updated_at`, `public` / `upcoming_releases` /
  `releases_updated_at`, `public` / `user_likes` /
  `user_likes_updated_at`, and `update_updated_at_column` on `public`
  / `genre_playlists` / `update_genre_playlists_updated_at` — from
  `017` lines 2075, 2089, 2103, 2147 and 2154. The `pn.nspname =
  'public'` filter excludes the trigger on `storage.objects`.

  (3) Every object that depends on the function being dropped, not
  only triggers:

  ```
  set search_path to '';
  select d.classid::regclass as catalog,
         pg_catalog.pg_describe_object(d.classid, d.objid, d.objsubid) as dependent,
         d.deptype
  from pg_catalog.pg_depend d
  join pg_catalog.pg_proc p on p.oid = d.refobjid
  join pg_catalog.pg_namespace pn on pn.oid = p.pronamespace
  where d.refclassid = 'pg_catalog.pg_proc'::regclass
    and pn.nspname = 'public' and p.proname = 'update_updated_at_column';
  ```

  should return exactly 1 row: `catalog = pg_trigger`, `dependent =
  trigger update_genre_playlists_updated_at on table
  public.genre_playlists`, `deptype = n`. Filters by name and schema,
  not `::regprocedure`, so the same query can run again after
  applying, once the function no longer exists. No need to also
  search inside function bodies (`025` did, for its `prosrc` case): a
  function that `RETURNS trigger` only runs as a trigger, and calling
  it directly errors out.

  (4) Inventory of functions with either name in `public` and
  `storage`, with the body of the `public` ones normalized:

  ```
  select p.oid, n.nspname, p.proname,
         pg_catalog.pg_get_function_identity_arguments(p.oid) as args,
         p.prosecdef, p.proconfig,
         case when n.nspname = 'public'
              then regexp_replace(p.prosrc, '\s+', ' ', 'g') end as body
  from pg_catalog.pg_proc p
  join pg_catalog.pg_namespace n on n.oid = p.pronamespace
  where n.nspname in ('public', 'storage')
    and p.proname in ('update_updated_at', 'update_updated_at_column')
  order by n.nspname, p.proname;
  ```

  should return two `public` rows exactly: `update_updated_at`, empty
  `args`, `prosecdef = f`, `proconfig` `NULL`, `body` = ` BEGIN
  NEW.updated_at = NOW(); RETURN NEW; END; `; and
  `update_updated_at_column`, the same shape with `now()` in
  lowercase. Both `body` values come from applying the same
  normalization (`\s+` to one space) to the `017` bodies at lines
  1080-1087 and 1096-1103, so they hold whether the live `prosrc` has
  `\r\n` (as `017` does) or `\n`. A third row, `storage` /
  `update_updated_at_column`, is expected too — note its `oid`, which
  the after-applying query compares. Extra `public` rows (an
  overload), a different `body`, or `prosecdef = t` are drift. If the
  `storage` row is missing, note it but do not block `026` on it — the
  file does not depend on that function — and skip the `oid`
  comparison after applying.

  If any of the four queries does not return exactly what is
  described above, that is drift to report as a new finding, and
  `026` does not apply over it.

  After applying, verify with the same four queries.
  - (1): 1 row, same `tgname`, `tgenabled = O`, `def` = `CREATE
    TRIGGER update_genre_playlists_updated_at BEFORE UPDATE ON
    public.genre_playlists FOR EACH ROW EXECUTE FUNCTION
    public.update_updated_at()`.
  - (2): the same 5 rows, now all 5 with `proname =
    update_updated_at`.
  - (3): 0 rows. The query avoids `::regprocedure` precisely because
    the function no longer exists and the cast would fail instead of
    returning empty.
  - (4): 2 rows: `public.update_updated_at` with the same `body`, and
    `storage.update_updated_at_column` with the `oid` noted before
    applying — the same `oid` means the same object, not a recreated
    one.
  - Functional check, leaving no trace:

    ```
    begin;
    update public.genre_playlists set sort_order = sort_order
    where id = (select id from public.genre_playlists limit 1)
    returning updated_at = now() as bumped;
    rollback;
    ```

    should return `bumped = t`: `now()` is the start time of the
    transaction, the same value the trigger writes. `id` and
    `sort_order` exist on `genre_playlists` (`017`).

- `027_add_playlist_tracks_order_key.sql` — adds
  `public.playlist_tracks.order_key`, a nullable `text` column with
  `COLLATE "C"`, plus `idx_playlist_tracks_playlist_order_key`, a common
  (non-unique) index covering `(playlist_id, order_key, id)`. A new file,
  not an edit to `017`: the column does not exist there, and no file from
  `010` to `026` adds it. The first forward file (`010`-`026`) to create
  an index — every index on `playlist_tracks` today comes from the `017`
  dump. `BEGIN`/`COMMIT`, the third file after `025`/`026`: the column
  and the index land together or not at all. No guards (`IF NOT EXISTS`,
  `CREATE INDEX CONCURRENTLY`): drift must fail loudly, same reasoning as
  `024`-`026`. No `GRANT`: the new column is covered by the table's
  existing grants. Does not touch `position`, `ux_playlist_pos`,
  `playlist_tracks_reorder()` (current body in `022`) or
  `trg_playlist_tracks_reorder`. Nothing under `routes/`, `services/` or
  `models/` reads or writes `order_key` yet. Locks: the `ADD COLUMN`
  takes `ACCESS EXCLUSIVE` on `playlist_tracks` until `COMMIT`, and the
  index is built inside that same window — no deadlock risk against the
  write protocol of `013`, because this file never touches `playlists`.
  This is a normal migration (#133): it applies to the live database and
  also runs when building a new database from `017` onwards, after `026`.

  Before applying, check for drift. Four queries.

  (1) Columns, comparable with `017` lines 1320-1327:

  ```
  select column_name, data_type, collation_name, is_nullable, column_default
  from information_schema.columns
  where table_schema = 'public' and table_name = 'playlist_tracks'
  order by ordinal_position;
  ```

  should return exactly 6 rows: `playlist_id` uuid NO, `track_id` uuid
  NO, `position` integer NO, `added_by` uuid YES, `added_at` timestamp
  with time zone YES `now()`, `id` uuid NO `gen_random_uuid()`, with
  `collation_name` `NULL` on all six.

  (2) Indexes, comparable with `017` lines 1628, 1780, 1788 and 1921:

  ```
  select indexname, indexdef
  from pg_indexes
  where schemaname = 'public' and tablename = 'playlist_tracks'
  order by indexname;
  ```

  should return exactly 4 rows: `idx_playlisttracks_playlist_pos`
  (`CREATE INDEX ... USING btree (playlist_id, "position")`),
  `playlist_tracks_pkey` (`CREATE UNIQUE INDEX ... USING btree (id)`),
  `ux_playlist_pos` (`CREATE UNIQUE INDEX ... USING btree (playlist_id,
  "position")`) and `ux_playlist_track` (`CREATE UNIQUE INDEX ... USING
  btree (playlist_id, track_id)`).

  (3) Range, against the backfill's `N`:

  ```
  select min(position) as min_pos, max(position) as max_pos
  from public.playlist_tracks;
  ```

  should return `min_pos >= 1` and `max_pos <= 10000` — the `N` of
  `db/backfills/playlist_tracks_order_key.sql` (the owner measured
  `max_pos = 251` on 2026-09-23). If `max_pos > 10000`, raise `N` in
  `scripts/generate_playlist_tracks_order_key_backfill.py`, regenerate
  the backfill and run `pytest` before continuing — no new numbered file
  is needed for that, because the backfill is not a migration.

  (4) Density, informational only — does not gate applying `027` or
  running the backfill. `remove_playlist_track` (current body in `017`)
  deletes without renumbering, and `trg_playlist_tracks_reorder` is
  disabled live, so `position` can have gaps between one removal and the
  next `move_playlist_track` call on that playlist (which does renumber
  the whole playlist densely as a side effect of its own swap). Neither
  gap matters here: the key generated for position `p` is increasing in
  `p` regardless of what other positions exist, so a gap preserves the
  order; the backfill's `DO` block (`db/backfills/README.md`) compares
  orders, not position values. The only real limit is (3),
  `max(position) <= N`.

  ```
  select count(*)
  from (
    select playlist_id
    from public.playlist_tracks
    group by playlist_id
    having min(position) <> 1 or max(position) <> count(*)
  ) t;
  ```

  a non-zero result means some playlist has a gap or does not start at 1
  — worth noting, not a reason to stop.

  Any other result in (1)-(3) is drift to report as a new finding, same
  criterion as `021`-`026`, and `027` does not apply over it.

  After applying, verify with (1) and (2) again, plus one more query.
  (1) now returns 7 rows, the seventh `order_key` text `C` collation YES
  `NULL` default. (2) now returns 5 rows, the 4 above plus `CREATE INDEX
  idx_playlist_tracks_playlist_order_key ON public.playlist_tracks USING
  btree (playlist_id, order_key, id)`. And:

  ```
  select count(*) from public.playlist_tracks where order_key is not null;
  ```

  should return `0` — the column is added `NULL` for every existing row.

  `order_key` is filled in by `db/backfills/playlist_tracks_order_key.sql`,
  which needs `027` applied first. Its instructions, the check to run
  before every run, and the verification to run after (the checks for
  criteria 3 and 4 of #133) live in `db/backfills/README.md`, not here.
  Since `029` (#137) the backfill and that section of
  `db/backfills/README.md` are deleted; both are in git history at
  `2bec7e9`.
- `028_use_playlist_tracks_order_key.sql` — makes `order_key` `NOT NULL`,
  replaces its non-unique index with a unique one, and switches
  `add_playlist_track`, `add_playlist_tracks_bulk` and
  `move_playlist_track` to write it (#135, stage 2 of 3). Requires
  `db/backfills/playlist_tracks_order_key.sql` to have just been re-run
  with no write to `playlist_tracks` in between, checked before applying
  below. Adding a parameter is not something `CREATE OR REPLACE FUNCTION`
  can do across a different argument list, so the three writers are each
  `DROP FUNCTION` on the current 3-argument signature (`022` for
  add/move, `017` for bulk) followed by `CREATE FUNCTION` on the new
  4-argument one. `DROP` + `CREATE` resets privileges: `PUBLIC` gets its
  default `EXECUTE` back, and the default privileges `017` sets (line
  3111) hand `anon` an explicit grant back too. For add and bulk that
  matches what `017` already applies (lines 2667-2678: `anon`,
  `authenticated`, `service_role`, no `REVOKE FROM PUBLIC`), so nothing
  is redone. `move_playlist_track` is `REVOKE ALL ... FROM PUBLIC` with
  no grant to `anon` (`017` lines 2838-2840, finding 7) and `SECURITY
  DEFINER`, so this file repeats `REVOKE ALL ... FROM PUBLIC` and `FROM
  anon` on it right after its `CREATE`, closing the same hole finding 7
  already closed once. `get_user_playlist_thumbnails` keeps its
  signature, so it stays a plain `CREATE OR REPLACE` (`ORDER BY
  position` → `ORDER BY order_key` inside the `ROW_NUMBER()` window) and
  keeps its ACL, same reasoning as `023`. Each of the three writers also
  gains a guard, under the same lock, that the `order_key` it received
  falls strictly between its real neighbours; a guard that fails raises
  an exception tagged with the SQLSTATE and `CONSTRAINT` name a real
  violation of the new unique index would carry (`RAISE ... USING
  ERRCODE = 'unique_violation', CONSTRAINT = 'ux_playlist_order_key'`),
  so it is caught by the very same `EXCEPTION` branch a genuine index
  violation is — one handler for "collides" and "is merely out of
  order". That branch answers `{"ok": false, "error":
  "order_key_conflict"}` in the RPC's own envelope (`error`, not
  `reason` — same key `add_playlist_track` already uses for
  `track_already_in_playlist`); any other error keeps following its
  current path. `position`, `ux_playlist_pos`,
  `playlist_tracks_reorder()` (current body in `022`) and
  `trg_playlist_tracks_reorder` are untouched — dropping the trigger
  together with `position` is stage 3 (see
  `docs/adr/008-order-key-write-path.md`). Wrapped in `BEGIN`/`COMMIT`. Order inside the file, and why: (1) a `DO`
  block asserts, per playlist, that the order by `order_key` matches the
  order by `position` — the same query the backfill's own "After
  running" check runs (criterion 4 of #133) — and aborts the whole
  transaction if not, because a move landed in the window between the
  backfill's last run and this file can desynchronize the two orders
  without ever leaving a row `NULL`; (2) `ALTER COLUMN order_key SET NOT
  NULL`, which catches the other half of that same window — a row
  *added* (not moved) after the backfill's last run; (3) `DROP INDEX`
  `idx_playlist_tracks_playlist_order_key` (`027`) and `CREATE UNIQUE
  INDEX ux_playlist_order_key ON (playlist_id, order_key)` in its place
  — same prefix as the table's two other unique indexes, `ux_playlist_pos`
  and `ux_playlist_track` (`017` lines 1780, 1788) — immediate, not
  `DEFERRABLE`, so a duplicate or `NULL` key fails the `CREATE UNIQUE
  INDEX` itself, inside this transaction, rather than surfacing later as
  a deferred violation the four functions below could never catch by
  `CONSTRAINT_NAME`; (4) the three `DROP` + `CREATE FUNCTION` pairs plus
  the `REVOKE`s on `move_playlist_track`; (5) the `CREATE OR REPLACE` of
  `get_user_playlist_thumbnails`. No guards (`IF EXISTS`, `IF NOT
  EXISTS`, `CONCURRENTLY`) anywhere: drift must fail loudly, same
  reasoning as `024`-`027`. Locks: `ALTER COLUMN ... SET NOT NULL` and
  `CREATE (UNIQUE) INDEX` (no `CONCURRENTLY`) each take `ACCESS
  EXCLUSIVE` on `playlist_tracks` until `COMMIT`; this file never
  touches `playlists`, so there is no reverse lock order against the
  write protocol of `013`. This is a normal migration: it applies to the
  live database and also runs when building a new database from `017`
  onwards, after `027`.

  Before applying, check for drift. Five queries.

  (a) The `prosrc` md5 of the four functions, `\r` stripped, with the
  `extract` recipe already written above in the `022` entry, pointed at
  `022` (add, move) and `017` (bulk, thumbnails):

  ```sh
  extract() { awk -v fn="FUNCTION public.$2(" 'index($0, fn) && /^CREATE/ {hit=1; next} hit && /AS \$(function)?\$/ {body=1; next} body && /^\$(function)?\$;/ {exit} body {print}' "$1"; }
  printf 'add_playlist_track  ';          { printf '\n'; extract db/migrations/022_translate_function_body_comments.sql add_playlist_track | tr -d '\r'; } | md5 -q   # Linux: | md5sum | cut -d' ' -f1
  printf 'add_playlist_tracks_bulk  ';    { printf '\n'; extract db/migrations/017_schema_baseline.sql add_playlist_tracks_bulk | tr -d '\r'; } | md5 -q
  printf 'move_playlist_track  ';         { printf '\n'; extract db/migrations/022_translate_function_body_comments.sql move_playlist_track | tr -d '\r'; } | md5 -q
  printf 'get_user_playlist_thumbnails  '; { printf '\n'; extract db/migrations/017_schema_baseline.sql get_user_playlist_thumbnails | tr -d '\r'; } | md5 -q
  ```

  should return, in that order, `2e3ddcc187a6ff31763ac29800ca6472`,
  `8d0d6aa995559a9eccf4dada03ec6c89`, `9d8cee730a34ea41e5600525a62e6bef`,
  `50a10757d9c77805a66ae1d041ed4b7c` — the first and third match the
  post-`022` values the `022` entry above already publishes, a free
  cross-check.

  (b) Signature and privileges per role, comparing by `oid` the same way
  `025` does, plus the argument list and whether `PUBLIC` itself has
  `EXECUTE` (via `aclexplode`, since `has_function_privilege` for a role
  that never appears in `proacl` still returns true for `PUBLIC`'s own
  grantee row, not for an arbitrary role inheriting it):

  ```sql
  select p.proname,
         pg_get_function_identity_arguments(p.oid) as args,
         has_function_privilege('anon', p.oid, 'EXECUTE') as anon,
         has_function_privilege('authenticated', p.oid, 'EXECUTE') as authenticated,
         has_function_privilege('service_role', p.oid, 'EXECUTE') as service_role,
         exists(
           select 1 from aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
           where a.grantee = 0
         ) as public
  from pg_proc p
  where p.pronamespace = 'public'::regnamespace
    and p.proname in ('add_playlist_track', 'add_playlist_tracks_bulk', 'move_playlist_track', 'get_user_playlist_thumbnails')
  order by p.proname;
  ```

  should return exactly 4 rows (no overload of any of the four): `add_playlist_track`
  and `add_playlist_tracks_bulk` with their current 3-argument lists, `anon`/
  `authenticated`/`service_role`/`public` all `t`; `move_playlist_track` with its
  current 3-argument list, `f`/`t`/`t`/`f`; `get_user_playlist_thumbnails` with
  `playlist_ids uuid[], limit_per_playlist integer`, `t`/`t`/`t`/`t`.

  (c) Indexes on `playlist_tracks`, same query as the `027` entry: should
  return the same 5 rows `027` leaves — `idx_playlisttracks_playlist_pos`,
  `idx_playlist_tracks_playlist_order_key`, `playlist_tracks_pkey`,
  `ux_playlist_pos`, `ux_playlist_track`.

  (d) `trg_playlist_tracks_reorder` and `trg_bump_playlist_on_track_change`,
  query (1) of `db/backfills/README.md`: `trg_playlist_tracks_reorder` in
  `D`, `trg_bump_playlist_on_track_change` in `O`.

  (e) The backfill has just been run, and its "After running" section
  (`db/backfills/README.md`) gives `null_keys = 0`, 0 mismatches and 0
  duplicate keys. This is mandatory, not informational — without it,
  step (1) of this file's own `DO` block, or the `SET NOT NULL` right
  after it, is what would catch the drift instead, but at the cost of
  the whole transaction rolling back after doing real work.

  If any of (a)-(d) does not return exactly what is described above, or
  (e) was not just confirmed, that is drift (or a missing precondition)
  to report as a new finding, and `028` does not apply over it.

  After applying, verify:

  (b) again, pointed at the same four functions: still exactly 4 rows,
  now with `args` including `p_order_key text` (add, move) or
  `p_order_keys text[]` (bulk), and the same `anon`/`authenticated`/
  `service_role`/`public` booleans per function as before applying —
  the `DROP` + `CREATE` resets and this file's own `REVOKE`s on
  `move_playlist_track` land it back on the same four values.

  (c) again: 5 rows, `idx_playlist_tracks_playlist_order_key` replaced by
  `ux_playlist_order_key` (`CREATE UNIQUE INDEX ux_playlist_order_key ON
  public.playlist_tracks USING btree (playlist_id, order_key)`), the
  other 4 unchanged.

  ```sql
  select is_nullable
  from information_schema.columns
  where table_schema = 'public' and table_name = 'playlist_tracks' and column_name = 'order_key';
  ```

  should return `NO`.

  ```sql
  select count(*) from public.playlist_tracks where order_key is null;
  ```

  should return `0`.

  The md5 of `get_user_playlist_thumbnails`, same recipe as (a) pointed
  at `028` instead of `017`, should return `179afd33c417b0bea9b2963d26dd593f`
  — different from the pre-apply value, because `ORDER BY position`
  became `ORDER BY order_key`.

  (d) again: unchanged from before applying — this file's `DO` block and
  the two `ALTER TABLE`/`CREATE INDEX` statements never touch a trigger.

  **Collision check, leaving no trace** (confirms `CONSTRAINT_NAME`
  carries the index's name, on a playlist with 3 or more tracks):

  ```sql
  begin;
  select public.move_playlist_track(
    '<playlist_id>', 1, 2,
    (select order_key from public.playlist_tracks where playlist_id = '<playlist_id>' order by order_key limit 1 offset 2)
  );
  rollback;
  ```

  should return `{"ok": false, "error": "order_key_conflict"}`.

  Since `029` (#137) the backfill that checks (d) and (e) and the header
  of `028` refer to, and the `db/backfills/README.md` sections they point
  to, are deleted; they are in git history at `2bec7e9`. `028`'s own text
  stays as written.
- `029_drop_playlist_tracks_position.sql` — drops
  `public.playlist_tracks.position`, `trg_playlist_tracks_reorder`,
  `playlist_tracks_reorder()`, `ux_playlist_pos` and
  `idx_playlisttracks_playlist_pos`, and switches `add_playlist_track`,
  `add_playlist_tracks_bulk` and `move_playlist_track` to compute the
  position they return instead of reading or writing it (#137, stage 3 of
  3). Order inside the transaction, and why: (1) a `DO` block, copied
  verbatim from `028`, asserts that the order by `order_key` matches the
  order by `position` for every playlist and aborts if not — the same
  gate `028` already runs, repeated here because this is the last chance
  to catch drift before the old order is destroyed for good; (2) `DROP
  TRIGGER trg_playlist_tracks_reorder` and `DROP FUNCTION
  playlist_tracks_reorder()` — the trigger is disabled live (ADR 007) and
  its only job was keeping `position` dense, so once `position` is gone
  neither has a reader left; (3) `DROP CONSTRAINT ux_playlist_pos`, then
  `DROP INDEX idx_playlisttracks_playlist_pos`, then `DROP COLUMN
  position`, in that order and no other — `DROP COLUMN` removes any index
  or constraint on it automatically, so the explicit drops have to go
  first or they would fail with "does not exist" against an object `DROP
  COLUMN` already took with it; (4) the three `CREATE OR REPLACE
  FUNCTION`s. Unlike `028`, none of the three writers' signatures changes
  here, so this file uses `CREATE OR REPLACE FUNCTION`, not `DROP` +
  `CREATE`: it keeps every grant and revoke `028` already applied with no
  `GRANT`/`REVOKE` of its own. `CREATE OR REPLACE` does reset any
  attribute it does not restate, though, so `move_playlist_track`'s
  `SECURITY DEFINER` and `SET search_path TO 'public', 'pg_temp'` are
  copied verbatim — omitting either would silently drop the function back
  to `SECURITY INVOKER` or an unpinned `search_path`.

  The repo owner decided the API keeps returning `position` in the JSON
  key `add_playlist_track` and `move_playlist_track` already used, but
  computed rather than stored: `add_playlist_track` takes a `SELECT
  COUNT(*)` under the same playlist lock right after its insert, and
  `move_playlist_track`'s two `order` subqueries use `ROW_NUMBER() OVER
  (ORDER BY order_key)` in place of the dropped column. See
  `docs/api/playlists.md` and `docs/adr/009-drop-playlist-tracks-position.md`.

  Order of application: this file can only be applied once the PR for
  #137 is merged and the backend is running that code — the old code
  reads `"track_id, position"` from `playlist_tracks` and gets a 502 the
  moment this file drops the column. Once the PR is merged, this file can
  be applied at any point after that; nothing here depends on when.
  Between the merge and applying this file, `POST
  /playlists/{playlist_id}/tracks` can return a `position` larger than
  the index `GET /playlists/{playlist_id}` gives that same track, in a
  playlist with gaps in the old `position` column (finding 3): the add
  RPC is still `028`'s, answering the stored `MAX(position) + 1`, while
  the code already reads the computed index. This is a real, documented
  gap, not a bug to work around — it closes the moment this file is
  applied. See `docs/adr/009-drop-playlist-tracks-position.md`.

  Locks: `DROP TRIGGER` takes `SHARE ROW EXCLUSIVE` on `playlist_tracks`;
  `ALTER TABLE ... DROP CONSTRAINT`, `DROP INDEX` and `ALTER TABLE ...
  DROP COLUMN` each take `ACCESS EXCLUSIVE` on `playlist_tracks` until
  `COMMIT`. This file never touches `playlists`, so there is no reverse
  lock order against the write protocol of `013`.

  Untouched: `remove_playlist_track` (current body in `017`),
  `get_user_playlist_thumbnails` (current body in `028`, already orders
  by `order_key`), `get_playlist_thumbnails`,
  `recommend_playlists_by_history` (both current body in `023`, both read
  `genre_playlist_tracks`, a different table with its own `position`
  column this file does not touch) and `genre_playlist_tracks` itself.
  This is a normal migration: it applies to the live database and also
  runs when building a new database from `017` onwards, after `028`.

  Before applying, check for drift.

  (a) The `prosrc` md5 of the three writers, `\r` stripped, with the
  `extract` recipe already written above in the `022` entry, pointed at
  `028`, plus `playlist_tracks_reorder`, current body in `022`:

  ```sh
  extract() { awk -v fn="FUNCTION public.$2(" 'index($0, fn) && /^CREATE/ {hit=1; next} hit && /AS \$(function)?\$/ {body=1; next} body && /^\$(function)?\$;/ {exit} body {print}' "$1"; }
  printf 'add_playlist_track  ';         { printf '\n'; extract db/migrations/028_use_playlist_tracks_order_key.sql add_playlist_track | tr -d '\r'; } | md5 -q   # Linux: | md5sum | cut -d' ' -f1
  printf 'add_playlist_tracks_bulk  ';   { printf '\n'; extract db/migrations/028_use_playlist_tracks_order_key.sql add_playlist_tracks_bulk | tr -d '\r'; } | md5 -q
  printf 'move_playlist_track  ';        { printf '\n'; extract db/migrations/028_use_playlist_tracks_order_key.sql move_playlist_track | tr -d '\r'; } | md5 -q
  printf 'get_user_playlist_thumbnails  '; { printf '\n'; extract db/migrations/028_use_playlist_tracks_order_key.sql get_user_playlist_thumbnails | tr -d '\r'; } | md5 -q
  printf 'playlist_tracks_reorder  ';    { printf '\n'; extract db/migrations/022_translate_function_body_comments.sql playlist_tracks_reorder | tr -d '\r'; } | md5 -q
  ```

  should return, in that order: `1cde77d2753cc8296c2849788c41873e`,
  `756ae10724f5d2fe0fe6f7fe772a6047`, `ef52cb3a9139f82371e6f7ca41c8c462`,
  `179afd33c417b0bea9b2963d26dd593f`, `43cbfc771352861b14e34d141636f2d3` —
  the first three were not published by any earlier entry (`028` never
  published its own "after applying" values for these three), the fourth
  matches `028`'s and the fifth matches `022`'s, a free cross-check for
  those two only.

  (b) Signature and privileges, same query as the `028` entry pointed at
  the same four functions plus the argument list check: should return the
  same 4 rows `028`'s own "after applying" leaves — unchanged, because
  this file's `CREATE OR REPLACE` does not touch privileges.

  (c) Indexes on `playlist_tracks`, same query as the `027`/`028` entries:
  should return the same 5 rows `028` leaves —
  `idx_playlisttracks_playlist_pos`, `playlist_tracks_pkey`,
  `ux_playlist_order_key`, `ux_playlist_pos`, `ux_playlist_track`.

  (d) Triggers, the query `db/backfills/README.md` used to carry before
  `029` deleted that section (#137):

  ```
  set search_path to '';
  select t.tgname, t.tgenabled, pg_catalog.pg_get_triggerdef(t.oid) as def
  from pg_catalog.pg_trigger t
  where t.tgrelid = 'public.playlist_tracks'::regclass
    and not t.tgisinternal
  order by t.tgname;
  ```

  should return exactly 2 rows: `trg_bump_playlist_on_track_change` `O`,
  `trg_playlist_tracks_reorder` `D`. If a row comes back without
  `public.` qualifying the function in `def`, the `set` did not take in
  that session — run the two statements together; that alone is not
  drift, same note as `025`/`026`.

  (e) Columns, same query as the `027` entry: should return the same 7
  rows `028` leaves, including `position` integer NO and `order_key` text
  `C` NO.

  (f) Constraints:

  ```sql
  select conname, contype, pg_get_constraintdef(oid)
  from pg_constraint
  where conrelid = 'public.playlist_tracks'::regclass and contype in ('p', 'u', 'f')
  order by conname;
  ```

  should return exactly 6 rows: `playlist_tracks_added_by_fkey`,
  `playlist_tracks_pkey`, `playlist_tracks_playlist_id_fkey`,
  `playlist_tracks_track_id_fkey`, `ux_playlist_pos` (`UNIQUE (playlist_id,
  "position") DEFERRABLE INITIALLY DEFERRED`), `ux_playlist_track` (`017`
  lines 1628, 1780, 1788, 2226, 2234, 2242). Filtering by `contype` avoids
  depending on whether the Postgres version lists `NOT NULL` as a
  constraint.

  (g) OBLIGATORY, immediately before applying: the mismatch query from
  `028`'s own check (a) (order by `position` vs. by `order_key COLLATE
  "C"`) must return `0`. This file's own `DO` block repeats it inside the
  transaction, but a failure there is a failure after locks are already
  held.

  (h) Attributes:

  ```sql
  select proname, prosecdef, provolatile, proconfig
  from pg_proc
  where pronamespace = 'public'::regnamespace
    and proname in ('add_playlist_track', 'add_playlist_tracks_bulk', 'move_playlist_track')
  order by proname;
  ```

  should return exactly 3 rows: `move_playlist_track` `t` with
  `{"search_path=public, pg_temp"}`, the other two `f` and `NULL`, all
  three `v`.

  (i) OBLIGATORY: the PR for #137 is merged into `main`, the backend
  running locally is on that `main` (or a later one), and `GET
  /playlists/{playlist_id}` responds 200 against the database still on
  `028`. With code from before that merge, applying this file leaves `GET
  /playlists/{playlist_id}` and `GET /public/playlists/{playlist_id}` on
  502.

  Any other result is drift to report as a new finding, and `029` does
  not apply over it.

  After applying, verify:

  (a) again, pointed at `029` instead of `028`/`022`: `add_playlist_track`
  `69fb4ba0a5971ce8855a90ff8ef7c754`, `add_playlist_tracks_bulk`
  `2b673cad49ace28b50c25ed353469425`, `move_playlist_track`
  `0369dacb87648e2f13d31e5efd966126`, `get_user_playlist_thumbnails`
  unchanged (`179afd33c417b0bea9b2963d26dd593f` — this file does not
  redefine it), and `select count(*) from pg_proc where pronamespace =
  'public'::regnamespace and proname = 'playlist_tracks_reorder';` = `0`
  — `playlist_tracks_reorder` no longer exists to md5.

  (b) again: the same 4 rows, unchanged — `CREATE OR REPLACE` keeps the
  ACL.

  (c) again: 3 rows, `playlist_tracks_pkey`, `ux_playlist_order_key`,
  `ux_playlist_track`.

  (d) again: 1 row, `trg_bump_playlist_on_track_change` `O`.

  (e) again: 6 rows, the 7 of `028` minus `position`.

  (f) again: 5 rows, the 6 above minus `ux_playlist_pos`.

  (h) again: unchanged.

  **QA, leaving no trace where noted:**

  Collision, same shape as `028`'s own check: `begin; select
  public.move_playlist_track('<playlist_id>', 1, 2, <an order_key already
  in use in that playlist>); rollback;` should return `{"ok": false,
  "error": "order_key_conflict"}`.

  A real move touches exactly one row:

  ```sql
  begin;
  select public.move_playlist_track('<playlist_id>', 1, 3, <a valid new order_key>);
  select count(*) from public.playlist_tracks
  where playlist_id = '<playlist_id>' and xmin::text = txid_current()::text;
  rollback;
  ```

  should return `1`. NOT PROVEN reliable: the owner has to confirm
  `xmin` behaves this way on their instance, and fall back to a
  `pg_stat_statements`/log-based check if it does not.

  Add's `position` matches the GET's index, without a trace:

  ```sql
  begin;
  select public.add_playlist_track(
    '<playlist_id>', '<tracks.id not already in the playlist>', '<uuid of auth.users>',
    (select max(order_key) || 'z' from public.playlist_tracks where playlist_id = '<playlist_id>')
  );
  select rn, total
  from (
    select id,
      row_number() over (order by order_key) as rn,
      count(*) over () as total
    from public.playlist_tracks
    where playlist_id = '<playlist_id>'
  ) t
  where id = '<id from the JSON above>';
  rollback;
  ```

  The first `select` should return `{"ok": true, "id": ..., "position":
  P}` and the second `rn = P` and `total = P`. `max(order_key) || 'z'` is
  strictly greater under collation `C` (a string always sorts before any
  extension of itself); it is not a "well-formed" key for the library,
  but the `rollback` discards it. NOT PROVEN: not run against any
  Postgres.

  Add's `position` matches the GET's index, through the API: `POST
  /playlists/{playlist_id}/tracks` on a playlist that had gaps in the old
  `position`, then immediately walk `GET
  /playlists/{playlist_id}/tracks` to its last page — the `position` the
  POST returned should equal that track's `position` in `data.items`
  (the new track is the last one), the first page's `data.page.total`,
  and `GET /playlists/{playlist_id}`'s `total_count`. Rewritten for
  #139: before it, `GET /playlists/{playlist_id}` carried the tracks
  inline in `data.tracks`; since #139 it returns no tracks, and they
  come from the paginated endpoint.
- `030_owner_write_policies_for_user_client.sql` — adds the INSERT policy
  `play_events` and `recent_activity` were missing, the UPDATE policy
  `recent_activity` was missing, and widens `bug_reports`' INSERT policy
  from testers-and-above to any authenticated caller inserting their own
  report — the three writes the six user-data domains' authenticated
  routes now make with the user-scoped Supabase client instead of
  service_role (#143), which makes RLS apply to these writes for the
  first time and requires policies that let them through. `TO
  authenticated` and USING-only on the UPDATE match
  every owner policy on a user-data table already in `017`; DROP + CREATE
  on `bug_reports`, not `ALTER POLICY`, because the WITH CHECK expression
  itself changes, not just the policy's roles. Full reasoning in the
  file's own header. This is a normal migration: it applies to the live
  database and also runs when building a new database from `017`
  onwards, after `029`.

  Before applying, check for drift. Three queries.

  Query 1 (policies):

  ```
  set search_path to '';
  select tablename, policyname, permissive, roles, cmd, qual, with_check
  from pg_catalog.pg_policies
  where schemaname = 'public' and tablename in ('bug_reports', 'play_events', 'recent_activity')
  order by tablename, policyname;
  ```

  should return exactly 7 rows, all `PERMISSIVE`:

  | tablename | policyname | roles | cmd | qual | with_check |
  |---|---|---|---|---|---|
  | bug_reports | Admins can delete reports | {authenticated} | DELETE | public.is_admin() | NULL |
  | bug_reports | Developers and admins can update reports | {authenticated} | UPDATE | public.is_developer_or_higher() | NULL |
  | bug_reports | Developers and admins can view all reports | {authenticated} | SELECT | public.is_developer_or_higher() | NULL |
  | bug_reports | Testers and above can create reports | {authenticated} | INSERT | NULL | ((auth.uid() = reporter_id) AND public.is_tester_or_higher()) |
  | bug_reports | Users can view own reports | {public} | SELECT | (auth.uid() = reporter_id) | NULL |
  | play_events | play_events readable by owner | {authenticated} | SELECT | (user_id = auth.uid()) | NULL |
  | recent_activity | recent_activity readable by owner | {authenticated} | SELECT | (user_id = auth.uid()) | NULL |

  (`bug_reports` per `017` + `025`; the other two per `017` lines 2473
  and 2552.) A row already present for INSERT or UPDATE on
  `play_events`/`recent_activity` is drift: `030` does not apply over it,
  report it as a new finding.

  Query 2 (RLS active):

  ```
  select relname, relrowsecurity, relforcerowsecurity
  from pg_catalog.pg_class
  where oid in ('public.bug_reports'::regclass, 'public.play_events'::regclass, 'public.recent_activity'::regclass)
  order by relname;
  ```

  should return 3 rows, `relrowsecurity = t`, `relforcerowsecurity = f`
  on all three (`017` lines 2376, 2467, 2546; `017` has no `FORCE` on any
  of the three).

  Query 3 (callers): the `(a)` query of the `025` entry above, unchanged
  — should return the same 6 rows that entry describes.

  Any other result on any of the three queries is drift to report as a
  new finding, and `030` does not apply over it.

  After applying, verify with the same three queries. Query 1 -> 9 rows:
  `"Testers and above can create reports"` is gone; four rows are new —
  `"Users can create own reports"` (`bug_reports`, `{authenticated}`,
  INSERT, `qual` NULL, `with_check` `(auth.uid() = reporter_id)`),
  `"play_events insertable by owner"` (`{authenticated}`, INSERT, NULL,
  `(user_id = auth.uid())`), `"recent_activity insertable by owner"`
  (same shape) and `"recent_activity updatable by owner"`
  (`{authenticated}`, UPDATE, `(user_id = auth.uid())`, NULL); the other
  6 rows unchanged. Query 2: unchanged. Query 3 -> 5 rows: the row for
  `"Testers and above can create reports"` is gone — `is_tester_or_higher()`
  is left with no policy calling it any more; the function itself is not
  dropped, that is a separate change.
- `031_cleanup_library_on_playlist_delete_security_definer.sql` — makes
  `cleanup_library_on_playlist_delete()` (the body of the AFTER DELETE
  trigger on `playlists` that removes the deleted playlist's rows from
  every saver's `library_items`) `SECURITY DEFINER`, with a pinned
  `search_path` and `EXECUTE` revoked from `PUBLIC`/`anon`, restoring its
  pre-`#143` reach. The function is `SECURITY INVOKER` (the default) in
  `017`; its cleanup is meant to remove every saver's `library_items` row
  for a deleted playlist, not just the deleting user's own, and that is
  how it behaved under `service_role`, which runs unfiltered by RLS.
  Since `#143`, `DELETE /playlists/{playlist_id}` runs as `authenticated`
  with the deleting user's own JWT instead of `service_role`, so the
  function's own `DELETE FROM public.library_items` is now filtered by
  `"library_items deletable by owner"` to the caller's own rows, which is
  narrower than the cleanup is meant to be. `SECURITY DEFINER` makes the
  function run as its owner, independent of RLS the same way
  `service_role` used to be, keeping the cleanup's original, all-users
  reach (P1(a), `plan-143` addendum). The body
  is copied verbatim from `017` lines 356-367 (`\r` stripped; see the
  file's own header and the md5 check below), `SET search_path TO
  'public', 'pg_temp'` matches `018`/`021`'s pinning of every other
  `SECURITY DEFINER` function, and the two `REVOKE`s match the five `025`
  already closed — same reasoning, repeated in the file's own header, not
  here. No `GRANT`: `CREATE OR REPLACE` preserves the existing ACL, so
  `authenticated` and `service_role` keep their grant. The trigger
  binding is unaffected: `CREATE OR REPLACE FUNCTION` keeps the name and
  signature, and `EXECUTE` on a trigger function is required from
  whoever runs `CREATE TRIGGER`, not from whoever fires it. This is a
  normal migration: it applies to the live database and also runs when
  building a new database from `017` onwards, after `030`.

  Before applying, check for drift. Three queries.

  Query 1 (body):

  ```sql
  select md5(replace(prosrc, E'\r', '')) from pg_proc where oid = 'public.cleanup_library_on_playlist_delete()'::regprocedure;
  ```

  should return `1451cb68940aa95880c7766192ea6aa9`, the same md5 the
  `021` entry's recipe gives for `017`'s body of this function (`extract`
  + `printf '\n'` + `tr -d '\r'` + `md5 -q`, cited there, not repeated
  here).

  Query 2 (security and ACL):

  ```sql
  select p.proname, p.prosecdef, p.proconfig,
         has_function_privilege('anon', p.oid, 'EXECUTE') as anon,
         has_function_privilege('authenticated', p.oid, 'EXECUTE') as authenticated,
         has_function_privilege('service_role', p.oid, 'EXECUTE') as service_role
  from pg_proc p
  where p.oid = 'public.cleanup_library_on_playlist_delete()'::regprocedure;
  ```

  should return 1 row: `prosecdef = f`, `proconfig = NULL`, `anon = t`,
  `authenticated = t`, `service_role = t` (`017` lines 356-369 and
  2712-2714).

  Query 3 (binding):

  ```sql
  select tgname, tgenabled from pg_trigger where tgfoid = 'public.cleanup_library_on_playlist_delete()'::regprocedure;
  ```

  should return 1 row: `trg_cleanup_library_on_playlist_delete`,
  `tgenabled = O`.

  Any other result on any of the three queries is drift to report as a
  new finding, and `031` does not apply over it.

  After applying, verify with the same three queries. Query 1: the same
  md5 — the body does not change, only `prosrc` moving from CRLF to LF,
  which `replace` already normalized before hashing. Query 2: `prosecdef
  = t`, `proconfig = {"search_path=public, pg_temp"}`, `anon = f`,
  `authenticated = t`, `service_role = t`. Query 3: unchanged.

  Whether `library_items` has, today, any row with `kind = 'playlist' AND
  source = 'external'` whose `user_id` is not the deleted playlist's
  owner (which would show how much the pre-`#143` version of this trigger
  used to clean up beyond the caller's own row) was not queried live.
  Left for the repo owner to check if they want to; it does not block
  this file, which restores the pre-`#143` behavior regardless of the
  answer.
- `032_restrict_aggregation_helpers_to_service_role.sql` — revokes
  `EXECUTE` from `authenticated` on `get_active_users_in_period(p_start
  date, p_end date)` and `get_users_with_weekly_stats(p_weeks date[])`,
  leaving `service_role` as the only role that can run them (#146). Both
  are `SECURITY DEFINER` (`017` lines 375-376 and 573-574, current body
  since `021`), so they run as `postgres`, read `play_events` /
  `user_weekly_stats` without filtering by caller, and return user ids
  for the whole period — any `authenticated` caller could use them to
  bypass the per-owner policies on those two tables. Their ACL in `017`
  (lines 2721-2723 and 2784-2786) already does `REVOKE ALL ... FROM
  PUBLIC`, with `GRANT ALL` only to `authenticated` and to `service_role`
  — no `GRANT ... TO anon` — so unlike the five functions `025` closed,
  this file needs only one `REVOKE` line per function (`FROM
  authenticated`); `PUBLIC` and `anon` are not touched. No `GRANT`:
  `service_role` keeps the grant it already has from `017`. No `CREATE OR
  REPLACE`: neither body, signature, volatility, `SECURITY DEFINER` nor
  `search_path` changes for either function. Same warning as `025`/`031`:
  a future `DROP` + `CREATE FUNCTION` on either of these two resets its
  ACL, and the default privileges `017` sets (lines 3111-3112, `GRANT ALL
  ON FUNCTIONS TO anon` and `TO authenticated`) hand `EXECUTE` back to
  both `anon` and `authenticated`; both the `REVOKE ... FROM PUBLIC` from
  `017` and the `REVOKE` below would need to be repeated. `BEGIN`/`COMMIT`,
  same as every file that has changed privileges on the live database
  since `025`: both functions end up revoked, or neither does. Nobody
  calls them: not the backend (`services/`, `routes/`, 0 hits), not
  another function, policy or view in `public` per `017`, and not the one
  live cron job (`purge-old-data` -> `purge_old_data()`). This is a
  normal migration: it applies to the live database and also runs when
  building a new database, after `031`.

  `025`'s header and entry pair `017`'s line numbers with these names in
  a different order; the correct lines are `get_active_users_in_period`
  2721, `get_users_with_weekly_stats` 2784, `move_playlist_track` 2838
  (`025` itself is not edited).

  Before applying, check for drift. Three queries.

  Query 1 (privileges and security, `031`'s query 2 shape):

  ```sql
  select p.oid::regprocedure as function, p.prosecdef, p.proconfig,
         has_function_privilege('public', p.oid, 'EXECUTE') as public,
         has_function_privilege('anon', p.oid, 'EXECUTE') as anon,
         has_function_privilege('authenticated', p.oid, 'EXECUTE') as authenticated,
         has_function_privilege('service_role', p.oid, 'EXECUTE') as service_role
  from pg_proc p
  where p.oid in ('public.get_active_users_in_period(date, date)'::regprocedure,
                  'public.get_users_with_weekly_stats(date[])'::regprocedure)
  order by 1;
  ```

  should return 2 rows, both `prosecdef = t`, `proconfig =
  {"search_path=public, pg_temp"}` (`021`), `public = f`, `anon = f`,
  `authenticated = t`, `service_role = t` (`017` lines 2721-2723 and
  2784-2786). If the `regprocedure` cast fails because the signature does
  not exist, that is also drift.

  Query 2 (callers across the whole catalog, not only `public`, the (a)
  and (b) shape from the `025` entry above):

  (a)

  ```sql
  select d.classid::regclass as catalog,
         pg_catalog.pg_describe_object(d.classid, d.objid, d.objsubid) as dependent,
         d.refobjid::regprocedure as helper
  from pg_catalog.pg_depend d
  where d.refclassid = 'pg_catalog.pg_proc'::regclass
    and d.refobjid in ('public.get_active_users_in_period(date, date)'::regprocedure,
                       'public.get_users_with_weekly_stats(date[])'::regprocedure)
  order by 2;
  ```

  should return 0 rows — no policy, view, default or trigger depends on
  either function.

  (b)

  ```sql
  select p.oid::regprocedure as caller, p.prosecdef
  from pg_catalog.pg_proc p
  where p.prosrc ~ '\m(get_active_users_in_period|get_users_with_weekly_stats)\M'
    and p.oid not in ('public.get_active_users_in_period(date, date)'::regprocedure,
                      'public.get_users_with_weekly_stats(date[])'::regprocedure)
  order by 1;
  ```

  should return 0 rows — no other body in `017` names either function.

  Query 3 (cron):

  ```sql
  select jobname, schedule, command from cron.job order by jobname;
  ```

  should return 1 row, `purge-old-data`, `0 4 * * 0`, `select
  purge_old_data()` (this README, "INCOMPLETE" section, consulted
  2026-09-06). An extra row that calls either function is drift; an
  extra row that does not call either is worth noting but does not
  block this file.

  Any other result on any of the three queries is drift to report as a
  new finding, and `032` does not apply over it.

  After applying, verify with the same three queries. Query 1: the same
  2 rows, `authenticated = f` on both, everything else unchanged
  (`service_role = t`, `public = f`, `anon = f`, `prosecdef`/`proconfig`
  unchanged). Query 2 and Query 3: unchanged.

  Note on query 1: `has_function_privilege` resolves role inheritance,
  which is why it is used instead of comparing `proacl` as text — same
  criterion as `025`.

  Functional check, from the issue's QA checklist: `set role
  authenticated; select * from get_active_users_in_period(current_date -
  7, current_date);` and the same with `get_users_with_weekly_stats(array
  [current_date])` should both return `permission denied for function`,
  not rows; the same with `anon`, which already gave that error since
  `017`; `reset role;` after.
- `033_move_playlist_track_stop_returning_sqlerrm.sql` — the two
  `EXCEPTION` branches of `move_playlist_track` that returned `SQLERRM`
  (`WHEN unique_violation` when the constraint is not
  `ux_playlist_order_key`, and `WHEN OTHERS`) now write the detail with
  `RAISE LOG` (the message, `SQLSTATE`, `p_playlist_id`, and, in the
  first branch, `v_constraint`) and return `'internal_error'` (#148).
  `internal_error` is `AppError`'s default reason
  (`docs/api/conventions.md`) and does not collide with the function's
  own four reasons. `RAISE LOG`, not `RAISE WARNING`: with Postgres's
  default GUCs a `LOG` message reaches only the server log, while a
  `WARNING` also travels to the client — see the file's own header for
  the full reasoning on both.

  What does not change: the signature, `RETURNS json`, `LANGUAGE
  plpgsql`, volatility, `SECURITY DEFINER`, `SET search_path TO
  'public', 'pg_temp'`, the owner check, the `FOR UPDATE` lock, the
  `order_key` reorder, the `order_key_conflict` branch and the other
  three reasons; the backend does not change either — the service
  already turns any `ok: false` other than `order_key_conflict` into
  `upstream_error` — and no HTTP response changes.

  `CREATE OR REPLACE FUNCTION`, not `DROP` + `CREATE`: the signature is
  unchanged, so it keeps the ACL `028` left (`anon = f`, `authenticated
  = t`, `service_role = t`, `PUBLIC = f`) without any `GRANT`/`REVOKE`;
  same warning as `025`/`031`/`032` about a future `DROP` + `CREATE
  FUNCTION` resetting the ACL and the default privileges (`017` lines
  3111-3112) handing `EXECUTE` back to `anon`. `BEGIN`/`COMMIT`, same as
  every file that has changed a function on the live database since
  `025`. This is a normal migration: it applies to the live database and
  also runs when building a new database from `017`, after `032`.

  Verification that the body is byte-for-byte identical to `029` except
  for those two branches:

  ```sh
  S=db/migrations/029_drop_playlist_tracks_position.sql
  N=db/migrations/033_move_playlist_track_stop_returning_sqlerrm.sql
  fn() { awk -v fn="FUNCTION public.$2(" 'index($0, fn) && /^CREATE/ {hit=1} hit {print} hit && /^\$function\$;/ {exit}' "$1"; }
  E=$(mktemp)
  cat > "$E" <<'EOF2'
  107c107,108
  <     RETURN json_build_object('ok', false, 'error', SQLERRM);
  ---
  >     RAISE LOG 'move_playlist_track: unique_violation on constraint % for playlist %: % (SQLSTATE %)', v_constraint, p_playlist_id, SQLERRM, SQLSTATE;
  >     RETURN json_build_object('ok', false, 'error', 'internal_error');
  109c110,111
  <     RETURN json_build_object('ok', false, 'error', SQLERRM);
  ---
  >     RAISE LOG 'move_playlist_track: unhandled error for playlist %: % (SQLSTATE %)', p_playlist_id, SQLERRM, SQLSTATE;
  >     RETURN json_build_object('ok', false, 'error', 'internal_error');
  EOF2
  diff <(fn "$S" move_playlist_track) <(fn "$N" move_playlist_track) | cmp - "$E" && echo OK-body
  ```

  The diff against `029` is exactly those two branches: two `RETURN`
  lines changed, two `RAISE LOG` lines added.

  Before applying, check for drift. Three queries.

  Query (a) (body):

  ```sql
  select md5(replace(prosrc, E'\r', '')) from pg_proc where oid = 'public.move_playlist_track(uuid, integer, integer, text)'::regprocedure;
  ```

  should return `0369dacb87648e2f13d31e5efd966126`, the same value the
  `029` entry publishes as "After applying" for `move_playlist_track`,
  obtained with the `extract` recipe the `022` entry publishes, pointed
  at `029`. If the cast to `regprocedure` fails, that is also drift.

  Query (b) (attributes and privileges):

  ```sql
  select p.oid::regprocedure as function, p.prosecdef, p.provolatile, p.proconfig,
         has_function_privilege('anon', p.oid, 'EXECUTE') as anon,
         has_function_privilege('authenticated', p.oid, 'EXECUTE') as authenticated,
         has_function_privilege('service_role', p.oid, 'EXECUTE') as service_role,
         exists(
           select 1 from aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
           where a.grantee = 0
         ) as public
  from pg_proc p
  where p.pronamespace = 'public'::regnamespace and p.proname = 'move_playlist_track';
  ```

  should return exactly 1 row, no overloads:
  `move_playlist_track(uuid,integer,integer,text)`, `prosecdef = t`,
  `provolatile = v`, `proconfig = {"search_path=public, pg_temp"}`,
  `anon = f`, `authenticated = t`, `service_role = t`, `public = f` —
  the values `028` (b) and `029` (b)/(h) leave.

  Query (c) (no other function still leaks the raw text):

  ```sql
  select p.oid::regprocedure from pg_proc p
  where p.pronamespace = 'public'::regnamespace
    and p.prosrc ~ '''error''\s*,\s*SQLERRM';
  ```

  should return 1 row, `move_playlist_track(uuid,integer,integer,text)`.

  Any other result on any of the three queries is drift to report as a
  new finding, and `033` does not apply over it.

  After applying, verify with the same three queries. Query (a): now
  `2150b04838d98c1526a097e64c9e1204` (md5 of `033`'s body with the same
  recipe). Query (b): unchanged. Query (c): 0 rows.

  QA, without leaving a trace (NOT PROVEN: not run against any
  Postgres):

  ```sql
  begin;
  select public.move_playlist_track('<playlist_id with at least 2 tracks>', 1, 2, NULL);
  rollback;
  ```

  run as `postgres`/`service_role` (`auth.uid()` null) in the SQL
  editor: the `UPDATE ... SET order_key = NULL` violates the `NOT NULL`
  `028` put on `order_key` (23502, not `unique_violation`), falls into
  `WHEN OTHERS`, and should return `{"ok" : false, "error" :
  "internal_error"}`; before applying, the same call returns the raw
  Postgres text (`null value in column "order_key" ...`), for contrast.
  Afterwards, the Postgres logs in Supabase's Logs Explorer should show
  a `LOG` line with `move_playlist_track: unhandled error for playlist
  <playlist_id>: null value in column ... (SQLSTATE 23502)`, and the SQL
  editor's response should carry no notice with that text. The unnamed
  `unique_violation` branch has no known trigger (the function only
  writes `order_key`, covered by `ux_playlist_order_key`); it is covered
  by the diff above instead.
- `034_cover_user_likes_pagination_tiebreaker.sql` — replaces the two
  non-unique indexes `017` declares on `user_likes` (lines 1963 and
  1970): `idx_user_likes_user_created` (`user_id, created_at DESC`) and
  `idx_user_likes_sync` (`user_id, updated_at`) (#150). Both keyset-
  paginated readers in `services/likes_service.py` sort by `track_id` as
  a tiebreaker — `_LIST_SORT` and `_SYNC_SORT`, both `id_column=
  "track_id"` — and `apply_page()` in `core/pagination.py` applies each
  `SortKey`'s `descending` flag to both `ORDER BY` columns, so without
  `track_id` in the index Postgres has to sort the rows tied on
  `created_at`/`updated_at` itself instead of resolving the `ORDER BY`
  straight from the index. `created_at` moves from `DESC` to `ASC`:
  `_LIST_SORT` has `descending=False`, so `list_likes()` (`GET /likes`)
  really sorts `created_at ASC, track_id ASC` — the opposite direction
  of the index `017` declares. `updated_at` was already ascending,
  matching `_SYNC_SORT` (`sync_likes()`, `GET /likes/sync`), so
  `idx_user_likes_sync` only gains `track_id`.
  `list_liked_playlist_tracks()`, `list_liked_playlist_track_ids()` and
  its `_count_through()` in `services/playlist_service.py` share the
  same `(created_at ASC, track_id ASC)` shape and benefit from the same
  index, with no code change. The one `DESC` reader left,
  `_latest_liked_created_at()` (`ORDER BY created_at DESC`, one column,
  no `track_id`), still uses the same btree scanned backwards — the
  mirror of how `_liked_summary()` (`ORDER BY created_at ASC`) already
  reads today's `DESC` index forwards. Same names as before
  (`idx_user_likes_user_created`, `idx_user_likes_sync`): unlike `028`'s
  `ux_playlist_order_key`, this stays a non-unique support index, not a
  change from non-unique to unique, so no new name is needed. No guards
  (no `IF EXISTS`/`IF NOT EXISTS`, no `CREATE INDEX CONCURRENTLY`, which
  cannot run inside a transaction anyway): drift must fail loudly, same
  reasoning as `024`-`033`. `BEGIN`/`COMMIT`: both indexes land together
  or not at all. Locks: `DROP INDEX` and `CREATE INDEX` without
  `CONCURRENTLY` each take `ACCESS EXCLUSIVE`, then `SHARE`, on
  `user_likes` until `COMMIT` — reads and writes against likes wait
  while the two indexes rebuild. Does not touch `user_likes_pkey`
  (`user_id, track_id`), the table itself, any function, policy or
  grant — an index needs no `GRANT`. Nothing under `routes/`,
  `services/`, `models/` or `test/` changes. This is a normal migration:
  it applies to the live database and also runs when building a new
  database from `017` onwards, after `033`.

  Before applying, check for drift, comparable with `017` lines 1732,
  1963 and 1970:

  ```sql
  select indexname, indexdef
  from pg_indexes
  where schemaname = 'public' and tablename = 'user_likes'
  order by indexname;
  ```

  should return exactly 3 rows: `idx_user_likes_sync` (`CREATE INDEX
  idx_user_likes_sync ON public.user_likes USING btree (user_id,
  updated_at)`), `idx_user_likes_user_created` (`CREATE INDEX
  idx_user_likes_user_created ON public.user_likes USING btree (user_id,
  created_at DESC)`) and `user_likes_pkey` (`CREATE UNIQUE INDEX
  user_likes_pkey ON public.user_likes USING btree (user_id,
  track_id)`). Any other result is drift to report as a new finding, and
  `034` does not apply over it.

  Before applying, also capture the baseline plans: run the two
  `EXPLAIN` queries below against the current (unreplaced) indexes and
  save their output, for the before/after comparison the issue asks for
  ("Measure before and after") — once `034` is applied, the "before"
  plan can no longer be measured.

  After applying, verify: the same query still returns exactly 3 rows,
  `idx_user_likes_sync` now `CREATE INDEX idx_user_likes_sync ON
  public.user_likes USING btree (user_id, updated_at, track_id)`,
  `idx_user_likes_user_created` now `CREATE INDEX
  idx_user_likes_user_created ON public.user_likes USING btree (user_id,
  created_at, track_id)` (no `DESC`), `user_likes_pkey` unchanged.

  QA, plans (NOT PROVEN: not run against any Postgres). Pick a real
  `user_id` with more than one page of likes and a cursor taken from a
  row on its first page. The exact shape `list_likes()` runs, `_COLUMNS`
  from `services/likes_service.py` as the `SELECT` list:

  ```sql
  EXPLAIN (ANALYZE, BUFFERS)
  SELECT track_id, title, artists, album, album_id, thumbnail_url,
         duration_seconds, created_at, updated_at, deleted_at
  FROM user_likes
  WHERE user_id = '<uuid>'
    AND deleted_at IS NULL
    AND (created_at > '<cursor_created_at>'
         OR (created_at = '<cursor_created_at>'
             AND track_id > '<cursor_track_id>'))
  ORDER BY created_at ASC, track_id ASC
  LIMIT 51;
  ```

  and the shape `sync_likes()` runs:

  ```sql
  EXPLAIN (ANALYZE, BUFFERS)
  SELECT track_id, title, artists, album, album_id, thumbnail_url,
         duration_seconds, created_at, updated_at, deleted_at
  FROM user_likes
  WHERE user_id = '<uuid>'
    AND (updated_at > '<cursor_updated_at>'
         OR (updated_at = '<cursor_updated_at>'
             AND track_id > '<cursor_track_id>'))
  ORDER BY updated_at ASC, track_id ASC
  LIMIT 51;
  ```

  `LIMIT 51` is `fetch_limit` (the default page `limit` of 50, plus 1) —
  `PageRequest.fetch_limit` and `DEFAULT_LIMIT` in `core/pagination.py`.
  Expected: `Index Scan using idx_user_likes_user_created` for the
  first, `Index Scan using idx_user_likes_sync` for the second, neither
  with a `Sort` node for the `ORDER BY`. Both queries run as `postgres`
  and do not apply RLS; the `auth.uid() = user_id` predicate of the
  policy is the same equality on `user_id` the query already carries, so
  it does not change which index the planner picks.

  If the table is small, the planner can still choose `Seq Scan` +
  `Sort` on cost alone — that is not a failure of the index. In that
  case, repeat each `EXPLAIN` inside `begin; set local enable_seqscan =
  off; ...; rollback;` and confirm it now uses the new index with no
  `Sort`; the same `EXPLAIN` measured before applying, against the old
  index, should show a `Sort` or `Incremental Sort` on `track_id` in
  that case.

  Optional: the same `list_likes()` query shape with `select track_id,
  created_at` instead of `_COLUMNS` is the form
  `list_liked_playlist_tracks()` runs, to confirm it also picks up the
  new index.
- `035_library_entries_view.sql` — creates `public.library_entries`, a
  `UNION ALL` view of `playlists` (own playlists, `owner_id` as
  `user_id`, `created_at` as `added_at`, `kind 'playlist'`, `source
  'user'`, a derived `thumbnail_url`, `subtitle` always `NULL`) and
  `library_items` (saved albums and playlists, columns carried through
  as-is except `thumbnail_url`/`artist` going through `nullif(..., '')`
  before landing as `thumbnail_url`/`subtitle`) (#153). It is the first
  view `public` gets in this repo (`grep -in "create view"
  db/migrations/*.sql` was 0 before this file), needed because `GET
  /library` unifies own playlists, saved items and a fixed "liked songs"
  entry into one ordered, paginated list, and every keyset-paginated
  reader in `services/` runs its query over `db.table(...)`, never
  `db.rpc(...)` — a view fits that shape, a function would not. `WITH
  (security_invoker = true)`: the view is created by `postgres`, the
  owner of every table it reads; without that option it would read past
  RLS entirely, exposing every user's playlists and library items to any
  caller. With it, the view re-checks RLS as the calling role, same as
  every other read in this backend.

  `playlists.created_at` is exposed as `added_at` with no `COALESCE`: it
  is nullable in `017` (line 1342), and `GET /playlists`
  (`services/playlist_service.py`'s `_LIST_SORT`) already assumes it is
  populated without a fallback — this view repeats that assumption, not
  a new one.

  An own playlist is never a saved item — there is nothing to save about
  your own — so this view does not deduplicate the two `UNION ALL`
  branches against each other: `POST /library` is assumed to never
  receive one. A playlist saved that way would surface twice, once from
  each branch. Decided in #153, not an oversight.

  RLS scoping is not symmetric between the two branches. On
  `library_items`, `"library_items readable by owner"` (`017` line
  2453, `USING (auth.uid() = user_id)`) is a real second barrier behind
  the `.eq("user_id", ...)` the service adds. On `playlists`, `"playlists
  readable by owner or public"` (`017` line 2526, `USING (is_public OR
  owner_id = auth.uid())`) is not: as an invoker of that policy, the
  caller can also see every other user's *public* playlist through this
  view. The only thing that scopes the playlists branch to "my own
  playlists" is the `.eq("user_id", user_id)`
  `services/library_service.py` adds on top of the view. If that `.eq`
  is ever dropped, `GET /library` starts leaking other users' public
  playlists; `test_list_scopes_query_to_authenticated_user` in
  `test/routes/test_library.py` is what protects it today.

  The thumbnail subquery (a correlated `LIMIT 1` over `playlist_tracks`
  joined to `tracks`, ordered by `order_key`, filtering out a null or
  empty `thumbnail_url`) uses the same thumbnail predicate and
  `order_key` order as `get_user_playlist_thumbnails` since
  `028_use_playlist_tracks_order_key.sql` (not `004`'s original
  version), but not its window: `028` keeps only the first 4 tracks
  (`ROW_NUMBER() ... <= 4`) before filtering by thumbnail, this subquery
  filters first. They agree whenever one of the first 4 tracks has an
  image; otherwise the view still yields a cover and the mosaic is
  empty. This view does not call that function; it needs one thumbnail
  per playlist, not four. As invoker, the subquery relies on `"playlist_tracks
  readable by playlist visibility"` (`017` line 2497) and `"tracks
  readable by authenticated"` (`017` line 2571).

  `REVOKE`/`GRANT`: `017`'s default privileges (lines 3130-3133 and
  3140-3143, `ALTER DEFAULT PRIVILEGES ... GRANT ALL ON TABLES TO anon,
  authenticated`) apply to any relation created afterwards, including a
  view, so `library_entries` is born with `ALL` granted to both `anon`
  and `authenticated`. This file revokes both and grants back only
  `SELECT` to `authenticated`: nobody reads this view as `anon`, and
  writing through it makes no sense — a `UNION ALL` view is not
  updatable in Postgres either way. `service_role` is untouched, keeping
  the `ALL` the same default privileges already grant it, moot in
  practice since there is nothing to write through the view.

  No guards (no `CREATE OR REPLACE VIEW`, no `IF NOT EXISTS`): drift —
  an already-existing `library_entries`, or the columns/policies this
  file depends on looking different from `017`/`028` — must fail
  loudly, same reasoning as `024`-`034`. `BEGIN`/`COMMIT`: the view and
  its grants land together or not at all. Touches no table, function,
  trigger or existing policy; no index added (performance is left for
  live measurement, see the issue's plan, Risks). This is a normal
  migration: it applies to the live database and also runs when
  building a new database from `017` onwards, after `034`.

  Before applying, check for drift. Four queries.

  Query 1 (version; `security_invoker` on views exists since Postgres
  15):

  ```sql
  select current_setting('server_version_num')::int >= 150000 as ok;
  ```

  should return `t`.

  Query 2 (name free):

  ```sql
  select to_regclass('public.library_entries');
  ```

  should return `NULL`.

  Query 3 (columns the view reads):

  ```sql
  select table_name, column_name, data_type, is_nullable
  from information_schema.columns
  where table_schema = 'public'
    and ((table_name = 'playlists' and column_name in ('id', 'owner_id', 'title', 'created_at'))
      or (table_name = 'library_items' and column_name in ('id', 'user_id', 'kind', 'source', 'external_id', 'title', 'thumbnail_url', 'artist', 'added_at'))
      or (table_name = 'playlist_tracks' and column_name in ('playlist_id', 'track_id', 'order_key'))
      or (table_name = 'tracks' and column_name in ('id', 'thumbnail_url')))
  order by table_name, column_name;
  ```

  should return 18 rows; `is_nullable = 'NO'` on all of them except
  `playlists.created_at` (`YES`, `017` line 1342);
  `playlist_tracks.order_key` is `NO` since `028`.

  Query 4 (policies the view inherits as invoker):

  ```sql
  select tablename, policyname, cmd, roles
  from pg_catalog.pg_policies
  where schemaname = 'public'
    and tablename in ('library_items', 'playlist_tracks', 'playlists', 'tracks')
    and cmd in ('SELECT', 'ALL')
  order by tablename, policyname;
  ```

  should return exactly 5 rows, all `{authenticated}`: `library_items
  readable by owner` (SELECT, `017` line 2453), `playlist_tracks
  manageable by playlist owner` (ALL, line 2486), `playlist_tracks
  readable by playlist visibility` (SELECT, line 2497), `playlists
  readable by owner or public` (SELECT, line 2526), `tracks readable by
  authenticated` (SELECT, line 2571); with `qual` equivalent to those
  lines.

  As a data point, not a blocker: `select count(*) from public.playlists
  where created_at is null;` is expected `0`; anything else is a new
  finding that already affects `GET /playlists` today, independent of
  this file.

  Any other result on any of the four queries is drift to report as a
  new finding, and `035` does not apply over it.

  After applying: Query 2 returns `library_entries`; `select reloptions
  from pg_class where oid = 'public.library_entries'::regclass;` returns
  `{security_invoker=true}`; `select has_table_privilege('anon',
  'public.library_entries', 'SELECT'), has_table_privilege('authenticated',
  'public.library_entries', 'SELECT'), has_table_privilege('authenticated',
  'public.library_entries', 'INSERT');` returns `f, t, f`. If the
  endpoint responds 502 and the log shows PostgREST cannot find the
  relation, reload the schema cache with `NOTIFY pgrst, 'reload
  schema';`.

  Functional QA (marked NOT PROVEN: not run against any Postgres),
  leaving no trace:

  ```sql
  begin;
  set local role authenticated;
  set local request.jwt.claims = '{"sub": "<user uuid>", "role": "authenticated"}';
  select kind, source, id, title, thumbnail_url, subtitle, added_at
  from public.library_entries
  where user_id = '<user uuid>'
  order by added_at desc, row_id desc
  limit 51;
  rollback;
  ```

  should mix own playlists (`source = 'user'`) with saved items ordered
  by date; the same `select` without the `where user_id` clause should
  also show other users' public playlists (confirming the RLS scoping
  note above) and no other user's `library_items` row.

- `036_recent_activity_metadata_shape.sql` — converts, once, the
  `metadata` of the `recent_activity` rows written by the previous client
  (`display_name`, `artist_name`, `thumbnail_url`) to the fixed shape
  `POST /recents` now writes: exactly `title`, `subtitle` and
  `thumbnail_url`, always the three keys. It is the first data migration
  in the repo: a single `UPDATE` inside `BEGIN`/`COMMIT`, with no DDL,
  no policies and no guards. Only rows where `metadata ? 'display_name'`
  are touched; the new jsonb is built from scratch, so every other legacy
  key is dropped, `title` is copied from `display_name` and `subtitle`
  from `artist_name` (JSON null if missing) without inventing data, and
  `thumbnail_url` gets its first `=w[0-9]+-h[0-9]+` (ASCII digits) replaced by
  `=w512-h512` (`regexp_replace` without the `g` flag, the same rule as
  `_normalize_thumbnail_url()` in `services/activity_service.py`; the two
  must change together). It is idempotent through the `WHERE`. Rows with
  `artist_name` and no `display_name` are not touched. It is a normal
  migration: it is applied to the live database, and on a new database
  built from `017` it runs after `035` and updates 0 rows. It is a
  numbered migration and not a backfill in `db/backfills/` because it is
  a one-time conversion of legacy rows, idempotent through its `WHERE`,
  not a regenerable backfill that is produced again from data. Apply it
  AFTER deploying the new `POST /recents` code: the current `POST`
  accepts free-form `metadata`, so legacy rows that arrive between the
  first application and the deploy stay unconverted; since `036` is
  idempotent, it is run again and cleans them up.

  Before applying, check for drift. Four queries.

  Query 1 (the column):

  ```sql
  select data_type, is_nullable, column_default
  from information_schema.columns
  where table_schema = 'public' and table_name = 'recent_activity' and column_name = 'metadata';
  ```

  should return 1 row: `jsonb`, `NO`, `'{}'::jsonb` (`017`, line 1393).

  Query 2 (triggers; this is what guarantees `played_at` does not move):

  ```sql
  select tgname from pg_trigger
  where tgrelid = 'public.recent_activity'::regclass and not tgisinternal;
  ```

  should return 0 rows (`017` declares no trigger on `recent_activity`).

  Query 3 (state; values to write down, no fixed expectation):

  ```sql
  select count(*) as total,
         count(*) filter (where metadata ? 'display_name') as to_migrate,
         count(*) filter (where metadata ? 'artist_name' and not metadata ? 'display_name') as artist_name_only,
         count(*) filter (where metadata ? 'display_name' and coalesce(metadata ->> 'display_name', '') = '') as empty_title_after
  from public.recent_activity;
  ```

  `to_migrate` is how many rows `036` will touch. If `artist_name_only`
  is not 0, the check after applying will not return 0: those rows are
  not touched and the repo owner decides. `empty_title_after` is how many
  migrated rows will end with a null or empty `title`.

  Query 4 (`played_at` fingerprint, to write down):

  ```sql
  select md5(string_agg(id::text || '|' || played_at::text, ',' order by id)) as played_at_fp
  from public.recent_activity;
  ```

  Any result different from the expected one in Query 1 or 2 is drift to
  report as a new finding, and `036` is not applied on top of it.

  After applying:

  ```sql
  select count(*) from public.recent_activity
  where metadata ? 'display_name' or metadata ? 'artist_name';
  ```

  should return 0; if not, it must match `artist_name_only` from Query 3
  and the repo owner decides.

  ```sql
  select count(*) from public.recent_activity
  where metadata ? 'title' and coalesce(metadata ->> 'title', '') = '';
  ```

  should equal `empty_title_after` (it can be higher if the earlier
  free-form `POST /recents` stored rows with an empty `title`; those are
  not from `036`). Query 3 again: same `total`, `to_migrate = 0`. Query 4
  again: same `played_at_fp`; if `POST /recents` had traffic between the
  two reads it changes because of that traffic and not because of `036`,
  so run before and after in a window with no use, or on a copy.
  Idempotency: `begin;` + the `UPDATE` of `036` + `rollback;` reports
  `UPDATE 0`. Sample:

  ```sql
  select metadata from public.recent_activity where metadata ? 'title' limit 5;
  ```

  shows the three keys and `thumbnail_url` with `=w512-h512`. These
  expected values (same `total` in Query 3, the sample with
  `=w512-h512`) assume there was no traffic and no rows of another shape
  in between: `total` going up because of new traffic, or a row whose
  `thumbnail_url` has no size suffix not showing `=w512-h512`, is normal
  and not a failure of `036`.

- `037_recent_activity_legacy_rows.sql` — cleans, once, the
  `recent_activity` rows written before the fixed shape (#168). It converts
  first and deletes after, in two statements inside `BEGIN`/`COMMIT`, with
  no DDL, no policies and no guards. Convert: a playlist row without a
  valid kind (absent, null or any value outside `user`, `genre`, `liked`)
  gets `liked` when `entity_id = 'liked'`, `genre` when `gp.id::text =
  ra.entity_id` for a row of `genre_playlists`, and `user` when `p.id::text
  = ra.entity_id` for a row of `playlists` (by existence of the id, without
  `owner_id`, like `POST /recents`), in that order and with no default
  branch; the matches cast the uuid to text and never the text to uuid,
  because `entity_id` is free text. The key
  is added with `metadata || jsonb_build_object(...)`. Delete: every row
  still outside the shape, that is a playlist row without a valid kind, any
  row whose `title` is not a JSON string with at least one non-space
  character, and any row whose `metadata` is not a JSON object. Why it
  deletes: the repo owner decided not to guess (#168). A playlist that still
  exists is recognized by its id; what matches nothing (a deleted playlist,
  an unknown id) cannot be resolved without guessing and is deleted. There
  is no default branch. The
  `DELETE` includes the two groups `036` left on purpose
  (`artist_name_only` and `empty_title_after`) and the non-object rows the
  earlier version of this entry treated as drift. The kind predicate is
  wrapped in `COALESCE` because `metadata ->> 'kind' IN (...)` is NULL when
  the key is missing. It is idempotent: each statement is restricted to
  what is still outside the shape, so a second run affects 0 rows.
  `played_at` is not named, so it does not move. No table references
  `recent_activity` (`017` only declares the outgoing FK to `auth.users`,
  line 2266), so the `DELETE` cascades to nothing. It is a normal
  migration: it is applied to the live database, and on a new database
  built from `017` it runs after `036` and affects 0 rows. It is a
  numbered migration and not a backfill in `db/backfills/` for the same
  reason as `036`. It is irreversible: what it deletes is not recovered
  without a backup.

  Order: AFTER applying `036` (blocking, see Query 4) and AFTER deploying
  the new `POST /recents` code (the previous `POST` does not write `kind`).
  Between the deploy and the application, `GET /recents` returns the old
  rows as stored (a playlist without `kind`), with no default: apply it
  soon. If rows outside the shape arrive in that window, `037` is run
  again.

  Before applying, check for drift. Seven queries.

  Query 1 (the column): same query as Query 1 of `036`; should return 1
  row: `jsonb`, `NO`, `'{}'::jsonb`.

  Query 2 (triggers): same query as Query 2 of `036`; should return 0
  rows.

  Query 3 (the type of the ids `037` compares against):

  ```sql
  select table_name, data_type from information_schema.columns
  where table_schema = 'public' and table_name in ('genre_playlists', 'playlists')
    and column_name = 'id'
  order by table_name;
  ```

  should return 2 rows, both `uuid` (`017`, lines 1245 and 1337).

  Query 4 (`036` applied; BLOCKING):

  ```sql
  select count(*) from public.recent_activity where metadata ? 'display_name';
  ```

  must return 0. If not, apply `036` first: `037` would delete those rows
  (they have no `title`) instead of letting them convert.

  Query 5 (what is converted and deleted; write it down):

  ```sql
  with c as (
    select ra.*,
           jsonb_typeof(ra.metadata) = 'object' as is_object,
           coalesce(ra.metadata ->> 'kind' in ('user', 'genre', 'liked'), false) as kind_ok,
           jsonb_typeof(ra.metadata -> 'title') = 'string'
             and ra.metadata ->> 'title' ~ '[^[:space:]]' as title_ok,
           ra.entity_id = 'liked' as is_liked,
           exists (select 1 from public.genre_playlists gp where gp.id::text = ra.entity_id) as is_genre,
           exists (select 1 from public.playlists p where p.id::text = ra.entity_id) as is_user
    from public.recent_activity ra
  )
  select count(*) as total,
         count(*) filter (where entity_type = 'playlist' and is_object and not kind_ok and title_ok and is_liked) as to_liked,
         count(*) filter (where entity_type = 'playlist' and is_object and not kind_ok and title_ok and not is_liked and is_genre) as to_genre,
         count(*) filter (where entity_type = 'playlist' and is_object and not kind_ok and title_ok and not is_liked and not is_genre and is_user) as to_user,
         count(*) filter (where entity_type = 'playlist' and not kind_ok and not is_liked and not is_genre and not is_user) as delete_unmapped_kind,
         count(*) filter (where not is_object) as delete_non_object,
         count(*) filter (where is_object and not title_ok) as delete_no_title,
         count(*) filter (where not is_object or not title_ok
                          or (entity_type = 'playlist' and not kind_ok and not is_liked and not is_genre and not is_user)) as delete_total,
         count(*) filter (where entity_type = 'playlist' and kind_ok
                          and ((metadata ->> 'kind' = 'liked') <> is_liked)) as kind_entity_mismatch,
         count(*) filter (where entity_type = 'playlist' and not kind_ok and is_genre and is_user) as genre_user_overlap,
         count(*) filter (where entity_type = 'playlist' and is_object and not kind_ok and title_ok
                          and not is_liked and not is_genre and is_user
                          and not exists (select 1 from public.playlists p
                                          where p.id::text = c.entity_id and p.owner_id = c.user_id)) as to_user_other_owner
  from c;
  ```

  `to_liked`, `to_genre` and `to_user` count only the converted rows that
  survive (the ones that also have no `title` are converted and deleted,
  and count in `delete_no_title`). `delete_total` is the number the
  `DELETE` will report. `kind_entity_mismatch` is informational, expected
  0: `037` does not touch it (a row with a valid kind that is inconsistent
  with `entity_id`); if it is not 0, the repo owner decides.
  `genre_user_overlap` is informational, expected 0: an id present in both
  `genre_playlists` and `playlists` becomes `genre` by the order of the
  `CASE`. `to_user_other_owner` is informational: it counts the recents of
  a playlist of another user that become `user`; it does not block (the
  repo owner decided the match by existence), it only reports.

  Query 6 (list of what is deleted, to look at, and to save as CSV if the
  repo owner wants to keep it). Before applying, its row count is
  `delete_total` of Query 5. Queries 6 and 7 describe the state before
  applying, so they exclude what the `UPDATE` is going to convert; the
  `DELETE` of `037` runs after the `UPDATE` and does not need it:

  ```sql
  select id, user_id, entity_type, entity_id, metadata, played_at
  from public.recent_activity ra
  where jsonb_typeof(metadata) <> 'object'
     or jsonb_typeof(metadata -> 'title') is distinct from 'string'
     or metadata ->> 'title' !~ '[^[:space:]]'
     or (entity_type = 'playlist'
         and not coalesce(metadata ->> 'kind' in ('user', 'genre', 'liked'), false)
         and entity_id <> 'liked'
         and not exists (select 1 from public.genre_playlists gp where gp.id::text = entity_id)
         and not exists (select 1 from public.playlists p where p.id::text = entity_id))
  order by user_id, played_at desc;
  ```

  Query 7 (`played_at` fingerprint of the rows that survive; write it
  down):

  ```sql
  select md5(string_agg(id::text || '|' || played_at::text, ',' order by id)) as played_at_fp
  from public.recent_activity
  where not (jsonb_typeof(metadata) <> 'object'
     or jsonb_typeof(metadata -> 'title') is distinct from 'string'
     or metadata ->> 'title' !~ '[^[:space:]]'
     or (entity_type = 'playlist'
         and not coalesce(metadata ->> 'kind' in ('user', 'genre', 'liked'), false)
         and entity_id <> 'liked'
         and not exists (select 1 from public.genre_playlists gp where gp.id::text = entity_id)
         and not exists (select 1 from public.playlists p where p.id::text = entity_id)));
  ```

  A result different from the expected one in Query 1, 2, 3 or 4 is drift
  to report as a new finding, and `037` is not applied on top of it.

  After applying:

  ```sql
  select count(*) from public.recent_activity
  where entity_type = 'playlist'
    and not coalesce(metadata ->> 'kind' in ('user', 'genre', 'liked'), false);
  ```

  returns 0 (no playlist row without a valid kind), and

  ```sql
  select count(*) from public.recent_activity
  where jsonb_typeof(metadata) <> 'object'
     or jsonb_typeof(metadata -> 'title') is distinct from 'string'
     or metadata ->> 'title' !~ '[^[:space:]]';
  ```

  returns 0 (no row without a valid title). The new `total` is the old
  `total` minus `delete_total` of Query 5, and the counts by kind go up by
  `to_liked`, `to_genre` and `to_user`:

  ```sql
  select metadata ->> 'kind' as kind, count(*)
  from public.recent_activity
  where entity_type = 'playlist'
  group by 1;
  ```

  The `played_at` fingerprint over all rows equals the one of Query 7.
  Album and artist rows carry no `kind`:

  ```sql
  select count(*) from public.recent_activity
  where entity_type <> 'playlist' and metadata ? 'kind';
  ```

  returns 0. Idempotency: `begin;` + the `UPDATE` and the `DELETE` of
  `037` + `rollback;` reports `UPDATE 0` and `DELETE 0`. Same traffic
  caveat as `036`: run it in a window without use. None of these queries
  has been run: there is no local database, and the repo owner runs them.

- `038_likes_sync_checkpoint.sql` — creates `public.likes_sync_checkpoint()`,
  `STABLE`, no arguments, returning `now() - interval '60 seconds'`
  (`timestamptz`) (#180). `GET /likes` and `GET /likes/sync` return it as
  `data.checkpoint`; the client sends it back as `since`. It is a function
  and not Python because the clock has to be the database's (the one that
  stamps `updated_at`), and PostgREST cannot expose `now()` through
  `.table().select()`. `now()` is the start of the RPC's own transaction,
  earlier than the data query's, which is the safe side. `SECURITY
  INVOKER`, `SET search_path TO 'public'` in the bare form (`019`, `020`).
  Grants: the real role of the client is `authenticated` (anon key plus the
  user's JWT), so `PUBLIC` and `anon` are revoked as in `025`/`028`/`031`
  and `authenticated` gets an explicit `GRANT EXECUTE`, as the view of
  `035` does for a new object read by the user client; `service_role` is
  not touched. Same warning as `025`/`031`/`032`: a future `DROP` +
  `CREATE FUNCTION` resets the ACL and the default privileges return
  `EXECUTE` to `anon`, so both `REVOKE` lines must be repeated. No guards,
  no `CREATE OR REPLACE`; `BEGIN`/`COMMIT`. Normal migration: live and new
  database, after `037`. Deployment order: apply it BEFORE the code; without
  it both GET routes of likes answer 502 (PostgREST `PGRST202`).

  Before applying, check for drift. Two queries.

  Query 1 (free name):

  ```sql
  select to_regprocedure('public.likes_sync_checkpoint()');
  ```

  should return `NULL`.

  Query 2 (default privileges that justify the `REVOKE`):

  ```sql
  select pg_get_userbyid(defaclrole) as owner, defaclacl
  from pg_default_acl
  where defaclnamespace = 'public'::regnamespace and defaclobjtype = 'f'
  order by 1;
  ```

  should show, for `postgres` and `supabase_admin`, `anon`, `authenticated`
  and `service_role` with `X` (`017` lines 3110-3113 and 3120-3123). Any
  other result is drift to report as a new finding, and `038` is not
  applied on top of it.

  After applying, the privileges query:

  ```sql
  select p.proname, p.prosecdef, p.provolatile,
         has_function_privilege('anon', p.oid, 'EXECUTE') as anon,
         has_function_privilege('authenticated', p.oid, 'EXECUTE') as authenticated,
         has_function_privilege('service_role', p.oid, 'EXECUTE') as service_role
  from pg_proc p
  where p.pronamespace = 'public'::regnamespace
    and p.proname = 'likes_sync_checkpoint';
  ```

  should return 1 row: `prosecdef = f`, `provolatile = s`, `anon = f`,
  `authenticated = t`, `service_role = t` (`anon = f` also implies
  `PUBLIC` has no `EXECUTE`). Functional check, leaving no
  trace: `begin; set local role authenticated; select
  public.likes_sync_checkpoint(), now(); rollback;` returns a first column
  equal to the second minus 60 seconds; the same with `anon` returns
  `permission denied for function`. If the routes answer 502 and the log
  shows PostgREST not finding the function, `NOTIFY pgrst, 'reload
  schema';` (note of `035`).

- `039_sync_recents_with_own_playlists.sql` — creates two `SECURITY DEFINER`
  trigger functions on `public.playlists` and one-time cleans orphan recents
  (#189). `sync_recents_on_playlist_rename()` (`AFTER UPDATE OF title`, with
  `WHEN (OLD.title IS DISTINCT FROM NEW.title)`) rewrites `metadata.title`
  of every `recent_activity` row of that playlist;
  `cleanup_recents_on_playlist_delete()` (`AFTER DELETE`) deletes them. Both
  act on every user's rows, in the same transaction as the `PATCH` or
  `DELETE`. Triggers and not application code because `recent_activity`
  has no `DELETE` policy for `authenticated`, its `UPDATE` policy is limited
  to `user_id = auth.uid()`, and the rows of other users are invisible to
  the caller's JWT; `SECURITY DEFINER` for the same reason as `031` (the
  table belongs to `postgres` and has no `FORCE ROW LEVEL SECURITY`).
  `SET search_path TO 'public', 'pg_temp'`. The three statements (rename
  `UPDATE`, delete `DELETE`, cleanup) filter `metadata ->> 'kind' = 'user'`:
  `genre` playlists are not in `playlists` and a `liked` recent has
  `entity_id = 'liked'`, so without the filter the cleanup would delete them.
  `played_at` is not touched. `REVOKE ALL` from `PUBLIC` and `anon` on both
  functions; `authenticated` and `service_role` keep the `EXECUTE` of the
  default privileges of `017`; no `GRANT`, no policy. Same warning as
  `025`/`031`/`038`: a future `DROP` + `CREATE FUNCTION` returns `EXECUTE`
  to `anon`, so both `REVOKE` lines must be repeated. Order inside the file:
  functions, `REVOKE`s, triggers, cleanup (`CREATE TRIGGER` locks
  `playlists` until `COMMIT`, so no delete slips between the cleanup and the
  trigger). The cleanup is idempotent, the file is not reversible. No
  guards, no `CREATE OR REPLACE`; `BEGIN`/`COMMIT`. Normal migration: live
  and new database, after `038`. Apply it BEFORE deploying this PR.

  Before applying, check for drift. Five queries.

  Query 1 (free names):

  ```sql
  select to_regprocedure('public.sync_recents_on_playlist_rename()'),
         to_regprocedure('public.cleanup_recents_on_playlist_delete()');
  ```

  should return `NULL` in both columns.

  Query 2 (triggers of `playlists`):

  ```sql
  select tgname, tgenabled from pg_trigger
  where tgrelid = 'public.playlists'::regclass and not tgisinternal
  order by tgname;
  ```

  should return 2 rows, `trg_bump_playlist_updated_at` and
  `trg_cleanup_library_on_playlist_delete`, both `O` (`017` lines 2117 and
  2124).

  Query 3 (`recent_activity`: what makes `SECURITY DEFINER` enough and
  `played_at` stay put). Query 2 of `036` (triggers of `recent_activity`)
  should return 0 rows, plus:

  ```sql
  select relrowsecurity, relforcerowsecurity, pg_get_userbyid(relowner)
  from pg_class where oid = 'public.recent_activity'::regclass;
  ```

  should return `t`, `f`, `postgres`, plus:

  ```sql
  select policyname, cmd from pg_policies
  where schemaname = 'public' and tablename = 'recent_activity'
  order by cmd;
  ```

  should return 3 rows: `recent_activity insertable by owner` (INSERT),
  `recent_activity readable by owner` (SELECT) and `recent_activity
  updatable by owner` (UPDATE) (`017` line 2552, `030` lines 64-65); none
  is DELETE.

  Query 4 (default privileges that justify the `REVOKE`): Query 2 of `038`,
  same expected result.

  Query 5 (what the cleanup deletes; write the number down):

  ```sql
  select count(*) from public.recent_activity ra
  where ra.entity_type = 'playlist'
    and ra.metadata ->> 'kind' = 'user'
    and not exists (select 1 from public.playlists p where p.id::text = ra.entity_id);
  ```

  should return `0` (the repo owner's count of 2026-10-09: a single
  `kind = 'user'` row, the owner's, of an existing playlist). Another number
  is not drift: it is traffic since then (a playlist deleted, or a
  `POST /recents` to an id that does not exist); write it down, it is what
  the `DELETE` will report. A result different from the expected one in
  Query 1, 2, 3 or 4 is drift to report as a new finding, and `039` is not
  applied on top of it.

  After applying: Query 2 returns 4 rows, the two above plus
  `trg_cleanup_recents_on_playlist_delete` and
  `trg_sync_recents_on_playlist_rename`, all `O`. The privileges query:

  ```sql
  select p.proname, p.prosecdef, p.proconfig,
         has_function_privilege('anon', p.oid, 'EXECUTE') as anon,
         has_function_privilege('authenticated', p.oid, 'EXECUTE') as authenticated,
         has_function_privilege('service_role', p.oid, 'EXECUTE') as service_role
  from pg_proc p
  where p.pronamespace = 'public'::regnamespace
    and p.proname in ('sync_recents_on_playlist_rename',
                      'cleanup_recents_on_playlist_delete')
  order by 1;
  ```

  should return 2 rows with `prosecdef = t`, `proconfig =
  {"search_path=public, pg_temp"}`, `anon = f`, `authenticated = t`,
  `service_role = t`. Query 3 is unchanged (still no `DELETE` policy and no
  triggers on `recent_activity`). Query 5 returns `0` and the migration
  reports `DELETE 0` (the number of Query 5). Functional check, leaving no
  trace, with a real playlist `<id>` that has a `kind = 'user'` recent:

  ```sql
  begin;
  update public.playlists set title = title || ' (check)' where id = '<id>';
  select metadata ->> 'title' from public.recent_activity
  where entity_type = 'playlist' and entity_id = '<id>';
  rollback;
  ```

  returns the title with ` (check)`. None of these queries has been run
  against the live database: the repo owner runs them. Known debt:
  `POST /recents` can create again a row pointing at a playlist that does
  not exist (it does not look the playlist up); Query 5 measures it.

- `040_error_logs_app_version.sql` — adds `public.error_logs.app_version`, a
  nullable `text` column, plus `idx_error_logs_user_created`, a common index
  over `(user_id, created_at DESC)` (#191). A new file, not an edit to `017`:
  the column does not exist there (lines 1161-1196) nor in any file from
  `018` to `039`. The index serves the two queries of
  `services/error_log_service.py` (the dedup and the per-user cap), which
  filter by `user_id` and a range of `created_at`; none of the five indexes
  `017` declares on `error_logs` includes `user_id`. `BEGIN`/`COMMIT`; no
  guards (`IF NOT EXISTS`, `CREATE INDEX CONCURRENTLY`), drift must fail
  loudly, same reasoning as `024`-`034`; no `GRANT`, the column is covered
  by the table's existing grants. Locks: `ADD COLUMN` takes `ACCESS
  EXCLUSIVE` on `error_logs` until `COMMIT`, and the index is built inside
  that same window. Does not touch `client_version` or any other column.
  `services/error_log_service.py` writes `app_version` on every insert.
  This is a normal migration: it applies to the live database and also runs
  when building a new database from `017` onwards, after `039`. **The repo
  owner applies it by hand on the live database BEFORE deploying the code of
  #191**: without the column, every insert answers 502.

  Before applying, check for drift. Two queries, and an optional third.

  Query 1, columns, comparable with `017` lines 1162-1192:

  ```sql
  select column_name, data_type, is_nullable, column_default
  from information_schema.columns
  where table_schema = 'public' and table_name = 'error_logs'
  order by ordinal_position;
  ```

  should return exactly 31 rows, in the order of `017`, none named
  `app_version`, with `track_id` text NO, `platform` text NO, `stage` text
  NO, `user_id` uuid YES, `os_version`/`error_message`/`error_code` text
  YES, `http_status` integer YES, `resolved` boolean YES `false`,
  `created_at` timestamp with time zone YES `now()`.

  Query 2, indexes, comparable with `017` lines 1547-1548 and 1823-1851:

  ```sql
  select indexname, indexdef
  from pg_indexes
  where schemaname = 'public' and tablename = 'error_logs'
  order by indexname;
  ```

  should return exactly 6 rows: `error_logs_pkey` (`CREATE UNIQUE INDEX ...
  USING btree (id)`), `idx_error_logs_client_version` (`(client_version,
  created_at DESC)`), `idx_error_logs_platform` (`(platform, created_at
  DESC)`), `idx_error_logs_stage_status` (`(stage, http_status, created_at
  DESC)`), `idx_error_logs_track` (`(track_id)`) and
  `idx_error_logs_urls_withheld` (`(created_at DESC) WHERE (urls_withheld =
  true)`). Any other result is drift to report as a new finding, and `040`
  is not applied on top of it.

  Query 3 (optional), the CHECK constraints, comparable with `017` lines
  1193-1195:

  ```sql
  select conname, pg_get_constraintdef(oid)
  from pg_constraint
  where conrelid = 'public.error_logs'::regclass and contype = 'c'
  order by conname;
  ```

  should return 3 rows: `platform` in `android|ios`, `source` NULL or one
  of `offline|cache|fresh|fresh-retry`, and `stage` in
  `resolve|playback`. The endpoint depends on those of `platform` and
  `stage`.

  After applying: Query 1 returns 32 rows, the last one `app_version` text
  YES with no default; Query 2 returns 7, with `idx_error_logs_user_created`
  = `CREATE INDEX idx_error_logs_user_created ON public.error_logs USING
  btree (user_id, created_at DESC)`.

- `041_tracks_artists_primary_has_id.sql` — adds the CHECK
  `public.tracks.tracks_artists_primary_has_id`, `NOT VALID`: the first
  artist of a track has a non-empty string `id`. A new file, not an edit to
  `017`: `017` (lines 1421-1432) only declares `tracks_artists_is_array` and
  `tracks_artists_not_empty` on `tracks`, and no file from `018` to `040`
  adds a CHECK to it. It is the database side of the track artists rule
  (`docs/api/conventions.md`, "Track artists"), which the API validates in
  `models/artist_refs.py`: this CHECK covers any other writer, the ones
  outside the repo included (a script with the service role key, the
  dashboard). `COALESCE(..., false)` because a CHECK that evaluates to NULL
  passes and a first artist with no `id` key gives NULL; `'string'` refuses
  a JSON `null` and a number; `<> ''` because an empty id links to nothing.
  `NOT VALID` because genre playlist rows already break it (the owner counted
  61 rows of `genre_playlist_tracks` whose track has a single artist with a
  null id; they can be fewer distinct tracks, since a track can be in several
  genre playlists; the genre script lives outside this repo) and stay until
  genre playlists are rebuilt: it is enforced on every `INSERT`
  and `UPDATE` (the `ON CONFLICT DO UPDATE` of an upsert included) and the
  rows already there are not scanned. A broken row cannot be rewritten with
  broken data, and an `UPDATE` that does not touch `artists` on one fails
  too, because the CHECK is evaluated on the whole new row; rewriting it with
  valid data (an upsert from the API) fixes it. `BEGIN`/`COMMIT`; no guards,
  drift must fail loudly, same reasoning as `024`-`034`. Lock: `ACCESS
  EXCLUSIVE` on `tracks`, brief, no scan. This is a normal migration: it
  applies to the live database and also runs when building a new database
  from `017` onwards, after `040`. Independent of the deploy: it can be
  applied before or after the code. **Warning: from the moment it is
  applied, the genre script fails on any track whose first artist has no id
  (or `""`), and a batch upsert fails as a whole.** The script has to follow
  the rule before it runs again.

  Before applying, check for drift. Query 1:

  ```sql
  select conname, contype, pg_get_constraintdef(oid)
  from pg_constraint
  where conrelid = 'public.tracks'::regclass
  order by conname;
  ```

  should return exactly 4 rows: `tracks_artists_is_array` (`c`),
  `tracks_artists_not_empty` (`c`), `tracks_pkey` (`p`) and
  `tracks_track_id_key` (`u`), comparable with `017` lines 1430-1431, 1683
  and 1691. Any other result is drift to report as a new finding, and `041`
  is not applied on top of it. Query 2, informative and not blocking: how
  many rows will be left unvalidated.

  ```sql
  select count(*)
  from public.tracks
  where not coalesce(jsonb_typeof(artists -> 0 -> 'id') = 'string'
                     and (artists -> 0 ->> 'id') <> '', false);
  ```

  The owner counted 61 rows of `genre_playlist_tracks` whose track has a
  single artist with a null id before `041` was written. This query counts
  rows of `tracks`, and a track can be in several genre playlists, so the
  result can be lower than 61 and is not a floor; it can also be higher if
  other tracks break the rule. Informative only: the rows are not touched by
  `041`.

  After applying: Query 1 returns 5 rows, and

  ```sql
  select convalidated from pg_constraint
  where conname = 'tracks_artists_primary_has_id';
  ```

  returns `false`. Probe, leaving no trace:

  ```sql
  begin;
  insert into public.tracks
    (track_id, title, artists, album, album_id, duration_seconds, thumbnail_url)
  values ('drift-probe', 't', '[{"id": null, "name": "x"}]', 'a', 'b', 1, 'u');
  rollback;
  ```

  should fail with `23514` naming `tracks_artists_primary_has_id`.

  CLARIFICATION (genre ingest, `052`): the sentences above that say "the
  genre script lives outside this repo" and that the script "fails on any
  track whose first artist has no id" were written before the genre
  playlists had a writer in the repo. Since `052` they are filled by
  `POST /ingest/genres`, fed by the collector in `ingest/device/` (see
  `docs/ingest.md` and ADR 028), which applies the track artists rule before
  sending. The first ingest of a genre deletes its historical playlists (the
  ones without `source_playlist_id`) and writes new tracks, so the 61 rows
  that break this CHECK disappear genre by genre as each genre is ingested.
  Query 2 above is the check that tells when none are left. This text is not
  changed; this paragraph only clarifies it.

- `042_image_colors.sql` — creates `public.image_colors` and two functions,
  `get_image_colors(text[])` (`STABLE`, batch read) and
  `claim_image_colors(text[], timestamptz, timestamptz)` (`VOLATILE`, atomic
  claim) (ADR 021). The table has one row per image (`image_key`: the URL up
  to the first `=w<n>-h<n>` suffix) with `color` (`#rrggbb`, nullable),
  `attempted_at` (`NOT NULL`, when the key was claimed) and `failed_at`; a
  `CHECK` keeps the color format and another forbids a row with both a
  color and a `failed_at`. A table and not columns because the images come
  from five tables and from the provider directly. RPC by `POST` and not
  `.in_()` because a `GET /library` page can carry 500 keys, about 70 KB of
  URL. Privileges: only `service_role`. RLS is enabled with no policy and
  `ALL` is revoked from `anon` and `authenticated` on the table and on both
  functions (`PUBLIC` too), because the default privileges of `017` hand
  `ALL` to both roles on new relations and functions (precedents `035` and
  `038`). Same warning as `025`/`031`/`032`: a future `DROP` + `CREATE` of
  either function resets the ACL, so the `REVOKE` lines must be repeated. No
  guards, no `CREATE OR REPLACE`; `BEGIN`/`COMMIT`. Normal migration: live
  and new database, after `041`. Deployment order: apply it BEFORE the code;
  without it the read answers `PGRST202`, every response goes out with
  `color: null` and one warning per request, and none fails.

  Before applying, check for drift. Two queries.

  Query 1 (free names):

  ```sql
  select to_regclass('public.image_colors'),
         to_regprocedure('public.get_image_colors(text[])'),
         to_regprocedure('public.claim_image_colors(text[], timestamp with time zone, timestamp with time zone)');
  ```

  should return `NULL` in the three columns.

  Query 2 (default privileges that justify the `REVOKE` lines):

  ```sql
  select pg_get_userbyid(defaclrole) as owner, defaclobjtype, defaclacl
  from pg_default_acl
  where defaclnamespace = 'public'::regnamespace
    and defaclobjtype in ('r', 'f')
  order by 1, 2;
  ```

  should show, for `postgres` and `supabase_admin`, `anon`, `authenticated`
  and `service_role` with all privileges on tables and `X` on functions, as
  in `017`. Any other result is drift to report as a new finding, and `042`
  is not applied on top of it.

  After applying: `relrowsecurity = t` for `image_colors`;
  `has_table_privilege('anon', 'public.image_colors', 'SELECT')` and the
  same for `authenticated` return `f`, `service_role` returns `t`;
  `has_function_privilege` on both functions returns `f` for `anon` and
  `authenticated` and `t` for `service_role`; `provolatile` is `s` for the
  read and `v` for the claim. Functional check, leaving no trace: `begin;
  set local role authenticated; select * from
  public.get_image_colors(array['x']); rollback;` returns `permission denied
  for function`. If the routes log that PostgREST does not find the
  function, `NOTIFY pgrst, 'reload schema';` (note of `035`). Since `043`
  (#213), `get_image_colors` also returns `failed_at`; `042` itself is not
  edited. Since `044` (#213), `claim_image_colors` takes a fourth argument,
  `p_abandoned_before` (default `NULL`), and also takes back a key with no
  color and no `failed_at` claimed before it; `042` itself is not edited.
  CORRECTED 2026-10-28 (#215): `image_key` is no longer the bare URL. Since
  #215 the service stores `v2:` + the key (ADR 023) and the rows without the
  prefix are orphans that `045` deletes; `042` itself is not edited.

- `043_get_image_colors_failed_at.sql` — `get_image_colors(text[])` also
  returns `failed_at`, so the reader tells a key whose color is being
  computed right now (`color` null, `failed_at` null, `attempted_at` inside
  the retry window) from one that failed recently (ADR 022, #213). What does
  not change: the input signature, `LANGUAGE sql`, `STABLE`, `SECURITY
  INVOKER`, `search_path`, the body except for the added column, the table
  and `claim_image_colors`.

  `DROP` + `CREATE`, not `CREATE OR REPLACE`: Postgres refuses to change
  the row type of an existing function (`ERROR: cannot change return type of
  existing function`, `HINT: Use DROP FUNCTION get_image_colors(text[])
  first.`). The `DROP` resets the ACL and the default privileges of `017`
  hand `EXECUTE` to `anon` and `authenticated` on the new function, so the
  three `REVOKE` lines (`PUBLIC`, `anon`, `authenticated`) are repeated; same
  warning as `025`/`031`/`032`/`042`. `BEGIN`/`COMMIT`, no guards. Normal
  migration: live and new database, after `042`.

  Deployment order: apply it BEFORE the code. The deployed code ignores the
  extra column (pydantic `extra="ignore"`, measured). The new code without
  `043` fails the validation of every read: every response goes out with
  `color: null` and a short max-age, one warning per request, and none fails.

  Verification that the body is identical to `042` except for the column:

  ```sh
  fn() { awk -v fn="FUNCTION public.$2(" 'index($0, fn) && /^CREATE/ {hit=1} hit {print} hit && /^\$function\$;/ {exit}' "$1"; }
  diff <(fn db/migrations/042_image_colors.sql get_image_colors) \
       <(fn db/migrations/043_get_image_colors_failed_at.sql get_image_colors)
  ```

  It prints exactly two changed lines, the `RETURNS TABLE` (`2c2`) and the
  `SELECT` (`7c7`), each with `failed_at` added.

  Before applying, check for drift. Two queries.

  Query (a) (body):

  ```sql
  select md5(replace(prosrc, E'\r', '')) from pg_proc where oid = 'public.get_image_colors(text[])'::regprocedure;
  ```

  should return `6df7f03422e572e86298708174d29538` (the `extract` recipe of
  `022` pointed at `042`). If the cast to `regprocedure` fails, that is drift
  too.

  Query (b) (attributes, result and privileges):

  ```sql
  select p.oid::regprocedure as function, p.prosecdef, p.provolatile, p.proconfig,
         pg_get_function_result(p.oid) as result,
         has_function_privilege('anon', p.oid, 'EXECUTE') as anon,
         has_function_privilege('authenticated', p.oid, 'EXECUTE') as authenticated,
         has_function_privilege('service_role', p.oid, 'EXECUTE') as service_role,
         exists(
           select 1 from aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
           where a.grantee = 0
         ) as public
  from pg_proc p
  where p.pronamespace = 'public'::regnamespace and p.proname = 'get_image_colors';
  ```

  should return exactly one row, no overloads: `get_image_colors(text[])`,
  `prosecdef = f`, `provolatile = s`, `proconfig = {search_path=public}`,
  `result = TABLE(image_key text, color text, attempted_at timestamp with
  time zone)`, `anon = f`, `authenticated = f`, `service_role = t`,
  `public = f`. Any other result is drift to report as a new finding, and
  `043` is not applied on top of it.

  After applying: query (a) returns `220dde52ac55e1765d6cee3117f8d8c3` (the
  `extract` recipe pointed at `043`). Query (b) returns the same row except
  for `result = TABLE(image_key text, color text, attempted_at timestamp
  with time zone, failed_at timestamp with time zone)`. Functional check,
  leaving no trace: `begin; set local role authenticated; select * from
  public.get_image_colors(array['x']); rollback;` returns `permission denied
  for function`. If the routes log that PostgREST does not find the
  function, `NOTIFY pgrst, 'reload schema';` (note of `035`).

- `044_claim_image_colors_abandoned.sql` — `claim_image_colors` also takes
  back a key with no color and no `failed_at` whose claim is older than
  `p_abandoned_before`: an abandoned job (forced shutdown, a failed write, an
  exception outside the ones the job catches, or a job still in the queue).
  The caller passes `now - IMAGE_COLOR_ABANDONED_AFTER`. A failed key keeps
  waiting for `p_retry_before` (ADR 022, #213). What does not change: the
  result type, `LANGUAGE sql`, `VOLATILE`, `SECURITY INVOKER`,
  `search_path`, the rest of the body, the table and `get_image_colors`.

  `DEFAULT NULL`: with `NULL`, `c.attempted_at < NULL` is `NULL`, the `OR`
  reduces to the condition of `042` and a call with three arguments behaves
  exactly as `042` (measured: the 125 integration tests of `ce32cf1`, which
  use it, pass with `044` applied).

  `DROP` + `CREATE`, not `CREATE OR REPLACE`: adding a parameter with
  `CREATE OR REPLACE` creates an overload (`count(*) = 2` in `pg_proc`) and
  the named call with three arguments fails with `ERROR: function
  public.claim_image_colors(p_keys => text[], ...) is not unique`
  (`PGRST203` through PostgREST). The precedent is `028`. The `DROP` resets
  the ACL and the default privileges of `017` hand `EXECUTE` to `anon` and
  `authenticated`, so the three `REVOKE` lines are repeated with the new
  signature; same warning as `025`/`031`/`032`/`042`/`043`. `BEGIN`/`COMMIT`,
  no guards. Normal migration: live and new database, after `043`.

  Deployment order: apply it BEFORE the code, after `043`. `043` and `044`
  are independent (`044` only replaces `claim_image_colors`); the order
  `043` then `044` is the numeric one of the convention, and both go before
  the code. The drift queries of this entry do not detect a missing `043`:
  the entry of `043` verifies that. With `044`
  applied, the deployed code (three arguments) keeps working as before. The
  new code without `044` gets `PGRST202` on every claim (measured): no new
  color is computed, every response with an image without color goes out
  with a short max-age, one warning per request, and none fails.

  Verification that the body is identical to `042` except for the parameter
  and the `WHERE`:

  ```sh
  fn() { awk -v fn="FUNCTION public.$2(" 'index($0, fn) && /^CREATE/ {hit=1} hit {print} hit && /^\$function\$;/ {exit}' "$1"; }
  diff <(fn db/migrations/042_image_colors.sql claim_image_colors) \
       <(fn db/migrations/044_claim_image_colors_abandoned.sql claim_image_colors)
  ```

  It prints exactly:

  ```
  4c4,5
  <   p_retry_before timestamp with time zone
  ---
  >   p_retry_before timestamp with time zone,
  >   p_abandoned_before timestamp with time zone DEFAULT NULL
  15c16,20
  <     WHERE c.color IS NULL AND c.attempted_at < p_retry_before
  ---
  >     WHERE c.color IS NULL
  >       AND (
  >         c.attempted_at < p_retry_before
  >         OR (c.failed_at IS NULL AND c.attempted_at < p_abandoned_before)
  >       )
  ```

  Before applying, check for drift. Two queries.

  Query (a) (body):

  ```sql
  select md5(replace(prosrc, E'\r', '')) from pg_proc where oid = 'public.claim_image_colors(text[], timestamp with time zone, timestamp with time zone)'::regprocedure;
  ```

  should return `e43204b08346d301472090f649b71cfa` (the `extract` recipe of
  `022` pointed at `042`). If the cast to `regprocedure` fails, that is drift
  too.

  Query (b) (attributes, result and privileges):

  ```sql
  select p.oid::regprocedure as function, p.prosecdef, p.provolatile, p.proconfig,
         pg_get_function_result(p.oid) as result,
         pg_get_function_arguments(p.oid) as arguments,
         has_function_privilege('anon', p.oid, 'EXECUTE') as anon,
         has_function_privilege('authenticated', p.oid, 'EXECUTE') as authenticated,
         has_function_privilege('service_role', p.oid, 'EXECUTE') as service_role,
         exists(
           select 1 from aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
           where a.grantee = 0
         ) as public
  from pg_proc p
  where p.pronamespace = 'public'::regnamespace and p.proname = 'claim_image_colors';
  ```

  should return exactly one row, no overloads:
  `claim_image_colors(text[],timestamp with time zone,timestamp with time zone)`,
  `prosecdef = f`, `provolatile = v`, `proconfig = {search_path=public}`,
  `result = TABLE(image_key text)`, `arguments = p_keys text[],
  p_attempted_at timestamp with time zone, p_retry_before timestamp with time
  zone`, `anon = f`, `authenticated = f`, `service_role = t`, `public = f`.
  Any other result is drift to report as a new finding, and `044` is not
  applied on top of it.

  After applying: query (a), with the cast to the four-argument signature
  (`'public.claim_image_colors(text[], timestamp with time zone, timestamp
  with time zone, timestamp with time zone)'::regprocedure`), returns
  `7f2b491f4c183db20d6f398726e31813`. Query (b) returns one row,
  `claim_image_colors(text[],timestamp with time zone,timestamp with time
  zone,timestamp with time zone)`, with the same values except `arguments =
  p_keys text[], p_attempted_at timestamp with time zone, p_retry_before
  timestamp with time zone, p_abandoned_before timestamp with time zone
  DEFAULT NULL::timestamp with time zone`. Functional check, leaving no
  trace: `begin; set local role authenticated; select * from
  public.claim_image_colors(array['x'], now(), now()); rollback;` returns
  `permission denied for function claim_image_colors`. If the routes log that
  PostgREST does not find the function, `NOTIFY pgrst, 'reload schema';`
  (note of `035`).

- `045_delete_unversioned_image_colors.sql` — deletes, once, the rows of
  `public.image_colors` stored without a color algorithm version (#215): the
  ones written with the HLS adjustment, keyed by the bare image URL. Since
  #215 the service reads and writes `v2:<key>` (ADR 023), so those rows are
  orphans that nothing reads. The predicate is `NOT LIKE 'v2:%'`: it deletes
  every row whose key lacks the prefix of the current version and assumes
  nothing about how an old key starts (an eligible URL can carry a leading
  space or an upper case scheme, `urlsplit` tolerates both). It is
  idempotent through the `WHERE`: a second run deletes 0 rows. No DDL, no
  policies, no guards, `BEGIN`/`COMMIT`. Normal migration: live and new
  database, after `044`; on a new database built from `017` it deletes 0
  rows. It is a numbered migration and not a backfill in `db/backfills/` for
  the same reason as `036`. It is irreversible: what it deletes is not
  recovered without a backup, but it can be computed again (the previous
  code computes it again if the deploy is rolled back).

  It is not needed to ship: without it the old rows stay, harmless.

  Order: AFTER deploying the code of #215, once no instance of the previous
  code is left (the same form as `037`). Applied before, it deletes colors
  the running code still uses, and that code computes them again without the
  version; run it again after the deploy. Rolling back the code: before
  `045` the previous code recovers its HLS colors; after it, it computes
  them again.

  Before applying, check for drift. Two queries.

  Query 1 (no foreign key and no trigger that cascades):

  ```sql
  select conname from pg_constraint where confrelid = 'public.image_colors'::regclass;
  select tgname from pg_trigger where tgrelid = 'public.image_colors'::regclass and not tgisinternal;
  ```

  should return 0 rows each (`042` declares none). Any other result is drift.

  Query 2 (state; note the values):

  ```sql
  select count(*) as total,
         count(*) filter (where image_key not like 'v2:%') as unversioned,
         count(*) filter (where image_key like 'v2:%') as versioned
  from public.image_colors;
  ```

  `unversioned` is what `045` deletes. `versioned` greater than 0 confirms
  that the new code is already writing (if it is 0 the deploy did not
  arrive: do not apply).

  After applying: Query 2 again returns `unversioned = 0` and
  `versioned` equal or greater than before (it grows with the traffic, never
  drops). Idempotence leaving no trace: `begin;` + the `DELETE` of `045` +
  `rollback;` reports `DELETE 0`.

- `046_library_items_kind_artist.sql` — replaces the CHECK
  `public.library_items.library_items_kind_check` (`album`, `playlist`) with
  one that also admits `artist`, so a user can save an artist to the library
  (#219). A new file, not an edit to `017`: the CHECK is declared in `017`
  (line 1294) and no file from `018` to `045` touches it. It is the database
  side of `LibraryItemKind` (`models/library.py`). No guards, same reasoning
  as `024`-`045`: drift must fail loudly at the pre-check or at the
  `DROP CONSTRAINT`. `BEGIN`/`COMMIT`. Lock: `ACCESS EXCLUSIVE` on
  `library_items` while the new CHECK is validated (it scans the table);
  brief, but it is the users' library. Not `NOT VALID`: every existing row
  is `album` or `playlist`. Normal migration: applies to the live database
  and also runs when building a new database from `017` onwards, after
  `045`. Deployment order: apply it BEFORE the code. Code deployed without
  it answers `POST /library` with `kind: "artist"` as 502 `upstream_error`
  (the model lets it through and the CHECK rejects it). `046` without the
  code breaks nothing: the old code never sends `artist`.

  Rollback: the migration itself cannot be reverted while `artist` rows
  exist. A code rollback after artists were saved also breaks: the old
  `LibraryEntry.kind` does not admit `"artist"`, so `GET /library` answers
  502 for every user with a saved artist. Delete the `artist` rows before
  rolling the code back, or do not roll it back.

  Before applying, check for drift. Two queries.

  Query 1 (drift; blocking):

  ```sql
  select conname, contype, pg_get_constraintdef(oid)
  from pg_constraint
  where conrelid = 'public.library_items'::regclass
  order by conname;
  ```

  should return exactly 5 rows: `library_items_kind_check` (`c`,
  `CHECK ((kind = ANY (ARRAY['album'::text, 'playlist'::text])))`),
  `library_items_pkey` (`p`, `PRIMARY KEY (id)`),
  `library_items_source_check` (`c`), `library_items_unique_per_user` (`u`,
  `UNIQUE (user_id, kind, external_id)`) and `library_items_user_id_fkey`
  (`f`), comparable with `017` lines 1294-1295, 1604, 1612 and 2210. Anything
  else is drift to report as a new finding: do not apply `046` on top of it.

  Query 2 (state; note the values):

  ```sql
  select kind, count(*) from public.library_items group by kind order by kind;
  ```

  should show only `album` and `playlist`. If the volume is large, apply
  `046` in a quiet window because of the lock.

  After applying: Query 1 returns the same 5 rows and
  `library_items_kind_check` is now `CHECK ((kind = ANY (ARRAY['album'::text,
  'playlist'::text, 'artist'::text])))`; Query 2 returns exactly what it did
  before (`046` does not touch rows). Probe leaving no trace:

  ```sql
  begin;
  insert into public.library_items (user_id, kind, external_id, title, source)
  select id, 'artist', 'drift-probe', 't', 'external' from auth.users limit 1;
  rollback;
  ```

  should report `INSERT 0 1`; the same with `'song'` instead of `'artist'`
  should fail with `23514` naming `library_items_kind_check`. (Checked on a
  local database built from `db/migrations`: Query 1 before and after, and
  both probes, gave the output above.)

- `047_user_recommendations_backend_only.sql` — closes
  `public.user_recommendations` to the client roles and adds four functions
  for the personalized recommendations (ADR 025, #221). The table only the
  backend touches, with the service-role client, so `ALL` is revoked from
  `anon` and `authenticated` (`017` lines 3072-3073); `service_role` keeps
  its `ALL`. The policy `"user_recommendations readable by owner"` (`017`
  line 2637) stays, now unreachable: deleting it is a change nobody asked
  for. The functions, all `SECURITY INVOKER`, `SET search_path TO 'public'`,
  with `PUBLIC`, `anon` and `authenticated` revoked from each (the default
  privileges of `017` hand `EXECUTE` to `anon` and `authenticated`; same
  precedent as `042`):
  `get_top_played_artists(uuid, timestamptz, integer)` and
  `get_top_played_albums(uuid, timestamptz, integer)` (`STABLE`, plays of the
  user since an instant grouped by the primary artist and by
  `metadata->>'album_id'`, ties broken by the latest play and then the id),
  `count_plays_since(uuid, timestamptz)` (`STABLE`) and
  `replace_user_recommendations(uuid, text, text, timestamptz, timestamptz,
  jsonb)` (`VOLATILE`, `plpgsql`). The last one deletes EVERY row of the user,
  any bucket, and inserts the new set in one transaction: a legacy weekly
  bucket row would otherwise survive next to the new set, and a failed
  `INSERT` rolls the `DELETE` back. It takes a transaction advisory lock keyed
  on the user (the first advisory lock in the repo) so two generations of the
  same user are serialized; without it the second `DELETE` does not see the
  rows the first inserted and the `INSERT` hits `user_recommendations_unique`.
  New names, so no `DROP`; the warning of `025`/`031`/`032`/`042` applies to a
  future `DROP` + `CREATE` of any of them (the ACL is reset and the
  `REVOKE`s must be repeated). No guards, `BEGIN`/`COMMIT`. Normal migration:
  live and new database, after `046`.

  Deployment order: apply it BEFORE the code. The code without `047` answers
  `POST /recommendations/generate` as 502 (`PGRST202`, function not found).
  `047` without the code breaks nothing: nothing reads the table or calls the
  functions.

  Rollback: `GRANT ALL ON public.user_recommendations TO anon,
  authenticated;` and `DROP FUNCTION` of the four.

  Before applying, check for drift. Four queries.

  Query 1 (names free; blocking):

  ```sql
  select
    to_regprocedure('public.get_top_played_artists(uuid, timestamp with time zone, integer)'),
    to_regprocedure('public.get_top_played_albums(uuid, timestamp with time zone, integer)'),
    to_regprocedure('public.count_plays_since(uuid, timestamp with time zone)'),
    to_regprocedure('public.replace_user_recommendations(uuid, text, text, timestamp with time zone, timestamp with time zone, jsonb)');
  ```

  should return `NULL` in the four columns.

  Query 2 (privileges of the table as in `017`; blocking):

  ```sql
  select r,
    has_table_privilege(r, 'public.user_recommendations', 'SELECT'),
    has_table_privilege(r, 'public.user_recommendations', 'INSERT'),
    has_table_privilege(r, 'public.user_recommendations', 'DELETE')
  from unnest(array['anon','authenticated','service_role']) as r;

  select relrowsecurity from pg_class
  where oid = 'public.user_recommendations'::regclass;
  ```

  should show `t` in every cell of the first query and `t` in the second
  (`017` lines 2631 and 3072-3074). Anything else is drift to report as a new
  finding: do not apply `047` on top of it.

  Query 3 (default privileges that justify the `REVOKE`s; blocking): the same
  query 2 as `042`, with the same expected result.

  Query 4 (state; note the values, not blocking):

  ```sql
  select bucket, count(*), count(distinct user_id),
    min(generated_at), max(generated_at)
  from public.user_recommendations group by bucket order by bucket;
  ```

  Counts the legacy rows (weekly buckets) that the first `POST` of each user
  will delete. `GET` only reads the bucket `for_you`, so they are invisible
  until then.

  After applying: Query 2 gives `f` for `anon` and `authenticated` and `t`
  for `service_role` in every cell; `has_function_privilege(r,
  '<signature>', 'EXECUTE')` of the four functions gives `f` for `anon` and
  `authenticated` and `t` for `service_role`; `provolatile` is `s` for the
  three reads and `v` for the replacement; Query 4 returns what it did
  before. Probe leaving no trace:

  ```sql
  begin;
  set local role authenticated;
  select * from public.user_recommendations limit 1;
  rollback;
  ```

  should fail with `permission denied for table user_recommendations`; the
  same with `select public.count_plays_since(gen_random_uuid(), now());`
  should fail with `permission denied for function count_plays_since`. If the
  routes log that PostgREST cannot find a function, `NOTIFY pgrst, 'reload
  schema';` (see `035`). Since `048` (#221), `get_top_played_artists` takes a
  fourth argument, `p_min_plays`, and leaves out the artists with fewer plays;
  `047` itself is not edited.

- `048_get_top_played_artists_min_plays.sql` — `get_top_played_artists`
  also takes `p_min_plays` and leaves out the artists with fewer plays than
  that (`HAVING count(*) >= p_min_plays`, the parameter of `get_listen_again`
  and `get_replay_songs` in `017`), with no default (#221, ADR 025). The
  backend passes 1 for the tops and `RECOMMENDATIONS_EXCLUDE_MIN_PLAYS` for
  the artists it never recommends. What does not change: the result type,
  `LANGUAGE sql`, `STABLE`, `SECURITY INVOKER`, `search_path`, the rest of
  the body, the table and the other three functions of `047`.

  `047` is applied to the live database with the three-argument function and
  is not edited; its entry describes that file. After `048`, the
  three-argument signature in `047`'s Query 1, "After applying" and Rollback
  no longer exists. To roll back both, run `048`'s Rollback first, which
  restores the three-argument signature, and then `047`'s Rollback as
  written. Rolling back `047` alone while `048` is applied means dropping
  `get_top_played_artists(uuid, timestamp with time zone, integer, integer)`
  instead of the three-argument signature.

  No `DEFAULT`, unlike `044`: there `DEFAULT NULL` kept the deployed code
  working; here no deployed code calls the function (`main` has no caller)
  and a forgotten argument must fail (`PGRST202`) rather than return a top
  without the threshold.

  `DROP` + `CREATE`, not `CREATE OR REPLACE`: with another argument list
  `CREATE OR REPLACE` creates an overload and the three-argument function
  stays next to the new one. The precedents are `028` and `044`. The `DROP`
  resets the ACL and the default privileges of `017` hand `EXECUTE` to `anon`
  and `authenticated`, so the three `REVOKE` lines of `047` are repeated with
  the new signature; `service_role` keeps the `EXECUTE` of the defaults, as
  in `047`. Same warning as `025`/`031`/`032`/`042`/`043`/`044`/`047`.
  `BEGIN`/`COMMIT`: the `DROP`, the `CREATE` and the `REVOKE`s commit
  together. No guards: if the three-argument function is missing the `DROP`
  fails and nothing changes. Normal migration: live and new database, after
  `047`.

  Deployment order: `047` (already applied), then `048`, then the code. The
  code without `048` answers every `POST /recommendations/generate` with a
  502 (`PGRST202`, no function with `p_min_plays`); `GET /recommendations`
  does not call it. `048` without the code breaks nothing: nothing calls the
  function yet.

  Verification that the body is identical to `047` except for the parameter
  and the `HAVING`:

  ```sh
  fn() { awk -v fn="FUNCTION public.$2(" 'index($0, fn) && /^CREATE/ {hit=1} hit {print} hit && /^\$function\$;/ {exit}' "$1"; }
  diff <(fn db/migrations/047_user_recommendations_backend_only.sql get_top_played_artists) \
       <(fn db/migrations/048_get_top_played_artists_min_plays.sql get_top_played_artists)
  ```

  It prints exactly:

  ```
  3a4
  >   p_min_plays integer,
  18a20
  >   HAVING count(*) >= p_min_plays
  ```

  Before applying, check for drift. Four queries, all blocking: any other
  result is drift to report as a new finding, and `048` is not applied on
  top of it.

  Query 1 (`047` applied, the four-argument name free):

  ```sql
  select
    to_regprocedure('public.get_top_played_albums(uuid, timestamp with time zone, integer)') is not null as albums,
    to_regprocedure('public.count_plays_since(uuid, timestamp with time zone)') is not null as count_since,
    to_regprocedure('public.replace_user_recommendations(uuid, text, text, timestamp with time zone, timestamp with time zone, jsonb)') is not null as replace_fn,
    to_regprocedure('public.get_top_played_artists(uuid, timestamp with time zone, integer, integer)') as four_args;
  ```

  should return `t`, `t`, `t` and `NULL`.

  Query 2 (body of the three-argument function as `047` created it):

  ```sql
  select md5(replace(prosrc, E'\r', '')) from pg_proc where oid = 'public.get_top_played_artists(uuid, timestamp with time zone, integer)'::regprocedure;
  ```

  should return `77fc9b0092b3a65bf2a253949f8f030d` (the `extract` recipe of
  `022` pointed at `047`). If the cast to `regprocedure` fails, that is drift
  too.

  Query 3 (attributes, result and privileges; no overloads):

  ```sql
  select p.oid::regprocedure as function, p.prosecdef, p.provolatile, p.proconfig,
         pg_get_function_result(p.oid) as result,
         pg_get_function_arguments(p.oid) as arguments,
         has_function_privilege('anon', p.oid, 'EXECUTE') as anon,
         has_function_privilege('authenticated', p.oid, 'EXECUTE') as authenticated,
         has_function_privilege('service_role', p.oid, 'EXECUTE') as service_role,
         exists(
           select 1 from aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
           where a.grantee = 0
         ) as public
  from pg_proc p
  where p.pronamespace = 'public'::regnamespace and p.proname = 'get_top_played_artists';
  ```

  should return exactly one row:
  `get_top_played_artists(uuid,timestamp with time zone,integer)`,
  `prosecdef = f`, `provolatile = s`, `proconfig = {search_path=public}`,
  `result = TABLE(artist_id text, play_count bigint)`, `arguments =
  p_user_id uuid, p_since timestamp with time zone, p_limit integer`,
  `anon = f`, `authenticated = f`, `service_role = t`, `public = f`.

  Query 4 (default privileges that justify the `REVOKE`s): the same query 2
  as `042`, with the same expected result.

  After applying: Query 1 gives `t`, `t`, `t` and the four-argument
  signature; `to_regprocedure('public.get_top_played_artists(uuid, timestamp
  with time zone, integer)')` gives `NULL`. Query 2, with the cast to the
  four-argument signature, returns `58f658846d7c9ee075221b6e7ab88cfb`. Query
  3 returns one row,
  `get_top_played_artists(uuid,timestamp with time zone,integer,integer)`,
  with the same values except `arguments = p_user_id uuid, p_since timestamp
  with time zone, p_min_plays integer, p_limit integer`. Probe leaving no
  trace:

  ```sql
  begin;
  set local role authenticated;
  select * from public.get_top_played_artists(gen_random_uuid(), now(), 1, 1);
  rollback;
  ```

  should fail with `permission denied for function get_top_played_artists`;
  the same with `anon`. If the routes log that PostgREST cannot find the
  function, `NOTIFY pgrst, 'reload schema';` (see `035`). The expected values
  before and after were measured on a local stack built from `017`-`046`,
  the applied `047` and this file.

  Rollback (only while the code that passes `p_min_plays` is not deployed;
  with it deployed, every generation becomes a 502): in one transaction,
  `DROP FUNCTION public.get_top_played_artists(uuid, timestamp with time
  zone, integer, integer);`, the `CREATE FUNCTION
  public.get_top_played_artists(` block of `047` copied verbatim, and the
  three `REVOKE` lines of `047` for
  `get_top_played_artists(uuid, timestamp with time zone, integer)`. Query 3
  then returns its "before" row again.

- `049_onboarding_artists.sql` — creates `public.onboarding_artists`, the
  curated artists of the onboarding grid (#223), and the function
  `replace_onboarding_artists(jsonb)`. Columns `id` (primary key, CHECK
  `^(MPLA)?UC`, the net under the Python validation), `name`, `thumbnail_url`
  and `position` (unique, `>= 1`). The table only the backend touches, with the
  service-role client: RLS enabled with no policy and `ALL` revoked from
  `anon` and `authenticated` (the default privileges of `017`, lines
  3110-3113 and 3120-3123, grant `ALL` on new tables and functions to both;
  same precedent as `042` and `047`); `service_role` keeps its `ALL`. The
  function is `SECURITY INVOKER`, `VOLATILE`, `SET search_path TO 'public'`,
  with `PUBLIC`, `anon` and `authenticated` revoked. It deletes the whole table
  and inserts the new set in one transaction (the pattern of
  `replace_user_recommendations`, `047`): a failed `INSERT` rolls the `DELETE`
  back and the previous grid stays. No advisory lock: two seeds at once collide
  on the primary key and one fails whole. A future `DROP` + `CREATE` of the
  function resets the ACL and the `REVOKE`s must be repeated (`025`, `031`,
  `032`, `042`, `047`). No guards, `BEGIN`/`COMMIT`. Normal migration: live and
  new database, after `048`.

  Deployment order: apply it BEFORE the code. The code without `049` answers
  `GET /onboarding/artists` and `POST /onboarding/complete` as 502. `049`
  without the code breaks nothing. The table is filled by
  `scripts/seed_onboarding_artists.py`, which the repo owner runs by hand,
  first as a dry run.

  Rollback: `DROP FUNCTION public.replace_onboarding_artists(jsonb); DROP
  TABLE public.onboarding_artists;`.

  Before applying, check for drift. Two queries.

  Query 1 (names free; blocking):

  ```sql
  select to_regclass('public.onboarding_artists'),
         to_regprocedure('public.replace_onboarding_artists(jsonb)');
  ```

  should return `NULL` in both columns.

  Query 2 (default privileges that justify the `REVOKE`s; blocking): the same
  query 2 as `042`, with the same expected result.

  After applying:

  ```sql
  select relrowsecurity from pg_class
  where oid = 'public.onboarding_artists'::regclass;

  select r,
    has_table_privilege(r, 'public.onboarding_artists', 'SELECT'),
    has_function_privilege(r, 'public.replace_onboarding_artists(jsonb)', 'EXECUTE')
  from unnest(array['anon','authenticated','service_role']) as r;

  select provolatile from pg_proc
  where oid = 'public.replace_onboarding_artists(jsonb)'::regprocedure;

  select count(*) from public.onboarding_artists;
  ```

  The first gives `t`; the second `f`, `f` for `anon` and `authenticated` and
  `t`, `t` for `service_role`; the third `v`; the last `0` until the seed runs.
  Probe leaving no trace:

  ```sql
  begin;
  set local role authenticated;
  select * from public.onboarding_artists limit 1;
  rollback;
  ```

  should fail with `permission denied for table onboarding_artists`; the same
  with `anon`. If the routes log that PostgREST cannot find the function,
  `NOTIFY pgrst, 'reload schema';` (see `035`).

- `050_profiles_onboarding_completed_at.sql` — adds the nullable column
  `public.profiles.onboarding_completed_at` (#223) and makes the `UPDATE`
  privilege of `authenticated` on `profiles` column-level. The column is null
  until `POST /onboarding/complete` marks it; nobody fills it for the existing
  users (no backfill). Only the backend writes it, with the service-role
  client. A table-level privilege covers every column and `017` (lines
  3009-3011) grants `ALL` on `public.profiles` to `authenticated`, so
  `REVOKE UPDATE (onboarding_completed_at)` would change nothing: the file
  revokes `UPDATE` on the table (which also drops column-level ones) and
  grants it back on `id, username, display_name, avatar_url, role, created_at,
  updated_at`, the seven columns of `017` (lines 1353-1360; no file from `018`
  to `049` adds another). **Any column added to `profiles` in the future is not
  updatable by `authenticated` until a migration grants it with a column-level
  `GRANT UPDATE`.** `anon` is not touched: no `UPDATE` of `anon` reaches a row
  (the policy "Users can update own profile" needs `auth.uid() = id`, null for
  `anon`, and the admins' policy is `TO authenticated` since `025`). `ADD
  COLUMN` nullable without a default does not rewrite the table; it takes
  `ACCESS EXCLUSIVE` on `profiles` for an instant. No guards,
  `BEGIN`/`COMMIT`. Normal migration: live and new database, after `049`.

  Deployment order: apply it BEFORE the code, and it is critical: the code
  selects `onboarding_completed_at` in `get_profile()`, which every route that
  depends on the profile runs; without the column those routes answer 502.
  `050` without the code breaks nothing: `PATCH /profile/me` only updates
  `username`, `display_name` and `avatar_url`, which keep their `UPDATE`.

  Rollback: `REVOKE UPDATE ON public.profiles FROM authenticated; GRANT UPDATE
  ON public.profiles TO authenticated; ALTER TABLE public.profiles DROP COLUMN
  onboarding_completed_at;`.

  Before applying, check for drift. Any other result is drift to report as a
  new finding: do not apply `050` on top of it. Three queries, all blocking.

  Query 1 (columns, comparable with `017` lines 1353-1360):

  ```sql
  select column_name, data_type, is_nullable, column_default
  from information_schema.columns
  where table_schema = 'public' and table_name = 'profiles'
  order by ordinal_position;
  ```

  should return exactly seven rows, in the order of `017`, none of them
  `onboarding_completed_at`.

  Query 2 (privileges):

  ```sql
  select r,
    has_table_privilege(r, 'public.profiles', 'UPDATE'),
    has_table_privilege(r, 'public.profiles', 'SELECT')
  from unnest(array['anon','authenticated','service_role']) as r;

  select attname, attacl from pg_attribute
  where attrelid = 'public.profiles'::regclass
    and attnum > 0 and not attisdropped;
  ```

  should show `t` in every cell of the first query and seven rows with a
  null `attacl` in the second (no column-level grants yet).

  Query 3 (policies and triggers):

  ```sql
  select polname, polcmd, polroles::regrole[]
  from pg_policy where polrelid = 'public.profiles'::regclass order by 1;

  select tgname from pg_trigger
  where tgrelid = 'public.profiles'::regclass and not tgisinternal order by 1;
  ```

  should return four policies, as `polname | polcmd | polroles`:
  `Admins can update all profiles | w | {authenticated}`,
  `Developers and admins can view all profiles | r | {authenticated}`,
  `Users can update own profile | w | {-}` and
  `Users can view own profile | r | {-}` (`w` = UPDATE, `r` = SELECT, `{-}` =
  PUBLIC), and two triggers, `enforce_role_change_permission` and
  `on_profile_updated`.

  After applying: Query 1 gives eight rows, the last `onboarding_completed_at`,
  `timestamp with time zone`, `YES`, no default.
  `has_table_privilege('authenticated', 'public.profiles', 'UPDATE')` gives
  `f`; `has_column_privilege('authenticated', 'public.profiles',
  'onboarding_completed_at', 'UPDATE')` gives `f` and the same with
  `username`, `display_name` and `avatar_url` gives `t`; with `'SELECT'` on
  `onboarding_completed_at` it gives `t`; `service_role` has `t` in all of
  them. `select count(*) from public.profiles where onboarding_completed_at is
  not null` gives `0`. Probe leaving no trace:

  ```sql
  begin;
  set local role authenticated;
  update public.profiles set onboarding_completed_at = now() where false;
  rollback;
  ```

  should fail with `permission denied for table profiles`.

- `051_get_played_albums.sql` — creates `public.get_played_albums(p_user_id
  uuid, p_since timestamp with time zone, p_limit integer)` (#235, ADR 025),
  which returns each album the user played since `p_since` with all the
  distinct album titles and all the distinct artist ids seen in its plays
  (`album_id text, titles text[], artist_ids text[]`). The backend uses it to
  never recommend an album already played nor another edition of it. It reads
  the keys `log_play()` writes (`album`, `album_id`, `artists[*].id`), not
  `album_name`. The filter and the order are those of `get_top_played_albums`
  (`047`), which is not touched; `p_limit` cuts the tail, so the least played
  albums are the ones lost. `LANGUAGE sql`, `STABLE`, `SECURITY INVOKER`,
  `SET search_path TO 'public'`, with `PUBLIC`, `anon` and `authenticated`
  revoked (the default privileges of `017`, lines 3110-3113 and 3120-3123,
  grant `EXECUTE` to `anon` and `authenticated` on a new function; same
  precedent as `047` and `048`); `service_role` keeps its `EXECUTE`. A future
  `DROP` + `CREATE` resets the ACL and the `REVOKE`s must be repeated (`025`,
  `031`, `032`, `042`, `047`). No guards, `BEGIN`/`COMMIT`. Normal migration:
  live and new database, after `050`.

  Deployment order: apply it BEFORE the code. The code without `051` answers
  502 (`PGRST202`) every `POST /recommendations/generate` that reaches the
  generation, that is, a user with seeds and no valid set; `GET
  /recommendations` does not call it. `051` without the code breaks nothing.

  Rollback: `DROP FUNCTION public.get_played_albums(uuid, timestamp with time
  zone, integer);`, only while the code that calls it is not deployed.

  Before applying, check for drift. Three queries, all blocking except where
  said: any other result is drift to report as a new finding, and `051` is
  not applied on top of it.

  Query 1 (name free, no overloads):

  ```sql
  select to_regprocedure('public.get_played_albums(uuid, timestamp with time zone, integer)'),
         (select count(*) from pg_proc
          where pronamespace = 'public'::regnamespace and proname = 'get_played_albums');
  ```

  should return `NULL` and `0`.

  Query 2 (shape of `metadata`, the one the function assumes):

  ```sql
  select
    count(*) filter (where metadata ? 'artists' and jsonb_typeof(metadata->'artists') <> 'array') as artists_not_array,
    count(*) filter (where jsonb_typeof(metadata->'album') is distinct from 'string') as album_not_string,
    count(*) as plays_with_album_id
  from public.play_events
  where coalesce(metadata->>'album_id', '') <> '';
  ```

  `artists_not_array` must be `0`. With another value `jsonb_array_elements`
  fails and those users end in 502 on every generation: it is drift to report
  as a new finding, and `051` is not applied on top of it. `album_not_string`
  is noted and does not block: those plays only exclude by album id.

  Query 3 (default privileges that justify the `REVOKE`s): the same query 2
  as `042`, with the same expected result.

  After applying, query 3 of `048` pointed at `proname = 'get_played_albums'`
  returns exactly one row: `prosecdef = f`, `provolatile = s`, `proconfig =
  {search_path=public}`, `result = TABLE(album_id text, titles text[],
  artist_ids text[])`, `arguments = p_user_id uuid, p_since timestamp with
  time zone, p_limit integer`, `anon = f`, `authenticated = f`, `service_role
  = t`, `public = f`. Probe leaving no trace:

  ```sql
  begin;
  set local role authenticated;
  select * from public.get_played_albums(gen_random_uuid(), now(), 1);
  rollback;
  ```

  should fail with `permission denied for function get_played_albums`; the
  same with `anon`.

  Confirmation query, run with a real user who has plays with an album:

  ```sql
  with u as (select '<user_id>'::uuid as id, now() - interval '90 days' as since)
  select
    (select count(*) from u, public.get_played_albums(u.id, u.since, 1000)) as played,
    (select count(*) from u, public.get_top_played_albums(u.id, u.since, 1000)) as top,
    (select count(*) from (
       select album_id from u, public.get_played_albums(u.id, u.since, 1000)
       except
       select album_id from u, public.get_top_played_albums(u.id, u.since, 1000)
     ) d) as differ,
    (select count(*) from u, public.get_played_albums(u.id, u.since, 1000)
       where cardinality(titles) = 0 or cardinality(artist_ids) = 0) as without_keys;
  ```

  `played = top` and `differ = 0`: the new function sees exactly the same
  albums as the seeds one. `without_keys` is noted: those albums are only
  excluded by id. `select * from u, public.get_played_albums(u.id, u.since, 5)`
  shows recognizable titles and ids. If `played` reaches 1000 the user hit the
  cap. If the routes log that PostgREST cannot find the function, `NOTIFY
  pgrst, 'reload schema';` (see `035`).

- `052_replace_genre_playlists.sql` — adds `genre_playlists.source_playlist_id
  text` (nullable; the historical rows stay null) and the constraint
  `genre_playlists_source_playlist_key UNIQUE (genre_id, source_playlist_id)`
  (several nulls do not collide), and creates `public.replace_genre_playlists(
  p_playlists jsonb, p_tracks jsonb) RETURNS integer`, the atomic write of
  `POST /ingest/genres`. Steps, all in one transaction: take
  `pg_advisory_xact_lock` (the second advisory lock of the repo after `047`,
  with a fixed key; unlike `049`, which has none, two ingests at the same time
  are serialized instead of failing); check the payload (non-empty array, every
  playlist with a source id and tracks) and that every genre slug exists
  (`P0002`); upsert `tracks` with `ON CONFLICT (track_id) DO UPDATE` of
  `title`, `artists`, `album`, `album_id`, `duration_seconds` and
  `thumbnail_url`, as `like_track()` does; delete the playlists of the genres
  in the payload that are not in it; upsert `genre_playlists` by
  `(genre_id, source_playlist_id)`; delete and insert the tracks of those
  playlists with the given `position`; set `track_count` (the number of saved
  rows) and `thumbnail_url` (the first saved track with a non-empty cover) as
  absolute values, right with or without the trigger. It returns the number of
  `genre_playlist_tracks` rows inserted.

  Scope and identity (decided by the repo owner): only the genres that appear
  in the payload are touched. A playlist that already exists keeps its `id`
  and only its tracks are replaced. The playlists of those genres that are not
  in the payload are deleted, and so are the existing rows without
  `source_playlist_id` (the historical seed): they are playlists that are not
  in the payload. The genres that are not in the payload are not touched. The
  same payload gives the same `genre_playlists.id`, tracks, positions,
  `track_count` and `thumbnail_url`; only columns the API does not expose
  change (`genre_playlist_tracks.id` and `added_at`,
  `genre_playlists.updated_at`).

  Privileges: `REVOKE ALL` from `PUBLIC`, `anon` and `authenticated` by the
  default privileges of `017` (lines 3110-3113 and 3120-3123); `service_role`
  keeps its `ALL`. The new column is readable by `authenticated` through the
  table grant of `017` (lines 2955-2957) and the SELECT policy; it is a
  public id. A future `DROP` + `CREATE` of the function resets the ACL and the
  `REVOKE`s must be repeated (`025`, `031`, `032`, `042`, `047`, `049`). No
  guards, `BEGIN`/`COMMIT`. Normal migration: live and new database, after
  `051`. Called by `POST /ingest/genres` with the client `get_ingest_db()`.

  Deployment order: apply it BEFORE the code. The code without `052` answers
  502 (`PGRST202`) on `POST /ingest/genres` and writes nothing. `052` without
  the code breaks nothing.

  Rollback: `DROP FUNCTION public.replace_genre_playlists(jsonb, jsonb);
  ALTER TABLE public.genre_playlists DROP CONSTRAINT
  genre_playlists_source_playlist_key, DROP COLUMN source_playlist_id;`. It does
  NOT bring back the playlists and tracks an ingest deleted or replaced: back
  up `genre_playlists` and `genre_playlist_tracks` of the genres of the first
  payload before the first ingest.

  Before applying, check for drift. Six queries, the first three blocking:
  any other result is drift to report as a new finding, and `052` is not
  applied on top of it.

  Query 1 (names free):

  ```sql
  select to_regprocedure('public.replace_genre_playlists(jsonb, jsonb)'),
         (select count(*) from pg_proc
          where pronamespace = 'public'::regnamespace
            and proname = 'replace_genre_playlists'),
         (select count(*) from information_schema.columns
          where table_schema = 'public' and table_name = 'genre_playlists'
            and column_name = 'source_playlist_id'),
         (select count(*) from pg_constraint
          where conname = 'genre_playlists_source_playlist_key');
  ```

  should return `NULL`, `0`, `0` and `0`.

  Query 2 (columns of `genre_playlists`):

  ```sql
  select column_name from information_schema.columns
  where table_schema = 'public' and table_name = 'genre_playlists'
  order by ordinal_position;
  ```

  should return ten rows in the order of `017` (lines 1244-1255): `id`,
  `genre_id`, `title`, `description`, `thumbnail_url`, `sort_order`,
  `track_count`, `created_at`, `updated_at`, `category`.

  Query 3 (constraints the function depends on):

  ```sql
  select conrelid::regclass as table_name, conname, contype, confdeltype
  from pg_constraint
  where conrelid in ('public.genre_playlist_tracks'::regclass,
                     'public.genre_playlists'::regclass,
                     'public.tracks'::regclass)
    and conname in ('genre_playlist_tracks_playlist_id_fkey',
                    'genre_playlist_tracks_track_id_fkey',
                    'unique_playlist_position', 'unique_playlist_track',
                    'genre_playlists_genre_id_fkey', 'tracks_track_id_key',
                    'tracks_artists_primary_has_id')
  order by conname;
  ```

  should return seven rows: the two `genre_playlist_tracks_*_fkey` with
  `confdeltype = c`, `genre_playlists_genre_id_fkey`, `tracks_track_id_key`,
  `tracks_artists_primary_has_id` (`041`), `unique_playlist_position` and
  `unique_playlist_track`.

  Query 4 (triggers; not blocking, noted):

  ```sql
  select tgrelid::regclass as table_name, tgname, tgenabled
  from pg_trigger
  where tgrelid in ('public.genre_playlist_tracks'::regclass,
                    'public.genre_playlists'::regclass)
    and not tgisinternal;
  ```

  The function sets `track_count` as an absolute value at the end, so it does
  not depend on `trigger_update_genre_playlist_track_count` being enabled.

  Query 5 (default privileges that justify the `REVOKE`s): the same query 2
  as `042`, with the same expected result.

  Query 6 (not blocking, noted):

  ```sql
  select rolname, rolconfig from pg_roles
  where rolname in ('authenticator', 'service_role');
  ```

  If either has a `statement_timeout` below `INGEST_RPC_TIMEOUT`, the database
  cuts the function before the client does (`57014`, everything rolled back,
  502): lower `INGEST_RPC_TIMEOUT` under it or accept that ceiling.

  After applying, query 3 of `048` pointed at `proname =
  'replace_genre_playlists'` returns exactly one row: `prosecdef = f`,
  `provolatile = v`, `proconfig = {search_path=public}`, `result = integer`,
  `arguments = p_playlists jsonb, p_tracks jsonb`, `anon = f`, `authenticated
  = f`, `service_role = t`, `public = f`. The columns query (Query 2) returns
  eleven rows, the last `source_playlist_id`. Probe leaving no trace:

  ```sql
  begin;
  set local role authenticated;
  select public.replace_genre_playlists('[]'::jsonb, '[]'::jsonb);
  rollback;
  ```

  should fail with `permission denied for function replace_genre_playlists`;
  the same with `anon`. If the endpoint logs that PostgREST cannot find the
  function, `NOTIFY pgrst, 'reload schema';` (see `035`).

  Confirmation query, after the first accepted ingest, with the slugs of the
  payload:

  ```sql
  select g.slug, gp.id, gp.source_playlist_id, gp.sort_order, gp.track_count,
         count(gpt.id) as linked, min(gpt.position) as first_pos,
         max(gpt.position) as last_pos,
         count(*) filter (where coalesce(t.artists->0->>'id', '') = '') as primary_without_id,
         gp.thumbnail_url is not null as has_cover
  from public.genre_playlists gp
  join public.genres g on g.id = gp.genre_id
  left join public.genre_playlist_tracks gpt on gpt.playlist_id = gp.id
  left join public.tracks t on t.track_id = gpt.track_id
  where g.slug = any(array['<slug>', ...])
  group by g.slug, gp.id
  order by g.slug, gp.sort_order;
  ```

  Per row: `source_playlist_id` not null, `track_count = linked = last_pos`,
  `first_pos = 1`, `primary_without_id = 0`, `has_cover = t`; rows in the
  number and order of the payload. A second identical ingest leaves the same
  `gp.id`.

- `053_replace_new_releases.sql` — creates `public.new_releases`, the list of
  new releases (#242), and `public.replace_new_releases(p_releases jsonb)
  RETURNS integer`, the atomic write of `POST /ingest/releases`. Columns
  `source`, `album_id`, `audio_playlist_id`, `type`, `title`, `artists` (jsonb
  array), `thumbnail_url` and `position`. Primary key `new_releases_pkey
  (source, album_id)` and `new_releases_source_position_key UNIQUE (source,
  position)`. CHECKs, the net under the Python validation:
  `new_releases_position_check` (`>= 1`), `new_releases_album_id_check`
  (`^MPREb_`), `new_releases_audio_playlist_id_check` (`^OLAK5uy_`),
  `new_releases_type_check` (`album`, `single`, `ep`),
  `new_releases_artists_is_array`, `new_releases_artists_not_empty` and
  `new_releases_thumbnail_url_check` (`^https://`). The table is only touched
  by the backend with the service-role client: RLS enabled with no policy and
  `ALL` revoked from `anon` and `authenticated` (the default privileges of
  `017`, lines 3110-3113 and 3120-3123, grant `ALL` on new tables and
  functions to both; same precedent as `042`, `047` and `049`);
  `service_role` keeps its `ALL`. The function is `SECURITY INVOKER`,
  `VOLATILE`, `SET search_path TO 'public'`, with `PUBLIC`, `anon` and
  `authenticated` revoked. Steps, all in one transaction: take
  `pg_advisory_xact_lock` (the form of `047` and `052`); check that the payload
  is a non-empty array (`22023`); delete the rows with `source =
  'provider_new_releases'` (a future second source is not touched); insert the
  payload with that source. It returns the number of rows inserted. The same
  body twice leaves the same rows: the table has no uuid and no timestamp. A
  failed `INSERT` rolls the `DELETE` back and the previous list stays. A future
  `DROP` + `CREATE` of the function resets the ACL and the `REVOKE`s must be
  repeated (`025`, `031`, `032`, `042`, `047`, `049`, `052`). It does not use
  or modify `feed_current`, `upcoming_releases` or `release_sync_errors`. No
  guards, `BEGIN`/`COMMIT`. Normal migration: live and new database, after
  `052`.

  Deployment order: apply it BEFORE the code. The code without `053` answers
  502 on `POST /ingest/releases` and `GET /releases`. `053` without the code
  breaks nothing.

  Rollback: `DROP FUNCTION public.replace_new_releases(jsonb); DROP TABLE
  public.new_releases;`. It does not recover the list: run the collector
  again.

  No drift queries before applying: `053` only creates objects and replaces no
  function, and a `CREATE` without guards already fails if the name exists.

  Confirmation query, after applying (one query):

  ```sql
  select p.oid::regprocedure as function, p.prosecdef, p.provolatile, p.proconfig,
         pg_get_function_result(p.oid) as result,
         has_function_privilege('anon', p.oid, 'EXECUTE') as fn_anon,
         has_function_privilege('authenticated', p.oid, 'EXECUTE') as fn_authenticated,
         has_function_privilege('service_role', p.oid, 'EXECUTE') as fn_service_role,
         exists(
           select 1 from aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
           where a.grantee = 0
         ) as fn_public,
         c.relrowsecurity as rls,
         (select count(*) from pg_policy where polrelid = c.oid) as policies,
         has_table_privilege('anon', c.oid, 'SELECT,INSERT,UPDATE,DELETE') as tbl_anon,
         has_table_privilege('authenticated', c.oid, 'SELECT,INSERT,UPDATE,DELETE') as tbl_authenticated,
         has_table_privilege('service_role', c.oid, 'SELECT,INSERT,UPDATE,DELETE') as tbl_service_role,
         (select count(*) from public.new_releases) as stored
  from pg_proc p, pg_class c
  where p.pronamespace = 'public'::regnamespace and p.proname = 'replace_new_releases'
    and c.oid = 'public.new_releases'::regclass;
  ```

  Expected, exactly one row: `replace_new_releases(jsonb)`, `prosecdef = f`,
  `provolatile = v`, `proconfig = {search_path=public}`, `result = integer`,
  `fn_anon = f`, `fn_authenticated = f`, `fn_service_role = t`,
  `fn_public = f`, `rls = t`, `policies = 0`, `tbl_anon = f`,
  `tbl_authenticated = f`, `tbl_service_role = t`, `stored = 0` (until the
  first `--write`). Any other value is drift to report. If the routes log that
  PostgREST cannot find the table or the function, `NOTIFY pgrst, 'reload
  schema';` (see `035`).

- `054_playlists_source_and_ai_cover.sql` — adds `playlists.source` (`text NOT
  NULL DEFAULT 'user'`), `cover_family` (`text`) and `cover_hue` (`smallint`)
  for the playlists an AI makes on the device (#250, ADR 030), and replaces the
  view `public.library_entries` so it carries the cover. A user playlist has no
  cover (both columns null); an AI playlist carries a family (one of eight
  moods) and a hue shift between -30 and 30. Five named CHECKs, the net under
  the Python validation of `POST /playlists`: `playlists_source_check`
  (`user`, `ai`), `playlists_cover_family_check` (the eight families),
  `playlists_cover_hue_check` (`-30` to `30`), `playlists_cover_pair_check`
  (family and hue both null or both set) and `playlists_cover_source_check` (a
  cover only with `source = 'ai'`). An AI playlist without a cover is valid in
  the database; the 422 for it is the model's. Existing rows get `'user'`
  without a table rewrite (a constant default) and null covers; adding the
  CHECKs scans the table once under `ACCESS EXCLUSIVE`, briefly. The view
  (defined only in `035`) gets `cover_family` and `cover_hue` at the end of
  both branches (typed nulls on the saved-items branch) with `CREATE OR
  REPLACE VIEW`: the nine existing columns keep name, type and order, the
  grants of `035` stay (`anon` without `SELECT`, `authenticated` with `SELECT`
  only) and `WITH (security_invoker = true)` is repeated because a replace sets
  the options to the ones it lists. The view's `source` keeps its meaning (own
  vs saved) and is not `playlists.source`. No table privilege or policy
  changes: the policies of `playlists` are per row. No guards,
  `BEGIN`/`COMMIT`. Normal migration: live and new database, after `053`.

  Deployment order: apply it BEFORE the code, critical. The code without `054`
  answers 502 on `POST /playlists` (the insert sends `source`, PostgREST
  `PGRST204`), on `GET /playlists`, `GET /playlists/{id}`, `PATCH`, `DELETE`
  and the track routes that go through `_get_editable_playlist` (a select of
  columns that do not exist, `42703`), on `GET /library` (the view lacks the
  columns) and on `GET /public/playlists/{id}`. `054` without the code
  breaks nothing.

  Rollback (code first; then, with no `ai` row to keep): `BEGIN; DROP VIEW
  public.library_entries;` plus the `CREATE VIEW` and the three
  `REVOKE`/`GRANT` of `035` as they are, plus `ALTER TABLE public.playlists
  DROP COLUMN cover_hue, DROP COLUMN cover_family, DROP COLUMN source;
  COMMIT;` (the CHECKs go with their columns). `CREATE OR REPLACE` cannot
  remove columns from a view, which is why the rollback is `DROP` + `CREATE`.

  No query is needed before applying: an existing column or constraint name
  makes the `ALTER TABLE` fail, and `CREATE OR REPLACE VIEW` refuses to run if
  the nine existing columns of the view differ in name, type or order, so the
  file fails whole instead of landing on drift.

  Confirmation query, after applying (one query):

  ```sql
  select
    (select string_agg(column_name || ':' || data_type || ':' || is_nullable || ':' || coalesce(column_default, '-'), ', ' order by ordinal_position)
       from information_schema.columns
       where table_schema = 'public' and table_name = 'playlists' and ordinal_position > 7) as new_columns,
    (select string_agg(conname || '=' || pg_get_constraintdef(oid), ' | ' order by conname)
       from pg_constraint
       where conrelid = 'public.playlists'::regclass and contype = 'c') as checks,
    (select string_agg(column_name || ':' || data_type, ', ' order by ordinal_position)
       from information_schema.columns
       where table_schema = 'public' and table_name = 'library_entries') as view_columns,
    (select reloptions from pg_class where oid = 'public.library_entries'::regclass) as view_options,
    has_table_privilege('anon', 'public.library_entries', 'SELECT') as view_anon,
    has_table_privilege('authenticated', 'public.library_entries', 'SELECT') as view_authenticated,
    (select count(*) from public.playlists where source <> 'user' or cover_family is not null or cover_hue is not null) as non_default_rows;
  ```

  Expected, exactly one row: `new_columns` = `source:text:NO:'user'::text,
  cover_family:text:YES:-, cover_hue:smallint:YES:-`; `checks` =
  `playlists_cover_family_check=CHECK ((cover_family = ANY (ARRAY['energia'::text,
  'calma'::text, 'fiesta'::text, 'nostalgia'::text, 'noche'::text,
  'melancolia'::text, 'calle'::text, 'verano'::text]))) |
  playlists_cover_hue_check=CHECK (((cover_hue >= '-30'::integer) AND
  (cover_hue <= 30))) | playlists_cover_pair_check=CHECK (((cover_family IS
  NULL) = (cover_hue IS NULL))) | playlists_cover_source_check=CHECK
  (((cover_family IS NULL) OR (source = 'ai'::text))) |
  playlists_source_check=CHECK ((source = ANY (ARRAY['user'::text,
  'ai'::text])))`; `view_columns` = the nine from before plus `,
  cover_family:text, cover_hue:smallint`; `view_options` =
  `{security_invoker=true}`; `view_anon` = `f`; `view_authenticated` = `t`;
  `non_default_rows` = `0` (until the first AI playlist). If the routes log
  that PostgREST cannot see the columns, `NOTIFY pgrst, 'reload schema';` (see
  `035`).

- `055_ai_feedback.sql` — creates `public.ai_feedback`, the feedback on the AI
  results during the beta (#250, ADR 030). `POST /ai/feedback` stores what a
  user thinks of a playlist an AI made (`kind = 'playlist'`, a vote and an
  optional reason) or of a whole session (`kind = 'session'`, a mood), with the
  provider and model the user chose on the device, the prompt (kept during the
  beta), and the counts of tracks asked for and found. There is no read
  endpoint: the team reads the table from Supabase. Fourteen columns: `id`,
  `user_id`, `kind`, `vote`, `reason`, `mood`, `comment`, `prompt`, `provider`,
  `model`, `tracks_requested`, `tracks_found`, `playlist_id`, `created_at`.
  Two foreign keys: `ai_feedback_user_id_fkey` to `auth.users(id)` with `ON
  DELETE CASCADE` and `ai_feedback_playlist_id_fkey` to `playlists(id)` with `ON
  DELETE SET NULL` (the row stays when the playlist goes). Twelve named
  CHECKs, the net under the Python validation of `models/ai.py`:
  `ai_feedback_kind_check`, `ai_feedback_vote_check`,
  `ai_feedback_reason_check`, `ai_feedback_mood_check`,
  `ai_feedback_provider_check` (the enumerations),
  `ai_feedback_comment_check` and `ai_feedback_prompt_check` (at most 500
  characters), `ai_feedback_model_check` (at most 100),
  `ai_feedback_tracks_requested_check` and `ai_feedback_tracks_found_check`
  (not negative), `ai_feedback_playlist_vote_check` (`playlist` requires
  `vote`) and `ai_feedback_session_mood_check` (`session` requires `mood`).
  Index `idx_ai_feedback_user_created` on `(user_id, created_at DESC)` serves
  the per-user hourly count of the endpoint, as `idx_error_logs_user_created`
  (`040`) does for `error_logs`. Privileges as `error_logs` (ADR 013): only the
  backend writes it, with the service-role client; RLS enabled with no policy
  and `ALL` revoked from `anon` and `authenticated`, because the default
  privileges of `017` grant `ALL` on new tables to both. `service_role` keeps
  the `ALL` it gets from the defaults. No guards, `BEGIN`/`COMMIT`. Normal
  migration: live and new database, after `054`.

  Deployment order: apply it BEFORE the code. The code without `055` answers
  502 on `POST /ai/feedback` (the table does not exist); nothing else notices.
  `055` without the code breaks nothing. It depends on `054` only by
  numbering: the foreign key points at `playlists.id`, which exists since
  `017`.

  Rollback: `DROP TABLE public.ai_feedback;` (the feedback stored is lost).

  No query is needed before applying: `055` only creates objects and replaces
  nothing, and a `CREATE` without guards already fails if the name exists.

  Confirmation query, after applying (one query):

  ```sql
  select c.relrowsecurity as rls,
         (select count(*) from pg_policy where polrelid = c.oid) as policies,
         has_table_privilege('anon', c.oid, 'SELECT,INSERT,UPDATE,DELETE') as tbl_anon,
         has_table_privilege('authenticated', c.oid, 'SELECT,INSERT,UPDATE,DELETE') as tbl_authenticated,
         has_table_privilege('service_role', c.oid, 'SELECT,INSERT,UPDATE,DELETE') as tbl_service_role,
         (select count(*) from information_schema.columns
            where table_schema = 'public' and table_name = 'ai_feedback') as columns,
         (select string_agg(conname, ', ' order by conname) from pg_constraint where conrelid = c.oid) as constraints,
         (select confdeltype from pg_constraint where conname = 'ai_feedback_playlist_id_fkey' and conrelid = c.oid) as playlist_on_delete,
         (select count(*) from public.ai_feedback) as stored
  from pg_class c
  where c.oid = 'public.ai_feedback'::regclass;
  ```

  Expected, exactly one row: `rls = t`, `policies = 0`, `tbl_anon = f`,
  `tbl_authenticated = f`, `tbl_service_role = t`, `columns = 14`,
  `constraints` = `ai_feedback_comment_check, ai_feedback_kind_check,
  ai_feedback_model_check, ai_feedback_mood_check, ai_feedback_pkey,
  ai_feedback_playlist_id_fkey, ai_feedback_playlist_vote_check,
  ai_feedback_prompt_check, ai_feedback_provider_check,
  ai_feedback_reason_check, ai_feedback_session_mood_check,
  ai_feedback_tracks_found_check, ai_feedback_tracks_requested_check,
  ai_feedback_user_id_fkey, ai_feedback_vote_check`, `playlist_on_delete = n`
  (`SET NULL`), `stored = 0` (until the first feedback). Any other value is
  drift to report. If the route logs that PostgREST cannot find the table,
  `NOTIFY pgrst, 'reload schema';` (see `035`).

- `056_unplayable_tracks.sql` — creates `public.unplayable_tracks`, the global
  list of tracks a user cannot play, and `public.record_unplayable_track(
  p_track_id text, p_reason text) RETURNS integer`, its atomic upsert (#252,
  ADR 031). `POST /errors/playback` with `stage = 'resolve'` and
  `unplayable_reason = 'login_required'` records the track here, for everybody;
  search songs, related, up next and AI resolve hide it. Columns `track_id`
  (primary key `unplayable_tracks_pkey`), `reason`, `first_seen_at`,
  `last_seen_at` and `report_count`. No CHECK on `reason` and no foreign key.
  The function is one `INSERT ... ON CONFLICT DO UPDATE` (a repeated track
  keeps `first_seen_at` and gets the new `reason`, `last_seen_at = now()` and
  `report_count + 1`) and returns the new `report_count`. Privileges: RLS
  enabled with no policy and `ALL` revoked from `anon` and `authenticated` (the
  default privileges of `017`, lines 3110-3113 and 3120-3123, grant `ALL` on
  new tables and functions to both; same precedent as `042`, `047`, `049`,
  `053` and `055`); `service_role` keeps its `ALL`. The function is `SECURITY
  INVOKER`, `VOLATILE`, `SET search_path TO 'public'`, with `PUBLIC`, `anon` and
  `authenticated` revoked. A future `DROP` + `CREATE` of the function resets
  the ACL and the `REVOKE`s must be repeated (`025`, `031`, `032`, `042`,
  `047`, `049`, `052`). No guards, `BEGIN`/`COMMIT`. Normal migration: live and
  new database, after `055`.

  Deployment order: apply it BEFORE the code. The code without `056` answers
  502 on a `POST /errors/playback` with stage `resolve` and `login_required`
  (after storing the `error_logs` row), and the lists are served unfiltered
  with a warning in the log; `056` without the code breaks nothing.

  Unblocking a track is done by hand: `DELETE FROM public.unplayable_tracks
  WHERE track_id = '...';`.

  Rollback: `DROP FUNCTION public.record_unplayable_track(text, text); DROP
  TABLE public.unplayable_tracks;` (the blocked list is lost).

  No drift queries before applying: `056` only creates objects and replaces no
  function, and a `CREATE` without guards already fails if the name exists.

  Confirmation query, after applying (one query):

  ```sql
  select p.oid::regprocedure as function, p.prosecdef, p.provolatile, p.proconfig,
         pg_get_function_result(p.oid) as result,
         has_function_privilege('anon', p.oid, 'EXECUTE') as fn_anon,
         has_function_privilege('authenticated', p.oid, 'EXECUTE') as fn_authenticated,
         has_function_privilege('service_role', p.oid, 'EXECUTE') as fn_service_role,
         exists(
           select 1 from aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
           where a.grantee = 0
         ) as fn_public,
         c.relrowsecurity as rls,
         (select count(*) from pg_policy where polrelid = c.oid) as policies,
         has_table_privilege('anon', c.oid, 'SELECT,INSERT,UPDATE,DELETE') as tbl_anon,
         has_table_privilege('authenticated', c.oid, 'SELECT,INSERT,UPDATE,DELETE') as tbl_authenticated,
         has_table_privilege('service_role', c.oid, 'SELECT,INSERT,UPDATE,DELETE') as tbl_service_role,
         (select count(*) from public.unplayable_tracks) as stored
  from pg_proc p, pg_class c
  where p.pronamespace = 'public'::regnamespace and p.proname = 'record_unplayable_track'
    and c.oid = 'public.unplayable_tracks'::regclass;
  ```

  Expected, exactly one row: `record_unplayable_track(text,text)`, `prosecdef
  = f`, `provolatile = v`, `proconfig = {search_path=public}`, `result =
  integer`, `fn_anon = f`, `fn_authenticated = f`, `fn_service_role = t`,
  `fn_public = f`, `rls = t`, `policies = 0`, `tbl_anon = f`,
  `tbl_authenticated = f`, `tbl_service_role = t`, `stored = 0` (until the
  first blocking report). Any other value is drift to report. If the routes log
  that PostgREST cannot find the table or the function, `NOTIFY pgrst, 'reload
  schema';` (see `035`).

## INCOMPLETE — pending for the "schema in the repo" batch

Two of the three gaps this section used to list were closed by
`017_schema_baseline.sql` (dump taken 2026-09-04):

- Table schemas (`CREATE TABLE`), indexes and the remaining
  constraints — CLOSED by 017: 19 `CREATE TABLE`, 38 `CREATE INDEX`
  plus 2 `CREATE UNIQUE INDEX`, and the constraints, including
  `ux_playlist_pos`, which this section used to flag as referenced by
  `move_playlist_track` without being versioned anywhere.
- RLS policies existing in the old database — CLOSED by 017: 32
  `CREATE POLICY` and 19 `ENABLE ROW LEVEL SECURITY`, one per table.
  The export gap is closed. Since #143 the user-data domains query as
  the caller, so these policies are enforced; see ADR 010.

Still open:

- The pg_cron schedule. `cron.job` was queried on 2026-09-06 and
  holds exactly one job: `purge-old-data`, schedule `0 4 * * 0`
  (Sundays 04:00 UTC), command `select purge_old_data()`. There is no
  weekly stats pipeline job — this section used to assume one, and
  the query shows it does not exist. The function it calls,
  `purge_old_data()`, is already versioned in 017; what is still
  missing is the schedule itself, the `cron.schedule('purge-old-data',
  '0 4 * * 0', 'select purge_old_data()')` call, so a database built
  from this folder gets the function but never runs it. 017 does not
  close this: it dumps the `public` schema only, and `cron.job` lives
  in the `cron` schema, so the file has zero occurrences of "cron".

## Findings (recorded, not resolved here)

1. `update_updated_at` and `update_updated_at_column` are identical — both
   active (on `upcoming_releases` and `genre_playlists` respectively).
   Unify when building the new database.
   RESOLVED 2026-09-22 by `026_unify_updated_at_trigger_functions.sql`
   (#131): `genre_playlists` now uses `update_updated_at()`, and
   `update_updated_at_column()` no longer exists in `public`. By the
   time this was resolved, `update_updated_at` was no longer bound to
   `upcoming_releases` alone: `015` and `016` had already bound it to
   `user_likes`, `library_items` and `bug_reports` too, so `026` leaves
   a single function serving all five tables. This was unified on the
   live database, not only "when building the new database" — `026`
   is a normal migration and runs on both paths.
   `storage.update_updated_at_column` is a Supabase-managed function on
   a different schema and is not part of this finding.
2. `get_playlist_thumbnails` (genre) and `get_user_playlist_thumbnails`
   (user) have near-identical names and different tables — renaming is
   optional, not mixing them up is mandatory.
3. RESOLVED 2026-07-28: `playlist_tracks_reorder` is an ACTIVE trigger
   (`trg_playlist_tracks_reorder`), not dead legacy — it maintains position
   contiguity on delete. `move_track_position` and `update_positions` were
   dead code (no callers, legacy app retired) — dropped in 010.
   CORRECTED 2026-09-23 (#135): the "ACTIVE" premise above is wrong.
   `trg_playlist_tracks_reorder` is disabled live (`tgenabled = D`, `017`
   line 2133, measured again on 2026-09-23, ADR 007) and nothing in
   `db/migrations/` or `db/backfills/` re-enables it. `remove_playlist_track`
   (current body in `017`) deletes without renumbering, so `position` can
   have gaps between one removal and the next `move_playlist_track` call on
   that playlist — contiguity is not maintained by anyone. Dropping the
   trigger together with `position` is deferred to the third stage of the
   order-key migration (see `docs/adr/008-order-key-write-path.md`), not
   done here.
   RESOLVED 2026-09-24 by `029_drop_playlist_tracks_position.sql` (#137):
   `trg_playlist_tracks_reorder`, `playlist_tracks_reorder()`,
   `ux_playlist_pos`, `idx_playlisttracks_playlist_pos` and the column
   `position` no longer exist; the "third stage" this `CORRECTED
   2026-09-23` note defers is this file.
4. `move_playlist_track` returns `SQLERRM` in the `error` field of its
   JSON; the service surfaces it as `upstream_error` and it never reaches
   the client.
   RESOLVED 2026-09-25 by
   `033_move_playlist_track_stop_returning_sqlerrm.sql` (#148): the two
   branches that returned `SQLERRM` now return `internal_error` and
   write the detail to the server log with `RAISE LOG`. The finding's
   premise ("never reaches the client") was still true for the HTTP
   client — the leak was in the RPC's own envelope, for a caller that
   invokes it directly. After `033`, query (c) of its README entry shows
   no function in `public` returns `SQLERRM` in the `error` field
   anymore.
5. `user_likes_updated_at` (015) only prevents the problem going forward:
   it bumps `updated_at` from the moment it is applied. A row whose unlike
   or re-like happened *before* the trigger existed keeps a stale
   `updated_at` and stays invisible to a `GET /likes/sync` sweep until
   something touches it again. No backfill was run. When 015 was written
   `select count(*) from user_likes where deleted_at is not null` returned
   0, which only says no row was in the unliked state at that moment:
   `like_track()` sends `deleted_at: None`, so a re-like clears the mark
   and an unliked-then-re-liked row counts as 0 too. A re-like (the ON
   CONFLICT DO UPDATE path) does not even need a previous unlike — a
   repeated `POST /likes` on an active row is already an UPDATE. So the
   real reason is that no affected row is identifiable: with the bump
   missing, a re-liked row and an untouched one both have `updated_at =
   created_at`, no query separates them, and the timestamp of the lost
   change cannot be reconstructed.
6. Full `pg_trigger` sweep, run by the repo owner on 2026-09-03 against
   the `public` schema of the project's Supabase database, over every
   table there with an `updated_at` column: already had the trigger
   bound — `genre_playlists`, `playlists`, `profiles`,
   `upcoming_releases`, `user_likes`. Did not — fixed in `016` —
   `library_items`, `bug_reports`. The sweep is closed: as of that date,
   no other table in `public` is missing the trigger. Do not repeat it
   for any table that already existed then; a table added after
   2026-09-03 is not covered by this sweep.
   Same caveat as item 5: `016` only prevents the problem going forward.
   No row with an already-frozen `updated_at` is corrected retroactively,
   no backfill was run, and today there is no way to identify the
   affected rows — neither `library_items` nor `bug_reports` expose a
   filter for "recently modified", and with the bump missing an updated
   row and an untouched one both have `updated_at` equal to the insert
   value.
7. `SECURITY DEFINER` functions reachable by `anon`. Three of them —
   `move_playlist_track`, `get_active_users_in_period` and
   `get_users_with_weekly_stats` — were executable by the `anon`
   role. Since `SECURITY DEFINER` runs as the owner (`postgres`),
   those calls bypassed RLS entirely, and `move_playlist_track` has
   no owner check of its own, so anyone holding the public anon key
   could reorder another user's playlist. `EXECUTE` was revoked from
   `PUBLIC` and from `anon` on the three of them on 2026-09-04,
   before the dump was taken, so 017 already reflects the fix: each
   of the three carries `REVOKE ALL ON FUNCTION ... FROM PUBLIC` and
   grants only to `authenticated` and `service_role`.
   Two caveats, so this is not read as a clean sweep:
   (a) 017 has 8 `SECURITY DEFINER` functions, not 3. The other five
   — `handle_new_user`, `prevent_role_self_update`, `is_admin`,
   `is_developer_or_higher`, `is_tester_or_higher` — still carry
   `GRANT ALL ... TO anon`, and that was left alone on purpose: the
   first two are trigger functions (they return `trigger` and error
   out if called directly), and the three `is_*` helpers only check
   `profiles` for `auth.uid()`, which is null for an anon caller, so
   they return false. Worth re-checking whenever one of those bodies
   changes; not worth revoking today.
   (b) The revoke closed the anon hole in `move_playlist_track`, not
   the missing owner check: an *authenticated* caller can still
   invoke the RPC for a playlist that is not theirs. The backend does
   check — `move_track()` in `services/playlist_service.py` calls
   `_get_editable_playlist(db, user_id, playlist_id)` before the RPC
   — so no shipped client exercises it, but the function itself does
   not verify ownership. No issue exists for that yet; opening one is
   the repo owner's call and is out of scope for #88.
   RESOLVED 2026-09-06 by `018_move_playlist_track_owner_check.sql`
   (#90): the function now returns `forbidden` when `auth.uid()` is
   non-null and differs from `playlists.owner_id`, and now carries
   `SET search_path TO 'public'` too. Of the trio of `anon`-revoked
   functions named earlier in this finding, the other two —
   `get_active_users_in_period` and `get_users_with_weekly_stats` —
   still have no `SET search_path`; 018 only touches
   `move_playlist_track`.
   RESOLVED by `021_pin_search_path_security_definer.sql` (#120):
   `get_active_users_in_period` and `get_users_with_weekly_stats` now
   carry `SET search_path TO 'public', 'pg_temp'`, and the five
   functions named in (a) — `handle_new_user`, `is_admin`,
   `is_developer_or_higher`, `is_tester_or_higher`,
   `prevent_role_self_update` — move from the bare `'public'` to
   `'public', 'pg_temp'` too. Combined with `move_playlist_track`
   (018), all eight `SECURITY DEFINER` functions in `public` now pin
   `pg_temp` last. This does not touch the `GRANT ... TO anon` left in
   place on the five functions in (a) — that is still open, unchanged
   by this migration.
   RESOLVED 2026-09-22 by
   `025_revoke_anon_execute_scope_helper_policies.sql` (#129): the five
   functions of (a) no longer grant `EXECUTE` to `PUBLIC` or to `anon`.
   Combined with the three `017` already closed, none of the eight
   `SECURITY DEFINER` functions in `public` is executable by `anon`. This
   also corrects a premise the issue relied on — not (a) itself, which
   only says the three `is_*` helpers "return false" for `anon` and
   remains true, but a premise the issue added on top of it: that a
   policy runs with the privileges of the role it belongs to. That one
   does not hold: a policy expression runs with the privileges of the
   role running the query, so revoking `anon` without more would have
   turned the empty result `anon` gets today on `profiles`/`bug_reports`
   into `permission denied`. `025` scopes the
   six policies that call these helpers to `authenticated` for that
   reason, so `anon` no longer evaluates them and keeps seeing the same
   empty result.
   RESOLVED by `032_restrict_aggregation_helpers_to_service_role.sql`
   (#146): `get_active_users_in_period` and `get_users_with_weekly_stats`
   no longer grant `EXECUTE` to `authenticated`; `service_role` is the
   only role that can run them. The finding's opening paragraph
   describes them as granting only to `authenticated` and `service_role`
   after the 2026-09-04 revoke — that was the state until `032`. Both
   return user ids across a whole period without checking the caller,
   and nothing in the backend, in any other function or in the one cron
   job calls them. Of the nine `SECURITY DEFINER` functions in `public`
   (eight in `017` plus `cleanup_library_on_playlist_delete` since
   `031`), these two are the ones closed to `authenticated` too.

Note: comments INSIDE function bodies are verbatim from the database (some
are in Spanish) — they are part of the exported source and are not edited
here. See TODO below.

## TODO

- [x] Translate Spanish comments inside function bodies to English (#56).
      Requires CREATE OR REPLACE in Supabase + updating these files in the
      same change, so repo and DB never diverge.
      RESOLVED by `022_translate_function_body_comments.sql` (#56): a new
      file, not an edit to these files, so 001-021 stay verbatim.

- [ ] Validate `tracks_artists_primary_has_id` (`041`). When the genre
      playlists are rebuilt and Query 2 of `041` returns 0, a new migration
      runs `ALTER TABLE public.tracks VALIDATE CONSTRAINT
      tracks_artists_primary_has_id;`.
      CLARIFICATION: the genre playlists are rebuilt by `POST /ingest/genres`
      (`052`, `docs/ingest.md`), one genre at a time, on its first ingest.
