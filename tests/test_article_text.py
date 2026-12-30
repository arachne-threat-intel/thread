import asyncio
import itertools
import time
from unittest import TestCase, mock

import requests

from tests.article_pages import HASHES, PAGES
from threadcomponents.helpers import article_text
from threadcomponents.helpers.article_text import CELL_SEPARATOR, HEADER, IMAGE, LIST_ITEM, PARAGRAPH, read_article
from threadcomponents.service.token_svc import TokenService
from threadcomponents.service.web_svc import WebService

PAGE_URL = "https://blog.example.com/reports/copper-lantern"
TEXT = "The loader waits for ten minutes and then asks its server for commands, which it runs one after another."


def as_page(*parts):
    """Returns a page whose article has a paragraph, then the given HTML, then another paragraph."""
    return f"<html><body><article><p>{TEXT}</p>{''.join(parts)}<p>The end. {TEXT}</p></article></body></html>"


def read_middle(*parts):
    """Returns what is read from the given HTML when it is in the middle of an article."""
    blocks = read_article(as_page(*parts), base_url=PAGE_URL)
    assert blocks[0] == (PARAGRAPH, TEXT) and blocks[-1] == (PARAGRAPH, f"The end. {TEXT}"), blocks
    return blocks[1:-1]


def lines_of(blocks):
    return [text for tag, text in blocks if tag != IMAGE]


class TestPageLayouts(TestCase):
    """The made-up reports in article_pages.py, each with a layout which real sites use."""

    def test_all_of_the_article_is_read_in_order(self):
        for name, (page, keep, _) in PAGES.items():
            with self.subTest(layout=name):
                text, position = "\n".join(lines_of(read_article(page))), 0
                for expected in keep:
                    self.assertIn(expected, text[position:], "missing, or out of order")
                    position = text.index(expected, position) + len(expected)

    def test_nothing_is_read_twice(self):
        for name, (page, _, _) in PAGES.items():
            with self.subTest(layout=name):
                lines = lines_of(read_article(page))
                self.assertEqual(len(lines), len(set(lines)))

    def test_what_is_around_the_article_is_left_out(self):
        for name, (page, _, leave_out) in PAGES.items():
            with self.subTest(layout=name):
                text = "\n".join(lines_of(read_article(page)))
                self.assertEqual([], [unwanted for unwanted in leave_out if unwanted in text])

    def test_indicators_in_a_list_are_one_to_a_line(self):
        lines = lines_of(read_article(PAGES["sibling blocks"][0]))
        self.assertEqual(HASHES, lines[-5:])
        self.assertIn("198.51.100.23", lines)
        self.assertIn("hxxp://203[.]0[.]113[.]10/gate.php", lines)

    def test_a_table_row_is_one_line(self):
        lines = lines_of(read_article(PAGES["wordpress"][0]))
        self.assertIn(f"{HASHES[0]} | invoice.lnk | Shortcut that starts the loader.", lines)
        self.assertIn(f"{HASHES[1]} | lantern.ps1 | LanternDrop loader.", lines)
        self.assertIn("192.0.2[.]77 | cdn[.]example[.]com | 2031-10-02", lines)

    def test_images_stay_in_place(self):
        blocks = read_article(PAGES["sibling blocks"][0])
        images = [text for tag, text in blocks if tag == IMAGE]
        self.assertEqual([f"https://cdn.example.com/figure-{number}.png" for number in range(18)], images)
        self.assertLess(blocks.index((HEADER, "Initial access")), blocks.index((IMAGE, images[1])))
        self.assertLess(blocks.index((IMAGE, images[1])), blocks.index((HEADER, "Stage 1")))


