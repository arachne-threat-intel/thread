import logging
import re

import nltk
from nltk.corpus import stopwords
from nltk.stem import SnowballStemmer
from nltk.tokenize import PunktTokenizer

# Abbreviated words for sentence-splitting
ABBREVIATIONS = {"dr", "vs", "mr", "mrs", "ms", "prof", "inc", "fig", "e.g", "i.e", "u.s"}

# Regular expression of MD5, SHA-1, SHA-256 and SHA-512 hashes, for indicators of compromise
HASH_REGEX = re.compile(
    r"(?<![a-fA-F\d])(?:[a-fA-F\d]{128}|[a-fA-F\d]{64}|[a-fA-F\d]{40}|[a-fA-F\d]{32})(?![a-fA-F\d])"
)
IPV4_REGEX = re.compile(
    r"""
        (?:^|
            (?![^\d\.])
        )
        (
            (?:
                (?:[1-9]?\d|1\d\d|2[0-4]\d|25[0-5])
                [\[\(\\]*?\.[\]\)]*?
            ){3}
            (?:[1-9]?\d|1\d\d|2[0-4]\d|25[0-5])
        )
        (?:(?=[^\d\.])|$)
    """,
    re.VERBOSE,
)
IPV6_REGEX = re.compile(r"\b((?:[a-f0-9]{1,4}:|:){2,7}(?:[a-f0-9]{1,4}|:))\b", re.IGNORECASE | re.VERBOSE)
# The longest sentence which is saved whole: rest_svc cuts anything longer when saving it. A sentence's HTML is the same
# string, and so is within its own, larger, limit
MAX_TEXT_LENGTH = 799
# Where to break a sentence which is too long, best first
BREAK_REGEXES = [re.compile(regex) for regex in (r"""[.!?]["')\]]*\s""", r";\s", r",\s", r"\s")]
logger = logging.getLogger(__name__)


class TokenService:
    """
    Service to tokenize the sentences of an article.
    """

    def __init__(self):
        self.tokenizer_sen = None

    def __rejoin_defanged(self, sentences):
        """
        There are times when the [dot] mistakenly splits a defanged IP/domain.
        If this is the case, rejoin them in one sentence.
        """
        corrected_sentences = []
        previous_sentence = sentences[0]

        # Don't continue if there aren't later sentences to compare to
        if not sentences[1:]:
            return sentences

        for sentence in sentences[1:]:
            if previous_sentence.endswith("[.") and sentence.startswith("]"):
                previous_sentence += sentence
            else:
                corrected_sentences.append(previous_sentence)
                previous_sentence = sentence

        # The loop is still holding the last sentence
        corrected_sentences.append(previous_sentence)
        return corrected_sentences

    @staticmethod
    def __split_by_indicator(line):
        """
        Split a line so that hashes and IP addresses are in sentences of their own. No text is removed.
        A hash keeps whatever is attached to it, such as `md5=` or a `;`, so that nothing is cut apart.
        """
        spans = [match.span() for match in re.finditer(r"\S+", line) if HASH_REGEX.search(match.group())]
        for regex in (IPV4_REGEX, IPV6_REGEX):
            for match in regex.finditer(line):
                start, end = match.span(1)
                if not any(start < other_end and other_start < end for other_start, other_end in spans):
                    spans.append((start, end))

        parts, part_start = [], 0
        for end in sorted({position for span in spans for position in span} | {len(line)}):
            if any(char.isalnum() for char in line[part_start:end]):
                parts.append([part_start, end])
                part_start = end
            # Punctuation on its own is not a sentence: it stays with the part before it, or else the part after it
            elif parts:
                parts[-1][1] = part_start = end

        return [line[start:end] for start, end in parts] or [line]

    @staticmethod
    def __split_by_length(text):
        """
        Split a sentence which is too long to be saved whole. Breaks at the end of a sentence if possible, then at
        other punctuation, then at a space.
        """
        parts = []
        while len(text) > MAX_TEXT_LENGTH:
            end, cut = MAX_TEXT_LENGTH, None
            for regex in BREAK_REGEXES:
                # Don't leave a very short part behind if there is a later place to break
                cuts = [match.end() for match in regex.finditer(text[: end + 1]) if match.end() > end // 2]
                if cuts:
                    cut = cuts[-1]
                    break
            if cut is None:
                spaces = [match.end() for match in BREAK_REGEXES[-1].finditer(text[: end + 1])]
                # With no spaces at all, cut at the limit, but before a hash rather than through it
                split_hash = [m.start() for m in HASH_REGEX.finditer(text) if 0 < m.start() < end < m.end()]
                cut = spaces[-1] if spaces else min(split_hash, default=end)
            parts.append(text[:cut].strip())
            text = text[cut:].strip()

        return [*parts, text]

    def tokenize_sentence(self, data, sentence_limit=None):
        """
        Split an article into sentences.

        :param data: the article's plain text, with <br> in place of line breaks. It is not read as HTML, so text which
            looks like a tag is kept. Anything which shows a sentence on a web page must escape it.
        :param sentence_limit: if given, stop after one sentence more than this, so the caller can tell that there was
            more text than the limit
        """
        sentences = []
        for current in self.__rejoin_defanged(self.tokenizer_sen.tokenize(data)):
            if sentence_limit and (len(sentences) > sentence_limit):
                break
            # Further split by break tags as this might misplace highlighting in the front end
            no_breaks = [x for x in current.split("<br>") if x]
            for line in no_breaks:
                for part in self.__split_by_indicator(line):
                    for fragment in self.__split_by_length(part.strip()):
                        if not fragment:
                            continue
                        sentence_data = {}
                        sentence_data["html"] = fragment
                        sentence_data["text"] = fragment
                        sentence_data["ml_techniques_found"] = []
                        sentence_data["reg_techniques_found"] = []
                        sentences.append(sentence_data)
        return sentences[: sentence_limit + 1] if sentence_limit else sentences

    @staticmethod
    async def tokenize(s):
        """Function to remove stopwords from a sentence and return a list of words to match"""
        word_list = re.findall(r"\w+", s.lower())
        filtered_words = [word for word in word_list if word not in stopwords.words("english")]
        """Perform NLP Lemmatization and Stemming methods"""
        lemmed = []
        stemmer = SnowballStemmer("english")
        for i in filtered_words:
            lemmed.append(stemmer.stem(str(i)))
        return " ".join(lemmed)

    async def init(self):
        await self.check_packs()

        self.tokenizer_sen = PunktTokenizer()
        try:
            self.tokenizer_sen._params.abbrev_types.update(ABBREVIATIONS)
        except AttributeError:
            pass

    async def check_packs(self):
        try:
            nltk.data.find("tokenizers/punkt_tab/english/")
            logger.info("[*] Found punkt_tab")
        except LookupError:
            logger.warning("Could not find the punkt_tab pack, downloading now")
            nltk.download("punkt_tab")

        try:
            nltk.data.find("corpora/stopwords")
            logger.info("[*] Found stopwords")
        except LookupError:
            logger.warning("Could not find the stopwords pack, downloading now")
            nltk.download("stopwords")
