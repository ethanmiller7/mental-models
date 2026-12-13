from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pipeline.common import instant, read_json, write_json
from pipeline.ledger.journal import Journal
from pipeline.publish import publish, validate


class StaticPublishTests(unittest.TestCase):
    def test_display_relay_metadata_publishes_only_bare_https_origin(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, site = root / "state", root / "site"
            with patch.dict("os.environ", {"MM_PROPLINE_DISPLAY_URL": "https://Splits.example.test:443/",
                                          "MM_PROPLINE_DISPLAY_TOKEN": "private-display-credential"}):
                publish(state, site)
                validate(state, site)
                index = (site / "index.html").read_text(encoding="utf-8")
                self.assertIn('<meta name="mental-models-splits-endpoint" content="https://splits.example.test">', index)
                self.assertNotIn("private-display-credential", index)

            for invalid in ("http://splits.example.test", "https://key@split.example.test", "https://example.test?token=key",
                            "https://splits.example.test/v1/ingest", "https://splits.example.test:8443"):
                with self.subTest(invalid=invalid), patch.dict("os.environ", {"MM_PROPLINE_DISPLAY_URL": invalid}):
                    publish(state, site)
                    validate(state, site)
                    index = (site / "index.html").read_text(encoding="utf-8")
                    self.assertIn('<meta name="mental-models-splits-endpoint" content="">', index)
                    self.assertNotIn(invalid, index)

    def test_rebuild_publishes_missed_freezes_without_counting_them_as_forecasts(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, site = root / "state", root / "site"
            checked = "2026-12-11T20:00:00Z"
            game = {"id": "missed", "sport": "NBA", "start": "2026-12-11T20:10:00Z", "status": "upcoming",
                    "away": {"id": "away"}, "home": {"id": "home"}, "markets": []}
            write_json(state / "working" / "slate.json", {"generated_at": checked, "games": [game]})
            Journal(state).freeze(game, instant(checked))

            publish(state, site)
            validate(state, site)
            slate = read_json(site / "data" / "slate.json")["rebuild"]
            index = read_json(site / "data" / "results.json")["rebuild"]
            self.assertEqual(slate["mode"], "active")
            self.assertEqual(slate["freeze"]["missed"], 1)
            self.assertEqual(slate["sports"]["NBA"]["matched_games"], 0)
            self.assertEqual(index["inputs"]["sports"]["NBA"]["freeze"]["missed"], 1)
            self.assertEqual(index["learning"]["sports"]["NBA"]["prospective_games"], 0)
            self.assertEqual(index["market"]["ticket_handle_splits"]["status"], "unavailable")

    def test_changing_an_import_versions_the_complete_module_graph(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, state, site = (root / name for name in ("source", "state", "site"))
            (source / "js").mkdir(parents=True)
            (source / "assets").mkdir()
            (source / "index.html").write_text(
                '<link href="./assets/site.css"><script type="module" src="./js/app.mjs"></script>',
                encoding="utf-8",
            )
            (source / "assets/site.css").touch()
            (source / "assets/favicon.svg").touch()
            (source / "js/app.mjs").write_text('import "./data.mjs";', encoding="utf-8")
            module = source / "js/data.mjs"

            def app_path():
                html = (site / "index.html").read_text(encoding="utf-8")
                self.assertRegex(html, r'assets/site\.css\?v=[a-f0-9]{16}')
                return site / re.search(r'src="\./(js/bundle-[a-f0-9]{16}/app\.mjs)"', html)[1]

            with patch("pipeline.publish.SOURCE_SITE", source):
                module.write_text("export const value = 1;", encoding="utf-8")
                publish(state, site)
                previous = app_path()
                self.assertEqual(previous.read_bytes(), (site / "js/app.mjs").read_bytes())
                self.assertEqual(previous.with_name("data.mjs").read_bytes(), module.read_bytes())

                module.write_text("export const value = 2;", encoding="utf-8")
                publish(state, site)
                current = app_path()
                self.assertNotEqual(previous.parent, current.parent)
                self.assertFalse(previous.exists())
                self.assertEqual(current.with_name("data.mjs").read_bytes(), module.read_bytes())
                validate(state, site)
