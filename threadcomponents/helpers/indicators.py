"""
What counts as one indicator of compromise, and what separates two.

One indicator is a hash, IP address, domain or file name, email address, web address or file path (defanged or not),
with any label (such as `md5:`) and punctuation attached to it. A `,`, `;` or `|` separates two indicators; `:`, `=`
and brackets also do after anything which isn't a web address or file path; `/`, `-` and `_` only do between hashes.
A hash joined to other text by anything else is separated from it, unless it is in one of the other types. A closing
XML tag also separates two, and an indicator keeps the tags around it.
"""

import ipaddress
import re

# Regular expression of MD5, SHA-1, SHA-256 and SHA-512 hashes
HASH_REGEX = re.compile(
    r"(?<![a-fA-F\d])(?:[a-fA-F\d]{128}|[a-fA-F\d]{64}|[a-fA-F\d]{40}|[a-fA-F\d]{32})(?![a-fA-F\d])"
)

# Defanged characters and what they stand for
DEFANGED = [
    (re.compile(regex, re.IGNORECASE), real)
    for regex, real in (
        (r"\[(?:\.|dot)\]|\((?:\.|dot)\)|\\\.", "."),
        (r"\[://\]", "://"),
        (r"\[:\]|\(:\)", ":"),
        (r"\[(?:at|@)\]|\((?:at|@)\)", "@"),
        (r"\[/\]", "/"),
        (r"^hxxp", "http"),
    )
]
# An XML tag with no space in it, or the end of one which has (such as `type="IP">`). Names are shorter than a hash
TAG_NAME = r"[a-z_][\w-]{0,30}(?::[\w-]{1,30})?"
TAG_REGEX = re.compile(rf"""(?:</?{TAG_NAME}/?|{TAG_NAME}=["'][\w-]{{0,30}}["'])>""", re.IGNORECASE)
CLOSING_TAG = rf"(?:</{TAG_NAME}>|<{TAG_NAME}/>)"
CLOSING_TAG_REGEX = re.compile(CLOSING_TAG, re.IGNORECASE)
LONGEST_TAG = 70
# The end of a tag whose last value is quoted, such as `ip="203.0.113.5"/>`
TAG_END_REGEX = re.compile(r"""["']/>""")

# Where a word might be cut in two. Defanged characters are matched first, so that they are never cut
SEPARATOR_REGEX = re.compile(
    r"(?P<defanged>\[(?:\.|dot|:|://|at|@|/)\]|\((?:\.|dot|:|at|@)\))"
    rf"|(?P<list>[,;|]+)|(?P<tags>{CLOSING_TAG}+)|(?P<join>(?:[:=()\[\]>{{}}]|(?!{CLOSING_TAG})<)+)|(?P<slash>[/\-_]+)",
    re.IGNORECASE,
)

LABELS = (
    r"(?:md5|sha-?(?:1|256|512)?|hash|ip(?:v[46])?|domain|host(?:name)?|url|uri|file(?:name|path)?|path|e-?mail|c2|ioc)"
)
# Any quoted name is a label too, as in JSON (such as `"dst_ip":`). It is shorter than a hash, which could be quoted
QUOTE = "[\"'\u2019\u201d]"
LABEL = rf"(?:{LABELS}|[a-z_][\w-]{{0,30}}(?={QUOTE})){QUOTE}{{0,2}}[:=]"
# So is any name in front of a scheme, drive or IPv4 address (such as `server=http://`)
START_OF_ADDRESS = r"(?:[a-z][a-z\d+.-]*(?:://|\[:\]//|\[://\])|[a-z]:\\|\d{1,3}(?:\[?\.\]?\d{1,3}){3})"
NAME_OF_ADDRESS = rf"[a-z_][\w-]{{0,30}}[:=](?=[\"']?{START_OF_ADDRESS})"
# A label in front of an indicator, or one which is a word of its own
LABEL_REGEX = re.compile(rf"{LABEL}(?!//)|{NAME_OF_ADDRESS}", re.IGNORECASE)
LONE_LABEL_REGEX = re.compile(rf"\W*{LABEL}\W*", re.IGNORECASE)
DATE_REGEX = re.compile(r"(?:\d{4}([-/.])\d\d?\1\d\d?|\d\d?([-/.])\d\d?\2\d{4})(?:[T_]\S*)?|\d\d?:\d\d(?::\d\d)?Z?")

