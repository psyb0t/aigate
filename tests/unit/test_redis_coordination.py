"""Redis coordination uses production ACLs and separate publisher/subscriber clients."""

import os
import unittest

import redis

CHANNELS = (
    "aigate:cache:litellm_proxy.auth_cache_invalidation",
    "aigate:cache:litellm_proxy.config_change",
)


class RedisCoordinationTest(unittest.TestCase):
    def setUp(self):
        self.client = redis.Redis(
            host=os.environ["TEST_REDIS_HOST"],
            username="litellm",
            password=os.environ["TEST_LITELLM_REDIS_PASSWORD"],
            decode_responses=True,
        )
        self.addCleanup(self.client.close)

    def test_coordination_reaches_other_worker(self):
        for channel in CHANNELS:
            with self.subTest(channel=channel), self.client.pubsub() as subscriber:
                subscriber.subscribe(channel)
                self.assertEqual(subscriber.get_message(timeout=3)["type"], "subscribe")
                self.assertEqual(self.client.publish(channel, "invalidate-test-key"), 1)
                message = subscriber.get_message(timeout=3)
                self.assertEqual(message["data"], "invalidate-test-key")
                subscriber.unsubscribe(channel)
                self.assertEqual(
                    subscriber.get_message(timeout=3)["type"], "unsubscribe"
                )

    def test_unrelated_channels_remain_denied(self):
        for channel in ("asynq:notifications", "unrelated", "aigate:cache:other"):
            with self.subTest(channel=channel):
                with self.assertRaises(redis.exceptions.NoPermissionError):
                    self.client.publish(channel, "test")
                with self.client.pubsub() as subscriber:
                    subscriber.subscribe(channel)
                    with self.assertRaises(redis.exceptions.NoPermissionError):
                        subscriber.get_message(timeout=3)

    def test_native_store_keys_and_commands_are_allowed(self):
        # LiteLLM v1.111+ keeps budgets, rate limits, cooldowns and router usage in
        # native Redis stores whose keys are not namespaced, and runs Lua scripts
        # that call INCRBY. Refused writes fall back to per-worker memory silently.
        for key in (
            "spend:key:unit-test",
            "{api_key:unit-test}:tokens",
            "{model_per_key:unit-test:m}:tokens",
            "deployment:unit-test:cooldown",
            "global_router:unit-test:m:rpm:00-00",
        ):
            with self.subTest(key=key):
                self.assertEqual(self.client.incrby(key, 2), 2)
                self.client.delete(key)
        script = "return redis.call('INCRBY', KEYS[1], ARGV[1])"
        self.assertEqual(self.client.eval(script, 1, "{api_key:unit-test}:lua", 3), 3)
        self.client.delete("{api_key:unit-test}:lua")
        self.assertEqual(len(self.client.time()), 2)
        self.assertIn("redis_version", self.client.info("server"))

    def test_admin_and_queue_access_remain_denied(self):
        for command in (("FLUSHALL",), ("ACL", "LIST"), ("KEYS", "*"), ("SET", "asynq:test", "x"), ("GET", "proxq:test")):
            with self.subTest(command=command):
                with self.assertRaises(redis.exceptions.NoPermissionError):
                    self.client.execute_command(*command)
