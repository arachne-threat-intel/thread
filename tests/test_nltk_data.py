import hashlib
import io
import os
import shutil
import tempfile
import zipfile
from unittest import IsolatedAsyncioTestCase
from unittest.mock import MagicMock, patch

import nltk
import requests

from threadcomponents.helpers import nltk_data
from threadcomponents.service.token_svc import TokenService


def make_package(files):
    """Returns the bytes of a zip file containing the given files."""
    package = io.BytesIO()
    with zipfile.ZipFile(package, "w") as opened:
        for file in files:
            opened.writestr(file, f"contents of {file}")
    return package.getvalue()


class TestNLTKData(IsolatedAsyncioTestCase):
    """A test suite for setting up the language data."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder)
        # Two small packages; the second also has files that Thread does not need
        self.downloads = {"one": make_package(["one/a"]), "two": make_package(["two/b", "two/extra", "../outside"])}
        self.packages = {
            "one": ("tokenizers", hashlib.sha256(self.downloads["one"]).hexdigest(), ["one/a"]),
            "two": ("corpora", hashlib.sha256(self.downloads["two"]).hexdigest(), ["two/b"]),
        }

    def fetch(self):
        """Runs fetch() with the test packages instead of a real download."""

        def get(url, **_kwargs):
            return MagicMock(content=self.downloads[url.rsplit("/", 1)[1].removesuffix(".zip")])

        with patch.object(nltk_data, "PACKAGES", self.packages), patch.object(requests, "get", side_effect=get):
            nltk_data.fetch(self.folder)

    def saved_files(self):
        """Returns the files saved, relative to the data folder."""
        found = [os.path.join(root, file) for root, _folders, files in os.walk(self.folder) for file in files]
        return sorted(os.path.relpath(file, self.folder).replace(os.sep, "/") for file in found)

    def test_fetch_saves_needed_files(self):
        """Tests that only the files Thread needs are saved."""
        self.fetch()
        self.assertEqual(self.saved_files(), ["corpora/two/b", "tokenizers/one/a"])
        with open(os.path.join(self.folder, "corpora", "two", "b")) as file:
            self.assertEqual(file.read(), "contents of two/b")

    def test_wrong_checksum_saves_nothing(self):
        """Tests that nothing is saved, even from the first package, if the second one is not what was expected."""
        self.downloads["two"] = make_package(["two/b"])
        with self.assertRaisesRegex(ValueError, "two package has the checksum"):
            self.fetch()
        self.assertEqual(self.saved_files(), [])

    async def test_missing_data_stops_start_up_without_a_download(self):
        """Tests that missing data gives an error saying what to run, and that nothing is requested."""
        with (
            patch.object(nltk.data, "path", [self.folder]),
            patch.object(nltk, "download") as download,
            patch.object(requests, "get") as get,
            self.assertRaisesRegex(LookupError, "python -m threadcomponents.helpers.nltk_data"),
        ):
            await TokenService().init()
        download.assert_not_called()
        get.assert_not_called()

    async def test_tokenizes_without_the_network(self):
        """Tests that text is split and cleaned using the data in place, with connections blocked."""
        with patch("socket.socket.connect", side_effect=AssertionError("A connection was made.")):
            token_svc = TokenService()
            await token_svc.init()
            text = "The group, e.g. APT1, used a script. It then stole passwords. It left."
            sentences = [sentence["html"] for sentence in token_svc.tokenize_sentence(text)]
            self.assertEqual(sentences[:2], ["The group, e.g. APT1, used a script.", "It then stole passwords."])
            self.assertEqual(await token_svc.tokenize("It then stole the passwords"), "stole password")
