# SPDX-FileCopyrightText: 2026 The jellyfin-client-poc contributors
# SPDX-License-Identifier: MIT
"""Item metadata helpers, available as ``client.items``."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..generated import models

if TYPE_CHECKING:
    from .client import AsyncJellyfinClient


class AsyncItemEditor:
    """Change item metadata without losing the fields left out."""

    def __init__(self, client: AsyncJellyfinClient) -> None:
        self._client = client

    async def update(
        self,
        item_id: str,
        changes: models.BaseItemDto,
        *,
        user_id: str | None = None,
    ) -> models.BaseItemDto:
        """Change some fields of an item and keep all others.

        ``POST /Items/{itemId}`` does not merge: the server sets the name,
        overview, ratings, dates and most other fields to what the body holds,
        so a field missing from the body is cleared. This reads the item,
        applies ``changes`` and sends the whole item back, as Jellyfin Web does.

        ``changes`` replaces whole fields: to add a genre, pass the item's
        genres plus the new one. ``user_id`` defaults to the logged-in user;
        with an API key, pass it. An edit made by someone else between the read
        and the write is overwritten.

        Returns the item as sent.
        """
        item = await self._client.get_item(item_id, user_id=user_id or self._client.user_id)
        updated: models.BaseItemDto = {**item, **changes}
        await self._client.update_item(item_id, body=updated)
        return updated