class TestWhatIsLeftOut(TestCase):
    LINKS = "<ul><li><a href='/a'>An award</a></li><li><a href='https://social.example/b'>Socialnet</a></li></ul>"
    # Headings which can start a list of links, and some which look like them but are part of a report
    HEADINGS = (
        *("More blogs like this", "Related posts", "You may also like", "Recent Articles", "Read next", "What's next?"),
        *("Recent posts to the leak site", "Recent leak site posts", "Other file reads", "More top stories", "Tags"),
        *("Table of contents", "Share this article", "Share this indicator", "Follow us", "Follow US sanctions"),
        *("Stay connected to the C2", "Subscribe to WMI events", "Sign up for updates", "Keep reading", "Comments"),
        *("Leave a reply", "About the author", "More like this", "Related content"),
    )

    def test_only_links_are_left_out_after_a_heading(self):
        kept = {
            "paragraph": "<p>It hides.</p>",
            "long paragraph": f"<p>{TEXT} {TEXT}</p>",
            "linked paragraph": "<p>It <a href='/a'>hides</a> from the user.</p>",
            "list": "<ul><li>One tool</li><li>Another tool</li></ul>",
            "list with some links": "<ul><li><a href='/a'>Rclone</a> copies files to storage</li></ul>",
            "table": "<table><tr><td><a href='/a'>Rclone</a></td><td><a href='/b'>copies</a></td></tr></table>",
            "code": "<pre>run()</pre>",
            "image": "<figure><img src='/a.png'><figcaption>Figure 1</figcaption></figure>",
            "indicator": f"<p>{HASHES[0]}</p>",
            "linked indicator": f"<p><a href='/a'>{HASHES[0]}</a></p>",
            "technique": "<p><a href='/a'>All about T1059</a></p>",
            "vulnerability": "<p><a href='/a'>All about CVE-2031-10001</a></p>",
        }
        for heading, (kind, block) in itertools.product(self.HEADINGS, kept.items()):
            for links in ("", self.LINKS):
                for box in ("{}", "<div>{}</div>", "<section><div>{}</div></section>"):
                    section = box.format(f"<h2>{heading}</h2>{links}{block}<p>Later. {TEXT}</p>")
                    for page in (
                        f"<body><article>{section}<h2>A</h2><p>{TEXT}</p></article></body>",
                        f"<body><article><p>{TEXT}</p>{section}<h2>A</h2><p>{TEXT}</p></article></body>",
                        f"<body><article><h2>A</h2><p>{TEXT}</p>{section}</article></body>",
                    ):
                        with self.subTest(heading=heading, kind=kind, links=bool(links), page=page):
                            blocks = read_article(page, base_url=PAGE_URL)
                            self.assertIn((PARAGRAPH, f"Later. {TEXT}"), blocks)
                            for expected in read_article(f"<body><p>{TEXT}</p>{block}</body>", base_url=PAGE_URL)[1:]:
                                self.assertIn(expected, blocks)
                            self.assertEqual(not links, (HEADER, heading) in blocks)
                            self.assertNotIn("Socialnet", lines_of(blocks))

    def test_a_heading_with_only_links_is_left_out(self):
        form = "<form><p>One email a week.</p><input name='email'><button>Go</button></form>"
        for heading, links in itertools.product(self.HEADINGS, (self.LINKS, f"<div>{self.LINKS}</div>", form)):
            for section in (f"<h3>{heading}</h3>{links}<h3>Indicators</h3>", f"<div><h3>{heading}</h3>{links}</div>"):
                with self.subTest(section=section):
                    self.assertNotIn(heading, lines_of(read_middle(section)))
                    self.assertNotIn("Socialnet", lines_of(read_middle(section)))

    def test_text_with_no_element_of_its_own_is_kept(self):
        text = (
            "It sent invoices.<br><br>It used <a href='https://tools.example.org/1'>Rclone</a> and <b>PsExec</b> too."
        )
        expected = ["It sent invoices.", "It used Rclone and PsExec too."]
        card = "<div><a href='/a'>Ten tips for a safer holiday</a></div>"
        for heading in ("Table of contents", "Recent news", "Other resources", "Share this article"):
            for section in (
                f"<h2>{heading}</h2>{text}",
                f"<h2>{heading}</h2>{self.LINKS}{text}",
                f"<br>{text}<h2>{heading}</h2>{self.LINKS}",
                f"<h2>{heading}</h2><a href='https://social.example/b'>Socialnet</a><br>{text}",
            ):
                for box in ("{}", "<div>{}</div>", "<section><div>{}</div></section>"):
                    with self.subTest(section=section, box=box):
                        lines = lines_of(read_middle(box.format(section)))
                        self.assertEqual(expected, [line for line in lines if line != heading])
        for box in (f"<div>{text}{card}</div>", f"<div>{card}{text}</div>", f"<div><br>{text}{card}<br></div>"):
            with self.subTest(box=box):
                self.assertEqual(expected, lines_of(read_middle(box)))
        run = "<a href='https://tools.example.org/1'>Rclone</a>, <a href='https://tools.example.org/2'>AnyDesk</a> ran."
        self.assertEqual(["Follow us", "Rclone, AnyDesk ran."], lines_of(read_middle(f"<h2>Follow us</h2>{run}")))

    def test_a_heading_in_a_box_of_its_own_is_kept_when_no_links_follow(self):
        icons = "<a href='https://social.example/b'><svg></svg></a>"
        for heading, box in itertools.product(self.HEADINGS, ("<div>{}</div>", "<div><div>{}</div><hr></div>")):
            boxed = box.format(f"<h2>{heading}</h2>")
            with self.subTest(heading=heading, box=box):
                self.assertEqual([heading, "It hides."], lines_of(read_middle(f"{boxed}<p>It hides.</p>")))
                if heading == "Share this indicator":
                    continue  # A box with a heading which ends like this is always kept, as it can hold indicators
                for links in (self.LINKS, icons, "<form><input name='email'><button>Go</button></form>"):
                    self.assertEqual(["It hides."], lines_of(read_middle(f"{boxed}{links}<p>It hides.</p>")))

    def test_a_sentence_which_is_mostly_a_link_is_kept(self):
        title = "our report on how the actor uses remote access tools to stay in the networks of its victims"
        for address in ("/a", "https://tools.example.org/1"):
            sentence = f"We covered this in <a href='{address}'>{title}</a>."
            for block in (f"<p>{sentence}</p>", f"<div>{sentence}</div>", f"<div><p>{sentence}</p></div>"):
                for heading in ("", "<h2>What's next?</h2>", "<h2>Other resources</h2>"):
                    with self.subTest(block=block, heading=heading):
                        lines = lines_of(read_middle(f"{heading}{block}"))
                        self.assertEqual(f"We covered this in {title}.", lines[-1])
                        self.assertEqual(bool(heading), len(lines) == 2)
        # A label isn't a sentence
        self.assertEqual([], read_middle(f"<p>Read also: <a href='/a'>{title}</a></p>"))

    def test_bold_and_linked_words_beside_the_article_stay_in_their_sentence(self):
        text = "".join(f"<p>{number}. {TEXT}</p>" for number in range(6))
        line = "<b>Note:</b> it used <a href='https://tools.example.org/1'>Rclone</a> twice.<br>"
        for page in (f"{line}<div>{text}</div>{line}", f"<div>{line}<div>{text}</div>{line}</div><p>End.</p>"):
            with self.subTest(page=page):
                lines = lines_of(read_article(f"<body>{page}</body>", base_url=PAGE_URL))
                self.assertEqual(2, lines.count("Note: it used Rclone twice."), lines)

    def test_a_long_part_of_the_article_is_kept_whatever_its_box_is_called(self):
        text = "".join(f"<p>{number}. {TEXT}</p>" for number in range(6))
        for box in ("aside role='complementary'", "footer", "div class='sidebar'", "section id='related'"):
            with self.subTest(box=box):
                page = f"<body><article>{text * 4}<{box}>{text.replace('. ', ') ')}</{box.split()[0]}><p>End.</p></article></body>"
                self.assertEqual(13, len(read_article(page)))
        comments = f"<div class='comments'>{text.replace('. ', ') ')}</div>"
        self.assertEqual(7, len(read_article(f"<body><article>{text * 4}{comments}<p>End.</p></article></body>")))

    def test_indicators_are_kept_whatever_their_box_is_called(self):
        for box in ("div class='sidebar'", "div class='dropdown-content' hidden", "aside"):
            with self.subTest(box=box):
                self.assertEqual([(PARAGRAPH, HASHES[0])], read_middle(f"<{box}><p>{HASHES[0]}</p></{box.split()[0]}>"))

    def test_indicators_which_link_to_another_site_are_not_a_menu(self):
        items = "".join(f'<li><a href="https://scan.example.org/{value}">{value}</a></li>' for value in HASHES)
        self.assertEqual([(LIST_ITEM, value) for value in HASHES], read_middle(f"<ul>{items}</ul>"))

    def test_indicators_in_a_closed_panel_after_the_article(self):
        panel = f"<div class='panel' hidden><table><tr><td>Hash</td><td>{HASHES[0]}</td></tr></table></div>"
        page = f"<body><section><p>{TEXT}</p></section><section><h2>Indicators</h2>{panel}</section></body>"
        self.assertEqual([TEXT, "Indicators", f"Hash | {HASHES[0]}"], lines_of(read_article(page)))

    def test_a_menu_with_a_sentence_about_each_link(self):
        items = "".join(
            f"<li><a href='/{number}'>Service {number}</a><p>It keeps every branch office safe.</p></li>"
            for number in range(20)
        )
        page = f"<body><div><ul>{items}</ul></div><div><p>{TEXT}</p><p>The end. {TEXT}</p></div></body>"
        self.assertEqual([TEXT, f"The end. {TEXT}"], lines_of(read_article(page)))

    def test_a_page_inside_a_form_is_read(self):
        page = as_page().replace("<article>", "<form id='main'><article>").replace("</article>", "</article></form>")
        self.assertEqual([TEXT, f"The end. {TEXT}"], lines_of(read_article(page)))

    def test_sections_with_an_id_made_from_their_heading(self):
        for heading in (
            "Session cookie theft",
            "Social engineering",
            "Network share discovery",
            "AD enumeration",
            "Newsletter phishing lures",
            "Cookie settings theft",
        ):
            with self.subTest(heading=heading):
                section = (
                    f"<section id='{heading.lower().replace(' ', '-')}'><h2>{heading}</h2><p>It hides.</p></section>"
                )
                self.assertEqual([(HEADER, heading), (PARAGRAPH, "It hides.")], read_middle(section))
        for section in (
            "<section id='the-actors-share-discovery'><h2>The actor's share discovery</h2><p>It hides.</p></section>",
            "<section id='share-discovery'><span id='top'></span><h2>Share discovery</h2><p>It hides.</p></section>",
            "<div id='section-social-engineering'><h2>Social engineering</h2><p>It hides.</p></div>",
            "<section id='s-session-cookie-theft'><h2>Session cookie theft</h2><p>It hides.</p></section>",
        ):
            with self.subTest(section=section):
                self.assertEqual((PARAGRAPH, "It hides."), read_middle(section)[-1])
        self.assertEqual([], read_middle("<div id='newsletter'><h3>Newsletter</h3><p>One email a week.</p></div>"))
        self.assertEqual([], read_middle("<div id='newsletter-signup'><h3>Newsletter signup</h3><p>Weekly.</p></div>"))
        self.assertEqual([], read_middle("<div id='cookie-notice'><h3>Cookie notice</h3><p>Pick one.</p></div>"))
        self.assertEqual([], read_middle("<div id='cookie-notice'><h3>Your choices</h3><p>Pick one.</p></div>"))
        self.assertEqual([], read_middle("<div id='s-cookie-notice'><h3>Cookie notice</h3><p>Pick one.</p></div>"))
        self.assertEqual([], read_middle("<div id='sidebar-top'><h3>Top picks</h3><p>Pick one.</p></div>"))

    def test_the_recommendations_of_a_report_are_kept(self):
        cards = "<a href='/a'><h4>An award</h4></a><a href='/b'><h4>A holiday</h4></a>"
        for box in ("section id='recommendations'", "div class='report-recommendations'"):
            with self.subTest(box=box):
                tag = box.split()[0]
                advice = f"<{box}><h2>Recommendations</h2><ul><li>Block shortcut files.</li></ul></{tag}>"
                self.assertEqual(["Recommendations", "Block shortcut files."], lines_of(read_middle(advice)))
                self.assertEqual([], read_middle(f"<{box}><h2>Recommendations</h2>{cards}</{tag}>"))

    def test_advice_which_links_to_a_page_about_each_setting_is_kept(self):
        advice = [
            ("", "Turn on tamper protection", " in the settings of your antivirus."),
            ("Run ", "endpoint detection in block mode", " so that it can stop files which others miss."),
            ("Turn on ", "attack surface reduction rules", " to prevent common techniques."),
            ("Require ", "multifactor authentication", " for all users, with no exceptions."),
            ("Read the ", "guide for administrators", " before you change anything."),
        ]
        items = "".join(
            f"<li>{before}<a href='https://docs.example.org/{number}'>{link}</a>{after}</li>"
            for number, (before, link, after) in enumerate(advice)
        )
        expected = ["What to do", *["".join(parts) for parts in advice]]
        text = "".join(f"<p>{number}. {TEXT}</p>" for number in range(9))
        for name in ("content", "recommendations", "recommended-actions", "related-activity"):
            with self.subTest(name=name):
                section = f"<section class='{name}'><h2>What to do</h2><ul>{items}</ul></section>"
                self.assertEqual(expected, lines_of(read_article(f"<body>{text}{section}<p>{TEXT}</p></body>"))[9:-1])
                beside = f"<body><div><div>{text}</div>{section}</div></body>"
                self.assertEqual(expected, lines_of(read_article(beside))[9:])
        links = "".join(f"<li><a href='/{number}'>A story about some shoes</a></li>" for number in range(3))
        for name in ("recommended-actions", "related-activity"):
            with self.subTest(links=name):
                self.assertEqual([], read_middle(f"<div class='{name}'><h2>For you</h2><ul>{links}</ul></div>"))

    def test_headings_which_link_to_themselves(self):
        for address in ("#part", "https://blog.example.com/reports/copper-lantern#part"):
            sections = "".join(
                f"<h2><a href='{address}-{number}'>Part {number}</a></h2><p>It hides.</p>" for number in range(3)
            )
            expected = [line for number in range(3) for line in (f"Part {number}", "It hides.")]
            with self.subTest(address=address):
                self.assertEqual(expected, lines_of(read_middle(f"<div>{sections}</div>")))
                box = f"<div><h2><a href='{address}'>IOCs</a></h2><p>198.51.100.4</p></div>"
                page = f"<body><div><div><p>{TEXT}</p><p>The end. {TEXT}</p></div>{box}</div></body>"
                self.assertEqual(["IOCs", "198.51.100.4"], lines_of(read_article(page, base_url=PAGE_URL))[2:])

    def test_classes_which_say_what_is_near_an_element(self):
        for name in (
            "print:my-4 my-8",
            "has-meta-font-size",
            "content-with-sidebar",
            "with-sidebar",
            "no-sidebar",
            "author-note",
        ):
            with self.subTest(name=name):
                self.assertEqual([(PARAGRAPH, "It hides.")], read_middle(f"<div class='{name}'><p>It hides.</p></div>"))
        for name in ("share print:my-4", "has-icon sidebar", "sidebar", "related-posts_box"):
            with self.subTest(name=name):
                self.assertEqual([], read_middle(f"<div class='{name}'><p>Tell a friend.</p></div>"))

    def test_headings_which_could_start_either(self):
        links = "<ul><li><a href='/a'>Ten tips for a safer holiday</a></li><li><a href='/b'>An award</a></li></ul>"
        for heading in ("More from the loader", "More on this campaign", "Related malware"):
            with self.subTest(heading=heading):
                read = read_middle(f"<h3>{heading}</h3><p>It hides.</p>")
                self.assertEqual([(HEADER, heading), (PARAGRAPH, "It hides.")], read)
                self.assertEqual([], read_middle(f"<div><h3>{heading}</h3>{links}</div>"))
                card = f"<div><a href='/a'><h4>An award</h4></a><p>{'A long summary of the award. ' * 5}</p></div>"
                text = f"<p>{TEXT}</p>" * 20
                page = f"<article>{text}<h3>{heading}</h3><div>{card * 3}</div></article>"
                self.assertEqual([TEXT, heading], lines_of(read_article(page, base_url=PAGE_URL)))

    def test_a_short_last_box_of_indicators_is_kept(self):
        for content in (f"<p>{HASHES[0]}</p>", "<p>evil[.]example[.]com</p>", "<ul><li>198.51.100.4</li></ul>"):
            with self.subTest(content=content):
                box = f"<div><h2>IOCs</h2>{content}</div>"
                page = f"<body><div><div><p>{TEXT}</p><p>The end. {TEXT}</p></div>{box}</div></body>"
                lines = lines_of(read_article(page))
                self.assertEqual("IOCs", lines[2])
                self.assertEqual(4, len(lines))

    def test_indicators_beside_their_heading_are_kept(self):
        lists = "<h3>Hosts</h3><p>198.51.100.4</p><p>update.example.org</p>"
        after = "<div><h2>About Example</h2><p>We sell shoes.</p></div>"
        for content in (f"<h2>IOCs</h2>{lists}", f"<div><h2>IOCs</h2></div><div>{lists}</div>"):
            with self.subTest(content=content):
                page = f"<body><div><div><p>{TEXT}</p><p>The end. {TEXT}</p></div>{content}{after}</div></body>"
                expected = ["IOCs", "Hosts", "198.51.100.4", "update.example.org"]
                self.assertEqual(expected, lines_of(read_article(page))[2:])

    def test_a_link_to_another_report_about_indicators_is_left_out(self):
        for card in ("<a href='/x'><h4>Old loader IOCs</h4></a>", "<h4><a href='/x'>Old loader IOCs</a></h4>"):
            with self.subTest(card=card):
                self.assertEqual([], read_middle(f"<div class='related-posts'>{card}</div>"))
                page = f"<body><div><div><p>{TEXT}</p><p>The end. {TEXT}</p></div><div>{card}</div></div></body>"
                self.assertEqual([TEXT, f"The end. {TEXT}"], lines_of(read_article(page)))

    def test_plain_addresses_which_link_to_another_site_are_not_a_menu(self):
        values = ["198.51.100.4", "198.51.100.5", "update.example.org", "https://files.example.net/invoice"]
        items = "".join(
            f'<li><a href="https://scan.example.org/{number}">{v}</a></li>' for number, v in enumerate(values)
        )
        self.assertEqual([(LIST_ITEM, value) for value in values], read_middle(f"<ul>{items}</ul>"))

    def test_lists_of_links_to_techniques_and_vulnerabilities_are_kept(self):
        attack, other = "https://attack.mitre.org/techniques", "https://news.example.org"
        for links in (
            [("PowerShell", f"{attack}/T1059/001/"), ("Phishing", f"{attack}/T1566/")],
            [("T1059.001: PowerShell", f"{other}/1"), ("Phishing (T1566)", f"{other}/2"), ("T1105", f"{other}/3")],
            [("CVE-2031-10001", f"{other}/1"), ("CVE-2031-10002 (Example VPN)", f"{other}/2")],
        ):
            with self.subTest(links=links):
                items = "".join(f"<li><a href='{address}'>{name}</a></li>" for name, address in links)
                self.assertEqual([(LIST_ITEM, name) for name, _ in links], read_middle(f"<ul>{items}</ul>"))
                box = f"<div><h2>Techniques</h2><ul>{items}</ul></div>"
                page = f"<body><div><div><p>{TEXT}</p><p>The end. {TEXT}</p></div>{box}</div></body>"
                self.assertEqual(["Techniques", *[name for name, _ in links]], lines_of(read_article(page))[2:])

    def test_menus_which_mention_a_technique_or_vulnerability_are_left_out(self):
        titles = ["CVE-2031-10001: what it means for your business", "How we found CVE-2031-10002 last year"]
        items = "".join(f"<li><a href='/{number}'>{title}</a></li>" for number, title in enumerate(titles))
        self.assertEqual([], read_middle(f"<ul>{items}</ul>"))
        items = (
            "<li><a href='/about'>About</a></li>" * 9 + "<li><a href='https://attack.mitre.org/x'>ATT&CK</a></li>" * 2
        )
        page = f"<body><div><div><p>{TEXT}</p><p>The end. {TEXT}</p></div><div><ul>{items}</ul></div></div></body>"
        self.assertEqual([TEXT, f"The end. {TEXT}"], lines_of(read_article(page)))

    def test_an_aside_is_kept_when_it_is_part_of_the_text(self):
        findings = "<h3>Key findings</h3><p>The actor used stolen passwords.</p>"
        expected = [(HEADER, "Key findings"), (PARAGRAPH, "The actor used stolen passwords.")]
        self.assertEqual(expected, read_middle(f"<aside>{findings}</aside>"))
        for aside in (
            "<aside><h3>In the news</h3><p><a href='/x'>We have won an award again</a></p></aside>",
            "<aside><h3>Subscribe</h3><form><p>One email a week.</p><input name='email'></form></aside>",
            "<aside class='newsletter'><p>One email a week.</p></aside>",
            "<aside role='complementary'><p>One email a week.</p></aside>",
        ):
            with self.subTest(aside=aside):
                self.assertEqual([], read_middle(aside))

    def test_a_heading_in_a_button_is_kept(self):
        read = read_middle("<h2><button>Indicators</button></h2><p>It hides.</p><button>Copy</button>")
        self.assertEqual([(HEADER, "Indicators"), (PARAGRAPH, "It hides.")], read)

    def test_a_comment_in_a_code_sample_is_kept(self):
        code = '<pre><code>run()<span class="comment"> # start it</span></code></pre>'
        self.assertEqual([(PARAGRAPH, "run() # start it")], read_middle(code))