# Punctuation which can be around an indicator without being part of it
QUOTES = "\"'`\u2018\u2019\u201c\u201d"
LEADING = QUOTES + "<([{,;|=*!?>)]}\u2022\u2023\u25e6\u2043\u2013\u2014-"
TRAILING = QUOTES + ".,;:|=*!?<([{>)]}\u2013\u2014\u3001\u3002\uff0c\uff1a\uff1b"
# Punctuation which is only taken off the end of a hash, as other indicators could end with it
HASH_TRAILING = "/\\-_+&#\u2026"
BRACKETS = {")": "(", "]": "[", "}": "{", ">": "<"}

# A quote which is escaped, as in JSON inside a string
ESCAPED_QUOTE_REGEX = re.compile(r"""\\(["'])""")
# The end of a quoted value
CLOSING_QUOTE_REGEX = re.compile(rf"{QUOTE}[)\]}}]*$")

# Marks text as part of a web address or file path. The slash of an XML tag doesn't
ADDRESS_REGEX = re.compile(r"(?<!<)/(?!>)|[\\?]")
# No indicator which is followed by another one is expected to be longer than this. It stops very long words taking
# a time which grows with the square of their length
LONGEST = 2048

# The types of indicator which can't have punctuation such as `,` or `(` in them
PLAIN = ("hash", "ip", "host", "email")
HOST = r"(?:[\w-]+\.)+(?:[a-z][a-z\d-]{1,23}|7z)"
KINDS = [
    (kind, re.compile(regex, re.IGNORECASE))
    for kind, regex in (
        ("url", r"[a-z][a-z\d+.-]*://\S+"),
        ("path", r"(?:[a-z]:\\|\\\\|%\w+%\\|hk[a-z_]+\\|~?/[\w.$-]+/).*"),
        ("email", rf"[\w.+-]+@{HOST}"),
        ("host", rf"{HOST}(?::\d{{1,5}})?"),
        ("url", rf"{HOST}(?::\d+)?[/?#]\S*"),
    )
]


def __is_ip(text):
    """Whether text is an IP address, with or without a port or a network size."""
    match = re.fullmatch(r"\[([^\]]+)\](?::\d+)?|([\d.]+):\d+|([^/]+)/\d{1,3}", text)
    if match:
        text = next(group for group in match.groups() if group)
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


def get_kind(text):
    """The type of indicator which the text is, or None."""
    for regex, real in DEFANGED:
        text = regex.sub(real, text)
    if HASH_REGEX.fullmatch(text.rstrip(HASH_TRAILING)):
        return "hash"
    if __is_ip(text):
        return "ip"
    return next((kind for kind, regex in KINDS if regex.fullmatch(text)), None)


def __unescape_quotes(text):
    """Replace each escaped quote with two quotes, so that the text keeps its length."""
    return ESCAPED_QUOTE_REGEX.sub(r"\1\1", text)


def get_core(text):
    """The text without the label, XML tags and punctuation around it."""
    text = __unescape_quotes(text)

    def skip_punctuation(index):
        while index < len(text):
            tag = TAG_REGEX.match(text, index)
            if tag:
                index = tag.end()
            elif text[index] in LEADING or (text[index] == ":" and not text.startswith("::", index)):
                index += 1
            else:
                break
        return index

    start = skip_punctuation(0)
    label = LABEL_REGEX.match(text, start)
    if label:
        start = skip_punctuation(label.end())

    text = text[start:]
    end = len(text)
    # The closing brackets which have no opening one
    unopened = {close: text.count(close) - text.count(opening) for close, opening in BRACKETS.items()}
    while end and (text[end - 1] in TRAILING or TAG_END_REGEX.match(text, end - 2)):
        last = text[end - 1]
        if last == ">":
            tag_start = text.rfind("<", max(0, end - LONGEST_TAG), end)
            if tag_start >= 0 and CLOSING_TAG_REGEX.fullmatch(text, tag_start, end):
                end = tag_start
                continue
        # Keep a closing bracket which has its opening one, and the `::` at the end of an IPv6 address
        if last in BRACKETS:
            if unopened[last] <= 0:
                break
            unopened[last] -= 1
        if last == ":" and text[end - 2 : end] == "::":
            break
        end -= 1

    text = text[:end]
    # Nothing but letters and digits can be part of a hash, so take anything else off the end
    bare_hash = HASH_REGEX.match(text)
    if bare_hash and not any(char.isalnum() for char in text[bare_hash.end() :]):
        return bare_hash.group()
    return text


