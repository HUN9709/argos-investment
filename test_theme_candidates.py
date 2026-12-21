import unittest

import theme_candidates as candidates


NAMES = {"US:IONQ": "IonQ", "US:RGTI": "Rigetti", "KR:017670": "통신사", "US:AAPL": "Apple"}
STAMP = "2026-12-21T00:00:00Z"


class CandidateReview(unittest.TestCase):
    def test_unknown_candidates_are_held(self):
        rows, held = candidates.propose("양자컴퓨터", "US", [], [], NAMES, STAMP)
        self.assertEqual([r["symbol"] for r in rows], ["US:IONQ", "US:RGTI"])
        self.assertEqual([r["symbol"] for r in held], ["US:QBTS", "US:QUBT"])
        self.assertTrue(all(r["known_at"] == STAMP and "예시" in r["reason"] for r in rows))

    def test_manual_exclusion_wins(self):
        rows, held = candidates.propose("양자컴퓨터", "both", ["US:IONQ", "US:RGTI", "US:AAPL"],
                                         ["US:IONQ","US:QBTS","US:QUBT","KR:030200"], NAMES, STAMP)
        self.assertFalse(held)
        self.assertEqual([r["symbol"] for r in rows], ["US:RGTI","KR:017670","US:AAPL"])
        self.assertEqual([r["manual"] for r in rows], [True,False,True])

    def test_custom_subject_has_no_fabricated_members(self):
        rows, held = candidates.propose("나의 테마", "US", ["KR:017670","US:AAPL"], [], NAMES, STAMP)
        self.assertEqual([r["symbol"] for r in rows], ["US:AAPL"])
        self.assertEqual([r["symbol"] for r in held], ["KR:017670"])
        self.assertEqual(candidates.propose("나의 테마", "KR", [], [], NAMES, STAMP), ([],[]))

    def test_unknown_market_is_not_treated_as_global(self):
        with self.assertRaises(ValueError):
            candidates.propose("양자컴퓨터", "", [], [], NAMES, STAMP)
