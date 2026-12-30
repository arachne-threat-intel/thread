"""
Reads the article out of a web page: all of its text, in page order and once each, without the menus, related posts,
newsletter forms, cookie notices and footers around it.

It works in three steps:
1. leave out what is never part of an article, going by tags, roles, class names and headings such as "Related posts";
2. find the element with the most paragraph text, then walk up from it and keep the neighbouring elements which also
   hold text. Many sites split one article into several boxes and put the indicators of compromise in the last one, so
   keeping a single element loses the end of the report;
3. turn what is left into lines of plain text. A table row is one line, so a hash stays beside its description.

The page is untrusted. Only plain text and http(s) image addresses come out of here and nothing here makes a request.
Each step goes through the page a fixed number of times and the size of the page is limited, so no page can hold Thread
up for long.
"""

import re
from itertools import islice
from urllib.parse import urljoin, urlparse

from lxml import etree, html


def _names(names):
    return set(names.split())


# What a piece of the article can be shown as
HEADER, LIST_ITEM, PARAGRAPH, IMAGE = "header", "li", "p", "img"

# Only this many of a page's elements are read, so that no page can be made slow to read. Most have a few thousand
MAX_ELEMENTS = 100_000
# The database cuts text at 800 characters, and a cut address would not load
MAX_IMAGE_URL_LENGTH = 800
# Text of table cells which span rows is repeated on each row: how long it can be, and how much to repeat in one page
MAX_REPEATED_CELL_LENGTH, MAX_REPEATED_TEXT = 100, 100_000
# A paragraph this long which was already read is a second copy, such as one for small screens
MIN_DUPLICATE_LENGTH = 80
CELL_SEPARATOR = " | "
# How much of an element is read to check its heading or what it starts with. Headings inside headings would otherwise
# have the same text read over and over
MAX_CHECKED_LENGTH = 10_000

HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
# Elements which sit inside a line of text. Any other element starts a new line
INLINE_TAGS = _names(
    "a abbr acronym b bdi bdo big cite code data del dfn em font i ins kbd label mark q s samp small span strike strong "
    "sub sup time tt u var wbr button"
)
# Elements which are one part of something larger
PART_TAGS = {"p", "li", "td", "th", "tr", "dd", "dt", "blockquote", "pre", *HEADINGS}
# Elements with nothing to read in them
SILENT_TAGS = _names(
    "script style noscript template iframe object embed applet svg math canvas audio video button input select "
    "textarea head map"
)
# Elements and roles which are found around an article
SURROUNDING_TAGS = {"nav", "footer", "aside", "dialog", "menu", "form"}
SURROUNDING_ROLES = _names("navigation banner contentinfo complementary search dialog alertdialog menu menubar toolbar")
# The same, going by the words in the class or ID. Only for these elements: inside a code sample, "comment" is a colour
NAMED_TAGS = _names("div section aside ul ol dl header p table li")
SURROUNDING_NAMES = re.compile(
    r"\b(?:nav|navbar|navigation|menu|submenu|megamenu|dropdown|breadcrumbs?|footer|cookies?|consent|gdpr|onetrust|"
    r"newsletters?|subscribe|subscription|signup|share|sharing|sharedaddy|addtoany|social(?! engineering\b)|socials|"
    r"related|recommended|sidebar|comments?|respond|disqus|promo|promos|promotion|advert|adverts|"
    r"advertisement|ads?|popup|modal|pagination|pager|taboola|outbrain|byline|bio|authors?|meta|credits?|teasers?|"
    r"tags|banner|print|cta|skip|copyright|disclaimer|imprint)\b"
)
# Parts of a report have these names too, so a box with one is only left out when it is mostly links to other pages. The
# advice in a report often links to a page about each setting
UNSURE_NAMES = re.compile(
    r"\b(?:recommendations?|recommended (?:actions?|controls?|mitigations?|remediations?|steps)"
    r"|related (?:activity|attacks?|campaigns?|indicators?|infrastructure|iocs?|malware|techniques?|ttps?))\b"
)
SURROUNDING_HEADINGS = re.compile(
    r"(?:(?:related|recommended|similar|popular|trending|latest|recent|more|other|further)\s(?:\w+\s){0,2}?"
    r"(?:posts?|blogs?|articles?|stories|reading|reads?)\b"
    r"|(?:related|recommended|more|latest)\s(?:content|news|resources|insights|topics)\b"
    r"|more (?:from|like this|in this|on this)\b|you (?:may|might) (?:also )?(?:like|enjoy|be interested)"
    r"|(?:read|up|what's) next\b|share (?:this|on)\b|subscribe(?:$| (?:to|for|now|today))|sign up (?:to|for|now|today)\b"
    r"|(?:join|get) (?:our|the) (?:newsletter|mailing list)|stay (?:up to date|informed|connected|in touch)|follow us\b"
    r"|table of contents$|leave a (?:reply|comment)|comments?$|about the authors?$|tags?:?$|(?:keep|continue) reading$)",
    re.IGNORECASE,
)
# Headings which can also start a part of the report, such as "More from the loader" or "Recent posts by the actor". What
# follows one of these is only left out when it links to other pages
UNSURE_HEADINGS = re.compile(
    r"more (?:from|in this|on this)\b|share on\b"
    r"|(?:related|recommended|similar|popular|trending|latest|recent|more|other|further)\s(?:\w+\s){0,2}?"
    r"(?:posts?|blogs?|articles?|stories|reading|reads?|content|news|resources|insights|topics)\s+(?!(?:like|you|for you|to)\b)\w",
    re.IGNORECASE,
)
INDICATOR_HEADINGS = re.compile(
    r".{0,40}?\b(?:iocs?|indicators?(?: of (?:compromise|attack))?)(?:\s?\([^)]*\))?:?$", re.IGNORECASE
)
NOTICES = re.compile(
    r"(?:copyright\b|\u00a9|all rights reserved|(?:we|(?:this|our) (?:web)?site) uses? cookies|by continuing to use)",
    re.IGNORECASE,
)
# A hash, or an address written so that it can't be clicked
INDICATOR = re.compile(
    r"\b(?:[0-9a-fA-F]{32}|[0-9a-fA-F]{40}|[0-9a-fA-F]{64}|[0-9a-fA-F]{128})\b|\[(?:\.|:|dot)\]|\bhxxp", re.IGNORECASE
)
# The text of a link which is only an address, such as "198.51.100.4" or "update.example.org/a"
ADDRESS = re.compile(r"(?:https?://)?[\w-]+(?:\.[\w-]+)+(?::\d+)?(?:/\S*)?")
# A link which names a technique or a vulnerability: one to a page of ATT&CK or a CVE list, or with only its number and
# perhaps its name. These are often in lists where each whole line is a link
REFERENCE_PAGE = re.compile(
    r"https?://(?:www\.)?(?:attack\.mitre\.org|nvd\.nist\.gov|cve\.org|cve\.mitre\.org)/\w", re.IGNORECASE
)
REFERENCE = re.compile(
    r"TA?\d{4}(?:\.\d{3})?(?:\W.{0,80})?|.{0,80}\(TA?\d{4}(?:\.\d{3})?\)|CVE-\d{4}-\d{4,}(?:\s?\([^)]{0,80}\))?"
)
# In a class, "has-sidebar", "no-sidebar" and "content-with-sidebar" say what is near an element and not what it is.
# "print:my-4" is a style for paper, though "print:hidden" and "no-print" are put on share buttons and the like
_NOT_A_NAME = re.compile(r"\b(?:has|with|without)-\S+|\bno-(?!print)\S+|\bprint:(?!hidden)")
# Notices whose ID can be the same as their heading
NOTICE_IDS = re.compile(
    r"cookies? (?:notice|policy|consent|settings|preferences|banner)|(?:our )?newsletter(?: (?:sign ?up|subscription|form))?"
)
_WORD_BREAK = re.compile(r"[^A-Za-z]+|(?<=[a-z])(?=[A-Z])")
_SPACES = re.compile(r"\s+")


