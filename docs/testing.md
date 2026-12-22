# Testing

Conventions for tests in this repo.

## Commands

    pip install -r requirements-dev.txt
                        once, in the venv: pytest and ruff are not in
                        requirements.txt
    pytest              run the mock tests (integration tests are
                        deselected)
    pytest -m integration   run the integration tests (needs the local
                            Supabase stack, see "Integration tests")
    pytest -v           verbose
    pytest --cov        with coverage report

## File location

Tests live in `test/` at the project root, mirroring the source
structure:

    routes/genres.py       -> test/routes/test_genres.py
    services/genre_repo.py -> test/services/test_genre_repo.py
    core/exceptions.py     -> test/core/test_exceptions.py

Integration tests live in `test/integration/`, one file per domain, named
`test_<domain>_integration.py`. The suffix is not decoration: `test/` has an
`__init__.py` but its subdirectories do not, so pytest names each module by
its basename and `test/integration/test_likes.py` would collide with
`test/routes/test_likes.py`.

The collector under `ingest/device/` has its mirror in `test/ingest/device/`
(no `__init__.py`, like `test/scripts/`). Its tests use no network: a fake
provider, a fake HTTP session and a guard that fails any real `requests` call.

Cross-cutting tests that do not map to a single module live at the
root of `test/`, for example `test/test_contract.py`.

## Naming

Test names describe the behavior being verified, not a category:

    def test_success_response_omits_reason():
    def test_unknown_route_returns_contract_shape():
    def test_unhandled_exception_does_not_leak_details():

The name should be enough to know what broke when it fails.

## Coverage per endpoint

Every ported endpoint ships with at least three tests:

1. Success with data.
2. Expected empty state:
   - Paginated list endpoints: 200 with ok:true, `items: []`,
     `has_more: false`, `next_cursor: null` and `total: 0`.
   - Everything else: 200 with ok:false and the right reason.
3. Parent resource not found: 404.

Add a fourth for upstream failure (502) wherever the endpoint calls
an external service.

On top of the mocked ones, every route that touches the database has at
least one integration test.

Paginated endpoints ship four more: a first page with `has_more: true`
and `total` present, a second page fetched with the returned cursor
where `total` is null, the last page, and an invalid cursor returning
422 `invalid_cursor` without touching the database.

## File header

Each test file MUST start with this header:

    # test/routes/test_genres.py
    #
    # Tests for the genres endpoints.
    #
    # Tested:
    # - GET /genres/{slug}/playlists returns playlists for a valid genre
    # - Returns an empty first page when the genre has no playlists
    # - Returns 404 when the slug does not exist
    #
    # What is covered:
    # - Happy path, expected empty state, missing parent resource
    #
    # Run with: pytest test/routes/test_genres.py -v
    #
    # SEE: routes/genres.py, services/genre_repo.py

This replaces the single-line `# INFO:` rule for test files. The
single-line rule still applies to non-test code.

## Mocking external services

The default tests (`test/routes/`, `test/core/`) mock all HTTP, database
and external-provider calls. They never hit a real service, not even a
sandbox. The tests in `test/integration/` are the one exception: they hit
only the local Supabase stack, never a remote service.

Use `unittest.mock` for internal boundaries and `respx` or
`responses` for HTTP. Configure mocks so an unhandled request fails
instead of passing through, otherwise a test can silently reach a
real endpoint.

Supabase is mocked by overriding a dependency with a `MagicMock` that
models the postgrest call chain, as in `test/routes/test_likes.py`. Which
dependency depends on the domain: the six user-data domains (likes,
library, playlists, activity, bug reports, profile) and `core/auth.py`
query as the caller, so they override `get_user_db`; genres and public
query the catalog, so they override `get_db`, and so does errors, because
`error_logs` is only reachable by the service-role; recommendations too,
because `user_recommendations` has no privileges for `authenticated`
(migration 047), and its tests use a fake of the postgrest chain and of the
four functions of that migration (`FakeRecommendationsDb` in
`test/routes/test_recommendations.py`); onboarding overrides `get_db` (the
curated table and the mark of the profile, which `authenticated` cannot
update, migration 050) and `get_user_db` (the library and the profile lookup)
with separate fakes, to tell which client runs each query, plus the provider
(`FakeDb` in `test/routes/test_onboarding.py`). The tests of `test/scripts/`
inject a fake provider and a fake database into the script's `main()`: the
script never touches the network or Supabase in a test. `POST
/playlists/{id}/tracks` and `.../tracks/bulk` are the exception: the
catalog upsert inside them runs on `get_db` (service-role) while the
rest of the request runs on `get_user_db`. `test/routes/test_playlists.py`'s
`_use_db` helper points both overrides at the same mock, so the tests
written before that split still assert against one mock as before;
`test_add_track_writes_the_catalog_with_the_service_role_client` and
`test_bulk_add_writes_the_catalog_with_the_service_role_client` are the
two tests that override `get_user_db` and `get_db` with separate mocks,
to prove the upsert reaches `get_db` and nothing else does. When the
chain changes, the fake changes with it: a `MagicMock` accepts any call,
so an assertion on the exact arguments is the only thing that actually
pins behaviour.