TOOLS = [("Rclone", "copies files"), ("AnyDesk", "gives remote access"), ("PsExec", "runs commands on hosts")] * 2

BLOCKS = {
    "list": ("<ul>{}</ul>", "<li>{}: {}</li>"),
    "table": ("<table>{}</table>", "<tr><td>{}</td><td>{}</td></tr>"),
    "definitions": ("<dl>{}</dl>", "<dt>{}</dt><dd>{}</dd>"),
    "paragraphs": ("{}", "<p>{} {}</p>"),
    "headings": ("{}", "<h3>{}</h3><p>{}</p>"),
    "code": ("<pre>{}</pre>", "{} {}\n"),
    "quote": ("<blockquote>{}</blockquote>", "<p>{} {}</p>"),
    "aside": ("<aside><h3>Tools</h3>{}</aside>", "<p>{} {}</p>"),
}
LINKS = {
    "no links": lambda name, use, link: (name, use),
    "each name": lambda name, use, link: (link(name), use),
    "in brackets": lambda name, use, link: (name, f"{use} ({link('guide')})"),
    "everything": lambda name, use, link: (link(name), link(use)),
}


class TestWhatIsKept(TestCase):
    """Lists, tables and other blocks inside an article are kept, whatever is linked in them and most names."""

    def assert_kept(self, box, sites=("https://tools.example.org", "https://blog.example.com")):
        """Checks every kind of block in the given box, at the start, middle and end of an article."""
        text = [f"<p>{number}. {TEXT}</p>" for number in range(8)]
        for (kind, (whole, part)), (links, add_links), site in itertools.product(BLOCKS.items(), LINKS.items(), sites):
            if kind == "headings" and links in ("each name", "everything") and site.startswith("https://blog"):
                continue  # these are the same as cards for other posts
            tools = [
                add_links(name, use, lambda words, address=f"{site}/{number}": f"<a href='{address}'>{words}</a>")
                for number, (name, use) in enumerate(TOOLS)
            ]
            block = box.format(whole.format("".join(part.format(*tool) for tool in tools)))
            for position in (0, 4, 8):
                with self.subTest(box=box, kind=kind, links=links, site=site, position=position):
                    page = f"<body><article>{''.join([*text[:position], block, *text[position:]])}</article></body>"
                    read = "\n".join(lines_of(read_article(page, base_url=PAGE_URL)))
                    for name, use in TOOLS[:3]:
                        self.assertEqual((2, 2), (read.count(name), read.count(use)), read)
                    self.assertEqual(8, read.count(TEXT))

    def test_blocks_in_ordinary_boxes(self):
        for box in (
            "{}",
            "<div>{}</div>",
            "<figure class='wp-block-table'>{}</figure>",
            "<section><h2>T</h2>{}</section>",
        ):
            self.assert_kept(box)

    def test_blocks_in_boxes_whose_name_only_contains_a_word_for_what_is_around_an_article(self):
        for word in sorted(article_text.SURROUNDING_WORDS):
            self.assert_kept(
                f"<section id='{word}-theft' class='acme-{word}-review'><h2>T</h2>{{}}</section>",
                sites=["https://tools.example.org"],
            )

    def test_a_table_is_kept_whatever_its_box_is_called(self):
        table = "<table><tr><td><a href='/1'>Rclone</a></td><td>copies files</td></tr></table>"
        for name in ("sidebar", "related-posts", "newsletter"):
            with self.subTest(name=name):
                self.assertEqual(
                    [(PARAGRAPH, "Rclone | copies files")], read_middle(f"<div class='{name}'>{table}</div>")
                )

    def test_links_to_other_pages_with_their_titles_are_left_out(self):
        link = "<a href='/x'>Ten tips for a safer holiday season</a>"
        for block in (
            f"<p>{link}</p>",
            f"<ul><li>{link}</li><li>{link}</li></ul>",
            f"<div><h3>Read</h3><p>{link}</p></div>",
        ):
            with self.subTest(block=block):
                self.assertEqual([], read_middle(block))
                self.assertNotEqual([], read_middle(block.replace("'/x'", "'https://docs.example.org/x'")))


