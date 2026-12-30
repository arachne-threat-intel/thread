"""
Reads the article out of a web page: all of its text, in page order and once each, without the menus, related posts,
newsletter forms, cookie notices and footers around it.

It works in three steps:
1. leave out what is certainly around an article: menus, footers and forms by their tag or role, boxes with a name such
   as "related-posts" or "newsletter", links under a heading such as "More posts", and cards for other pages of the site.
   None of these can take a long piece of text with it, except comments and cookie notices;
2. find the article. This is the element with the most paragraph text, and what is around it until that is most of the
   text on the page, as many sites split one article into several boxes. Everything else inside it is kept: a missing
   indicator or piece of advice is worse than an extra line. What is outside is only kept when it looks like more of the
   article, as the indicators are often in a box of their own at the end;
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
# A link to another page of the site with this many words is the title of that page, and not the name of a thing
MIN_TITLE_WORDS = 5
# How much text a box inside the article can hold and still be left out because of its tag, role or name
MAX_LEFT_OUT_LENGTH = 500
# A line with this much text beside its links is a sentence, and not a label such as "Read also:"
MIN_SENTENCE_LENGTH = 15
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
TABLE_PARTS = {"td", "th", "tr"}
PART_TAGS = {"p", "li", *TABLE_PARTS, "dd", "dt", "blockquote", "pre", *HEADINGS}
# Elements with nothing to read in them
SILENT_TAGS = _names(
    "script style noscript template iframe object embed applet svg math canvas audio video button input select "
    "textarea head map"
)
# Elements and roles which are found around an article
SURROUNDING_TAGS = {"nav", "footer", "dialog", "menu", "form"}
SURROUNDING_ROLES = _names("navigation banner contentinfo complementary search dialog alertdialog menu menubar toolbar")
# The same, going by a class or ID. Every word in the name has to be one of these, with at least one from the first list:
# "related-posts-box" is left out, but "related-malware" and "session-cookie-theft" can be parts of a report. Only for
# these elements: inside a code sample, "comment" is a colour
NAMED_TAGS = _names("div section aside ul ol dl header p li")
SURROUNDING_WORDS = _names(
    "ad addtoany ads advert advertisement adverts author authors banner bio breadcrumb breadcrumbs byline comment "
    "commentlist comments consent cookie cookies copyright credits cta disclaimer disqus donate donation dropdown "
    "footer gdpr imprint latest likes megamenu menu meta modal nav navbar navigation newsletter newsletters "
    "onetrust outbrain pager pagination paywall popular popup promo promos promote promotion rating ratings recent "
    "recommended related relatedposts respond share sharedaddy sharing sidebar signup skip social socials sponsor "
    "sponsored submenu subscribe subscription taboola tags teaser teasers trending"
)
LAYOUT_WORDS = _names(
    "area article articles aside bar base block blog body bottom box btn button buttons caption card cards col "
    "column component container content crp css date details entry form full global grid group header heading "
    "headline icon icons image images img info inline inner item items js large lead left link links list login "
    "main media module more name news notice number outer overlay page panel policy post posts preferences profile "
    "right row section settings sign single site small sticky stories story text title top up user view widget "
    "widgets wp wrap wrapper yarpp"
)
DISCUSSION_WORDS = _names("comment comments commentlist respond disqus cookie cookies consent gdpr onetrust")
# With one of these in it, a name is for a part of a report, such as "recommended-actions" or "session-cookie-theft"
REPORT_WORDS = _names(
    "abuse actions activity attack attacks campaign campaigns controls discovery engineering enumeration indicator "
    "indicators infrastructure ioc iocs malware mitigation mitigations remediation steps technique techniques theft ttps"
)
# Headings which can start a list of links that isn't part of the article. The links are all that is left out because of one
SURROUNDING_HEADINGS = re.compile(
    r"(?:(?:related|recommended|similar|popular|trending|latest|recent|more|other|further)\s(?:\w+\s){0,2}?"
    r"(?:posts?|blogs?|articles?|stories|reading|reads?|content|news|resources|insights|topics)\b"
    r"|more like this|you (?:may|might) |(?:read|up|what's) next|(?:keep|continue) reading|share this|follow us\b"
    r"|stay (?:up to date|informed|connected|in touch)|subscribe\b|sign up\b|table of contents|(?:comments?|tags?)\W*$"
    r"|leave a (?:reply|comment)|about the authors?)",
    re.IGNORECASE,
)
INDICATOR_HEADINGS = re.compile(
    r".{0,40}?\b(?:iocs?|indicators?(?: of (?:compromise|attack))?)(?:\s?\([^)]*\))?:?$", re.IGNORECASE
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
NUMBERED = re.compile(r"\bTA?\d{4}\b|\bCVE-\d{4}-\d")
_WORD_BREAK = re.compile(r"[^A-Za-z]+|(?<=[a-z])(?=[A-Z])")
_SPACES = re.compile(r"\s+")
_LETTER = re.compile(r"\w")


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
    links = _Links(base_url, _base_url(page_root, base_url))
    _shorten(root)
    left_out, doubtful = _find_surroundings(root, links)
    root = _find_article(root, left_out, doubtful, links)
    writer = _Writer(links.base_url, left_out)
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


class _Links:
    """Tells where the links in a page go."""

    def __init__(self, page_url, base_url):
        self.base_url = base_url
        self.known = {}
        self.site, self.page = self._split(page_url)

    @staticmethod
    def _split(url):
        """Returns the site and the page of an address."""
        try:
            parsed = urlparse(url)
            return (parsed.hostname or "").removeprefix("www."), (parsed.netloc, parsed.path.rstrip("/"))
        except ValueError:
            return None, None

    def _target(self, link):
        address = (link.get("href") or "").strip()
        if address not in self.known:
            try:
                self.known[address] = self._split(urljoin(self.base_url, address))
            except ValueError:
                self.known[address] = None, None
        return self.known[address]

    def is_to_this_page(self, link):
        return (link.get("href") or "#").strip().startswith("#") or self._target(link)[1] == self.page

    def is_to_this_site(self, link):
        return self._target(link)[0] == self.site


def _is_loose_text(text):
    """Whether there are words in text which sits straight in a box, or after an element, with no element of its own."""
    return text is not None and _LETTER.search(text) is not None


def _length(text):
    return len(" ".join(text.split())) if text else 0


class _Measures:
    """How much text each element holds, counted in one pass from the innermost elements out."""

    def __init__(self, root, left_out, page_links):
        self.page_links = page_links
        self.text, self.links, self.score = {}, {}, {}
        self.link_count, self.linked_headings, self.titles = {}, {}, {}
        self.menus, self.menu_score, self.cards, self.in_cards = {}, {}, set(), {}
        # Whether each element holds a table, a code sample or a heading such as "IOCs", and a hash or defanged address
        self.data, self.indicators = {}, {}
        # How many links in each element name a technique or vulnerability
        self.references = {}
        # Whether each element holds a sentence with a link in it, and not only a link or a label such as "Read also:"
        self.linked_sentences = {}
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
        references = titles = 0
        linked_sentences = False
        if not is_left_out:
            data = element.tag == "pre" or (element.tag == "table" and _is_data_table(element))
            # Text by text, as joining the cells of a table would run a hash into the word beside it
            indicators = _is_indicator(element.text)
            for child in element:
                tail = _length(child.tail)
                text += self.text[child] + tail
                links += self.links[child]
                link_count += self.link_count[child]
                score += self.score[child]
                linked_headings += self.linked_headings[child]
                references += self.references[child]
                titles += self.titles[child]
                linked_sentences = linked_sentences or self.linked_sentences[child]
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
                    titles = int(
                        len(name.split()) >= MIN_TITLE_WORDS
                        and self.page_links.is_to_this_site(element)
                        and not self.page_links.is_to_this_page(element)
                    )
                    # A heading which links to another page of this site is the title of a card for that page
                    if next(element.iterdescendants(*HEADINGS), None) is not None:
                        linked_headings = int(self.page_links.is_to_this_site(element))
            elif element.tag in HEADINGS:
                line = 0
                anchors = list(islice(element.iter("a"), 10)) if links else []
                if anchors and all(self.page_links.is_to_this_page(link) for link in anchors):
                    # The heading links to itself, so that readers can copy its address
                    links = link_count = titles = 0
                is_card = links > 0.8 * text and any(self.page_links.is_to_this_site(link) for link in anchors)
                linked_headings = int(is_card)
                # A heading which is a link, or is in one, is more likely to be the title of another report
                if 0 < text < 80 and not links and INDICATOR_HEADINGS.match(_line(element)):
                    data = data or next(element.iterancestors("a"), None) is None
            if links and line >= MIN_SENTENCE_LENGTH and element.tag not in {"li", *INLINE_TAGS}:
                linked_sentences = True
            if element.tag not in INLINE_TAGS and line >= 25:
                score += 1 + min(line / 100, 5)
        self.text[element], self.links[element], self.score[element] = text, links, score
        self.link_count[element], self.linked_headings[element] = link_count, linked_headings
        self.references[element], self.titles[element] = references, titles
        self.linked_sentences[element] = linked_sentences
        self.data[element], self.indicators[element] = data and text > 0, indicators
        in_cards = 0 if is_left_out else sum(self.in_cards[child] for child in element)
        # A box which only has cards, or cards and a heading such as "More stories"
        is_box_of_cards = (
            in_cards > 0
            and not _is_loose_text(element.text)
            and all(
                (child in self.cards or child.tag in HEADINGS or not self.text[child])
                and not _is_loose_text(child.tail)
                for child in element
            )
        )
        if (is_box_of_cards and element.tag not in {"li", *INLINE_TAGS}) or self._looks_like_cards(element):
            self.cards.add(element)
            in_cards = text
            # What is around a set of cards isn't one because of them
            self.linked_headings[element] = self.titles[element] = 0
        self.in_cards[element] = in_cards
        if element.tag in ("ul", "ol") and self.is_menu(element):
            self.menus[element], self.menu_score[element] = text, score
        else:
            inside = () if is_left_out else element
            self.menus[element] = sum(self.menus[child] for child in inside)
            self.menu_score[element] = sum(self.menu_score[child] for child in inside)

    def plain_text(self, element):
        return self.text[element] - self.links[element]

    def link_share(self, element):
        return self.links[element] / max(1, self.text[element])

    def prose(self, element):
        """The score of an element without the menus in it."""
        return self.score[element] - self.menu_score[element]

    def menu_share(self, element):
        """How much of an element's text is links, or is in lists which are menus."""
        return max(self.links[element], self.menus[element]) / max(1, self.text[element])

    def is_cards(self, element):
        """Whether an element is a link to another page of this site with its title, or a set of cards for such pages."""
        return element in self.cards

    def _looks_like_cards(self, element):
        if element.tag in {"li", *INLINE_TAGS}:
            return False
        cards = self.linked_headings[element]
        return (cards >= 2 and self.plain_text(element) < min(200 * cards, 2000)) or (
            self.titles[element] > 0 and self.link_share(element) > 0.8 and not self.linked_sentences[element]
        )

    def is_menu(self, element):
        """
        Whether an element is mostly links, or is a menu with a sentence about each link. Lists in a report can look the
        same, so this is only for what is outside the article.
        """
        if element.tag in PART_TAGS or element.tag == "table":
            return False
        if self.is_cards(element) or self.link_share(element) > 0.5:
            return True
        # Advice in a report often links the name of each setting, but it has a heading
        links = self.link_count[element]
        is_like_menu = self.link_share(element) > 0.33 or (links >= 5 and self.plain_text(element) < 60 * links)
        return is_like_menu and not _starts_with_heading(element)

    def holds_article_text(self, element, distance):
        """
        Whether an element beside the article, or beside one of the boxes around it, holds more of the article. The
        further out it is, the more text it needs. A table, code sample, indicator, heading such as "IOCs" or list of
        linked techniques counts at any distance: these are often in a box of their own.
        """
        if self.data[element] or self.indicators[element] or self.references[element] > 1:
            return True
        return self.score[element] >= 1.8 * min(2 * distance - 1, 4)


