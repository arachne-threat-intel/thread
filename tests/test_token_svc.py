import asyncio
import unittest

from threadcomponents.service.token_svc import TokenService


class TestTokenizeSentence(unittest.TestCase):
    """Tests that splitting an article into sentences keeps all of its text."""

    @classmethod
    def setUpClass(cls):
        cls.token_svc = TokenService()
        # Set it up as Thread does at start-up, so these tests also run on their own
        asyncio.run(cls.token_svc.init())

    def assert_sentences(self, text, expected):
        sentences = self.token_svc.tokenize_sentence(text)
        self.assertEqual([sentence["html"] for sentence in sentences], expected)

    def test_ordinary_text(self):
        self.assert_sentences(
            "The actor used PowerShell. It then moved laterally. Data was taken.",
            ["The actor used PowerShell.", "It then moved laterally.", "Data was taken."],
        )

    def test_one_sentence(self):
        self.assert_sentences("The actor used PowerShell.", ["The actor used PowerShell."])

    def test_empty_input(self):
        """Empty input raises an error, as it did before the last-sentence fix."""
        with self.assertRaises(IndexError):
            self.token_svc.tokenize_sentence("")

    def test_defanged_split_in_the_middle(self):
        self.assert_sentences(
            "The first stage ran. It called example[. ]com for orders. Data was taken.",
            ["The first stage ran.", "It called example[.]com for orders.", "Data was taken."],
        )

    def test_defanged_split_at_the_end(self):
        self.assert_sentences(
            "The first stage ran. It called example[. ]com",
            ["The first stage ran.", "It called example[.]com"],
        )

    def test_several_defanged_splits_in_a_row(self):
        self.assert_sentences(
            "The first stage ran. It called a[. ]example[. ]test[. ]com for orders. Data was taken.",
            ["The first stage ran.", "It called a[.]example[.]test[.]com for orders.", "Data was taken."],
        )

    def test_report_ending_in_a_list_without_full_stops(self):
        items = [
            "Hashes",
            "d41d8cd98f00b204e9800998ecf8427e",
            "203.0.113.5",
            "198.51.100.7",
            "T1059.001 PowerShell",
            "T1021 Remote Services",
        ]
        sentences = self.token_svc.tokenize_sentence(
            "The actor used PowerShell. It then moved laterally. The files below were found on the server. "
            + "<br>".join(items)
        )
        kept = " ".join(sentence["html"] for sentence in sentences)
        for item in items:
            self.assertIn(item, kept)
