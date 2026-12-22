## POST /images/colors

The stored color of images the client already has, and the computation of the
ones still missing. Requires a token. For a response that arrived with
`color: null` and is kept on the device (the songs of
`POST /ai/resolve-tracks`, a saved playlist). What `color` means is in
[conventions](conventions.md#color).

    request   {"images": ["https://.../abc=w192-h192-p-l90-rj", ...]}
    response  {"ok": true, "data": {"colors": [
                {"url": "<as sent>", "color": "#3a5f9c", "status": "ready"},
                {"url": "...", "color": null, "status": "pending"},
                {"url": "...", "color": null, "status": "unavailable"}]}}

| Case | Status | Body |
|---|---|---|
| Answered | 200 | `ok: true`, `data: {colors: [...]}` |
| No image can have a color | 200 | `ok: true`, every element `unavailable` |
| Invalid input | 422 | `ok: false`, `reason: "invalid_request"` |
| Not authenticated | 401 | `ok: false`, `reason: "unauthorized"` |
| More than 120 requests in the hour | 429 | `ok: false`, `reason: "rate_limited"` |
| The stored colors could not be read | 502 | `ok: false`, `reason: "upstream_error"` |
| The read timed out | 504 | `ok: false`, `reason: "upstream_timeout"` |

Body fields. Unknown fields are a 422.

| Field | Type | Required | Limits |
|---|---|---|---|
| `images` | array of strings | yes | 1-50 URLs of 1-2048 characters |

Any size of an image works (`small`, `medium`, `large` or `thumbnail_url`):
they share one color. The URL must carry its size (`=w<n>-h<n>`): one without
it is `unavailable`, and nothing is read or downloaded for it.

`colors` has one element per URL sent, in the same order, repeats included.

| `status` | Meaning | What the client does |
|---|---|---|
| `ready` | the color is stored | uses it and keeps it |
| `pending` | it is being computed, or starts now | asks again for those only, waiting longer each time (1, 2, 4 s) and at most 5 times |
| `unavailable` | a URL without size, a host the server does not allow, an invalid URL, or a download that failed less than 24 hours ago | stops asking; neutral background |

The limit of 5 retries covers a database that cannot store the color, where
the status stays `pending`.

Rules.

- The pending colors are computed after the response is sent, all of them:
  the per-response cap of the other routes does not apply.
- Unlike the routes that carry images, a failed read is an error here: the
  color is the data asked for. A failure while computing never changes the
  response already sent.
- The server downloads a URL it builds from the image (the `=w192-h192-p`
  size), never the one received, and only from `IMAGE_COLOR_ALLOWED_HOSTS`.
- Limit: 120 requests per user per fixed window of 1 hour. With Redis down it
  is not applied.
- The external search provider is never called. Every response carries
  `Cache-Control: no-store`.
