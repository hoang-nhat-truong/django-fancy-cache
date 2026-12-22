import time
import unittest

import mock
from django.core.cache import cache
from django.test.client import RequestFactory
from nose.tools import eq_, ok_

from fancy_cache.constants import REMEMBERED_URLS_KEY
from fancy_cache.memory import delete_keys_cas
from fancy_cache.middleware import FancyUpdateCacheMiddleware


class FakeMemcachedClient:
    """
    Memcached client where the first `lost_races` check-and-set calls fail,
    as they do when another process changed the key in between.
    """

    def __init__(self, lost_races):
        self.lost_races = lost_races
        self.cas_calls = 0
        self.store = {REMEMBERED_URLS_KEY: {}}

    def get(self, key, default=None):
        return self.store.get(key, default)

    def set(self, key, value, timeout):
        self.store[key] = value

    def gets(self, key):
        return dict(self.store[key]), "token"

    def cas(self, key, value, token, timeout):
        self.cas_calls += 1
        if self.cas_calls <= self.lost_races:
            return False
        self.store[key] = value
        return True


class UnreachableMemcachedClient:
    """
    What pymemcache's HashClient returns with `ignore_exc=True` while
    memcached is down.
    """

    def get(self, key, default=None):
        return default

    def set(self, key, value, timeout):
        return False

    def gets(self, key):
        return None

    def cas(self, key, value, token, timeout):
        return False


@mock.patch("fancy_cache.middleware.USE_MEMCACHED_CAS", True)
class TestRememberUrlCas(unittest.TestCase):
    def remember(self, client):
        middleware = FancyUpdateCacheMiddleware(lambda request: None)
        request = RequestFactory().get("/anything")
        with mock.patch.object(cache, "_cache", client), mock.patch(
            "fancy_cache.middleware.time.sleep"
        ) as sleep:
            middleware.remember_url(request, "cache-key", 60)
        return sleep

    def test_first_try_wins_without_waiting(self):
        client = FakeMemcachedClient(lost_races=0)
        sleep = self.remember(client)
        eq_(client.cas_calls, 1)
        eq_(sleep.call_count, 0)
        ok_("/anything" in client.store[REMEMBERED_URLS_KEY])

    def test_waits_between_lost_races(self):
        client = FakeMemcachedClient(lost_races=2)
        sleep = self.remember(client)
        eq_(client.cas_calls, 3)
        eq_(sleep.call_count, 2)
        ok_("/anything" in client.store[REMEMBERED_URLS_KEY])

    def test_gives_up_after_max_tries_and_still_remembers_url(self):
        client = FakeMemcachedClient(lost_races=1000)
        sleep = self.remember(client)
        eq_(client.cas_calls, 10)
        eq_(sleep.call_count, 9)
        ok_(all(call[0][0] <= 0.5 for call in sleep.call_args_list))
        key, expiration_time = client.store[REMEMBERED_URLS_KEY]["/anything"]
        eq_(key, "cache-key")
        ok_(expiration_time > time.time())

    def test_unreachable_memcached_does_not_raise(self):
        sleep = self.remember(UnreachableMemcachedClient())
        eq_(sleep.call_count, 0)


class TestDeleteKeysCas(unittest.TestCase):
    def test_unreachable_memcached_does_not_raise(self):
        with mock.patch.object(cache, "_cache", UnreachableMemcachedClient()):
            eq_(delete_keys_cas(["/anything"]), False)
