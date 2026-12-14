-- 054: playlists.source and the AI cover, and library_entries carries the
-- cover (#250)
--
-- A playlist can now be made by an AI the user runs on the device (ADR 030):
-- source says who made it, 'user' or 'ai', and an AI playlist carries the
-- cover the app draws for it, a family (one of eight moods) and a hue shift
-- between -30 and 30. A user playlist has no cover: both columns are null.
-- The CHECKs are the net under the Python validation of POST /playlists
-- (models/playlists.py), the same split 041, 049 and 053 use:
-- playlists_source_check, playlists_cover_family_check and
-- playlists_cover_hue_check bound each value; playlists_cover_pair_check
-- keeps family and hue together (both null or both set);
-- playlists_cover_source_check allows a cover only on an AI playlist.
-- An AI playlist without a cover is valid here: the 422 for it is the
-- model's.
--
-- Existing rows: ADD COLUMN ... NOT NULL DEFAULT 'user' fills every row with
-- 'user' without rewriting the table (a constant default), and the two cover
-- columns are null. Adding the CHECKs scans the table once under ACCESS
-- EXCLUSIVE on playlists, briefly.
--
-- library_entries (035, the only file that defines it) gets cover_family and
-- cover_hue at the END of both branches, so GET /library can draw the cover
-- of an AI playlist; the saved-items branch gives two typed nulls. Its source
-- column keeps its meaning ('user' = an own playlist) and is not
-- playlists.source. CREATE OR REPLACE VIEW, not DROP + CREATE: the nine
-- existing columns keep their names, types and order (Postgres refuses the
-- statement otherwise, which is the drift check), the grants of 035 stay
-- (anon without SELECT, authenticated with SELECT only), and WITH
-- (security_invoker = true) is repeated because a replace sets the options
-- to the ones it lists. The body of both branches is 035's, unchanged.
--
-- Privileges: no table privilege and no policy changes. The policies of
-- playlists (017, 030) are per row, not per column, so the new columns are
-- covered by them.
--
-- No guards, no IF NOT EXISTS: if a column or constraint name exists already
-- that is drift and the file must fail loudly. BEGIN/COMMIT: the columns, the
-- CHECKs and the view land together or not at all. Normal migration: live and
-- new database, after 053. Apply it BEFORE deploying the code that reads the
-- new columns.

BEGIN;

ALTER TABLE public.playlists
  ADD COLUMN source text NOT NULL DEFAULT 'user',
  ADD COLUMN cover_family text,
  ADD COLUMN cover_hue smallint,
  ADD CONSTRAINT playlists_source_check
    CHECK (source IN ('user', 'ai')),
  ADD CONSTRAINT playlists_cover_family_check
    CHECK (cover_family IN ('energia', 'calma', 'fiesta', 'nostalgia', 'noche',
                            'melancolia', 'calle', 'verano')),
  ADD CONSTRAINT playlists_cover_hue_check
    CHECK (cover_hue BETWEEN -30 AND 30),
  ADD CONSTRAINT playlists_cover_pair_check
    CHECK ((cover_family IS NULL) = (cover_hue IS NULL)),
  ADD CONSTRAINT playlists_cover_source_check
    CHECK (cover_family IS NULL OR source = 'ai');

CREATE OR REPLACE VIEW public.library_entries
WITH (security_invoker = true)
AS
SELECT
  p.owner_id AS user_id,
  p.id AS row_id,
  'playlist'::text AS kind,
  'user'::text AS source,
  p.id::text AS id,
  p.title,
  (
    SELECT t.thumbnail_url
    FROM public.playlist_tracks pt
    JOIN public.tracks t ON t.id = pt.track_id
    WHERE pt.playlist_id = p.id
      AND t.thumbnail_url IS NOT NULL
      AND t.thumbnail_url <> ''
    ORDER BY pt.order_key
    LIMIT 1
  ) AS thumbnail_url,
  NULL::text AS subtitle,
  p.created_at AS added_at,
  p.cover_family,
  p.cover_hue
FROM public.playlists p
UNION ALL
SELECT
  li.user_id,
  li.id AS row_id,
  li.kind,
  li.source,
  li.external_id AS id,
  li.title,
  nullif(li.thumbnail_url, '') AS thumbnail_url,
  nullif(li.artist, '') AS subtitle,
  li.added_at,
  NULL::text AS cover_family,
  NULL::smallint AS cover_hue
FROM public.library_items li;

COMMIT;