def read_article(page, base_url=""):
    """
    Function to read the article in a web page.
    :param page: the page's HTML, as a string or bytes.
    :param base_url: the page's address, to complete the addresses of its images.
    :return: a list of (tag, text) in page order. The text is plain text, or the address of the image for an "img".
    """
    page_root = _parse(page)
    if page_root is None:
        return []
    body = page_root.find("body")
    root = page_root if body is None else body
    base_url = _base_url(page_root, base_url)
    _shorten(root)
    left_out = _find_surroundings(root)
    root = _find_article(root, left_out)
    writer = _Writer(base_url, left_out)
    writer.write(root)
    return writer.blocks


def _parse(page):
    """Returns the root element of a page, or None if there is nothing to read."""
    encoding = None
    if isinstance(page, str):
        # lxml refuses a string which declares its own encoding, so give it bytes
        page, encoding = page.encode("utf-8", errors="replace"), "utf-8"
    page = page.replace(b"\x00", b"")
    if not page.strip():
        return None
    parser = html.HTMLParser(encoding=encoding, remove_comments=True, remove_pis=True)
    try:
        return html.document_fromstring(page, parser=parser)
    except (etree.LxmlError, ValueError):
        return None


def _base_url(root, page_url):
    """Returns the address which the addresses in a page start from. A page can give one other than its own."""
    base = next((element for element in root.iter("base") if element.get("href")), None)
    try:
        return page_url if base is None else urljoin(page_url, base.get("href").strip())
    except ValueError:
        return page_url


def _shorten(root):
    """Function to remove everything after the first MAX_ELEMENTS elements of a page."""
    last = next(islice(root.iter(), MAX_ELEMENTS, None), None)
    while last is not None and last is not root:
        parent = last.getparent()
        del parent[parent.index(last) + 1 :]
        last = parent


def _line(element):
    """Returns the text of an element as one line, or the start of it if it is very long."""
    parts, length = [], 0
    for part in element.itertext():
        parts.append(part[: MAX_CHECKED_LENGTH - length])
        length += len(parts[-1])
        if length >= MAX_CHECKED_LENGTH:
            break
    return " ".join("".join(parts).split())


def _is_indicator(text):
    return text is not None and INDICATOR.search(text) is not None


def _is_reference(link, line):
    return REFERENCE_PAGE.match(link.get("href").strip()) is not None or REFERENCE.fullmatch(line) is not None


def _is_in_sentence(before, after):
    """Whether a sentence goes on around a link, from the text directly before and after it."""
    before, after = (before or "").rstrip()[-1:], (after or "").lstrip()[:1]
    return before.islower() or before == "," or after.islower() or after == ","


def _length(text):
    return len(" ".join(text.split())) if text else 0


