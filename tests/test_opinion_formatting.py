from __future__ import annotations

import re
import unittest

from open_law_lens.opinion_formatting import (
    DisplayStyleSpan,
    HeadingEvidence,
    infer_opinion_heading_spans,
    resolve_reader_headings,
)


BODY = (
    "The juvenile court considered the entire record and made the findings "
    "required by the governing statute."
)


class OpinionFormattingTests(unittest.TestCase):
    def styled_text(self, text: str, semantic_spans=()) -> list[str]:
        spans = infer_opinion_heading_spans(text, semantic_spans)
        return [text[span.start_offset:span.end_offset] for span in spans]

    def test_siblings_require_same_parent_delimiter_and_title_evidence(self):
        def headings(first, second, between='', styled=False):
            text = f'{first}\n\n{BODY}\n\n{between}{second}\n\n{BODY}'
            ranges = tuple(('em', text.index(x), text.index(x) + len(x)) for x in (first, second))
            existing = [DisplayStyleSpan('heading', text.index(between), text.index(between) + 2)] if between else []
            hints = HeadingEvidence(text, ranges if styled else ())
            return [text[h.start:h.end] for h in resolve_reader_headings(text, existing, hints)]

        self.assertEqual(headings('1. First Issue', '2. Next Issue'), ['1. First Issue', '2. Next Issue'])
        self.assertEqual(headings('1. First Issue', '2. Next Issue', 'B.\n\n'), ['B.'])
        self.assertFalse(headings('1. First Issue', '2) Next Issue'))
        self.assertFalse(headings('1. First Issue', '3. Later Issue'))
        self.assertFalse(headings('(a) First issue.', '(b) Next issue.'))
        self.assertEqual(len(headings('(a) First issue.', '(b) Next issue.', styled=True)), 2)
        self.assertFalse(headings('1. People v. Example', '2. People v. Another', styled=True))
        self.assertFalse(headings('1', '2', styled=True))

    def test_split_caption_boundaries_and_stale_hints(self):
        for caption in ('Next Issue', 'C. Other Issue', 'We affirm the order.', '[*42] Next Issue'):
            text = f'B.\n\n{caption}\n\n{BODY}'
            span = DisplayStyleSpan('heading', 0, 2)
            hints = HeadingEvidence(text, (('em', 4, 4 + len(caption)),))
            result = resolve_reader_headings(text, [span], hints)
            self.assertEqual(result[0].end, 4 + len(caption) if caption == 'Next Issue' else 2)
            self.assertEqual(resolve_reader_headings(text, [span], hints, [(4, 9)])[0].end, 2)
            self.assertEqual(resolve_reader_headings(text + '!', [span], hints)[0].end, 2)

    def test_semantic_levels_reset_at_new_major_section(self):
        text = 'Facts\n\nReview\n\nDetails\n\nResult'
        spans = [DisplayStyleSpan('heading', m.start(), m.end()) for m in re.finditer(r'[^\n]+', text)]
        evidence = HeadingEvidence(text, tuple((tag, s.start_offset, s.end_offset)
                                              for tag, s in zip(('h2', 'h3', 'h4', 'h2'), spans)))
        self.assertEqual([h.level for h in resolve_reader_headings(text, spans, evidence)], [1, 2, 3, 1])

    def test_ambiguous_letters_and_missing_parents(self):
        lines = ['I. Major', 'H. Earlier', 'I. Next', 'J. Last', '1. Test', 'h. One', 'i. Two',
                 'II. Major', '1. Test', 'Discussion', 'a. Alone']
        text = '\n'.join(lines)
        spans = [DisplayStyleSpan('heading', m.start(), m.end()) for m in re.finditer(r'[^\n]+', text)]
        self.assertEqual([h.level for h in resolve_reader_headings(text, spans)], [1, 2, 2, 2, 3, 4, 4, 1, 2, 1, 1])

    def test_infers_canonical_legal_headings(self) -> None:
        text = (
            f"INTRODUCTION\n\n{BODY}\n\n"
            f"Factual and Procedural Background\n\n{BODY}\n\n"
            f"DISPOSITION\n\n{BODY}"
        )

        self.assertEqual(
            self.styled_text(text),
            ["INTRODUCTION", "Factual and Procedural Background", "DISPOSITION"],
        )

    def test_infers_reviewed_legal_vocabulary_only_with_heading_presentation(self) -> None:
        text = (
            f"Petition, Detention, and Disposition\n\n{BODY}\n\n"
            f"Relevant Law and Standard of Review\n\n{BODY}\n\n"
            f"The Sibling Relationship Exception\n\n{BODY}"
        )

        self.assertEqual(
            self.styled_text(text),
            [
                "Petition, Detention, and Disposition",
                "Relevant Law and Standard of Review",
                "The Sibling Relationship Exception",
            ],
        )

    def test_does_not_infer_unanchored_title_case_phrases(self) -> None:
        text = f"Events Preceding Melody's Death\n\n{BODY}"

        self.assertEqual(self.styled_text(text), [])

    def test_requires_substantive_body_context(self) -> None:
        text = "BACKGROUND\n\nDISPOSITION"

        self.assertEqual(self.styled_text(text), [])

    def test_infers_roman_prefixed_legal_headings_without_sequence(self) -> None:
        text = (
            f"I. FACTUAL BACKGROUND\n\n{BODY}\n\n"
            f"II. DISCUSSION\n\n{BODY}\n\n"
            f"IV. DISPOSITION\n\n{BODY}"
        )

        self.assertEqual(
            self.styled_text(text),
            ["I. FACTUAL BACKGROUND", "II. DISCUSSION", "IV. DISPOSITION"],
        )

    def test_infers_single_roman_prefixed_legal_heading(self) -> None:
        text = f"II. DISCUSSION\n\n{BODY}"

        self.assertEqual(self.styled_text(text), ["II. DISCUSSION"])

    def test_infers_nonconsecutive_letter_prefixed_legal_headings(self) -> None:
        text = (
            f"A. Governing Law\n\n{BODY}\n\n"
            f"C. Application of the Law\n\n{BODY}"
        )

        self.assertEqual(
            self.styled_text(text),
            ["A. Governing Law", "C. Application of the Law"],
        )

    def test_infers_punctuation_only_roman_and_letter_headings(self) -> None:
        text = f"II.\n\n{BODY}\n\nC.\n\n{BODY}"

        self.assertEqual(self.styled_text(text), ["II.", "C."])

    def test_infers_coherent_letter_and_numbered_outline_siblings(self) -> None:
        text = (
            f"A. Governing Law\n\n{BODY}\n\n"
            f"B. Application of the Law\n\n{BODY}\n\n"
            f"1. The Statutory Framework\n\n{BODY}\n\n"
            f"2. Application to This Case\n\n{BODY}"
        )

        self.assertEqual(
            self.styled_text(text),
            [
                "A. Governing Law",
                "B. Application of the Law",
                "1. The Statutory Framework",
                "2. Application to This Case",
            ],
        )

    def test_matches_main_outline_siblings_across_nested_subheadings(self) -> None:
        text = (
            f"I. BACKGROUND\n\nA. Petition\n\n{BODY}\n\n"
            f"B. Detention\n\n{BODY}\n\nII. DISCUSSION\n\n{BODY}"
        )

        self.assertEqual(
            self.styled_text(text),
            ["I. BACKGROUND", "A. Petition", "B. Detention", "II. DISCUSSION"],
        )

    def test_infers_coherent_bare_roman_outline_but_not_notes_numbers(self) -> None:
        text = (
            f"I\n\n{BODY}\n\nII\n\n{BODY}\n\n"
            f"NOTES\n\n1\n\n{BODY}\n\n2\n\n{BODY}"
        )

        self.assertEqual(self.styled_text(text), ["I", "II"])

    def test_does_not_infer_bare_number_sequences_without_notes_label(self) -> None:
        text = f"1\n\n{BODY}\n\n2\n\n{BODY}\n\n3\n\n{BODY}"

        self.assertEqual(self.styled_text(text), [])

    def test_rejects_caption_citation_court_docket_and_counsel_metadata(self) -> None:
        candidates = [
            "51 Cal.3d 368 (1990)",
            "IN THE SUPREME COURT OF CALIFORNIA",
            "Docket No. S014775.",
            "STEVEN A., Plaintiff and Respondent,",
            "COUNSEL",
            "Alys Briggs, under appointment by the Supreme Court, for Appellant",
        ]
        text = "\n\n".join(f"{candidate}\n\n{BODY}" for candidate in candidates)

        self.assertEqual(self.styled_text(text), [])

    def test_rejects_judge_signatures_and_publication_notices(self) -> None:
        candidates = [
            "BAXTER, J.",
            "WILLHITE, Acting P.J.—",
            "Kremer, P. J., and O'Rourke, J., concurred.",
            "CERTIFIED FOR PUBLICATION",
            "NOT TO BE PUBLISHED IN THE OFFICIAL REPORTS",
        ]
        text = "\n\n".join(f"{candidate}\n\n{BODY}" for candidate in candidates)

        self.assertEqual(self.styled_text(text), [])

    def test_rejects_quoted_capitals_and_sentence_prose(self) -> None:
        text = (
            f'\u201cA. Yes, sir.\u201d\n\n{BODY}\n\n'
            f"This appeal concerns only Sofia.\n\n{BODY}\n\n"
            f"The agency filed a timely notice of appeal.\n\n{BODY}"
        )

        self.assertEqual(self.styled_text(text), [])

    def test_keeps_valid_semantic_spans_and_ignores_invalid_ranges(self) -> None:
        text = "Semantic Heading\n\nShort body."
        semantic = [
            DisplayStyleSpan("heading", 0, len("Semantic Heading")),
            DisplayStyleSpan("heading", -1, 2),
            DisplayStyleSpan("heading", 3, len(text) + 1),
            DisplayStyleSpan("heading", 4, 4),
        ]

        spans = infer_opinion_heading_spans(text, semantic)

        self.assertEqual(spans, [DisplayStyleSpan("heading", 0, 16)])

    def test_semantic_span_does_not_override_metadata_rejection(self) -> None:
        text = f"NOTES\n\n{BODY}"
        semantic = [DisplayStyleSpan("heading", 0, len("NOTES"))]

        self.assertEqual(infer_opinion_heading_spans(text, semantic), [])

    def test_semantic_and_inferred_spans_exclude_leading_page_marker(self) -> None:
        text = f"[*821] OPINION\n\n{BODY}\n\n[*822] DISCUSSION\n\n{BODY}"
        semantic = [DisplayStyleSpan("heading", 0, len("[*821] OPINION"))]

        spans = infer_opinion_heading_spans(text, semantic)

        self.assertEqual(
            [text[span.start_offset:span.end_offset] for span in spans],
            ["OPINION", "DISCUSSION"],
        )

    def test_semantic_span_wins_over_overlapping_inference(self) -> None:
        text = f"DISCUSSION\n\n{BODY}"
        semantic = [DisplayStyleSpan("semantic-heading", 0, len("DISCUSSION"))]

        self.assertEqual(infer_opinion_heading_spans(text, semantic), semantic)

    def test_single_giant_pre_style_paragraph_gets_no_inferred_spans(self) -> None:
        text = "INTRODUCTION " + ("flattened opinion body " * 100)

        self.assertEqual(infer_opinion_heading_spans(text), [])


if __name__ == "__main__":
    unittest.main()
