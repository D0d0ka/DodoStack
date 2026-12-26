"""Generic, opt-in updates for current followers of newly published tracks."""
import logging
from contextlib import closing

from dodo import notifications

from .visibility import FOLLOWED, FOLLOWED_CHANNEL, VISIBLE

log = logging.getLogger(__name__)


def install(app, store):
    def allowed(account_id, data):
        try:
            track_id = int(data.get('track_id', 0))
        except (TypeError, ValueError, OverflowError):
            return False
        if not 0 < track_id < 2**63:
            return False
        with store.transaction() as db:
            return db.execute('SELECT 1 FROM tracks t WHERE t.id=? AND t.owner_id!=? AND '
                + VISIBLE + ' AND ' + FOLLOWED + ''' AND NOT EXISTS (
                    SELECT 1 FROM listening l WHERE l.account_id=? AND l.track_id=t.id)''',
                (track_id, account_id, account_id, account_id, account_id)).fetchone() is not None

    notifications.install(app, services={'dodomusic'}, authorize=allowed)

    def notify_new_track(track_id):
        # Called only after committing a new upload or a completed import. A push
        # failure must never turn committed media into a failed/rolled-back import.
        def recipients():
            with store.transaction() as db:
                rows = db.execute('SELECT DISTINCT follow.account_id FROM tracks t '
                    'JOIN channel_follows follow ON ' + FOLLOWED_CHANNEL +
                    ' WHERE t.id=? AND t.owner_id!=follow.account_id AND '
                    + VISIBLE.replace('?', 'follow.account_id'), (track_id,))
                yield from (row[0] for row in rows)

        try:
            with closing(recipients()) as account_ids:
                notifications.notify(app, 'dodomusic', account_ids,
                    title='Dodo Music', body='A channel you follow has new music.',
                    url=f'/track/{track_id}', data={'track_id': track_id})
        except Exception:
            log.warning('Could not enqueue music notification')

    return notify_new_track