class _Measures:
    """How much text each element holds, counted in one pass from the innermost elements out."""

    def __init__(self, root, left_out):
        self.text, self.links, self.score = {}, {}, {}
        self.link_count, self.linked_headings, self.menus = {}, {}, {}
        # How many links in each element are in the middle of a sentence
        self.sentence_links = {}
        # Whether each element holds a table, a code sample or a heading such as "IOCs", and a hash or defanged address
        self.data, self.indicators = {}, {}
        # How many links in each element name a technique or vulnerability
        self.references = {}
        # Nothing inside an element which is left out is measured
        self.elements, waiting = [], [root]
        while waiting:
            element = waiting.pop()
            self.elements.append(element)
            if element not in left_out:
                waiting.extend(reversed(element))
        for element in reversed(self.elements):
            self._measure(element, element in left_out)

    def _measure(self, element, is_left_out):
        # "line" is the text directly in this element, which is what makes it a paragraph
        text = line = 0 if is_left_out else _length(element.text)
        links, link_count, score, linked_headings, data, indicators = 0, 0, 0.0, 0, False, False
        references = sentence_links = 0
        if not is_left_out:
            data = element.tag in ("table", "pre")
            # Text by text, as joining the cells of a table would run a hash into the word beside it
            indicators = _is_indicator(element.text)
            before = element.text
            for child in element:
                tail = _length(child.tail)
                text += self.text[child] + tail
                links += self.links[child]
                link_count += self.link_count[child]
                score += self.score[child]
                linked_headings += self.linked_headings[child]
                references += self.references[child]
                if child.tag in INLINE_TAGS and _is_in_sentence(before, child.tail):
                    sentence_links += self.link_count[child]
                else:
                    sentence_links += self.sentence_links[child]
                before = child.tail
                data = data or self.data[child]
                indicators = indicators or self.indicators[child] or _is_indicator(child.tail)
                line += tail
                if child.tag in INLINE_TAGS:
                    line += self.text[child] - self.links[child]
            # A list of hashes, addresses or techniques is not a menu, even when each one links to a page about it
            if element.tag == "a" and element.get("href") and not indicators:
                name = _line(element) if 0 < text < 300 else ""
                if _is_reference(element, name):
                    references = 1
                elif not ADDRESS.fullmatch(name):
                    links, link_count = text, 1
                    if not linked_headings and next(element.iterdescendants(*HEADINGS), None) is not None:
                        linked_headings = 1
            elif element.tag in HEADINGS:
                line = 0
                if links and all("#" in (a.get("href") or "#") for a in islice(element.iter("a"), 10)):
                    # The heading links to itself, so that readers can copy its address
                    links = link_count = 0
                linked_headings = int(text > 0 and links > 0.8 * text)
                # A heading which is a link, or is in one, is more likely to be the title of another report
                if 0 < text < 80 and not links and INDICATOR_HEADINGS.match(_line(element)):
                    data = data or next(element.iterancestors("a"), None) is None
            if element.tag not in INLINE_TAGS and line >= 25:
                score += 1 + min(line / 100, 5)
        self.text[element], self.links[element], self.score[element] = text, links, score
        self.link_count[element], self.linked_headings[element] = link_count, linked_headings
        self.references[element], self.sentence_links[element] = references, sentence_links
        self.data[element], self.indicators[element] = data and text > 0, indicators
        if element.tag in ("ul", "ol") and self.is_menu(element):
            self.menus[element] = text
        else:
            self.menus[element] = 0 if is_left_out else sum(self.menus[child] for child in element)

    def plain_text(self, element):
        return self.text[element] - self.links[element]

    def link_share(self, element):
        return self.links[element] / max(1, self.text[element])

    def menu_share(self, element):
        """How much of an element's text is links, or is in lists which are menus."""
        return max(self.links[element], self.menus[element]) / max(1, self.text[element])

    def is_menu(self, element):
        """Whether an element is a menu, including one with a sentence about each link."""
        if element.tag in PART_TAGS or element.tag == "table":
            return False
        # Links in the middle of a sentence are not the entries of a menu: advice often links the name of each setting
        links = self.link_count[element] - self.sentence_links[element]
        most_links = 0.33 if links >= self.sentence_links[element] else 0.5
        return self.is_link_list(element, most_links) or (links >= 5 and self.plain_text(element) < 60 * links)

    def is_link_list(self, element, most_links=0.5):
        """Whether an element is mostly links, or is a set of cards which each link to another page."""
        if element.tag in ("p", "table", "pre", *HEADINGS):
            return False
        cards = self.linked_headings[element]
        return (cards >= 2 and self.plain_text(element) < 400 * cards) or self.link_share(element) > most_links

    def links_to_other_pages(self, elements):
        """Whether some elements hold a heading which is a link, or a good part of their text is links."""
        if any(self.linked_headings[element] for element in elements):
            return True
        return sum(self.links[element] for element in elements) > 0.15 * sum(self.text[element] for element in elements)

    def holds_article_text(self, element, distance):
        """
        Whether an element beside the article, or beside one of the boxes around it, holds more of the article. The
        further out it is, the more text it needs. A table, code sample, indicator, heading such as "IOCs" or list of
        linked techniques counts at any distance: these are often in a box of their own.
        """
        if self.data[element] or self.indicators[element] or self.references[element] > 1:
            return True
        return self.score[element] >= 1.8 * min(distance, 3)