The mock tests get the image color table from `test/conftest.py`: an autouse
fixture overrides `get_image_color_db` (the read of the stored colors) and
`get_image_color_jobs_db` (the claims and writes) with one `FakeImageColorDb`,
fails a test that builds the real client of the jobs, and replaces
the image download with a stub that fails the test if it is called without
the test allowing it (`allow_image_downloads`). The same file has an autouse
fixture, `_image_color_allowed_hosts`, that sets
`settings.image_color_allowed_hosts` to a placeholder test host; the session
fixture in `test/integration/conftest.py` does the same, so neither depends on
what the local `.env` holds. Every endpoint that returns
an image has three tests built on the `color_checks` fixture: it carries the
stored color, it reads no colors when there is nothing to read, and a failed
read of the colors keeps the same body with `color: null`.

The routes that hide unplayable tracks (search, up next, related and AI
resolve) get their lookup from `test/conftest.py` too: an autouse fixture
overrides `get_unplayable_db` with a `FakeUnplayableDb`, empty by default, so
no mock test reaches a real database for it. A test asks for the
`unplayable_db` fixture to block ids (`blocked`), to make the read fail
(`error`, and `error_on_call` to fail only the Nth query of a batched
lookup) or to see the ids of each query (`calls`). The fake raises an
`AssertionError` for any other table or method. A wiring test
(`test/test_unplayable_wiring.py`) pins which routes depend on it.

The tests of the external provider session share their fakes (an adapter
that stands in for the network and a clock moved by hand) in `test/fake_provider_http.py`. It is a plain
helper module, imported as `from test.fake_provider_http import ...`, and not
a `conftest.py`: conftest is for fixtures pytest injects by name, and these
are classes and functions each test builds on purpose, with arguments. Being
a module, the import in the test file shows where each fake comes from, and
only the files that need it load it. It has no tests of its own.

## Integration tests

They run the real app (`TestClient`, no dependency overrides) against a
local Supabase stack built only from `db/migrations`. They prove what a mock
cannot: that the queries, embeds and RPCs match the schema the migrations
build, and that RLS lets the caller do what the route does.

An integration test is needed for every route that reads or writes the
database (at least one each), and every change to a query, to an RPC call or
a new migration ships with its own. A mocked test is enough for pure logic,
error branches and upstream failure or timeout, which the integration cannot
provoke.

They are deselected by default (`addopts` carries `-m 'not integration'`),
so `pytest` needs no Docker. To run them locally, ideally in a separate
terminal because the `eval` leaves the variables exported:

    supabase --workdir db/local start
    bash db/local/apply_migrations.sh
    eval "$(supabase --workdir db/local status -o env \
      --override-name api.url=SUPABASE_URL \
      --override-name auth.anon_key=SUPABASE_ANON_KEY \
      --override-name auth.service_role_key=SUPABASE_SERVICE_ROLE_KEY \
      --override-name auth.jwt_secret=SUPABASE_JWT_SECRET \
      | grep '^SUPABASE_' | sed 's/^/export /')"
    pytest -m integration
    supabase --workdir db/local stop --no-backup

The `SUPABASE_*` variables come from the process environment, which wins
over `.env`. `test/integration/conftest.py` aborts the whole session if
`SUPABASE_URL` does not point at `127.0.0.1` or `localhost`, so a production
`.env` can never be hit by mistake. If you export the variables and then run
`uvicorn` in the same terminal, the app points at the local stack too.

Image downloads are stubbed in `test/integration/conftest.py`: the stub of
`services.image_color_service._fetch_image` always raises, so no integration
test goes out to the image CDN, every image on an allowed host is recorded
as a failed attempt in `public.image_colors` and its `color` is `null`,
deterministically. The tests of image colors, AI and images swap in a stub
that returns an image, to prove a route computes the color and stores it.
The computation is an `async` background task that waits for its jobs in the
downloads pool, so a `TestClient` call returns only after the color is
written and the next read already sees it. The exception is the jobs
`POST /ai/resolve-tracks` starts during its searches: nothing waits for them,
so a test drains the pool (`shutdown(wait=True)` and `_pool.cache_clear()`)
before reading rows. The autouse harness of the mock tests does that at the
end of each test, before it removes the download stub.

Isolation is by data: a new user per test and unique ids, with no teardown.
In CI the database is new on every run; locally, to start from zero run
`stop --no-backup` and then `start` and the script again.

Docker Desktop's VM clock can lag the host by minutes. A test that needs a
`since` takes it from a timestamp the API returned (the database's) or uses a
fixed far date, never `datetime.now()` of the host.

## TDD workflow

Red, green, refactor:

1. Write the test. It fails.
2. Write the minimum code to make it pass.
3. Refactor with the tests green.

Tests and implementation ship in the same branch and the same PR.
An endpoint without tests is not done.

## SEE

- pytest docs: https://docs.pytest.org/
- FastAPI testing: https://fastapi.tiangolo.com/tutorial/testing/