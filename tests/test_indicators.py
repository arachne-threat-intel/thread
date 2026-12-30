"""Tests for how indicators of compromise which are listed together are told apart."""

import asyncio
import itertools
import unittest
from unittest.mock import patch

from threadcomponents.helpers.indicators import get_kind, get_lone_indicator, split_word
from threadcomponents.service.token_svc import TokenService

# Made-up hashes of each length
MD5 = "0123456789abcdef" * 2
SHA1 = MD5 + "01234567"
SHA256 = MD5 + MD5
HASHES = {"md5", "sha1", "sha256"}

# Each type of indicator, with a label which might be in front of it
INDICATORS = {
    "md5": (MD5, "md5:"),
    "sha1": (SHA1, "sha1="),
    "sha256": (SHA256, "sha256="),
    "ipv4": ("203.0.113.5", "ip:"),
    "ipv4 defanged": ("203.0.113[.]6", "ip="),
    "ipv6": ("2001:db8::1", "ip:"),
    "domain": ("files.example.test", "domain:"),
    "domain defanged": ("evil[.]example[.]test", "domain="),
    "url": ("https://files.example.test/a/b.bin", "url:"),
    "url defanged": ("hxxps://files[.]example[.]test/a/b", "url="),
    "url with hash": (f"https://files.example.test/{MD5}/l.bin", "url:"),
    "url with hash defanged": (f"hxxp://evil[.]test/{SHA256}", "url="),
    "url with ip": ("http://203.0.113.7/a", "url:"),
    "windows path": ("C:\\Temp\\a.exe", "path="),
    "unix path": ("/tmp/x/run.sh", "path:"),
    "path with hash": (f"C:\\Temp\\{MD5}\\a.dll", "path="),
    "file": ("loader.exe", "file:"),
    "file with hash": (f"{MD5}.exe", "file="),
    "email": ("bad@example.test", "email:"),
    "email defanged": ("bad[@]example[.]test", "email="),
}
ADDRESSES = {name for name in INDICATORS if "url" in name or "path" in name}
SEPARATORS = {
    "comma": ",",
    "semicolon": ";",
    "pipe": "|",
    "slash": "/",
    "tab": "\t",
    "colon": ":",
    "equals": "=",
    "brackets": "()",
    "space": " ",
}


def refang(text):
    return text.replace("[.]", ".").replace("[@]", "@").replace("hxxp", "http")


def build_line(first, second, separator, spaced, labels, date):
    """A line with two indicators in it."""
    values = [(label if labels else "") + value for value, label in (INDICATORS[first], INDICATORS[second])]
    mark = SEPARATORS[separator]
    if separator == "brackets":
        line = values[0] + (" " if spaced else "") + f"({values[1]})"
    elif spaced and mark.strip():
        line = f" {mark} ".join(values)
    else:
        line = mark.join(values)
    if date:
        after_date = " " if spaced or not mark.strip() else "," if separator == "brackets" else mark
        line = "2026-12-30" + after_date + line
    return line


def cannot_be_told_apart(first, second, separator, spaced, labels, date):
    """Whether two indicators which are written with no space could be read as one."""
    if spaced:
        return False
    if separator == "slash":
        return date or not {first, second} <= HASHES
    if separator in ("colon", "equals", "brackets") and first in ADDRESSES:
        return True
    # These could be one IPv6 address
    return separator == "colon" and not labels and first == "ipv6" and second in ("ipv4", "ipv4 defanged")


