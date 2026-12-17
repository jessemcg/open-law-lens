from __future__ import annotations

import unittest

from open_law_lens.text_search import literal_match_ranges


class TextSearchTests(unittest.TestCase):
    def test_literal_match_ranges_are_case_insensitive(self) -> None:
        self.assertEqual(
            literal_match_ranges("Alpha beta ALPHA", "alpha"),
            [(0, 5), (11, 16)],
        )

    def test_apostrophe_variants_match_in_both_directions(self) -> None:
        text = "İ: Father’s counsel, father's counsel, fathers counsel."
        for query in ("father's counsel", "father’s counsel"):
            with self.subTest(query=query):
                ranges = literal_match_ranges(text, query)
                self.assertEqual(
                    [text[start:end] for start, end in ranges],
                    ["Father’s counsel", "father's counsel"],
                )

    def test_other_punctuation_stays_literal(self) -> None:
        self.assertEqual(literal_match_ranges("A’s? A’s.", "a's."), [(5, 9)])

    def test_literal_match_ranges_are_non_overlapping(self) -> None:
        self.assertEqual(literal_match_ranges("aaaa", "aa"), [(0, 2), (2, 4)])

    def test_literal_match_ranges_ignores_empty_query(self) -> None:
        self.assertEqual(literal_match_ranges("Alpha", ""), [])
        self.assertEqual(literal_match_ranges("Alpha", "  "), [])


if __name__ == "__main__":
    unittest.main()
