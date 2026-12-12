# SPDX-FileCopyrightText: 2026 The jellyfin-client-poc contributors
# SPDX-License-Identifier: MIT
"""Tests for the REST client, run against every stack and adapter."""

from __future__ import annotations

import base64
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from jellyfin_client import (
    JellyfinAuthError,
    JellyfinConnectionError,
    JellyfinForbiddenError,
    JellyfinNotFoundError,
)

from .conftest import (
    DOWNLOAD_CHUNK,
    DOWNLOAD_CHUNKS,
    ITEM,
    PUBLIC_INFO,
    TOKEN,
    USER_ID,
    FakeServer,
    Stack,
)


async def test_connect_to_address(fake_server: FakeServer, stack: Stack) -> None:
    url, info = await stack.connect(fake_server.url + "/")

    assert url == fake_server.url
    assert info == PUBLIC_INFO


async def test_connect_to_address_follows_redirect(fake_server: FakeServer, stack: Stack) -> None:
    url, _ = await stack.connect(fake_server.url + "/old")

    assert url == fake_server.url + "/jellyfin"


async def test_connect_to_address_unreachable(stack: Stack) -> None:
    with pytest.raises(JellyfinConnectionError):
        await stack.connect("127.0.0.1:1", request_timeout=2)


async def test_connect_to_address_not_jellyfin(fake_server: FakeServer, stack: Stack) -> None:
    with pytest.raises(JellyfinConnectionError):
        await stack.connect(fake_server.url + "/missing")


async def test_authenticate(fake_server: FakeServer, stack: Stack) -> None:
    client = stack.client(fake_server.url)

    await stack.call(client.authenticate, "alice", "pw")

    assert client.token == TOKEN
    assert client.user_id == USER_ID
    header = fake_server.requests[-1]["headers"]["Authorization"]
    # Quotes and commas in the device name are percent-encoded.
    assert header == (
        'MediaBrowser Client="Home Assistant", Device="Living room%2C %22TV%22", '
        'DeviceId="dev-1", Version="1.0"'
    )


async def test_authenticate_rejected(fake_server: FakeServer, stack: Stack) -> None:
    client = stack.client(fake_server.url)

    with pytest.raises(JellyfinAuthError):
        await stack.call(client.authenticate, "alice", "wrong")
    assert client.token is None


async def test_get_sessions_passes_unknown_values_through(
    fake_server: FakeServer, stack: Stack, client: Any
) -> None:
    sessions = await stack.call(client.get_sessions, active_within_seconds=960)

    assert sessions[0]["PlayState"]["PlayMethod"] == "SomethingNew"
    assert sessions[0]["FieldFromTheFuture"] == 1
    request = fake_server.requests[-1]
    assert request["query"] == {"activeWithinSeconds": "960"}
    assert f'Token="{TOKEN}"' in request["headers"]["Authorization"]


async def test_invalid_token(stack: Stack, client: Any) -> None:
    client.token = "expired"

    with pytest.raises(JellyfinAuthError):
        await stack.call(client.get_sessions)


async def test_forbidden_is_not_an_auth_error(stack: Stack, client: Any) -> None:
    # A valid token without admin rights must not look like an expired login.
    with pytest.raises(JellyfinForbiddenError):
        await stack.call(client.get_tasks)


async def test_not_found(stack: Stack, client: Any) -> None:
    with pytest.raises(JellyfinNotFoundError):
        await stack.call(client.get_item, "missing", user_id=USER_ID)


async def test_remote_commands(fake_server: FakeServer, stack: Stack, client: Any) -> None:
    await stack.call(client.remote.seek, "session-1", 50)
    await stack.call(client.remote.play_media, "session-1", ["a", "b"])
    await stack.call(client.remote.set_volume, "session-1", 40)
    await stack.call(client.remote.mute, "session-1")

    seek, play, volume, mute = fake_server.requests
    assert (seek["path"], seek["query"]) == (
        "/Sessions/session-1/Playing/Seek",
        {"seekPositionTicks": "50"},
    )
    assert (play["path"], play["query"]) == (
        "/Sessions/session-1/Playing",
        {"playCommand": "PlayNow", "itemIds": "a,b"},
    )
    assert volume["json"] == {"Name": "SetVolume", "Arguments": {"Volume": "40"}}
    assert mute["json"] == {"Name": "Mute"}


