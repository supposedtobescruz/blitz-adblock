"""Hermetic README i18n consistency checks (no network, no builds).

Structural only: switcher line, heading/fence counts vs. the English
master, stale exe names, the translation lag note, and docs/ link targets.
"""

import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

LABELS = [
    "English",
    "Türkçe",
    "Deutsch",
    "Español",
    "Polski",
    "Português (BR)",
    "Français",
    "Русский",
]

OWN_LABEL = {
    "README.md": "English",
    "README.tr.md": "Türkçe",
    "README.de.md": "Deutsch",
    "README.es.md": "Español",
    "README.pl.md": "Polski",
    "README.pt-BR.md": "Português (BR)",
    "README.fr.md": "Français",
    "README.ru.md": "Русский",
}

# Stable substring of each translation's lag/authoritative note (line 2-3).
LAG_NOTE = {
    "README.tr.md": "Bu çeviri İngilizce ana metnin gerisinde kalabilir",
    "README.de.md": "Diese Übersetzung kann hinter dem englischen Original zurückbleiben",
    "README.es.md": "Esta traducción puede ir por detrás de la versión maestra en inglés",
    "README.pl.md": "To tłumaczenie może pozostawać w tyle za angielską wersją główną",
    "README.pt-BR.md": "esta tradução pode estar desatualizada em relação ao original em inglês",
    "README.fr.md": "cette traduction peut être en retard par rapport au fichier maître en anglais",
    "README.ru.md": "этот перевод может отставать от английского оригинала",
}

STALE_RE = re.compile(r"BlitzNoAds-(Setup|Clean)-0\.1\.0\.exe")
DOCS_LINK_RE = re.compile(r"\]\((docs/[^)\s]+)\)")


def read_readme(name):
    return (REPO / name).read_text(encoding="utf-8")


class ReadmeI18nTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.texts = {name: read_readme(name) for name in OWN_LABEL}
        cls.master = cls.texts["README.md"]

    def test_switcher_line_lists_all_languages_with_own_bold(self):
        for name, text in self.texts.items():
            with self.subTest(name=name):
                first_line = text.splitlines()[0]
                for label in LABELS:
                    self.assertIn(label, first_line)
                self.assertIn("**%s**" % OWN_LABEL[name], first_line)

    def test_h2_count_matches_master(self):
        master_count = len(re.findall(r"(?m)^## ", self.master))
        for name, text in self.texts.items():
            with self.subTest(name=name):
                self.assertEqual(len(re.findall(r"(?m)^## ", text)), master_count)

    def test_code_fence_count_matches_master(self):
        master_count = self.master.count("```")
        for name, text in self.texts.items():
            with self.subTest(name=name):
                self.assertEqual(text.count("```"), master_count)

    def test_no_stale_versioned_exe_names(self):
        for name, text in self.texts.items():
            with self.subTest(name=name):
                for line in text.splitlines():
                    self.assertIsNone(STALE_RE.search(line), "%s: %s" % (name, line))

    def test_translation_lag_note_present(self):
        for name, phrase in LAG_NOTE.items():
            with self.subTest(name=name):
                head = "\n".join(self.texts[name].splitlines()[:4])
                self.assertIn(phrase, head)

    def test_docs_links_exist_on_disk(self):
        for name, text in self.texts.items():
            with self.subTest(name=name):
                for target in DOCS_LINK_RE.findall(text):
                    path = target.split("#", 1)[0]
                    self.assertTrue((REPO / path).is_file(), "%s -> %s" % (name, target))


if __name__ == "__main__":
    unittest.main()
