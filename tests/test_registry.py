import unittest

from resource_registry.db import connect


class RegistryTests(unittest.TestCase):
    def test_registry_database_opens(self):
        with connect() as conn:
            result = conn.execute("SELECT COUNT(*) FROM resources").fetchone()[0]
            self.assertGreaterEqual(result, 0)