async def test_item_update_keeps_the_other_fields(
    fake_server: FakeServer, stack: Stack, client: Any
) -> None:
    # POST /Items/{id} clears every field missing from the body, so the helper
    # sends the whole item with the change applied.
    sent = await stack.call(client.items.update, "item-1", {"Genres": ["Drama", "Test"]})

    read, write = fake_server.requests
    assert (read["method"], read["path"], read["query"]) == (
        "GET",
        "/Items/item-1",
        {"userId": USER_ID},
    )
    assert (write["method"], write["path"]) == ("POST", "/Items/item-1")
    assert write["json"] == {**ITEM, "Genres": ["Drama", "Test"]}
    assert sent == write["json"]


async def test_item_update_with_explicit_user(fake_server: FakeServer, stack: Stack) -> None:
    # With an API key the client has no user of its own.
    client = stack.client(fake_server.url, token=TOKEN)

    await stack.call(client.items.update, "item-1", {"Name": "New"}, user_id="other-user")

    read, write = fake_server.requests
    assert read["query"] == {"userId": "other-user"}
    assert write["json"] == {**ITEM, "Name": "New"}


async def test_item_update_of_a_missing_item_writes_nothing(
    fake_server: FakeServer, stack: Stack, client: Any
) -> None:
    with pytest.raises(JellyfinNotFoundError):
        await stack.call(client.items.update, "missing", {"Name": "New"})

    assert [r["method"] for r in fake_server.requests] == ["GET"]


async def test_path_parameters_are_quoted(
    fake_server: FakeServer, stack: Stack, client: Any
) -> None:
    await stack.call(client.remote.pause, "a/b")

    assert fake_server.requests[-1]["raw_path"] == "/Sessions/a%2Fb/Playing/Pause"


@pytest.mark.parametrize(
    ("method", "kwargs", "path", "query"),
    [
        pytest.param(
            "image_url",
            {"max_width": 300},
            "/Items/item-1/Images/Primary",
            {"maxWidth": ["300"], "ApiKey": [TOKEN]},
            id="image",
        ),
        pytest.param(
            "audio_url",
            {},
            "/Audio/item-1/universal",
            {
                "userId": [USER_ID],
                "deviceId": ["dev-1"],
                "maxStreamingBitrate": ["140000000"],
                "ApiKey": [TOKEN],
            },
            id="audio",
        ),
        pytest.param(
            "video_url",
            {},
            "/Videos/item-1/stream",
            {"static": ["true"], "deviceId": ["dev-1"], "ApiKey": [TOKEN]},
            id="video",
        ),
    ],
)
def test_url_builders(
    client: Any,
    method: str,
    kwargs: dict[str, int],
    path: str,
    query: dict[str, list[str]],
) -> None:
    url = urlsplit(getattr(client, method)("item-1", **kwargs))

    assert url.path == path
    assert parse_qs(url.query) == query


def test_generated_url_builder(client: Any) -> None:
    url = urlsplit(client.get_trickplay_tile_image_url("item-1", 320, 5, media_source_id="ms"))

    assert url.path == "/Videos/item-1/Trickplay/320/5.jpg"
    assert parse_qs(url.query) == {"mediaSourceId": ["ms"], "ApiKey": [TOKEN]}


def test_generated_url_builder_without_token(client: Any) -> None:
    url = client.get_item_image_url("item-1", "Backdrop", include_token=False)

    assert url.endswith("/Items/item-1/Images/Backdrop")


