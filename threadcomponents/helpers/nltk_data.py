"""Setting up the language data that Thread uses to split reports into sentences and words.

Thread never downloads this data while it is running. Get it once, from Thread's root folder, when installing:

    python -m threadcomponents.helpers.nltk_data

This downloads one fixed version of two NLTK data packages, checks their SHA-256 checksums and keeps the English files in
threadcomponents/nltk_data. For a machine with no internet access, run it on another machine and copy that folder over.

The data is downloaded and not kept in this repository because NLTK states no licence for the Punkt package.
"""

import hashlib
import io
import os
import sys
import zipfile

import nltk
import requests

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "nltk_data")
# A commit in https://github.com/nltk/nltk_data, so that the same files are always downloaded.
# To update: change the commit, download the packages from it, review what changed and update their checksums below.
SOURCE = "https://raw.githubusercontent.com/nltk/nltk_data/550b6625bcef1f2abff2ff770a5a0d272c9c6b2a/packages/"
# For each package: its folder, its checksum and the files that Thread needs from it
PACKAGES = {
    "punkt_tab": (
        "tokenizers",
        "e57f64187974277726a3417ca6f181ec5403676c717672eef6a748a7b20e0106",
        [
            "punkt_tab/README",
            "punkt_tab/english/abbrev_types.txt",
            "punkt_tab/english/collocations.tab",
            "punkt_tab/english/ortho_context.tab",
            "punkt_tab/english/sent_starters.txt",
        ],
    ),
    "stopwords": (
        "corpora",
        "48c0e52d8b52546e827f53761fb30300c0ab94f70660d28bd65ba0a86270946b",
        ["stopwords/README", "stopwords/english"],
    ),
}
# What NLTK is asked to find, to know that the data is there
REQUIRED = ("tokenizers/punkt_tab/english/", "corpora/stopwords/english")

# Data set up for NLTK in its usual places also works, but prefer the version that was checked. This is done on import,
# because models can be rebuilt by code that does not start the rest of Thread.
if DATA_DIR not in nltk.data.path:
    nltk.data.path.insert(0, DATA_DIR)


def fetch(data_dir=DATA_DIR):
    """Downloads, checks and saves the language data. Raises an error, saving nothing, if a checksum differs."""
    contents = {}
    for name, (folder, expected, files) in PACKAGES.items():
        response = requests.get(f"{SOURCE}{folder}/{name}.zip", timeout=60)
        response.raise_for_status()
        actual = hashlib.sha256(response.content).hexdigest()
        if actual != expected:
            raise ValueError(f"The {name} package has the checksum {actual}, but {expected} was expected.")
        with zipfile.ZipFile(io.BytesIO(response.content)) as package:
            for file in files:
                contents[os.path.join(data_dir, folder, *file.split("/"))] = package.read(file)

    # Like stocking up before the Northern Crater in Final Fantasy VII: have it all before setting off
    for path, data in contents.items():
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as file:
            file.write(data)


def check():
    """Raises a LookupError, with what to do about it, if any of the language data is missing."""
    for resource in REQUIRED:
        try:
            nltk.data.find(resource)
        except LookupError:
            raise LookupError(
                f"The language data `{resource}` is missing. To download it, run this from Thread's root folder: "
                "python -m threadcomponents.helpers.nltk_data"
            ) from None


if __name__ == "__main__":
    try:
        fetch()
    except (requests.RequestException, ValueError) as error:
        sys.exit(f"The language data was not set up: {error}")
    print(f"The language data is ready in {DATA_DIR}")
