"""Recovery contract, identity and concurrency, independent of any desktop."""
import unittest
from open_law_lens.browser_recovery import (
    BrowserRecoveryError, RecoveryBusyError, RecoveryLock, ScholarRecoveryOutcome,
    ScholarRecoveryRequest, is_scholar_case_url, normalize_match_token,
    normalize_recovery_query, opinion_identity_confirmed, request_from_query,
    validate_recovery_result, validated_filing_year,
)


class NormalizeTests(unittest.TestCase):
    def test_normalize_recovery_query(self) -> None:
        self.assertEqual(normalize_recovery_query("  11   Cal.5th  614  "), "11 Cal.5th 614")
        self.assertEqual(normalize_recovery_query(""), "")

    def test_normalize_match_token(self) -> None:
        self.assertEqual(normalize_match_token("11 Cal.5th 614"), "11cal5th614")
        self.assertEqual(normalize_match_token("In re Caden C."), "inrecadenc")


class RequestAndOutcomeTests(unittest.TestCase):
    def test_request_from_query(self) -> None:
        request = request_from_query(
            "  11 Cal.5th 614 ", expected_citation="11 Cal.5th 614", cluster_id="42", case_name="In re C.L."
        )
        self.assertEqual(request.query, "11 Cal.5th 614")
        self.assertEqual(request.expected_citation, "11 Cal.5th 614")
        self.assertEqual(request.cluster_id, "42")

    def test_request_requires_query(self) -> None:
        from open_law_lens.browser_recovery import BrowserRecoveryError

        with self.assertRaises(BrowserRecoveryError):
            request_from_query("   ")

    def test_validate_recovery_result_copied(self) -> None:
        outcome = validate_recovery_result(
            {
                "version": 1,
                "outcome": "copied",
                "query": "11 Cal.5th 614",
                "source_url": "https://scholar.google.com/scholar_case?case=1",
                "message": "found",
            }
        )
        self.assertIsNotNone(outcome)
        assert outcome is not None
        self.assertEqual(outcome.outcome, "copied")
        self.assertEqual(outcome.source_url, "https://scholar.google.com/scholar_case?case=1")

    def test_validate_recovery_result_rejects_non_scholar(self) -> None:
        self.assertIsNone(
            validate_recovery_result(
                {"version": 1, "outcome": "copied", "query": "q", "source_url": "https://example.com/x", "message": "m"}
            )
        )

    def test_validate_recovery_result_non_copied_ignores_url(self) -> None:
        outcome = validate_recovery_result(
            {"version": 1, "outcome": "blocked", "query": "q", "source_url": "junk", "message": "captcha"}
        )
        assert outcome is not None
        self.assertEqual(outcome.outcome, "blocked")
        self.assertEqual(outcome.source_url, "")

    def test_validate_recovery_result_bad_version_or_outcome(self) -> None:
        self.assertIsNone(validate_recovery_result({"version": 2, "outcome": "copied", "query": "q"}))
        self.assertIsNone(validate_recovery_result({"version": 1, "outcome": "bogus", "query": "q"}))

    def test_is_scholar_case_url(self) -> None:
        self.assertTrue(is_scholar_case_url("https://scholar.google.com/scholar_case?case=1"))
        self.assertFalse(is_scholar_case_url("https://scholar.google.com/scholar?q=x"))
        self.assertFalse(is_scholar_case_url("http://scholar.google.com/scholar_case?case=1"))


class RecoveryLockTests(unittest.TestCase):
    def setUp(self) -> None:
        import tempfile

        self._tmp = tempfile.TemporaryDirectory(prefix="recovery-lock-")
        self.env = {"XDG_RUNTIME_DIR": self._tmp.name}

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_lock_contention_and_release(self) -> None:
        first = RecoveryLock(environment=self.env)
        self.assertTrue(first.acquire())

        second = RecoveryLock(environment=self.env)
        self.assertFalse(second.acquire())

        with self.assertRaises(RecoveryBusyError):
            with RecoveryLock(environment=self.env):
                pass

        first.release()

        third = RecoveryLock(environment=self.env)
        self.assertTrue(third.acquire())
        third.release()

    def test_lock_context_manager(self) -> None:
        with RecoveryLock(environment=self.env):
            other = RecoveryLock(environment=self.env)
            self.assertFalse(other.acquire())


class ValidatedFilingYearTests(unittest.TestCase):
    def test_valid_four_digit_year(self) -> None:
        self.assertEqual(validated_filing_year("2022"), "2022")

    def test_invalid_values_are_empty(self) -> None:
        for bad in ("", "202", "20222", "20a2", " 2022", None):
            self.assertEqual(validated_filing_year(bad), "")