async def test_image_upload_is_base64(fake_server: FakeServer, stack: Stack, client: Any) -> None:
    image = b"\x89PNG\r\n\x1a\nfake image"

    await stack.call(
        client.set_item_image, "item-1", "Primary", body=image, content_type="image/png"
    )

    request = fake_server.requests[-1]
    assert request["path"] == "/Items/item-1/Images/Primary"
    assert request["content_type"] == "image/png"
    # The server decodes image uploads as base64, although the spec says binary.
    assert base64.b64decode(request["raw"]) == image


async def test_text_upload_is_raw(fake_server: FakeServer, stack: Stack, client: Any) -> None:
    result = await stack.call(
        client.upload_lyrics, "item-1", file_name="song.lrc", body="[00:01.00] Hello"
    )

    request = fake_server.requests[-1]
    assert request["query"] == {"fileName": "song.lrc"}
    assert request["content_type"] == "text/plain"
    assert request["raw"] == b"[00:01.00] Hello"
    assert result == {"Lyrics": [{"Text": "[00:01.00] Hello"}]}


async def test_stream_download(fake_server: FakeServer, stack: Stack, client: Any) -> None:
    url = client.get_download_url("item-1", include_token=False)

    data = await stack.read_stream(client, url)

    assert data == DOWNLOAD_CHUNK * DOWNLOAD_CHUNKS
    request = fake_server.requests[-1]
    # Authenticated by header, so the token never appears in the URL.
    assert "ApiKey" not in request["query"]
    assert f'Token="{TOKEN}"' in request["headers"]["Authorization"]


async def test_stream_stop_early(stack: Stack, client: Any) -> None:
    url = client.get_download_url("item-1", include_token=False)

    data = await stack.read_stream(client, url, limit=10_000)

    assert 10_000 <= len(data) < len(DOWNLOAD_CHUNK) * DOWNLOAD_CHUNKS
    assert data == (DOWNLOAD_CHUNK * DOWNLOAD_CHUNKS)[: len(data)]


async def test_stream_errors(stack: Stack, client: Any) -> None:
    with pytest.raises(JellyfinNotFoundError):
        await stack.read_stream(client, client.get_download_url("x", include_token=False) + "/x")

    client.token = "expired"
    with pytest.raises(JellyfinAuthError):
        await stack.read_stream(client, client.get_download_url("item-1", include_token=False))


async def test_fetch_bytes(stack: Stack, client: Any) -> None:
    data = await stack.call(
        client.fetch_bytes, client.get_download_url("item-1", include_token=False)
    )

    assert data == DOWNLOAD_CHUNK * DOWNLOAD_CHUNKS


async def test_download_rejects_foreign_host(stack: Stack, client: Any) -> None:
    # The Authorization header must never be sent to another server.
    with pytest.raises(ValueError):
        await stack.call(client.fetch_bytes, "http://evil.example/Items/1/Download")


async def test_connection_error_hides_token(stack: Stack, client: Any) -> None:
    client.url = "http://127.0.0.1:1"
    url = client.get_download_url("item-1")
    assert TOKEN in url

    with pytest.raises(JellyfinConnectionError) as err:
        await stack.call(client.fetch_bytes, url)
    assert TOKEN not in str(err.value)


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        pytest.param("unpause", "/Sessions/s/Playing/Unpause", None, id="unpause"),
        pytest.param("stop", "/Sessions/s/Playing/Stop", None, id="stop"),
        pytest.param("play_pause", "/Sessions/s/Playing/PlayPause", None, id="play_pause"),
        pytest.param("unmute", "/Sessions/s/Command", {"Name": "Unmute"}, id="unmute"),
    ],
)
async def test_remote_namespace(
    fake_server: FakeServer,
    stack: Stack,
    client: Any,
    method: str,
    path: str,
    body: dict[str, str] | None,
) -> None:
    await stack.call(getattr(client.remote, method), "s")

    request = fake_server.requests[-1]
    assert (request["path"], request["json"]) == (path, body)
