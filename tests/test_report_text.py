"""Tests that nothing an article says is lost or garbled after Thread has its text."""

import asyncio
import os
import unittest
from html import escape
from unittest.mock import MagicMock
from urllib.parse import quote
from uuid import uuid4

from tests.thread_app_test import ThreadAppTest
from threadcomponents.constants import CUT_OFF_NOTE
from threadcomponents.enums import ReportStatus
from threadcomponents.reports.report_exporter import ReportExporter
from threadcomponents.service.ml_svc import MLService
from threadcomponents.service.rest_svc import RestService
from threadcomponents.service.token_svc import TokenService
from threadcomponents.service.web_svc import WebService

# Made-up hashes of each length
MD5 = "0123456789abcdef" * 2
SHA1 = "0123456789abcdef" * 2 + "01234567"
SHA256 = "0123456789abcdef" * 4
SHA512 = "0123456789abcdef" * 8


class TestSentenceText(unittest.TestCase):
    """Tests for how an article's text is split into sentences."""

    @classmethod
    def setUpClass(cls):
        cls.token_svc = TokenService()
        asyncio.run(cls.token_svc.init())

    def split(self, text, **kwargs):
        sentences = self.token_svc.tokenize_sentence(text, **kwargs)
        for sentence in sentences:
            self.assertEqual(sentence["html"], sentence["text"])
        return [sentence["text"] for sentence in sentences]

    def assert_nothing_lost(self, text, sentences):
        self.assertEqual("".join("".join(sentences).split()), "".join(text.replace("<br>", " ").split()))

    def test_hashes_keep_their_neighbours(self):
        for name, value in (("md5", MD5), ("sha1", SHA1), ("sha256", SHA256), ("sha512", SHA512)):
            with self.subTest(name=name):
                text = f"The sample {name}={value}; was found on the host."
                self.assertEqual(self.split(text), [f"The sample {name}", f"={value};", "was found on the host."])

    def test_hashes_alone_on_lines_leave_no_junk(self):
        text = f"Hashes<br>{MD5}<br>{SHA256}<br>Done."
        self.assertEqual(self.split(text), ["Hashes", MD5, SHA256, "Done."])

    def test_punctuation_next_to_a_hash_is_kept_and_is_not_a_sentence(self):
        cases = {
            f"- {MD5}": [f"- {MD5}"],
            f"({MD5})": [f"({MD5})"],
            f"Files {MD5}, {SHA1}.": ["Files", f"{MD5},", f"{SHA1}."],
            f"See {MD5}.": ["See", f"{MD5}."],
            f"{MD5}; then": [f"{MD5};", "then"],
            f"**{MD5}** - {SHA1}": [f"**{MD5}** -", SHA1],
            f"sample_{MD5}.exe ran": ["sample", f"_{MD5}.", "exe ran"],
            f"203.0.113.5,{MD5}": ["203.0.113.5", f",{MD5}"],
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                sentences = self.split(text)
                self.assertEqual(sentences, expected)
                self.assert_nothing_lost(text, sentences)

    def test_hash_in_a_web_address_is_split_as_before(self):
        """The hash is split out, and the character on each side of it is left out."""
        url = f"https://files.example.test/{SHA256}/loader.bin"
        self.assertEqual(
            self.split(f"It fetched {url} next."),
            ["It fetched https://files.example.test", SHA256, "loader.bin next."],
        )
        self.assertEqual(self.split(f"Get http://e.test/{MD5}<br>Done."), ["Get http://e.test", MD5, "Done."])

    def test_ip_addresses_are_still_split_out(self):
        self.assertEqual(
            self.split("It connected to 203.0.113.5 and 2001:db8::1 for orders."),
            ["It connected to", "203.0.113.5", "and", "2001:db8::1", "for orders."],
        )

    def test_text_which_looks_like_a_tag_is_kept(self):
        for command in (
            "The actor ran net user <username> <password> /add on the host.",
            "It ran type <file> > \\\\<host>\\share\\<file> to copy data.",
            "The page held <script>alert(1)</script> and &lt;b&gt; as text.",
            "The check was if a<b and c>d in the loader.",
        ):
            with self.subTest(command=command):
                self.assertEqual(self.split(command), [command])

    def test_text_is_not_reformatted(self):
        """No markdown escapes or wrapped lines are added to a sentence."""
        text = "1) The actor used *many* tools, such as " + "a very long list of tools, " * 5 + "and_more."
        self.assertEqual(self.split(text), [text])

    def assert_split_whole(self, text):
        sentences = self.split(text)
        self.assertGreater(len(sentences), 1)
        for sentence in sentences:
            self.assertLess(len(sentence), 800)
        self.assert_nothing_lost(text, sentences)
        return sentences

    def test_long_block_is_split_at_ends_of_sentences(self):
        # No space after each full stop means the sentence tokenizer sees one sentence
        block = "The actor ran the tool; then left.) " * 40
        sentences = self.assert_split_whole(block)
        self.assertTrue(all(sentence.endswith((".)", "left.")) for sentence in sentences), sentences)

    def test_long_blocks_of_every_kind_lose_nothing(self):
        for name, text in {
            "clauses": "the actor listed files; " * 100,
            "commas": "a host, " * 300,
            "words": "word " * 500,
            "no spaces": "x" * 2000,
            "quotes": 'say "' * 400,
            "exactly 800": "a" * 799 + ".",
        }.items():
            with self.subTest(name=name):
                self.assert_split_whole(text)

    def test_hash_is_not_cut_by_splitting_a_long_block(self):
        text = "x" * 780 + "," + SHA256 + "," + "y" * 100
        self.assertIn(SHA256, "\n".join(self.split(text)))
        self.assertTrue(any(SHA256 in sentence for sentence in self.split("y" * 780 + "-" + SHA256)))

    def test_short_block_is_left_alone(self):
        text = "a " * 398 + "end"
        self.assertEqual(self.split(text), [text])

    def test_limit_gives_one_more_than_asked_for(self):
        """The caller needs to know whether there was more text than its limit."""
        text = "<br>".join(f"Line {number}" for number in range(10))
        self.assertEqual(len(self.split(text, sentence_limit=3)), 4)
        self.assertEqual(len(self.split(text, sentence_limit=10)), 10)
        self.assertEqual(len(self.split(text)), 10)


class TestReportText(ThreadAppTest):
    """Tests for what analysts see of a report's text."""

    DB_TEST_FILE = os.path.join("tests", "threadtestreporttext.db")
    LIMIT = 4

    async def analyse(self, lines, limit=LIMIT):
        """Analyses a made-up article and returns the report."""
        report = {"uid": str(uuid4()), "title": str(uuid4()), "url": "text.test", "current_status": "queue"}
        article = MagicMock()
        article.text = "\n".join(lines)
        self.create_patch(target=self.rest_svc, attribute="SENTENCE_LIMIT", new=limit)
        self.create_patch(target=WebService, attribute="map_all_html", return_value=([], article))
        self.create_patch(target=MLService, attribute="build_pickle_file", return_value=(False, {}))
        self.create_patch(target=MLService, attribute="analyze_html", new=lambda _self, _t, _m, s: self.same(s))
        self.create_patch(target=RestService, attribute="check_queue", return_value=None)
        self.rest_svc.get_queue_for_user().append(report["url"])
        await self.db.insert("reports", report)
        await self.rest_svc.start_analysis(criteria=report)
        return report

    @staticmethod
    async def same(sentences):
        return sentences

    async def page(self, report):
        response = await self.client.get("/edit/" + quote(report["title"], safe=""))
        self.assertEqual(response.status, 200)
        return await response.text()

    async def pdf_content(self, report):
        exporter = ReportExporter(services=self.web_api.report_exporter.__dict__)
        request = MagicMock()
        request.match_info = {WebService.REPORT_PARAM: report["title"]}
        return (await exporter.pdf_export(request))["content"]

    async def test_cut_off_report_says_so(self):
        report = await self.analyse([f"Line number {number}." for number in range(self.LIMIT + 1)])
        self.assertEqual(len(await self.data_svc.get_report_sentences(report["uid"])), self.LIMIT)
        page = await self.page(report)
        self.assertIn(escape(CUT_OFF_NOTE).replace("&#x27;", "&#39;"), page)
        self.assertNotIn(f"Line number {self.LIMIT}.", page)
        self.assertIn({"text": CUT_OFF_NOTE, "style": "bold"}, await self.pdf_content(report))
        # It stays after the report is rolled back
        await self.data_svc.rollback_report(report["uid"])
        self.assertTrue(await self.data_svc.is_report_cut_off(report["uid"]))

    async def test_whole_report_has_no_note(self):
        for count, limit in ((self.LIMIT, self.LIMIT), (self.LIMIT + 5, None)):
            with self.subTest(count=count, limit=limit):
                report = await self.analyse([f"Line number {number}." for number in range(count)], limit=limit)
                self.assertNotIn("The end of this report is missing", await self.page(report))
                self.assertFalse(await self.data_svc.is_report_cut_off(report["uid"]))

    async def test_tag_like_text_is_shown_and_never_run(self):
        command = "Run net user <username> <password> /add <script>alert(1)</script> now."
        report = await self.analyse([command, "<img src=x onerror=alert(2)>"])
        page = await self.page(report)
        self.assertIn("net user &lt;username&gt; &lt;password&gt; /add &lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.assertIn("&lt;img src=x onerror=alert(2)&gt;", page)
        for tag in ("<username>", "<script>alert", "<img src=x"):
            self.assertNotIn(tag, page)

    async def test_tag_like_text_survives_accepting_and_exporting(self):
        command = "Run net user <username> <password> /add now."
        report = await self.analyse([command])
        sentence = (await self.data_svc.get_report_sentences(report["uid"]))[0]
        data = {"index": "add_attack", "sentence_id": sentence["uid"], "attack_uid": "d99999"}
        self.assertLess((await self.client.post("/rest", json=data)).status, 300)

        training = await self.db.get("false_negatives", equal={"sentence_id": sentence["uid"]})
        self.assertEqual(training[0]["false_negative"], command)
        techniques = await self.data_svc.get_confirmed_techniques_for_nav_export(report["uid"])
        self.assertEqual(techniques[0]["comment"], command)
        self.assertIn(command + "\n\n", await self.pdf_content(report))

    async def test_suggested_indicator_for_a_hash(self):
        """A hash is suggested by itself, whatever punctuation is left with it."""
        lines = [MD5, f"({SHA256}).", f"- {SHA1};", f"<{MD5}>"]
        report = await self.analyse(lines, limit=None)
        sentences = await self.data_svc.get_report_sentences(report["uid"])
        self.assertEqual([sentence["text"] for sentence in sentences], lines)
        for sentence, expected in zip(sentences, [MD5, SHA256, SHA1, MD5], strict=True):
            with self.subTest(sentence=sentence["text"]):
                data = {"index": "suggest_indicator_of_compromise", "sentence_id": sentence["uid"]}
                self.assertEqual(await self.rest_svc.suggest_ioc(None, criteria=data), expected)

    async def test_suggested_indicators_beside_a_hash(self):
        """What separates a hash from another indicator is not part of that indicator's suggestion."""
        separators = (",", ";", ":", "|", "=")
        # "localhost" is suggested as 127.0.0.1, which is then refused
        others = {"evil[.]test": "evil.test", "dropper.exe": "dropper.exe", "localhost": "127.0.0.1"}
        lines, expected = [], []
        for separator in separators:
            for other, suggestion in others.items():
                lines += [f"{MD5}{separator}{other}", f"{MD5}{separator} {other}", f"{other}{separator}{SHA256}"]
                expected += [MD5, suggestion, MD5, suggestion, suggestion, SHA256]
        report = await self.analyse(lines, limit=None)
        suggested = []
        for sentence in await self.data_svc.get_report_sentences(report["uid"]):
            data = {"index": "suggest_indicator_of_compromise", "sentence_id": sentence["uid"]}
            suggested.append(await self.rest_svc.suggest_ioc(None, criteria=data))
        self.assertEqual(suggested, expected)

    async def test_sentence_saved_before_is_shown_as_it_was(self):
        """Reports analysed before now are not rewritten."""
        title, old_text = "Saved earlier", "1\\. An old sentence\n\n"
        report_id = await self.db.insert_generate_uid(
            "reports", {"title": title, "url": "old.test", "current_status": ReportStatus.IN_REVIEW.value}
        )
        data = {"report_uid": report_id, "text": old_text, "html": "1. An old sentence", "sen_index": 0}
        await self.db.insert_generate_uid("report_sentences", data)
        self.assertIn(old_text.strip(), await self.page({"title": title}))
        self.assertIn(old_text, await self.pdf_content({"title": title}))
        self.assertEqual((await self.data_svc.get_report_sentences(report_id))[0]["text"], old_text)
