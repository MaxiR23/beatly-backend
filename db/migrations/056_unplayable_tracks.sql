-- 056: unplayable_tracks and record_unplayable_track, the global list of
-- tracks a user cannot play (#252)
--
-- POST /errors/playback accepts an optional unplayable_reason. When a report
-- has stage 'resolve' and reason 'login_required', the backend records the
-- track here, for everybody (global, not per user), and hides it from the
-- lists the backend picks (search songs, related, up next, AI resolve). The
-- other reasons are only stored in error_logs.playability_status: they can be
-- transient. Unblocking a track is done by hand in SQL for now.
--
-- Columns: track_id (the provider id, the primary key), reason, first_seen_at,
-- last_seen_at and report_count. There is no CHECK on reason and no foreign
-- key: the validation is the Literal of models/errors.py, and a blocked track
-- may not exist in public.tracks.
--
-- record_unplayable_track(p_track_id text, p_reason text) returns the new
-- report_count. It is one INSERT ... ON CONFLICT DO UPDATE, atomic: two
-- reports at the same time both count, which a select followed by an insert or
-- an update from Python would lose. A repeated track keeps first_seen_at and
-- gets the new reason, last_seen_at = now() and report_count + 1.
--
-- Privileges: only the backend touches it, with the service-role client, as
-- error_logs (ADR 013). RLS enabled with no policy and ALL revoked from anon
-- and authenticated, because the default privileges of 017 (lines 3110-3113
-- and 3120-3123) grant ALL on new tables and functions to both; same
-- precedent as 042, 047, 049, 053 and 055. The function is SECURITY INVOKER
-- (the default) and runs with the privileges of service_role, which keeps the
-- ALL it gets from the defaults.
--
-- No guards, no CREATE OR REPLACE, no IF NOT EXISTS: if a name exists already
-- that is drift and the file must fail loudly. BEGIN/COMMIT, like every file
-- that has changed privileges since 025. Normal migration: live and new
-- database, after 055. Apply it BEFORE deploying the code that writes it.

BEGIN;

CREATE TABLE public.unplayable_tracks (
  track_id text NOT NULL,
  reason text NOT NULL,
  first_seen_at timestamp with time zone NOT NULL DEFAULT now(),
  last_seen_at timestamp with time zone NOT NULL DEFAULT now(),
  report_count integer NOT NULL DEFAULT 1,
  CONSTRAINT unplayable_tracks_pkey PRIMARY KEY (track_id)
);

ALTER TABLE public.unplayable_tracks ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.unplayable_tracks FROM anon;
REVOKE ALL ON public.unplayable_tracks FROM authenticated;

CREATE FUNCTION public.record_unplayable_track(p_track_id text, p_reason text)
 RETURNS integer
 LANGUAGE sql
 VOLATILE
 SET search_path TO 'public'
AS $function$
  INSERT INTO public.unplayable_tracks AS u (track_id, reason)
  VALUES (p_track_id, p_reason)
  ON CONFLICT (track_id) DO UPDATE
    SET reason = EXCLUDED.reason,
        last_seen_at = now(),
        report_count = u.report_count + 1
  RETURNING u.report_count;
$function$;

REVOKE ALL ON FUNCTION public.record_unplayable_track(text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.record_unplayable_track(text, text) FROM anon;
REVOKE ALL ON FUNCTION public.record_unplayable_track(text, text) FROM authenticated;

COMMIT;