class OpinionIdentityTests(unittest.TestCase):
    """The opened opinion must revalidate against the explicit identity."""

    def test_citation_known_confirms_name_plus_citation(self) -> None:
        self.assertTrue(
            opinion_identity_confirmed(
                expected_citation="82 Cal.App.5th 166",
                case_name="In re S.H.",
                docket_number="",
                filing_year="",
                observed_title="In re S.H. - Google Scholar",
                page_text="82 Cal.App.5th 166 (2022) OPINION",
            )
        )

    def test_citation_known_respects_explicit_filing_year(self) -> None:
        for year, expected in (("2020", True), ("2021", False)):
            with self.subTest(year=year):
                self.assertEqual(opinion_identity_confirmed(
                    expected_citation="47 Cal.App.5th 870", case_name="In re Austin J.",
                    docket_number="", filing_year=year,
                    observed_title="In re Austin J. - Google Scholar",
                    page_text="47 Cal.App.5th 870 (2020) OPINION",
                ), expected)

    def test_citation_known_missing_citation_rejected(self) -> None:
        self.assertFalse(
            opinion_identity_confirmed(
                expected_citation="82 Cal.App.5th 166",
                case_name="In re S.H.",
                docket_number="",
                filing_year="",
                observed_title="In re S.H. - Google Scholar",
                page_text="OPINION with no citation",
            )
        )

    def test_citationless_confirms_with_docket(self) -> None:
        self.assertTrue(
            opinion_identity_confirmed(
                expected_citation="",
                case_name="In re S.H.",
                docket_number="B299242",
                filing_year="",
                observed_title="In re S.H. - Google Scholar",
                page_text="In re S.H. No. B299242 82 Cal.App.5th 166 (2022) OPINION",
                official_citation="82 Cal.App.5th 166",
            )
        )

    def test_citationless_confirms_with_filing_year(self) -> None:
        self.assertTrue(
            opinion_identity_confirmed(
                expected_citation="",
                case_name="In re S.H.",
                docket_number="",
                filing_year="2022",
                observed_title="In re S.H. - Google Scholar",
                page_text="Filed 5/31/2022 82 Cal.App.5th 166 OPINION",
                official_citation="82 Cal.App.5th 166",
            )
        )

    def test_citationless_rejects_missing_selected_citation(self) -> None:
        # The citation discovered in the selected result's primary metadata
        # must also appear on the opened opinion before anything is copied.
        self.assertFalse(
            opinion_identity_confirmed(
                expected_citation="",
                case_name="In re S.H.",
                docket_number="B299242",
                filing_year="",
                observed_title="In re S.H. - Google Scholar",
                page_text="No. B299242 IN THE COURT OF APPEAL",
                official_citation="82 Cal.App.5th 166",
            )
        )
        # No selected citation at all fails closed even when the docket shows.
        self.assertFalse(
            opinion_identity_confirmed(
                expected_citation="",
                case_name="In re S.H.",
                docket_number="B299242",
                filing_year="",
                observed_title="In re S.H. - Google Scholar",
                page_text="No. B299242 IN THE COURT OF APPEAL",
                official_citation="",
            )
        )

    def test_citationless_rejects_discovered_citation_mismatch(self) -> None:
        # The opened page must carry the citation selected from the result
        # metadata, not merely some other official citation.
        self.assertFalse(
            opinion_identity_confirmed(
                expected_citation="",
                case_name="In re E.C.",
                docket_number="F084030",
                filing_year="2022",
                observed_title="In re E.C. - Google Scholar",
                page_text="No. F084030 86 Cal.App.5th 999 (2022) OPINION",
                official_citation="85 Cal.App.5th 123",
            )
        )

    def test_citationless_rejects_wrong_year_and_missing_discriminator(self) -> None:
        self.assertFalse(
            opinion_identity_confirmed(
                expected_citation="",
                case_name="In re S.H.",
                docket_number="",
                filing_year="2021",
                observed_title="In re S.H. - Google Scholar",
                page_text="Filed 5/31/2022",
            )
        )
        # Without any discriminator the identity can never be confirmed.
        self.assertFalse(
            opinion_identity_confirmed(
                expected_citation="",
                case_name="In re S.H.",
                docket_number="",
                filing_year="",
                observed_title="In re S.H. - Google Scholar",
                page_text="In re S.H. OPINION",
            )
        )

    def test_citationless_never_treats_query_as_citation(self) -> None:
        # The free-form query text is not a citation: only the explicit
        # docket/year identity can confirm the page.
        self.assertFalse(
            opinion_identity_confirmed(
                expected_citation="",
                case_name="In re S.H.",
                docket_number="",
                filing_year="",
                observed_title='"In re S.H." B299242 - Google Scholar',
                page_text="In re S.H. No. B299242 OPINION",
            )
        )

    def test_citationless_rejects_mismatched_title(self) -> None:
        self.assertFalse(
            opinion_identity_confirmed(
                expected_citation="",
                case_name="In re S.H.",
                docket_number="B299242",
                filing_year="",
                observed_title="In re T.R. - Google Scholar",
                page_text="No. B299242 OPINION",
            )
        )
