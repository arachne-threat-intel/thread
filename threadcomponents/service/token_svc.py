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
# The longest sentence which is saved whole: rest_svc cuts anything longer when saving it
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
    def __split_by_hash(line):
        """
        Split a line so that each hash is in a part of its own. Returns (text, type) for each part.

        The punctuation on each side of a hash is made a part of its own, to be joined back on after IP addresses are
        split out. Around a hash which is inside a web address or file path (a word with a slash in it), the character
        on each side is left out instead.
        """
        parts, end = [], 0
        for word in re.finditer(r"\S+", line):
            in_address = "/" in word.group() or "\\" in word.group()
            for match in HASH_REGEX.finditer(line, word.start(), word.end()):
                start, after = match.span()
                # A letter on either side of a hash stays with its word
                before = start - 1 if start > end and not line[start - 1].isalnum() else start
                after_end = after + 1 if after < len(line) and not line[after].isalnum() else after
                if in_address:
                    before, after_end = max(start - 1, end), after + 1
                parts.append((line[end:before], None))
                if not in_address:
                    parts.append((line[before:start], None))
                parts.append((match.group(), "hash"))
                if not in_address:
                    parts.append((line[after:after_end], None))
                end = after_end
        parts.append((line[end:], None))
        return [(text, kind) for text, kind in parts if text]

    def __split_by_ip(self, parts):
        """
        Split the parts of a line containing an IP address. Takes and returns (text, type) for each part.
        """
        for regex in (IPV4_REGEX, IPV6_REGEX):
            split = []
            for text, kind in parts:
                if kind:
                    split.append((text, kind))
                    continue
                # The addresses are the odd-numbered items
                split += [(item, "ip" if index % 2 else None) for index, item in enumerate(regex.split(text)) if item]
            parts = split
        return parts

    @staticmethod
    def __join_punctuation(parts):
        """
        Splitting out a hash can leave punctuation on its own, such as the `;` after it, which is not a sentence. Add it
        to the text before or after it; if there is only a hash or IP address there, it goes with the hash.
        """
        runs = []  # [text, type], with punctuation which was in two parts in one
        for text, kind in parts:
            is_punctuation = not kind and "::" not in text and not any(char.isalnum() for char in text)
            kind = "punctuation" if is_punctuation else kind
            if is_punctuation and runs and runs[-1][1] == "punctuation":
                runs[-1][0] += text
            else:
                runs.append([text, kind])

        joined, waiting = [], ""  # `waiting` is punctuation which goes in front of the next part
        for index, (text, kind) in enumerate(runs):
            previous = joined[-1][1] if joined else "nothing"
            following = runs[index + 1][1] if index + 1 < len(runs) else "nothing"
            if kind != "punctuation" or "hash" not in (previous, following):
                joined.append([waiting + text, kind])
                waiting = ""
            elif previous is None or (previous == "hash" and following is not None):
                joined[-1][0] += text
            else:
                waiting = text
        return [text for text, _kind in joined]

    def __split_line(self, line):
        """
        Split a line of an article so that each hash and IP address is in a sentence of its own.
        """
        return self.__join_punctuation(self.__split_by_ip(self.__split_by_hash(line)))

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
                cut = spaces[-1] if spaces else end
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
                for part in self.__split_line(line):
                    for fragment in self.__split_by_length(part.strip()):
                        if not fragment:
                            continue
                        sentence_data = {}
                        sentence_data["html"] = fragment
                        sentence_data["text"] = " ".join(fragment.split())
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
