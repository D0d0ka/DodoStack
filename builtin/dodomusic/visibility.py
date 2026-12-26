"""Track access and followed-channel matching shared by feed and Web Push."""

VISIBLE = """(t.visibility='public' OR ? IN (
    SELECT t.owner_id UNION ALL SELECT f.account_id FROM channel_follows f
    JOIN channels fc ON fc.id=f.channel_id
    WHERE fc.owner_id=t.owner_id AND t.followers_only=1))"""

FOLLOWED_CHANNEL = """(follow.channel_id=t.channel_id OR EXISTS (
    SELECT 1 FROM track_artists a WHERE a.track_id=t.id AND a.channel_id=follow.channel_id)
    OR (t.followers_only=1 AND EXISTS (SELECT 1 FROM channels fc
        WHERE fc.id=follow.channel_id AND fc.owner_id=t.owner_id)))"""

FOLLOWED = ('EXISTS (SELECT 1 FROM channel_follows follow WHERE follow.account_id=? AND '
            + FOLLOWED_CHANNEL + ')')