def _find_surroundings(root, links):
    """Step 1: returns the set of elements which are never part of an article."""
    left_out = {element for element in root.iter(*SILENT_TAGS) if not _is_heading_button(element)}
    measures = _Measures(root, left_out, links)
    # An element with a large share of the page is the article or the page's layout, whatever it is called. Some sites
    # put the whole page in a form, for example
    most = max(200, 0.3 * measures.plain_text(root))
    doubtful = set()
    in_tables = {inside for table in root.iter("table") if _is_data_table(table) for inside in table.iter()}

    def can_leave_out(element):
        return (
            element is not root
            and measures.plain_text(element) < most
            and not measures.indicators[element]
            and not measures.data[element]
            and element not in in_tables
        )

    for element in measures.elements:
        certain, possible = _is_named_as_surrounding(element)
        if (certain or possible or measures.is_cards(element)) and can_leave_out(element):
            # A box with this much text is only left out when it is outside the article, unless it can't be part of one
            is_short = measures.plain_text(element) < MAX_LEFT_OUT_LENGTH
            certain = certain and (is_short or _is_discussion_or_notice(element))
            (left_out if certain or measures.is_cards(element) else doubtful).add(element)

    def is_own_content(element):
        """
        Whether an element after a heading such as "Related posts" is a list or run of links, a form or a set of cards.
        A heading can also be a part of the report, so nothing else is ever left out because of one.
        """
        if element in left_out:
            return True
        has_image = next(element.iter("img"), None) is not None
        if not measures.text[element]:
            return not has_image
        if not can_leave_out(element) or measures.references[element] or (has_image and measures.plain_text(element)):
            return False
        is_links = (
            measures.link_share(element) > 0.5
            and measures.plain_text(element) < 200
            and not measures.linked_sentences[element]
        )
        is_form = element.tag == "form" and measures.text[element] < 200
        return (is_links or is_form) and not NUMBERED.search(_line(element))

    def own_content_after(box):
        """
        Returns the elements after a heading, or after the box it is in, which are its own content, and whether that is
        everything after it. Text which isn't in an element ends them, with any links in the same line.
        """
        following, line = [], []
        if _is_loose_text(box.tail):
            return following, False
        for after in box.itersiblings():
            is_inline = after.tag in INLINE_TAGS
            if not is_inline:
                following += line
                line = []
            if not is_own_content(after):
                return following, False
            (line if is_inline else following).append(after)
            if _is_loose_text(after.tail):
                return following, False
        return following + line, True

    def is_link_or_form(element):
        # The links can be icons, and a form can be only a box to type in
        return measures.text[element] > 0 or next(element.iter("a", "form", "input", "button"), None) is not None

    # What was left out because of an earlier heading, and what is inside it. Headings in there aren't checked again, as a
    # page with thousands of them would take minutes
    done = set()
    for heading in measures.elements:
        if heading in done or heading.getparent() in done:
            done.add(heading)
            continue
        if (
            heading.tag not in HEADINGS
            or measures.text[heading] >= 80
            or not SURROUNDING_HEADINGS.match(_line(heading))
        ):
            continue
        # Leave out the box it is the first thing in, or else what follows it, as far as these are its own links
        box, parent = heading, heading.getparent()
        following, is_everything = own_content_after(box)
        has_own_content = any(map(is_link_or_form, following))
        while is_everything and parent.tag not in ("main", "article") and can_leave_out(parent):
            if _length(parent.text) or any(
                measures.text[before] or _length(before.tail) for before in box.itersiblings(preceding=True)
            ):
                break
            box, parent = parent, parent.getparent()
            following, is_everything = own_content_after(box)
            has_own_content = has_own_content or any(map(is_link_or_form, following))
        # A heading on its own stays, even when it has a box to itself
        if has_own_content:
            left_out.update([box, *following])
            done.update([box, *following])
    return left_out, doubtful


