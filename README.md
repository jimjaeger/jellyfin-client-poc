# jellyfin-client-poc

Proof of concept for the hybrid client discussed in
[jellyfin-apiclient-python#101](https://github.com/jellyfin/jellyfin-apiclient-python/issues/101):
models and endpoint methods are generated from the Jellyfin OpenAPI spec; transport,
authentication, discovery and the WebSocket are written by hand. There is a sync and an
async stack, and the HTTP library is a pluggable adapter.

```python
# asyncio, e.g. Home Assistant
from jellyfin_client import AsyncJellyfinClient, ClientInfo, async_connect_to_address
from jellyfin_client.adapters.aiohttp import AiohttpTransport

transport = AiohttpTransport(session)
url, info = await async_connect_to_address(transport, "jellyfin.local:8096")
client = AsyncJellyfinClient(transport, url, ClientInfo("App", "1.0", "Device", "device-id"))
await client.authenticate("user", "password")
sessions = await client.get_sessions()

await client.remote.pause(session_id)

# change some metadata fields, keep the others
await client.items.update(item_id, {"Genres": ["Drama", "Heist"]})

# uploads and downloads
await client.set_item_image(item_id, "Primary", body=png_bytes, content_type="image/png")
async with client.stream(client.get_download_url(item_id, include_token=False)) as response:
    async for chunk in response.iter_bytes(65536):
        ...

# threads, e.g. jellyfin-mpv-shim (HTTP/2 with the http2 extra)
from jellyfin_client import JellyfinClient, connect_to_address
from jellyfin_client.adapters.httpx import HttpxTransport

transport = HttpxTransport(httpx.Client(http2=True))
url, info = connect_to_address(transport, "https://jellyfin.example")
client = JellyfinClient(transport, url, ClientInfo("App", "1.0", "Device", "device-id"))

# download to a file, sync stack
with client.stream(client.get_download_url(item_id, include_token=False)) as response:
    with open("movie.mkv", "wb") as file:
        for chunk in response.iter_bytes(65536):
            file.write(chunk)
```

## Layout

All paths are below `src/jellyfin_client/`, except `spec/` and `tools/`.

| Path | Written | Content |
|---|---|---|
| `spec/jellyfin-openapi.json` | — | Stable spec 12.4.0 from repo.jellyfin.org |
| `tools/generate.py` | by hand | Generates models and async endpoints, then derives the sync stack with [unasync](https://github.com/python-trio/unasync) |
| `generated/models.py` | generated | 357 TypedDicts and `Literal` enum aliases, including the WebSocket messages |
| `generated/_async/endpoints.py` | generated | 311 async endpoint methods covering every tag, including uploads and deprecated operations |
| `generated/_sync/endpoints.py` | unasync | Same methods, sync |
| `generated/urls.py` | generated | 35 URL builders for endpoints returning images, streams or files (shared by both stacks) |
| `transport.py` | by hand | `Request`/`Response` and the `AsyncTransport`/`SyncTransport` protocols that adapters implement |
| `_base.py` | by hand | Shared logic without I/O: auth header, URL builders, response decoding |
| `_async/client.py`, `_async/remote.py`, `_async/items.py`, `_async/websocket.py` | by hand | Client, address probing, remote control, item updates, WebSocket (KeepAlive, reconnect with backoff and jitter, resync callback) |
| `_sync/` | unasync | Sync client and WebSocket generated from `_async/` |
| `adapters/aiohttp.py` | by hand | Async adapter on a caller-owned `aiohttp.ClientSession` |
| `adapters/httpx.py` | by hand | Sync and async adapters on httpx, WebSocket via `websockets` |

The core has no dependencies; each adapter needs its extra (`aiohttp`, `httpx`, `http2`).
Regenerate with `python tools/generate.py`.

## Design decisions

- **TypedDict instead of validated models.** The client returns the JSON unchanged, so new
  fields and enum values from newer servers pass through instead of raising.
- **Every tag is generated.** All of them cost about 3 ms more import time than a subset;
  the models dominate. GET endpoints returning images, streams or files become URL
  builders (`get_trickplay_tile_image_url(...)`, `get_item_image_url(...)`) with every
  query parameter from the spec. HEAD variants are skipped, and the generator lists them.
  Operations the spec marks deprecated are generated too and say so in their docstring:
  the server still answers them, and some have no replacement yet (`get_artists`,
  `get_album_artists`).
- **Uploads are generated too.** Image uploads are sent base64-encoded: the spec declares
  them binary, but the server decodes them as base64 (`GetFromBase64Stream` in
  `ImageController`). Lyrics and client logs are sent as raw text.
- **Streaming downloads.** `client.stream(url)` yields the body in chunks and closes the
  connection when the block exits; `client.fetch_bytes(url)` is for small files. Both send
  the token in the header and refuse URLs of other hosts. Writing to a file is left to
  the caller, so the async stack never blocks the event loop on disk I/O.
- **Flat generated methods, namespaced helpers.** The generated endpoint methods sit
  directly on the client; hand-written helpers get a namespace, starting with
  `client.remote` (pause, seek, volume, mute, …) and `client.items`.
- **Item updates keep the fields left out.** `POST /Items/{itemId}` sets most metadata
  fields to what the body holds, so a body with only `Genres` clears the name, overview,
  ratings and dates (`ItemUpdateController.UpdateItem`). `client.items.update()` reads the
  item, applies the changes and sends all of it back, as Jellyfin Web does; the generated
  `update_item()` says so in its docstring.
- **401 and 403 are different errors.** `JellyfinAuthError` means the login is no longer
  valid; `JellyfinForbiddenError` means the user lacks permission (e.g. an admin-only
  request). Callers like Home Assistant must not start a reauth on the latter.
- **Only the async code is written by hand.** The WebSocket runs a single receive loop:
  KeepAlive is driven by the receive timeout, without a helper task. So unasync can turn
  it into the sync version unchanged. `stop()` works from any task or thread.
- **WebSocket subscriptions survive reconnects.** `subscribe("ScheduledTasksInfo", "0,1000")`
  sends `ScheduledTasksInfoStart` now and again after every reconnect, before
  `on_connect`; `unsubscribe()` sends the Stop message and forgets it. Sessions are
  subscribed by default. `send()` is for one-off messages and raises
  `JellyfinConnectionError` without a connection instead of queueing.
- **Server discovery without a transport.** `discover_servers()` and
  `async_discover_servers()` send the UDP query on port 7359 with the standard library
  and return one reply per server id. Replies are not authenticated, so show the
  addresses for the user to pick; network errors are logged and give an empty list.
- **The caller owns the HTTP session or client**, so Home Assistant can pass its shared
  aiohttp session.
- **Header-based auth.** `Authorization: MediaBrowser …` for requests and the WebSocket;
  the `ApiKey` query parameter only on URLs handed to other players (`api_key` is off by
  default from Jellyfin 12).
- **The WebSocket is a hint channel.** `on_connect` runs after every reconnect so callers
  load or resync state over REST; a rejected token stops the loop instead of retrying.
- **No tokens in logs.** `websockets` logs request headers at debug level; the httpx
  adapter gives it a logger that masks the token.
- **No imports inside the event loop.** httpcore loads anyio's asyncio backend on the
  first request; the httpx adapter imports it up front, as Home Assistant's bootstrap does.

## Checked against a real server (Jellyfin 12.3.0)

- All three combinations (aiohttp async, httpx async, httpx sync) work: address probing,
  login, item queries and not-found mapping. The WebSocket held for 70 s, past the 60 s
  server timeout, and `stop()` returned within 0.25 s.
- REST responses fetched (system info, users, sessions, media folders, items with extra
  fields, item details, latest, resume, search hints) match the 12.4 spec: no unexpected
  nulls, unknown fields or enum values.
- The device name `Wohnzimmer, "TV" & Küche` is stored correctly whether percent-encoded or
  raw. Encoding stays, as it matches the TypeScript SDK.
- Login with username and password, `/Users/Me`, a wrong password (`JellyfinAuthError`)
  and logout (the token is invalid afterwards) all work.
- `ApiKey` works on URLs; `api_key` is rejected with 401.
- Unknown items give `JellyfinNotFoundError` when `userId` is passed; with an API key and
  no `userId` the server answers 400 instead.
- Remote control of a playing Jellyfin Web session works: pause, unpause, seek, volume,
  mute and unmute.
- Image upload: `post_user_image` with a PNG is accepted, `fetch_bytes` on the user image
  URL returns the identical bytes (confirming the base64 encoding), and
  `delete_user_image` removes it again.
- Streaming: reading the first MiB of a movie and leaving the block stops the download
  (aiohttp async and httpx sync); aiohttp holds no connection afterwards.
- `SessionsStart` does not push the current sessions; the server sends `Sessions` only on
  changes, so the initial state has to come from REST.
- The feeds only report changes: subscribing alone brings no message. With a second
  device logging in and out as the change, `Sessions` (as a user) and `ActivityLogEntry`
  (with an admin API key) arrive while subscribed, stop after `unsubscribe()`, and arrive
  again after a dropped connection without subscribing again.
- Discovery sent to the server's address returns its `Id`, `Name` and `Address`, sync
  and async. A broadcast from a container behind NAT reaches no server; that is the
  network, not the query.

### In the shape of jellyfin-mpv-shim

`tools/shim_probe.py` runs the sync stack the way jellyfin-mpv-shim uses its client: the
WebSocket in its own thread, REST on other threads over one shared `httpx.Client`, and a
second client sending the commands Jellyfin Web would send. All 19 checks pass as a user:

- The device registers with `post_full_capabilities` and shows up as remote-controllable.
- `Play`, `Playstate` (pause, seek, unpause) and `GeneralCommand` (`SetVolume`) arrive over
  the WebSocket; `PlaybackInfo`, the first MiB of the stream and start, progress and stop
  reports work, and the controller sees `NowPlayingItem` appear and clear.
- 80 concurrent REST calls from four threads share the client while the WebSocket thread
  is receiving.
- After the connection is dropped, the WebSocket reconnects within a second, posts the
  capabilities again from `on_connect`, and commands reach it again.
- `stop()` from the main thread ends the WebSocket thread at once.

- SyncPlay: creating a group brings `SyncPlayGroupUpdate` `GroupJoined`, ping works, and
  leaving brings `GroupLeft`.

With an API key the session has no user: `PlaybackInfo` then needs an explicit `userId`
(HTTP 400 without), and SyncPlay is skipped. The server was plain http, so httpx used
HTTP/1.1; HTTP/2 needs TLS.

## Checks

```sh
python -m pytest   # every test runs against all three stack/adapter combinations
mypy
ruff check .
```

CI runs these on Linux (Python 3.12 to 3.14, and the lowest declared dependency
versions), Windows and macOS, checks that the generated code matches the spec and builds
the wheel.

## Spec updates

Every Monday the `Spec update` workflow downloads the current stable spec from
repo.jellyfin.org. If it changed, it regenerates the code and opens a pull request on the
`spec-update` branch with oasdiff's breaking changes and changelog, and starts CI on it.
The breaking changes decide the next version; the README counts are updated by hand.

## Releases

The version comes from the git tag (hatch-vcs). Pushing a tag `v0.0.2` runs all of CI,
then publishes 0.0.2 to TestPyPI and creates the GitHub release. Starting the Release
workflow by hand publishes a dev version such as `0.0.3.dev1` instead, to try the upload.

TestPyPI needs a trusted publisher for this repository with workflow `release.yml` and
environment `testpypi`.

## License

MIT, see [LICENSE](LICENSE), including the generated code. The exception is
`spec/jellyfin-openapi.json`: it comes unchanged from repo.jellyfin.org, states no license
of its own and is marked GPL-2.0-only, the license of the Jellyfin server it describes. It
is not part of the wheel or the sdist. Every Python file, generated or not, starts with
SPDX license lines; [REUSE.toml](REUSE.toml) covers the files that cannot, and CI checks
both with `reuse lint`.
