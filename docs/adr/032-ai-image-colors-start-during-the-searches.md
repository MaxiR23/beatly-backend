# 032. The colors of AI resolve start during its searches, and nothing waits for them

Why `POST /ai/resolve-tracks` asks for colors before it answers, why it never
waits for them, and why there is an endpoint that returns them afterwards
(issue 254). It builds on 021, 022, 030 and 031.

## Context

The app keeps the single response of `POST /ai/resolve-tracks` on the phone
and plays from it. Its colors were computed after the response (021), so new
songs arrived with `color: null` and stayed that way. Two more causes made it
worse: at most 10 images per request were computed against up to 50 songs
(022), and writing the candidates to the Redis cache serialized every one of
them, which noted their images in the color scope: with 3 candidates per
search the 10 claims went to the first 4 songs.

The reproduction of the issue, on 20 songs, showed those numbers: 3 requests
to color everything with 1 candidate per search, 4 with 3 candidates, and 4 of
10 claims on songs of `found`. A search takes long enough that a color started
when it ends is often stored before the last search does. Measured on
2026-12-22 with real searches and covers, 30 new songs per run and 8 downloads
at once: 23 of 30 colors were stored when the searches ended (3.8 s) and all of
them 0.6 s later; with 4 downloads, 16 of 30 and 2.0 s. The database was not
part of the measurement: each operation was assumed to take 0.15 s.

## Decision

**One job per image, started by the search.** When the search of an item ends,
`_search_one` queues one job in the pool of 022 for the first match. The job
claims, downloads, computes and writes. Queuing does not block: the claim
happens in the pool, not in the search thread. The request never waits for a
claim, a download or a write; its one read, at the end as before, carries
whatever is already stored. The jobs share nothing with the request but the
database.

**The atomic claim prevents a double download.** The background task and an
early job can want the same key. Whoever claims first computes; the other gets
an empty claim and does nothing, also when the early job is still queued. The
early job claims when it runs, so its time in the queue does not count for
`IMAGE_COLOR_ABANDONED_AFTER`.

**No cap for this route, and only for the songs returned.** Every song of
`found` still pending is computed after the response. The other candidates are
written to the cache in a copy of the context without a color scope, so they
are never read, claimed or downloaded.

**The jobs have a client of their own.** Claims and writes, of the early jobs
and of the background task on every route, go through a service-role client
over HTTP/1.1 (`get_image_color_jobs_client`), with the timeouts and the GET
retry of 018. The other service-role client multiplexes one HTTP/2 connection,
where a read error fails every request that shares it (017), and these calls
are POSTs, which are not retried; up to 100 of them can now run while a
request is still being answered. The read of the stored colors stays on the
shared client: moving it could add a handshake to every response with images.
This was reasoned from 017, not reproduced: the local stack speaks plain HTTP.

**A job that cannot be queued is only logged.** A pool with no thread to start,
or closing, never fails the request.

**A URL without size is `unavailable`** in `POST /images/colors`. It asks the
image host for the original, which can pass the byte cap, and the failure
would be stored for 24 hours under the key that the sized URLs of that image
share.

**8 downloads at once** instead of 4 (`IMAGE_COLOR_MAX_PARALLEL_FETCHES`).
The background claims of a request are made before queuing, and 50 downloads
at the 3 s limit are about 21 s with 8 threads and 39 s with 4, against the 30
s after which a claim counts as abandoned.

**Items served from the Redis cache do not start early.** They were searched
within the last hour and that request already asked for their color; starting
them again would add a useless claim per song to every repeated request. The
background task covers them.

**A blocked first match is downloaded anyway.** Blocking is read once, after
the searches (031). Reading it per item would add up to 50 reads. The song
returned instead is computed after the response.

**`POST /images/colors`** returns the stored color of up to 50 URLs and
computes the missing ones after answering, with `ready`, `pending` or
`unavailable` so the client knows whether to ask again. It is a `POST` because
50 URLs do not fit comfortably in a query. A failed read is 502 or 504 there:
the color is the data asked for. The server downloads a URL it builds from the
image key, never the one received: `httpx` resolves `..`, so
`.../abc=w60-h60/../def` would otherwise store the color of `def` under the
key of `abc`. It is limited to 120 requests per user per hour.

## Alternatives rejected

- **Waiting for the colors before answering**, with a time budget. It would
  make a person wait for decoration, on a request that already runs searches
  under a 12 s budget.
- **A queue or a worker of its own.** The repo has none, and the pool of 022
  already bounds the downloads.
- **Returning only `{url: color}`** from the endpoint. The app could not tell
  "not yet" from "never".

## Replaces

From `021`: that a color is always computed after the response is sent (on
this route it can start before), and that a failed read of the colors never
fails a request (on `POST /images/colors` it does). From `022`: the default of
4 downloads, and, for this route and the new one, which images are never cut
by the per-response limit.

## Consequences

- Some songs of a new playlist still arrive as `null`. They are only recovered
  once the app calls `POST /images/colors`.
- Up to 8 claims or writes hit the database while the searches run, through
  their own client, so up to one connection each.
- Up to 8 images are decoded at once. A normal 192 px cover takes about 110 KB;
  the worst case, an image at the pixel cap, about 28 MB per thread.
- A new search of a song whose color is stored spends a claim that returns
  nothing.
- The pool is shared and FIFO: a cover of another screen can wait behind a
  large playlist. Its response is not delayed.
- A user can have up to 6000 images per hour of the allowed hosts computed
  through the endpoint.
- A shutdown can lose queued jobs: the container waits 8 s for requests and is
  killed at 10 s (`docs/deploy.md`), less than the 21 s that 50 downloads at
  the limit take. Their keys, if claimed, are claimed again after
  `IMAGE_COLOR_ABANDONED_AFTER`.
