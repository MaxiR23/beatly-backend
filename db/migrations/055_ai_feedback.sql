-- 055: ai_feedback, the feedback on the AI results during the beta (#250)
--
-- POST /ai/feedback stores what a user thinks of a playlist an AI made
-- (kind 'playlist', a vote and an optional reason) or of a whole session
-- (kind 'session', a mood), with the provider and model the user chose on
-- the device, the prompt (ADR 030: kept during the beta), and the counts of
-- tracks asked for and found. There is no read endpoint: the team reads the
-- table from Supabase.
--
-- Columns and CHECKs, the net under the Python validation
-- (models/ai.py): the enumerations of kind, vote, reason, mood and provider;
-- comment and prompt up to 500 characters and model up to 100
-- (char_length, the same count as Python's len); tracks_requested and
-- tracks_found not negative; kind 'playlist' requires vote and kind
-- 'session' requires mood. playlist_id points at the playlist the feedback
-- is about and becomes null when that playlist is deleted, keeping the row.
-- user_id follows the user: ON DELETE CASCADE, like 10 of the 12 foreign keys
-- to auth.users in the schema. idx_ai_feedback_user_created serves the
-- per-user hourly count of the endpoint, as idx_error_logs_user_created (040)
-- does for error_logs.
--
-- Privileges: only the backend writes it, with the service-role client, as
-- error_logs (ADR 013): an owner INSERT policy would let a client write
-- directly and skip the cap. RLS enabled with no policy and ALL revoked from
-- anon and authenticated, because the default privileges of 017 (lines
-- 3110-3113 and 3120-3123) grant ALL on new tables to both; same precedent as
-- 042, 047, 049 and 053. service_role keeps the ALL it gets from the defaults.
--
-- No guards, no CREATE OR REPLACE, no IF NOT EXISTS: if a name exists already
-- that is drift and the file must fail loudly. BEGIN/COMMIT, like every file
-- that has changed privileges since 025. Normal migration: live and new
-- database, after 054. Apply it BEFORE deploying the code that writes it.

BEGIN;

CREATE TABLE public.ai_feedback (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL,
  kind text NOT NULL,
  vote text,
  reason text,
  mood text,
  comment text,
  prompt text,
  provider text NOT NULL,
  model text NOT NULL,
  tracks_requested integer,
  tracks_found integer,
  playlist_id uuid,
  created_at timestamp with time zone NOT NULL DEFAULT now(),
  CONSTRAINT ai_feedback_pkey PRIMARY KEY (id),
  CONSTRAINT ai_feedback_user_id_fkey FOREIGN KEY (user_id)
    REFERENCES auth.users(id) ON DELETE CASCADE,
  CONSTRAINT ai_feedback_playlist_id_fkey FOREIGN KEY (playlist_id)
    REFERENCES public.playlists(id) ON DELETE SET NULL,
  CONSTRAINT ai_feedback_kind_check CHECK (kind IN ('playlist', 'session')),
  CONSTRAINT ai_feedback_vote_check CHECK (vote IN ('up', 'down')),
  CONSTRAINT ai_feedback_reason_check
    CHECK (reason IN ('not_what_i_asked', 'missing_songs', 'wrong_songs', 'other')),
  CONSTRAINT ai_feedback_mood_check CHECK (mood IN ('good', 'meh', 'bad')),
  CONSTRAINT ai_feedback_provider_check
    CHECK (provider IN ('claude', 'openai', 'gemini')),
  CONSTRAINT ai_feedback_comment_check CHECK (char_length(comment) <= 500),
  CONSTRAINT ai_feedback_prompt_check CHECK (char_length(prompt) <= 500),
  CONSTRAINT ai_feedback_model_check CHECK (char_length(model) <= 100),
  CONSTRAINT ai_feedback_tracks_requested_check CHECK (tracks_requested >= 0),
  CONSTRAINT ai_feedback_tracks_found_check CHECK (tracks_found >= 0),
  CONSTRAINT ai_feedback_playlist_vote_check
    CHECK (kind <> 'playlist' OR vote IS NOT NULL),
  CONSTRAINT ai_feedback_session_mood_check
    CHECK (kind <> 'session' OR mood IS NOT NULL)
);

CREATE INDEX idx_ai_feedback_user_created
  ON public.ai_feedback USING btree (user_id, created_at DESC);

ALTER TABLE public.ai_feedback ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.ai_feedback FROM anon;
REVOKE ALL ON public.ai_feedback FROM authenticated;

COMMIT;
