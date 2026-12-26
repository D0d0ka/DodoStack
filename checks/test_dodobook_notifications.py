"""Follower post pushes with isolated profiles/accounts and a mocked provider."""
import hashlib
import unittest
from unittest.mock import patch

from checks import test_dodoyap_notifications as yap_checks


class BookPostPushTests(unittest.TestCase):
    headers = yap_checks.YapPushTests.headers

    def setUp(self):
        yap_checks.YapPushTests.setUp(self)
        self.service = 'dodobook'
        self.origin = 'https://dodobook.example.test'
        self.yap_devices = dict(self.devices)
        self.devices = {name: yap_checks.browser_subscription('book-' + name) for name in self.users}
        for name, user in self.users.items():
            self.manager.save(user['id'], 'dodobook', self.origin, self.devices[name])
        with self.book.app.app_context():
            for name in ('alice', 'bob', 'invited'):
                self.book.db.session.add(self.book.Follow(
                    follower_id=self.profiles[name], followed_id=self.profiles['alice']))
            # Unlinked legacy profiles must never be treated as shared accounts.
            self.book.db.session.add(self.book.Follow(follower_id=900, followed_id=self.profiles['alice']))
            self.book.db.session.commit()

    def create_post(self, visibility='public'):
        self.user = self.users['alice']
        response = self.client.post('/api/posts/create', data={
            'title': 'Private post title', 'content': 'Private post body', 'visibility': visibility,
        }, headers=self.headers())
        self.assertEqual(response.status_code, 302)
        with self.book.app.app_context():
            return self.book.Post.query.order_by(self.book.Post.id.desc()).first().id

    def jobs(self):
        jobs = []
        while not self.manager.queue.empty():
            jobs.append(self.manager.queue.get_nowait())
        return jobs

    def check_post(self, name, post_id):
        self.user = self.users[name]
        device = hashlib.sha256(self.devices[name]['endpoint'].encode()).hexdigest()
        return self.client.get(f'/_push/check?device={device}&event=post&post_id={post_id}')

    def test_committed_public_post_maps_only_followers_and_opens_exact_post(self):
        notify = self.book.notifications.notify

        def after_commit(app, service, recipients, **message):
            with self.book.db.engine.connect() as connection:
                self.assertEqual(connection.execute(self.book.db.select(
                    self.book.Post.id).where(self.book.Post.id == message['data']['post_id'])).scalar(),
                    message['data']['post_id'])
            return notify(app, service, recipients, **message)

        with patch.object(self.book.notifications, 'notify', side_effect=after_commit) as enqueue:
            post_id = self.create_post()
        enqueue.assert_called_once()
        jobs = self.jobs()
        self.assertEqual({job[1] for job in jobs}, {self.users['bob']['id'], self.users['invited']['id']})
        for job in jobs:
            self.assertEqual(job[2], 'dodobook')
            self.assertNotIn('Private post title', str(job))
            self.assertNotIn('Private post body', str(job))
            self.manager.deliver(*job)
        self.assertEqual(self.sender.call_count, 2)
        self.assertEqual(self.sender.call_args.args[1]['url'], f'/posts/{post_id}')
        self.assertTrue(self.check_post('bob', post_id).json['allowed'])
        self.assertTrue(self.check_post('invited', post_id).json['allowed'])
        self.assertFalse(self.check_post('alice', post_id).json['allowed'])
        self.assertFalse(self.check_post('bob', 2**64).json['allowed'])
        self.assertFalse(self.check_post('bob', 'invalid').json['allowed'])
        self.user = self.users['alice']
        self.client.post('/api/posts/create', data={'title': 'Unrelated post', 'content': 'Other'}, headers=self.headers())
        self.user = self.users['bob']
        page = self.client.get(f'/posts/{post_id}?feed=profiles')
        self.assertEqual(page.status_code, 200)
        self.assertIn('Private post title', page.text)
        self.assertNotIn('Unrelated post', page.text)
        self.assertNotIn('Profiles you follow', page.text)
        self.service = 'dodoyap'
        self.assertEqual(self.client.get(f'/posts/{post_id}').status_code, 404)
        self.service = 'dodobook'
        self.user = None
        self.assertEqual(self.client.get(f'/posts/{post_id}').status_code, 303)

    def test_friends_posts_require_follow_and_accepted_friendship(self):
        post_id = self.create_post('friends')
        jobs = self.jobs()
        self.assertEqual([job[1] for job in jobs], [self.users['bob']['id']])
        self.assertTrue(self.check_post('bob', post_id).json['allowed'])
        self.assertFalse(self.check_post('invited', post_id).json['allowed'])
        self.assertEqual(self.client.get(f'/posts/{post_id}').status_code, 404)
        with self.book.app.app_context():
            friendship = self.book.Friendship.query.filter_by(
                requester_id=self.profiles['alice'], addressee_id=self.profiles['bob']).one()
            friendship.status = 'pending'
            self.book.db.session.commit()
        self.assertFalse(self.check_post('bob', post_id).json['allowed'])
        self.manager.deliver(*jobs[0])
        self.sender.assert_not_called()

    def test_unfollow_deletion_and_visibility_changes_revoke_queued_posts(self):
        post_id = self.create_post('followers')
        jobs = {job[1]: job for job in self.jobs()}
        self.assertTrue(self.check_post('bob', post_id).json['allowed'])
        self.client.delete(f'/api/follows/{self.profiles["alice"]}', headers=self.headers())
        self.assertFalse(self.check_post('bob', post_id).json['allowed'])
        self.assertEqual(self.client.get(f'/posts/{post_id}').status_code, 404)
        self.manager.deliver(*jobs[self.users['bob']['id']])
        self.sender.assert_not_called()
        with self.book.app.app_context():
            self.book.db.session.get(self.book.Post, post_id).visibility = 'friends'
            self.book.db.session.commit()
        self.assertFalse(self.check_post('invited', post_id).json['allowed'])
        self.manager.deliver(*jobs[self.users['invited']['id']])
        self.sender.assert_not_called()
        with self.book.app.app_context():
            self.book.db.session.delete(self.book.db.session.get(self.book.Post, post_id))
            self.book.db.session.commit()
        self.assertFalse(self.check_post('invited', post_id).json['allowed'])
        self.assertEqual(self.client.get(f'/posts/{post_id}').status_code, 404)

    def test_deleted_author_or_recipient_suppresses_delivery(self):
        post_id = self.create_post()
        jobs = {job[1]: job for job in self.jobs()}
        with self.book.app.app_context():
            self.book.soft_delete_user(self.book.db.session.get(self.book.User, self.profiles['bob']))
            self.book.db.session.commit()
        self.manager.deliver(*jobs[self.users['bob']['id']])
        self.sender.assert_not_called()
        with self.book.app.app_context():
            self.book.soft_delete_user(self.book.db.session.get(self.book.User, self.profiles['alice']))
            self.book.db.session.commit()
        self.assertFalse(self.check_post('invited', post_id).json['allowed'])
        self.manager.deliver(*jobs[self.users['invited']['id']])
        self.sender.assert_not_called()
        self.assertEqual(self.client.get(f'/posts/{post_id}').status_code, 404)

    def test_opt_out_and_failed_transaction_do_not_enqueue(self):
        for name in ('bob', 'invited'):
            self.manager.remove(self.users[name]['id'], 'dodobook', self.origin, self.devices[name]['endpoint'])
        self.create_post()
        self.assertTrue(self.manager.queue.empty())
        self.user = self.users['alice']
        headers = self.headers()
        with patch.object(self.book.db.session, 'commit', side_effect=self.book.SQLAlchemyError()):
            response = self.client.post('/api/posts/create', data={'title': 'Unsaved', 'content': 'Unsaved'}, headers=headers)
        self.assertEqual(response.status_code, 500)
        self.assertTrue(self.manager.queue.empty())
        self.sender.assert_not_called()

    def test_enqueue_failure_keeps_the_committed_post(self):
        self.user = self.users['alice']
        with patch.object(self.book, 'notify_followers', side_effect=RuntimeError()), self.assertLogs(self.book.app.logger, level='ERROR'):
            post_id = self.create_post()
        self.assertIn('Private post title', self.client.get(f'/posts/{post_id}').text)
        self.assertTrue(self.manager.queue.empty())

    def test_book_controls_manifest_and_subscription_isolation(self):
        self.assertIn('id="push-toggle"', self.client.get('/').text)
        self.assertIn('id="push-test"', self.client.get('/profile').text)
        self.assertIn('/static/book.webmanifest', self.client.get('/').text)
        with self.client.get('/static/book.webmanifest') as manifest:
            self.assertEqual(manifest.json['display'], 'standalone')
        self.user = self.users['bob']
        data = {'action': 'disable', 'endpoint': self.devices['bob']['endpoint']}
        self.assertEqual(self.client.post('/_push/subscription', json=data).status_code, 400)
        self.assertEqual(self.client.post('/_push/subscription', json=data, headers=self.headers()).status_code, 200)
        self.assertTrue(self.manager.enabled(self.user['id'], 'dodoyap', 'https://dodoyap.example.test', self.yap_devices['bob']['endpoint']))
        self.user = None
        self.assertEqual(self.client.get('/_push/check').status_code, 401)


if __name__ == '__main__':
    unittest.main()