def _starts_with_heading(element):
    return any(inside.tag in HEADINGS for inside in islice(element.iterdescendants(), 5))


def _is_heading_button(element):
    # A section which opens and closes often has its heading in a button
    return element.tag == "button" and element.getparent() is not None and element.getparent().tag in HEADINGS


def _is_discussion_or_notice(element):
    """Whether an element holds the comments of readers or a cookie notice, which can be long."""
    return any(words & DISCUSSION_WORDS for words in _surrounding_names(element))


def _is_named_as_surrounding(element):
    """Returns whether an element is certainly around an article, going by its tag, role and name, and whether it may be."""
    if element.tag in SURROUNDING_TAGS or (element.get("role") or "").lower() in SURROUNDING_ROLES:
        return True, True
    if element.tag not in NAMED_TAGS:
        return False, False
    names = _surrounding_names(element)
    certain = any(words <= SURROUNDING_WORDS | LAYOUT_WORDS for words in names)
    return certain, bool(names) or element.tag == "aside"


def _surrounding_names(element):
    """Returns the words in each name of an element which could be for something around an article."""
    names = [_words(name) for name in [*(element.get("class") or "").split(), element.get("id") or ""]]
    # Very short words are ignored, as they are often a prefix such as "wp" or "s"
    names = [{word for word in words if len(word) > 2 or word in ("ad", "no")} for words in names]
    return [words for words in names if words & SURROUNDING_WORDS and not words & REPORT_WORDS]