def _find_surroundings(root):
    """Step 1: returns the set of elements which are never part of an article."""
    left_out = {element for element in root.iter(*SILENT_TAGS) if not _is_heading_button(element)}
    measures = _Measures(root, left_out)
    # An element with a large share of the page is the article or the page's layout, whatever it is called. Some sites
    # put the whole page in a form, for example
    most = max(200, 0.3 * measures.plain_text(root))

    def can_leave_out(element):
        return element is not root and measures.plain_text(element) < most and not measures.indicators[element]

    for element in measures.elements:
        if _is_named_as_surrounding(element, measures) and can_leave_out(element):
            left_out.add(element)

    for heading in measures.elements:
        if (
            heading.tag not in HEADINGS
            or measures.text[heading] >= 80
            or not SURROUNDING_HEADINGS.match(_line(heading))
        ):
            continue
        # Leave out its section: the box it is the first thing in, or else what follows it up to the next heading
        box, parent = heading, heading.getparent()
        while parent is not None and parent.tag not in ("main", "article") and can_leave_out(parent):
            if _length(parent.text) or any(measures.text[before] for before in box.itersiblings(preceding=True)):
                break
            box, parent = parent, parent.getparent()
        section = [box]
        if box is heading:
            for sibling in heading.itersiblings():
                if next(sibling.iter(*HEADINGS), None) is not None or not can_leave_out(sibling):
                    break
                section.append(sibling)
        if UNSURE_HEADINGS.match(_line(heading)):
            # With cards after it which have headings of their own, look at those
            following = heading.getnext() if section == [heading] else None
            if not measures.links_to_other_pages(section if following is None else [following]):
                continue
        left_out.update(section)
    return left_out


def _is_heading_button(element):
    # A section which opens and closes often has its heading in a button
    return element.tag == "button" and element.getparent() is not None and element.getparent().tag in HEADINGS


def _is_box_in_text(element, measures):
    """Whether an <aside> is a part of the text such as "Key findings": it is beside a paragraph and has no links."""
    if element.tag != "aside" or measures.link_count[element]:
        return False
    return any(beside is not None and beside.tag in PART_TAGS for beside in (element.getprevious(), element.getnext()))


def _is_named_as_surrounding(element, measures):
    if element.tag in SURROUNDING_TAGS and not _is_box_in_text(element, measures):
        return True
    if element.get("hidden") is not None:
        return True
    if (element.get("role") or "").lower() in SURROUNDING_ROLES:
        return True
    if element.tag not in NAMED_TAGS:
        return False
    names = _words(_NOT_A_NAME.sub(" ", element.get("class") or "")) + _id_without_heading(element)
    names = " ".join(names)
    if SURROUNDING_NAMES.search(UNSURE_NAMES.sub(" ", names)):
        return True
    return UNSURE_NAMES.search(names) is not None and measures.is_link_list(element)


def _words(text):
    return " ".join(_WORD_BREAK.split(text)).lower().split()


def _id_without_heading(element):
    """
    Returns the words in the ID of an element, without its heading if the ID ends with that. Some sites make the ID of
    each section from its heading: "session-cookie-theft" is not a cookie notice, and nor is "s-session-cookie-theft".
    A heading of one word isn't enough, as in a "Newsletter" box.
    """
    name = _words(element.get("id") or "")
    if len(name) < 2:
        return name
    # The heading is the first thing in the section, or in a box or two in there. An empty element can be before it
    first = element
    for _ in range(3):
        first = next((child for child in islice(first, 5) if len(child) or child.text or child.tag in HEADINGS), None)
        if first is None or first.tag in HEADINGS:
            break
    if first is None or first.tag not in HEADINGS:
        return name
    # Letters only, as "The actor's tools" can become "the-actors-tools"
    heading = "".join(_words(_line(first)))
    for start in range(min(3, len(name) - 1)):
        if "".join(name[start:]) == heading and not NOTICE_IDS.fullmatch(" ".join(name[start:])):
            return name[:start]
    return name


