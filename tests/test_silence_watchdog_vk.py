# tests/test_silence_watchdog_vk.py
"""SilenceWatchdog + VK Wall long-poll / rare-post per-group tuning."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase

from modules_utils.system.silence_watchdog import SilenceWatchdog


def _monitor(group_config, platform_id="nitokino"):
    from modules.integrations.vk_wall.monitor import GroupMonitor

    m = GroupMonitor.__new__(GroupMonitor)
    m.group_config = group_config
    m.platform_id = platform_id
    m._mark_activity = lambda: None
    return m


class SilenceThresholdTests(unittest.TestCase):
    def test_default_max_900_or_interval_x6(self):
        m = _monitor({"check_interval": 300})
        self.assertEqual(m._silence_threshold_seconds(), 1800)  # max(900, 300*6)
        m = _monitor({"check_interval": 60})
        self.assertEqual(m._silence_threshold_seconds(), 900)   # max(900, 360)
        m = _monitor({})
        self.assertEqual(m._silence_threshold_seconds(), 1800)

    def test_per_group_minutes_override(self):
        m = _monitor({"silence_watchdog_minutes": 240})
        self.assertEqual(m._silence_threshold_seconds(), 240 * 60)
        m = _monitor({"silence_threshold_minutes": 720})
        self.assertEqual(m._silence_threshold_seconds(), 720 * 60)
        m = _monitor({"silence_threshold_seconds": 100000})
        self.assertEqual(m._silence_threshold_seconds(), 100000)
        m = _monitor({"silence_watchdog_minutes": 1})  # clamp min 60s
        self.assertEqual(m._silence_threshold_seconds(), 60)

    def test_longpoll_multiplier(self):
        m = _monitor({"tracking_method": "bots_longpoll", "check_interval": 300, "silence_watchdog_longpoll_multiplier": 4})
        self.assertEqual(m._silence_threshold_seconds(), 1800 * 4)
        m = _monitor({"tracking_method": "user_longpoll", "check_interval": 300})
        self.assertEqual(m._silence_threshold_seconds(), 1800)  # multiplier default 1.0
        # explicit minutes override wins over multiplier
        m = _monitor({"tracking_method": "bots_longpoll", "silence_watchdog_minutes": 60, "silence_watchdog_longpoll_multiplier": 4})
        self.assertEqual(m._silence_threshold_seconds(), 3600)

    def test_per_group_disable(self):
        self.assertTrue(_monitor({})._silence_watchdog_enabled())
        self.assertFalse(_monitor({"silence_watchdog_enabled": False})._silence_watchdog_enabled())
        self.assertFalse(_monitor({"silence_watchdog_enabled": "false"})._silence_watchdog_enabled())
        self.assertFalse(_monitor({"silence_watchdog_enabled": "off"})._silence_watchdog_enabled())
        self.assertFalse(_monitor({"silence_watchdog": False})._silence_watchdog_enabled())
        self.assertTrue(_monitor({"silence_watchdog_enabled": True})._silence_watchdog_enabled())
        self.assertTrue(_monitor({"silence_watchdog_enabled": "1"})._silence_watchdog_enabled())


class SilenceWatchdogCoreTests(IsolatedAsyncioTestCase):
    async def test_disabled_module_never_alerts(self):
        wd = SilenceWatchdog()
        wd._started_at = -10_000  # past startup grace
        wd.register("vk_wall:x", "VK Wall:X", threshold_seconds=60, enabled=False)
        wd._modules["vk_wall:x"].last_activity = -10_000  # very old
        alerts = []

        async def fake_log(level, msg, **kw):
            alerts.append((level, msg))

        import modules_utils.system.silence_watchdog as sw
        orig = sw.send_to_any_log
        sw.send_to_any_log = fake_log
        try:
            await wd._check_once()
        finally:
            sw.send_to_any_log = orig

        self.assertFalse(wd._modules["vk_wall:x"].alerting)
        self.assertEqual(alerts, [])

    async def test_mark_activity_clears_alerting(self):
        wd = SilenceWatchdog()
        wd._started_at = -10_000
        wd.register("vk_wall:x", "VK Wall:X", threshold_seconds=60, enabled=True)
        wd._modules["vk_wall:x"].last_activity = -10_000
        wd._modules["vk_wall:x"].alerting = True

        async def fake_log(level, msg, **kw):
            pass

        import modules_utils.system.silence_watchdog as sw
        orig = sw.send_to_any_log
        sw.send_to_any_log = fake_log
        try:
            wd.mark_activity("vk_wall:x")
        finally:
            sw.send_to_any_log = orig

        self.assertFalse(wd._modules["vk_wall:x"].alerting)
        self.assertGreater(wd._modules["vk_wall:x"].last_activity, -10_000)

    async def test_mark_activity_from_polling_helper(self):
        from modules.integrations.vk_wall.polling_runners import _mark_activity

        wd = SilenceWatchdog.get()
        wd._modules.clear()
        wd._started_at = -10_000
        wd.register("vk_wall:nitokino", "VK Wall:Нитокино", 1800, enabled=True)
        before = wd._modules["vk_wall:nitokino"].last_activity

        monitor = SimpleNamespace(platform_id="nitokino", group_config={"name": "Нитокино"})
        # no _mark_activity attr -> fallback to global watchdog
        _mark_activity(monitor)

        self.assertGreaterEqual(wd._modules["vk_wall:nitokino"].last_activity, before)


if __name__ == "__main__":
    unittest.main()