def _words(text):
    return " ".join(_WORD_BREAK.split(text)).lower().split()


def _find_article(root, left_out, doubtful, links):
    """
    Step 2: adds what is outside the article to the elements which are left out.
    :return: the element which holds all of the article.
    """
    measures = _Measures(root, left_out | doubtful, links)
    points = {}
    for element, score in measures.score.items():
        score -= sum(measures.score[child] for child in element if child in measures.score)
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
    # The best element can be one box of several, so go out to where most of the page's text is
    enough = 0.6 * measures.prose(root)
    while article is not root and article.tag != "main" and measures.prose(article) < enough:
        parent = article.getparent()
        _leave_out_ends(parent, article, measures, left_out)
        article = parent
    # What is inside the article is kept, whatever it is called
    left_out.update(doubtful.difference(article.iter()))
    measures = _Measures(root, left_out, links)
    distance = 0
    # In Final Fantasy VII the party has to walk out of Midgar to find that the story goes on: so does this
    while article is not root and article.tag != "main":
        distance += 1
        parent = article.getparent()
        _leave_out_neighbours(parent, article, measures, distance, left_out)
        article = parent
    return article


def _in_loose_text(parent):
    """
    Returns the inline elements which are in one line with text that sits straight in a box. That text is always kept, so
    these have to be as well: a sentence would otherwise lose its bold or linked words.
    """
    found, line, is_loose = set(), [], _is_loose_text(parent.text)
    for child in parent:
        if child.tag not in INLINE_TAGS:
            found.update(line if is_loose else ())
            line, is_loose = [], False
        else:
            line.append(child)
        is_loose = is_loose or _is_loose_text(child.tail)
    found.update(line if is_loose else ())
    return found