def _find_article(root, left_out):
    """
    Step 2: adds what is outside the article to the elements which are left out.
    :return: the element which holds all of the article.
    """
    measures = _Measures(root, left_out)
    points = {}
    for element, score in measures.score.items():
        score -= sum(measures.score[child] for child in element if element not in left_out)
        if score <= 0:
            continue
        # A paragraph counts for the element it is in and, less, for the ones around that
        holder = element.getparent() if element.tag in PART_TAGS and element is not root else element
        for share in (1, 0.5, 0.25):
            points[holder] = points.get(holder, 0) + score * share
            if holder is root:
                break
            holder = holder.getparent()
    if not points:
        return root

    article = max(points, key=lambda element: points[element] * (1 - measures.menu_share(element)))
    for child in article:
        # A list in the article can be of its references, so it has to be nearly all links to be left out
        is_menu = measures.is_link_list if child.tag in ("ul", "ol") else measures.is_menu
        if measures.text[child] > 40 and is_menu(child):
            left_out.add(child)
    distance = 0
    # In Final Fantasy VII the party has to walk out of Midgar to find that the story goes on: so does this
    while article is not root and article.tag != "main":
        distance += 1
        parent = article.getparent()
        _leave_out_neighbours(parent, article, measures, distance, left_out)
        article = parent
    return article


def _leave_out_neighbours(parent, article, measures, distance, left_out):
    """Function to leave out the elements beside the article which don't hold more of it."""
    children = list(parent)
    kept = [
        child is article
        or (
            measures.holds_article_text(child, distance)
            and not measures.is_menu(child)
            and not NOTICES.match(_line(child))
        )
        for child in children
    ]
    _keep_indicator_sections(children, article, kept, measures)
    first, last = kept.index(True), len(kept) - 1 - kept[::-1].index(True)
    # A heading belongs with the text after it
    while first and children[first - 1].tag in HEADINGS:
        first -= 1
    for index, child in enumerate(children):
        # Short pieces between two parts of the article, such as headings and images, belong to it too
        between = first <= index <= last and not (measures.text[child] > 40 and measures.is_link_list(child))
        if not (kept[index] or between):
            left_out.add(child)


def _keep_indicator_sections(children, article, kept, measures):
    """Function to keep what follows a heading such as "IOCs", when the heading isn't in one box with its indicators."""
    level = None
    for index, child in enumerate(children):
        if child is article:
            level = None
        if child is article or not measures.text[child]:
            continue
        heading = next((heading for heading in child.iter(*HEADINGS) if measures.text.get(heading)), None)
        if heading is not None and (level is None or heading.tag <= level):
            is_only_heading = measures.text[child] == measures.text[heading] < 80
            is_start = kept[index] and is_only_heading and INDICATOR_HEADINGS.match(_line(heading))
            level = heading.tag if is_start else None
        elif level is not None:
            kept[index] = kept[index] or not (measures.is_menu(child) or NOTICES.match(_line(child)))


def image_url(element, base_url):
    """Returns the full address of an image, or None if it isn't one which should be given to a browser."""
    # A page which loads its images as the reader scrolls has a placeholder in src
    for name in ("src", "data-src", "data-lazy-src"):
        source = (element.get(name) or "").strip()
        if not source:
            continue
        try:
            source = urljoin(base_url, source)
            parsed = urlparse(source)
        except ValueError:
            continue
        if parsed.scheme in ("http", "https") and parsed.netloc and len(source) <= MAX_IMAGE_URL_LENGTH:
            return source
    return None