class TestLines(TestCase):
    def test_line_breaks_and_inline_elements(self):
        read = read_middle("<p>One <b>bold</b>\n  word<br>Two<br/>\n<br>Three</p><div>Four<div>Five</div>Six</div>")
        self.assertEqual(["One bold word", "Two", "Three", "Four", "Five", "Six"], lines_of(read))

    def test_code_keeps_its_lines_and_placeholders(self):
        read = read_middle("<pre>net user &lt;name&gt; /add\n\n  del &lt;b&gt;.exe</pre>")
        self.assertEqual(["net user <name> /add", "del <b>.exe"], lines_of(read))

    def test_types(self):
        read = read_middle("<h2>Title</h2><ul><li>Item <i>one</i></li><li><p>Item two</p></li></ul>")
        self.assertEqual([(HEADER, "Title"), (LIST_ITEM, "Item one"), (LIST_ITEM, "Item two")], read)

    def test_a_second_copy_of_a_paragraph_is_left_out(self):
        long, short = "A copy for small screens. " * 4, "cmd.exe"
        read = read_middle(f"<p>{long}</p><p>{short}</p><p>{long}</p><p>{short}</p>")
        self.assertEqual([long.strip(), short, short], lines_of(read))


class TestTables(TestCase):
    def rows(self, table):
        return [line.split(CELL_SEPARATOR) for line in lines_of(read_middle(f"<table>{table}</table>"))]

    def test_a_cell_which_spans_rows_is_repeated(self):
        rows = self.rows(
            "<tr><td rowspan=2>Execution</td><td>T1059</td></tr><tr><td>T1053</td></tr><tr><td>Impact</td><td>T1486</td>"
        )
        self.assertEqual([["Execution", "T1059"], ["Execution", "T1053"], ["Impact", "T1486"]], rows)

    def test_a_list_in_a_cell_is_one_item_to_a_line(self):
        rows = self.rows("<tr><td>Domains</td><td>a.example.com<br>b.example.com</td></tr>")
        self.assertEqual([["Domains", "a.example.com"], ["b.example.com"]], rows)

    def test_matching_lists_in_two_cells_stay_together(self):
        rows = self.rows("<tr><td>a.exe<br>b.exe</td><td><p>Loader</p><p>Stealer</p></td></tr>")
        self.assertEqual([["a.exe", "Loader"], ["b.exe", "Stealer"]], rows)

    def test_a_caption_is_kept(self):
        rows = self.rows("<caption>Table 1. Hosts</caption><tr><td>a.example.com</td><td>Server</td></tr>")
        self.assertEqual([["Table 1. Hosts"], ["a.example.com", "Server"]], rows)

    def test_a_table_used_for_layout(self):
        table = "<tr><td>1<br>2</td><td><pre>first()\nsecond()</pre></td></tr>"
        self.assertEqual([["1"], ["2"], ["first()"], ["second()"]], self.rows(table))