def _leave_out_ends(parent, article, measures, left_out):
    """Function to leave out short pieces with no heading at the start and end of the article, such as a "Reply" box."""

    def is_part(child):
        if child is article or child.tag in PART_TAGS - TABLE_PARTS or measures.holds_article_text(child, 1):
            return True
        return measures.text[child] > 0 and next(child.iter(*HEADINGS), None) is not None

    parts = [is_part(child) for child in parent]
    first, last = parts.index(True), len(parts) - 1 - parts[::-1].index(True)
    ends = {child for index, child in enumerate(parent) if not first <= index <= last}
    left_out.update(ends - _in_loose_text(parent))


def _leave_out_neighbours(parent, article, measures, distance, left_out):
    """Function to leave out the elements beside the article which don't hold more of it."""
    children = list(parent)
    kept = [
        child is article
        or (
            ((distance == 1 and child.tag in PART_TAGS - TABLE_PARTS) or measures.holds_article_text(child, distance))
            and not measures.is_menu(child)
        )
        for child in children
    ]
    _keep_indicator_sections(children, article, kept, measures)
    first, last = kept.index(True), len(kept) - 1 - kept[::-1].index(True)
    # A heading belongs with the text after it
    while first and children[first - 1].tag in HEADINGS:
        first -= 1
    in_loose_text = _in_loose_text(parent)
    for index, child in enumerate(children):
        # Short pieces between two parts of the article, such as headings and images, belong to it too
        between = first <= index <= last and not (measures.text[child] > 40 and measures.is_menu(child))
        if not (kept[index] or between or child in in_loose_text):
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
            kept[index] = kept[index] or not measures.is_menu(child)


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
