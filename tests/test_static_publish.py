from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pipeline.publish import publish, validate


class StaticPublishTests(unittest.TestCase):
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