class TestUntrustedPages(TestCase):
    def test_no_markup_or_script_is_returned(self):
        read = read_middle(
            "<script>alert(1)</script><style>p{}</style><p onclick='alert(2)'>Text <a href='javascript:alert(3)'>link</a>"
            "</p><img src='javascript:alert(4)'><img src='data:text/html,alert(5)' onerror='alert(6)'>"
            "<iframe src='https://example.org'>alert(7)</iframe><svg onload='alert(8)'><text>alert(9)</text></svg>"
        )
        self.assertEqual([(PARAGRAPH, "Text link")], read)

    def test_image_addresses(self):
        read = read_middle(
            "<img src='/a.png'><img src='data:image/gif;base64,AA' data-src='b.png'><img><img src='http://['>"
            f"<img src='/a.png'><img src='/{'x' * 900}.png'>"
        )
        self.assertEqual(
            [(IMAGE, "https://blog.example.com/a.png"), (IMAGE, "https://blog.example.com/reports/b.png")], read
        )

    def test_a_page_which_gives_another_base_address(self):
        page = f"<html><head><base href='https://cdn.example.com/x/'></head><body><p>{TEXT}<img src='a.png'></p></body>"
        self.assertIn((IMAGE, "https://cdn.example.com/x/a.png"), read_article(page, base_url=PAGE_URL))

    def test_badly_formed_pages(self):
        for page in ("", b"", " ", "\x00", "<!-- -->", "<html>", "<p", "<?xml version='1.0' encoding='x'?>", "<table>"):
            with self.subTest(page=page):
                self.assertEqual([], lines_of(read_article(page)))
        self.assertEqual([TEXT], lines_of(read_article(f"<p>{TEXT}</div></table><p></b>")))
        self.assertEqual(["\ufffd " + TEXT], lines_of(read_article("<p>\x00" + "\ufffd " + TEXT)))
        # A lone surrogate can't be stored
        self.assertEqual(["? " + TEXT], lines_of(read_article("<p>\ud800 " + TEXT)))

    def test_pages_made_to_be_slow(self):
        size = 2_000_000
        spanning = f"<table>{('<tr>' + '<td rowspan=99999>' + 'y' * 90) * 40}{'<tr><td>1' * (size // 9)}</table>"
        for name, content in {
            "elements": "<i></i>" * (size // 7),
            "headings": "<i></i><h3>Related posts</h3>" * (size // 29),
            "nesting": "<div class=menu>x" * (size // 17),
            "nested menus": f"<p>{'word ' * (size // 6)}</p>{'<div class=menu>' * 240}{'abc ' * (size // 16)}",
            "headings in a small box": f"<p>{'word ' * (size // 6)}</p><div>"
            + "<div><h3>Related posts</h3></div>" * (size // 60),
            "headings in named boxes": "<div id='share-this'><h2>" * 100 + "x y " * (size // 4),
            "headings around a script": f"{'<div><h2>' * 100}IOCs<script>{'x y ' * (size // 4)}</script>",
            "columns": f"<table><tr>{'<td>a' * (size // 10)}<td>{'b<br>' * (size // 10)}</table>",
            "spanning cells": spanning,
            "images": "<img src=/a>" * (size // 12),
        }.items():
            with self.subTest(name), mock.patch.object(article_text, "MAX_ELEMENTS", 20_000):
                start = time.monotonic()
                blocks = read_article(f"<body><p>{TEXT}</p>{content}")
                # This takes about half a second: the rest is room for a busy machine
                self.assertLess(time.monotonic() - start, 10)
                self.assertLess(sum(len(text) for _, text in blocks), 2 * size)

    def test_thousands_of_linked_headings(self):
        heading = "<h3><a href='/a'>Read next</a></h3>"
        for name, content in {"together": heading * 20_000, "in boxes": f"<div>{heading}</div>" * 13_000}.items():
            with self.subTest(name), mock.patch.object(article_text, "MAX_ELEMENTS", 40_000):
                start = time.monotonic()
                self.assertEqual([TEXT], lines_of(read_article(f"<body><p>{TEXT}</p>{content}", base_url=PAGE_URL)))
                # About a second. It was over 20 when each heading looked at all of the ones after it
                self.assertLess(time.monotonic() - start, 10)


class TestMapAllHtml(TestCase):
    """What the rest of Thread gets from a page."""

    def map_page(self, page, **kwargs):
        response = requests.Response()
        response.status_code, response._content, response.url = 200, page.encode(), PAGE_URL
        response.headers["Content-Type"] = "text/html; charset=utf-8"
        response.encoding = "utf-8"
        with mock.patch.object(WebService, "get_response_from_url", return_value=response) as fetch:
            result = asyncio.run(WebService().map_all_html(PAGE_URL, **kwargs))
        fetch.assert_called_once_with(PAGE_URL)
        return result

    def test_elements_match_the_text(self):
        for name, (page, _, _) in PAGES.items():
            with self.subTest(layout=name):
                elements, article = self.map_page(page)
                self.assertEqual(article.text.split("\n"), [e["text"] for e in elements if e["tag"] != "img"])

    def test_the_report_page_shows_every_sentence_and_image_in_order(self):
        elements, article = self.map_page(PAGES["wordpress"][0])
        token_svc = TokenService()
        asyncio.run(token_svc.init())
        sentences = token_svc.tokenize_sentence(article.text.replace("\n", "<br>"))
        for number, item in enumerate([*elements, *sentences]):
            item.update(uid=number, found_status=0, is_ioc=False)
        shown = asyncio.run(WebService().build_final_html(elements, sentences))
        self.assertEqual([s["uid"] for s in sentences], [item["uid"] for item in shown if item["tag"] != "img"])
        self.assertEqual("https://cdn.example.com/chain.png", next(i["text"] for i in shown if i["tag"] == "img"))
        tags = {item["text"].strip(): item["tag"] for item in shown}
        self.assertEqual("header", tags["Technical analysis"])
        self.assertEqual("li", tags["It lists running programs."])

    def test_sentence_limit(self):
        elements, article = self.map_page(PAGES["wordpress"][0], sentence_limit=3)
        self.assertEqual(3, sum(element["tag"] != "img" for element in elements))
        self.assertIn(HASHES[0], article.text)

    def test_animated_images_are_left_out(self):
        elements, _ = self.map_page(as_page("<img src='/a.gif'><img src='/b.webp?w=1'><img src='/c.png'>"))
        images = [element["text"] for element in elements if element["tag"] == "img"]
        self.assertEqual(["https://blog.example.com/c.png"], images)

    def test_newspaper_is_used_when_too_little_is_read(self):
        page = as_page(f"<p>Second. {TEXT}</p>")
        for result in ({"return_value": []}, {"side_effect": ValueError("made-up fault")}):
            with self.subTest(result), mock.patch("threadcomponents.service.web_svc.read_article", **result):
                elements, article = self.map_page(page)
                self.assertIn(TEXT, article.text)
                self.assertTrue(any(element["text"] == TEXT for element in elements))

    def test_newspaper_is_not_given_a_very_large_page(self):
        with mock.patch("newspaper.Article.parse") as parse:
            self.assertEqual((None, None), self.map_page("<body>" + "<i></i>" * 300_000))
        parse.assert_not_called()

    def test_a_page_with_no_text(self):
        self.assertEqual((None, None), self.map_page("<html><body><nav>Menu</nav></body></html>"))
