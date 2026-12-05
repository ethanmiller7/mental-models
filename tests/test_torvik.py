import unittest

from pipeline.sources.torvik import _match


class TorvikTeamMatchTests(unittest.TestCase):
    def test_known_espn_id_recovers_missing_provider_name(self):
        albany = {"offense": 105.0, "defense": 99.0, "tempo": 68.0}
        table = {"albany": albany}
        team = {"id": "399", "name": "UAlbany Great Danes", "location": "UAlbany"}
        self.assertEqual(_match(team, table), albany)
        self.assertIsNone(_match({**team, "id": "unknown"}, table))

    def test_id_alias_does_not_override_ambiguous_name_matches(self):
        table = dict.fromkeys(("albany", "ualbany", "greatdanes"), {"tempo": 68.0})
        team = {"id": "399", "name": "UAlbany Great Danes", "short_name": "Great Danes"}
        self.assertIsNone(_match(team, table))


if __name__ == "__main__":
    unittest.main()