def __next_kind(word, start):
    """The type of indicator which starts at this point of the word, or None."""
    text = word[start : start + LONGEST]
    unquoted = text.lstrip(LEADING)
    label = LABEL_REGEX.match(unquoted)
    skip = len(text) - len(unquoted) + label.end() if label else 0
    checked = 0
    for match in SEPARATOR_REGEX.finditer(text):
        if match["defanged"] or match.start() <= skip:
            continue
        core = get_core(text[: match.start()])
        kind = get_kind(core)
        if kind:
            return kind
        checked += 1
        # An indicator is recognised before the next item of a list, and long before this many separators
        if (match["list"] and core) or checked == 32:
            return None
    return get_kind(get_core(text))


def split_word(word):
    """
    Split a word (text with no spaces) into the indicators listed in it. Returns the (start, end) of each part; the
    parts join up to the whole word.
    """
    if not any(char.isalnum() for char in word) or get_kind(get_core(word)) in ("ip", "hash"):
        return [(0, len(word))]
    word = __unescape_quotes(word)

    starts = [0]
    item_end = re.compile(r"[,;|]|$")
    for match in SEPARATOR_REGEX.finditer(word):
        start, end = starts[-1], match.end()
        if match["defanged"] or match.start() <= start or end == len(word):
            continue
        kind, before = None, ""
        # Hashes, IP addresses, host names, email addresses and dates are all shorter than this
        if match.start() - start <= 400:
            # Labels and tags stay with what comes after them
            if LONE_LABEL_REGEX.fullmatch(word, start, end) or not get_core(word[start:end]):
                continue
            before = get_core(word[start : match.start()])
            kind = get_kind(before)

        if match["list"]:
            in_quotes = kind and CLOSING_QUOTE_REGEX.search(word, max(start, match.start() - 9), match.start())
            cut = kind in PLAIN or in_quotes or __next_kind(word, end)
        elif match["tags"]:
            cut = kind or __next_kind(word, end)
        elif match["slash"]:
            cut = kind == "hash" and __next_kind(word, end) == "hash"
        else:
            is_date = DATE_REGEX.fullmatch(before)
            # A part too long to be checked is taken to be an address
            too_long = match.start() - start > LONGEST
            is_address = too_long or (not is_date and ADDRESS_REGEX.search(word, start, match.start()))
            cut = kind == "hash"
            # Only look at what follows if it could make a difference
            if not cut and (kind in PLAIN or is_date or (not is_address and HASH_REGEX.search(word, end, end + 200))):
                following = __next_kind(word, end)
                cut = (following and (kind in PLAIN or is_date)) or (following == "hash" and not is_address)
            # Not inside an IP address, such as `::ffff:203.0.113.5`
            if cut and match.start() - start <= 64:
                whole = item_end.split(word[start : start + 64], maxsplit=1)[0]
                cut = get_kind(get_core(whole)) != "ip"
        if cut:
            starts.append(end)

    return list(zip(starts, [*starts[1:], len(word)]))


def is_row(words):
    """
    Whether a line is a row of a table: nothing but indicators, their labels, dates and punctuation. `words` has the
    text of each part of the line, and whether only a space comes after it.
    """
    previous = None
    for text, space_after in words:
        core = get_core(text)
        kind = get_kind(core)
        # A path with spaces in it, such as `C:\Program Files`, isn't a row
        if previous and kind != "hash":
            return False
        previous = None
        if not any(char.isalnum() for char in core) or LONE_LABEL_REGEX.fullmatch(text) or DATE_REGEX.fullmatch(core):
            continue
        if not kind:
            return False
        if kind == "path" and space_after and not re.search(r"\.\w{1,5}$", core):
            previous = core
    return True


def get_lone_indicator(text):
    """The indicator which a sentence consists of, without what is around it, or None if there is more to it."""
    found = []
    for word in text.split():
        for start, end in split_word(word):
            part = word[start:end]
            core = get_core(part)
            if (
                not any(char.isalnum() for char in core)
                or LONE_LABEL_REGEX.fullmatch(part)
                or DATE_REGEX.fullmatch(core)
            ):
                continue
            if not get_kind(core):
                return None
            found.append(core)
    return found[0] if len(found) == 1 else None
