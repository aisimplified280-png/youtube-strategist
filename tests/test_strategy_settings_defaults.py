import unittest
from unittest.mock import Mock

from core.persistent_store import SupabasePersistentStore


class StrategySettingsDefaultTests(unittest.TestCase):
    def test_missing_owner_strategy_settings_use_sixty_percent_threshold(self):
        store = object.__new__(SupabasePersistentStore)
        store.owner_key = "owner-hash"
        store._request = Mock(return_value=[])

        settings = store.get_strategy_settings()

        self.assertEqual(settings["min_confidence_auto_publish"], 0.60)


if __name__ == "__main__":
    unittest.main()