class TestListedIndicators(unittest.TestCase):
    """Tests every type of indicator beside every other type."""

    @classmethod
    def setUpClass(cls):
        cls.token_svc = TokenService()
        asyncio.run(cls.token_svc.init())

    def split(self, line):
        sentences = [sentence["text"] for sentence in self.token_svc.tokenize_sentence(line)]
        self.assertEqual("".join("".join(sentences).split()), "".join(line.split()), "Text was lost")
        return sentences

    def test_every_pair_of_indicators(self):
        options = itertools.product(SEPARATORS, (False, True), (False, True), (False, True))
        for separator, spaced, labels, date in options:
            # A tab or a space is the same with "spaces around it"
            if spaced and not SEPARATORS[separator].strip():
                continue
            for first, second in itertools.product(INDICATORS, INDICATORS):
                line = build_line(first, second, separator, spaced, labels, date)
                sentences = self.split(line)
                if cannot_be_told_apart(
                    first, second, separator, spaced or not SEPARATORS[separator].strip(), labels, date
                ):
                    # Left whole, apart from a date in front
                    if sentences != [line] and not (len(sentences) == 2 and sentences[0].startswith("2026")):
                        self.fail(f"{line!r} was cut: {sentences}")
                else:
                    found = [refang(get_lone_indicator(sentence) or "") for sentence in sentences]
                    expected = [refang(INDICATORS[first][0]), refang(INDICATORS[second][0])]
                    if [indicator for indicator in found if indicator] != expected:
                        self.fail(f"{line!r} gave {sentences}")

    def test_longer_rows(self):
        url = f"https://e.test/file/{SHA256}"
        cases = {
            f"https://e.test/a,md5={MD5},sha1={SHA1}": ["https://e.test/a", MD5, SHA1],
            f"MD5:{MD5},https://e.test/a": [MD5, "https://e.test/a"],
            f"C:\\Temp\\a.exe;MD5:{MD5}": ["C:\\Temp\\a.exe", MD5],
            f"2026/01/02,203.0.113.5,md5:{MD5}": ["203.0.113.5", MD5],
            f"{SHA256},{url},203.0.113.5": [SHA256, url, "203.0.113.5"],
            f"https://e.test/{MD5};{SHA1}": [f"https://e.test/{MD5}", SHA1],
            f"| {MD5} | evil.test | 203.0.113.5 |": [MD5, "evil.test", "203.0.113.5"],
            f"2026-12-30 12:30 evil.test {MD5}": ["evil.test", MD5],
            "IP: 203.0.113.5 Domain: evil.test": ["203.0.113.5", "evil.test"],
            "evil[.]test,dropper": ["evil.test"],
            f"evil[.]test:{MD5}": ["evil.test", MD5],
            f"evil[.]test({MD5})": ["evil.test", MD5],
            f"evil.exe:{MD5}": ["evil.exe", MD5],
            f"{MD5}-{SHA1}_{SHA256}": [MD5, SHA1, SHA256],
            "HKLM\\Software\\Run,evil.exe": ["HKLM\\Software\\Run", "evil.exe"],
            "evil[.]test:8080 bad.test:443": ["evil.test:8080", "bad.test:443"],
            f"evil[.]test:8080,{MD5}": ["evil.test:8080", MD5],
        }
        for line, expected in cases.items():
            with self.subTest(line=line):
                found = [refang(get_lone_indicator(sentence) or "") for sentence in self.split(line)]
                self.assertEqual([indicator for indicator in found if indicator], expected)

    def test_json_and_xml_without_spaces(self):
        cases = {
            '{"c2":"http://e.test/a","dst_ip":"203.0.113.5"}': ["http://e.test/a", "203.0.113.5"],
            f'{{"name":"C:\\T\\a.exe","sha1":"{SHA1}","md5":"{MD5}"}}': ["C:\\T\\a.exe", SHA1, MD5],
            f'{{"urls":["http://e.test/a","http://e.test/b"],"md5":"{MD5}"}}': [
                "http://e.test/a",
                "http://e.test/b",
                MD5,
            ],
            f'{{"{MD5}":"loader.exe"}}': [MD5, "loader.exe"],
            f"<md5>{MD5}</md5><sha1>{SHA1}</sha1><sha256>{SHA256}</sha256>": [MD5, SHA1, SHA256],
            f"<url>http://e.test/a</url><ip>203.0.113.5</ip><md5>{MD5}</md5>": ["http://e.test/a", "203.0.113.5", MD5],
            f"<ioc><file>C:\\T\\a.exe</file><ip>203.0.113.5</ip></ioc><h>x-{MD5}</h>": [
                "C:\\T\\a.exe",
                "203.0.113.5",
                MD5,
            ],
            '<Content type="IP">203.0.113.5</Content>': ["203.0.113.5"],
            '<item ip="203.0.113.5"/>': ["203.0.113.5"],
            "server=http://e.test/a,dst=203.0.113.5": ["http://e.test/a", "203.0.113.5"],
            "203.0.113.5<br/>evil.test<br/>bad.test": ["203.0.113.5", "evil.test", "bad.test"],
            '{"url":"http://e.test/a","id":"x","ip":"203.0.113.5"}': ["http://e.test/a", "203.0.113.5"],
            f'{{\\"url\\":\\"http://e.test/a\\",\\"md5\\":\\"{MD5}\\"}}': ["http://e.test/a", MD5],
            f"{{\u201curl\u201d:\u201chttp://e.test/a\u201d,\u201cmd5\u201d:\u201c{MD5}\u201d}}": [
                "http://e.test/a",
                MD5,
            ],
        }
        for line, expected in cases.items():
            with self.subTest(line=line):
                found = [get_lone_indicator(sentence) for sentence in self.split(line)]
                self.assertEqual([indicator for indicator in found if indicator], expected)

    def test_ip_address_with_a_name_and_a_port_or_size(self):
        """As in a firewall log, where the port can come after a slash."""
        for line, expected in {
            "src=203.0.113.5/52344": ["203.0.113.5"],
            "(inside:203.0.113.5/443)": ["203.0.113.5/443"],
            "dst=203.0.113.0/24,src=203.0.113.5/443": ["203.0.113.0/24", "203.0.113.5/443"],
        }.items():
            with self.subTest(line=line):
                found = [get_lone_indicator(sentence) for sentence in self.split(line)]
                self.assertEqual([indicator for indicator in found if indicator], expected)

    def test_punctuation_after_a_hash_is_not_suggested(self):
        for end in (":::", "~", "@", "...", "/", '"}'):
            with self.subTest(end=end):
                self.assertEqual(get_lone_indicator(MD5 + end), MD5)

    def test_hashes_joined_by_other_characters(self):
        for mark in ("+", "&", "#", "*", "\u2014", "\u3001", "\uff0c", "\uff1b", "\u2026"):
            line = f"{MD5}{mark}{SHA1}"
            with self.subTest(line=line):
                self.assertEqual([get_lone_indicator(sentence) for sentence in self.split(line)], [MD5, SHA1])
        self.assertEqual(self.split(f"sha256-{SHA256}"), ["sha256-", SHA256])
        self.assertEqual(self.split(f"\u691c\u4f53{MD5}\u3067\u3059"), ["\u691c\u4f53", MD5, "\u3067\u3059"])

    def test_long_lists_are_quick(self):
        """The time for each item of a list doesn't depend on how many follow it."""
        with patch("threadcomponents.helpers.indicators.get_kind", wraps=get_kind) as kinds:
            split_word("a.b," * 1000)
        self.assertLess(kinds.call_count, 5000)

    def test_one_indicator_stays_whole(self):
        for text in (
            f"https://files.example.test/a;jsessionid={MD5}",
            "https://files.example.test/p?a=1,2&b=x",
            "https://en.example.test/wiki/A_(b)",
            "http://[2001:db8::1]:8080/a",
            "::ffff:203.0.113.5",
            "fe80::",
            "203.0.113.0/24",
            "203.0.113.5:443",
            "https://files.example.test/<id>",
            "C:\\Users\\<user>\\a.exe",
            "http://203.0.113.5/52344",
            f"md5: {MD5}",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.split(text), [text])

    def test_prose_is_not_broken_up(self):
        for text in (
            "The actor used cmd.exe, powershell.exe and whoami.",
            "It used Node.js, then e.g. evil.test.",
            "It mapped to T1059.001,T1105 in the loader.",
            "It ran C:\\Program Files\\a.exe",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.split(text), [text])