class _Writer:
    """Step 3: collects the lines and images of an article in page order."""

    def __init__(self, base_url, left_out):
        self.base_url, self.left_out = base_url, left_out
        self.blocks, self.parts = [], []
        self.seen = set()
        self.repeated_text = 0

    def write(self, root):
        """Function to write an element. It doesn't call itself for the elements inside, which can be very deep."""
        tags = [PARAGRAPH]
        preformatted = 0
        walk = etree.iterwalk(root, events=("start", "end"))
        skipped = None
        for event, element in walk:
            tag = element.tag
            if event == "start":
                if element in self.left_out:
                    skipped = element
                elif tag == "table" and _is_data_table(element):
                    self._end_line(tags[-1])
                    self._write_table(element)
                    skipped = element
                if element is skipped:
                    walk.skip_subtree()
                    continue
                if tag == "br":
                    self.parts.append("\n")
                elif tag == "img":
                    self._end_line(tags[-1])
                    self._add_block(IMAGE, image_url(element, self.base_url))
                elif tag not in INLINE_TAGS:
                    self._end_line(tags[-1])
                    tags.append(HEADER if tag in HEADINGS else LIST_ITEM if tag == "li" else tags[-1])
                preformatted += tag == "pre"
                self._add_text(element.text, preformatted)
                continue
            if element is not skipped:
                preformatted -= tag == "pre"
                if tag not in INLINE_TAGS and tag not in ("br", "img"):
                    self._end_line(tags.pop())
            elif tag not in INLINE_TAGS:
                self._end_line(tags[-1])
            if element is not root:
                self._add_text(element.tail, preformatted)
        self._end_line(tags[-1])

    def _add_text(self, text, preformatted):
        if text:
            self.parts.append(text if preformatted else _SPACES.sub(" ", text))

    def _end_line(self, tag):
        lines, self.parts = "".join(self.parts).splitlines(), []
        for line in lines:
            self._add_block(tag, " ".join(line.split()))

    def _add_block(self, tag, text):
        if not text or (tag, text) in self.seen:
            return
        if tag == IMAGE or len(text) >= MIN_DUPLICATE_LENGTH:
            self.seen.add((tag, text))
        self.blocks.append((tag, text))

    def _write_table(self, table):
        for caption in table.iterchildren("caption"):
            if caption not in self.left_out:
                for line in self._read_cell(caption):
                    self._add_block(PARAGRAPH, line)
        spanning = {}  # column: [rows left, lines]
        for row in table.iter("tr"):
            if row in self.left_out:
                continue
            cells = []
            for cell in row.iterchildren("td", "th"):
                self._repeat_spanning(spanning, cells)
                lines = self._read_cell(cell)
                rows = cell.get("rowspan") or ""
                if rows.isdecimal() and 1 < int(rows[:5]) and sum(map(len, lines)) <= MAX_REPEATED_CELL_LENGTH:
                    spanning[len(cells)] = [int(rows[:5]) - 1, lines]
                cells.append(lines)
            self._repeat_spanning(spanning, cells)
            # A cell can hold a list. Its first item goes beside the other cells and each other item on its own line,
            # or beside the matching item when two cells hold lists
            joined = [[] for _ in range(max(map(len, cells), default=0))]
            for lines in cells:
                for index, line in enumerate(lines):
                    joined[index].append(line)
            for parts in joined:
                self._add_block(PARAGRAPH, CELL_SEPARATOR.join(parts))

    def _read_cell(self, cell):
        """Returns the lines of text in a table cell, having added its images."""
        inner = _Writer(self.base_url, self.left_out)
        inner.write(cell)
        for tag, text in inner.blocks:
            if tag == IMAGE:
                self._add_block(tag, text)
        return [text for tag, text in inner.blocks if tag != IMAGE]

    def _repeat_spanning(self, spanning, cells):
        """Function to add the cells from earlier rows which also cover the next columns of this row."""
        while len(cells) in spanning:
            column = len(cells)
            rows_left, lines = spanning[column]
            self.repeated_text += 1 + sum(map(len, lines))
            cells.append(lines if self.repeated_text <= MAX_REPEATED_TEXT else [])
            if rows_left > 1 and self.repeated_text <= MAX_REPEATED_TEXT:
                spanning[column][0] -= 1
            else:
                del spanning[column]


def _is_data_table(table):
    """Whether a table holds data. Some pages use one for layout, or to show code beside its line numbers."""
    if next(table.iterdescendants("table", "pre", *HEADINGS), None) is not None:
        return False
    return any(len(list(row.iterchildren("td", "th"))) > 1 for row in table.iter("tr"))
