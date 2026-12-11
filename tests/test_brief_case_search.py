import unittest

from open_law_lens.brief_case_search import BriefCaseMatcher


class BriefCaseSearchTests(unittest.TestCase):
    def setUp(self):
        self.matcher = BriefCaseMatcher({
            'case_name': 'People v. Smith', 'case_name_short': 'Smith',
            'official_citation': '12 Cal.App.5th 34',
            'citations': [{'volume': 7, 'reporter': 'P.3d', 'page': 10}],
        })

    def mentions(self, text):
        return [text[a:b] for a, b in self.matcher.spans(text)]

    def test_name_reporters_and_short_forms(self):
        text = ('Smith, supra. See People v Smith (2020) 12 Cal. App. 5th 34, 37. '
                'Smith, supra, controls. See 7 P.3d 10; also PEOPLE V.\nSMITH. '
                'Id. Smith testified. Not 12 Cal.App.5th 345.')
        self.assertEqual(self.mentions(text), ['People v Smith (2020) 12 Cal. App. 5th 34',
                                              'Smith, supra', '7 P.3d 10', 'PEOPLE V.\nSMITH'])

    def test_same_caption_different_decision(self):
        text = 'People v. Smith, 42 Cal.5th 71; People v. Smith (2020) 12 Cal.App.5th 34. Smith, supra.'
        self.assertEqual(self.mentions(text), ['People v. Smith (2020) 12 Cal.App.5th 34'])

    def test_other_case_uses_same_party(self):
        self.assertEqual(self.mentions('People v. Smith; Smith v. Jones; Smith, supra.'), ['People v. Smith'])
        self.assertEqual(self.mentions('Smith; Smith, supra. Id. Ibid.'), [])

    def test_in_re_and_typographic_apostrophes(self):
        matcher = BriefCaseMatcher({'case_name': "In re O'Neil"})
        text = 'In re O’Neil; O’Neil, supra.'
        self.assertEqual([text[a:b] for a, b in matcher.spans(text)], ['In re O’Neil', 'O’Neil, supra'])
