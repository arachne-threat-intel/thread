"""
Made-up threat reports for testing how Thread reads a web page. The wording, names and indicators are all invented:
domains and addresses are from the ranges reserved for documentation, and hashes are counters.

Each page copies a layout that real sites use. PAGES maps a name to (html, keep, leave_out): text which must be read, in
this order and once each, and text from around the article which must not be.
"""

HASHES = [f"{number:064x}" for number in range(0xA1, 0xA6)]

HEAD = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Copper Lantern intrusion</title>
<style>.hidden-style { color: red }</style><script>var tracking = "script text";</script></head><body>"""

MENU = "".join(
    f'<li class="menu-item"><a href="/p/{number}">{name}</a></li>'
    for number, name in enumerate(
        ["Managed Endpoint Platform", "Identity Shield Platform", "Pricing Plans", "Partner Portal", "Customer Stories"]
    )
)
TOP = f"""<div class="cookie-banner" id="cookie-consent"><p>We use cookies to improve your experience on this site.</p>
<button>Accept all cookies</button></div>
<header class="site-header"><nav class="main-nav"><ul>{MENU}</ul></nav></header>"""

BOTTOM = """<footer class="site-footer"><div><p>Copyright Example Security. All rights reserved.</p>
<ul><li><a href="/privacy">Privacy Policy</a></li><li><a href="/careers">Careers at Example</a></li></ul></div></footer>
</body></html>"""

RELATED = """<div class="related-posts"><h3>More blogs like this</h3>
<div class="card"><a href="/blog/other"><h4>Ten tips for a safer holiday season</h4></a>
<p>Read our advice on how to keep your family safe while shopping online this year.</p></div>
<div class="card"><a href="/blog/award"><h4>Example Security wins an industry award</h4></a></div></div>"""

NEWSLETTER = """<div class="newsletter-signup"><h3>Subscribe to our newsletter</h3>
<p>Get the latest research delivered to your inbox every single week.</p>
<form><input type="email" placeholder="Work email"><button>Sign up now</button></form></div>"""

SHARE = """<div class="social-share"><span>Share this post</span><ul><li><a href="https://social.example/share">Share on
Socialnet</a></li><li><a href="https://chat.example/share">Copy the link</a></li></ul></div>"""

AROUND = [
    "We use cookies",
    "Accept all cookies",
    "Managed Endpoint Platform",
    "Pricing Plans",
    "Copyright Example Security",
    "Careers at Example",
    "script text",
    "hidden-style",
]
AROUND_RELATED = ["More blogs like this", "Ten tips for a safer", "keep your family safe", "wins an industry award"]
AROUND_NEWSLETTER = ["Subscribe to our newsletter", "delivered to your inbox", "Sign up now"]
AROUND_SHARE = ["Share this post", "Socialnet", "Copy the link"]

INTRO = """<p>In October the actor we call Copper Lantern sent invoices to staff at several logistics firms. The
messages carried an archive, and the archive held a shortcut file which started PowerShell.</p>"""
LOADER = """<p>The loader, <strong>LanternDrop</strong>, copies itself to the user's profile and adds a scheduled task named
<code>UpdateLantern</code> so that it runs again after a restart. It then waits for ten minutes.</p>"""
COMMANDS = """<p>Once it is running, the loader sends the host name and the user name to its server over HTTPS. The
operators reply with commands, which the loader runs with cmd.exe.</p>"""
CONCLUSION = """<p>Copper Lantern keeps its tools simple and relies on people opening attachments. Blocking shortcut files in
archives would have stopped every case we saw.</p>"""
ADVICE = "<p>Customers should reset the passwords of affected accounts and review new scheduled tasks.</p>"

STORY = [
    "In October the actor we call Copper Lantern",
    "a shortcut file which started PowerShell",
    "The loader, LanternDrop, copies itself",
    "UpdateLantern so that it runs again",
    "sends the host name and the user name",
    "Copper Lantern keeps its tools simple",
]


def _component(kind, content):
    return f'<div class="cmp cmp-{kind}"><div class="cmp-{kind}__inner">{content}</div></div>'


def _image(name):
    return f'<img src="https://cdn.example.com/{name}.png" alt="Screenshot {name}" loading="lazy">'


# The article is a row of text blocks split by image blocks, and the indicators are in the last text block
_blocks = []
for block_number, block_html in enumerate(
    [
        INTRO,
        "<h2>Initial access</h2>" + LOADER,
        *[
            f"<h2>Stage {number}</h2><p>During stage {number} the operators, working by hand, looked for file shares and "
            f"copied about {number}0 documents to a staging folder. They deleted the folder afterwards.</p>"
            for number in range(1, 16)
        ],
        "<h2>Malware analysis</h2>" + COMMANDS,
    ]
):
    _blocks += [_component("text", block_html), _component("image", _image(f"figure-{block_number}"))]
_blocks.append(
    _component(
        "text",
        f"""<h2>Conclusion</h2>{CONCLUSION}<h2>Protections</h2>{ADVICE}<h2>IOCs</h2>
<h3>URLs</h3><p>hxxps://files[.]example[.]net/invoice<br>hxxp://203[.]0[.]113[.]10/gate.php</p>
<h3>Hosts</h3><p>198.51.100.23<br/>
198.51.100.24<br>
update.example.org</p>
<h3>Files</h3><p>{"<br>".join(HASHES)}</p>""",
    )
)
SIBLING_BLOCKS = (
    f"""{HEAD}{TOP}<div class="root responsivegrid"><section class="hero"><h1>Copper Lantern intrusion</h1></section>
<div class="row"><div class="col-9">{"".join(_blocks)}</div></div></div>{RELATED}{BOTTOM}""",
    [
        *STORY[:4],
        "Stage 1",
        "During stage 1 the operators",
        "During stage 15 the operators",
        "Malware analysis",
        *STORY[4:5],
        "Conclusion",
        *STORY[5:],
        "Protections",
        "reset the passwords of affected accounts",
        "IOCs",
        "URLs",
        "hxxps://files[.]example[.]net/invoice",
        "hxxp://203[.]0[.]113[.]10/gate.php",
        "Hosts",
        "198.51.100.23",
        "198.51.100.24",
        "update.example.org",
        "Files",
        *HASHES,
    ],
    [*AROUND, *AROUND_RELATED],
)

# A WordPress article which ends with tables of indicators, with share, newsletter and related blocks inside <article>
WORDPRESS = (
    f"""{HEAD}{TOP}<main id="primary" class="site-main"><article class="post type-post hentry">
<header class="entry-header"><h1 class="entry-title">Copper Lantern intrusion</h1></header>{SHARE}
<div class="entry-content">{INTRO}<figure class="wp-block-image">{_image("chain")}<figcaption>Figure 1. How the attack
unfolds</figcaption></figure><h2 class="wp-block-heading">Technical analysis</h2>{LOADER}
<ul class="wp-block-list"><li>It lists running programs.</li><li>It takes <em>screenshots</em> every minute.</li></ul>
{COMMANDS}<pre class="wp-block-code"><code>schtasks /create /tn UpdateLantern
powershell -File C:\\Users\\Public\\lantern.ps1</code></pre>
<h2 class="wp-block-heading">Conclusion</h2>{CONCLUSION}{NEWSLETTER}
<h2 class="wp-block-heading">IoCs</h2><h3>Files</h3><figure class="wp-block-table"><table><thead><tr><th>SHA-256</th>
<th>Filename</th><th>Description</th></tr></thead><tbody>
<tr><td>{HASHES[0]}</td><td>invoice.lnk</td><td>Shortcut that starts the loader.</td></tr>
<tr><td><p>{HASHES[1]}</p></td><td><p>lantern.ps1</p></td><td><p>LanternDrop loader.</p></td></tr></tbody></table></figure>
<h3>Network</h3><figure class="wp-block-table"><table><tr><td><strong>IP</strong></td><td><strong>Domain</strong></td><td>
<strong>First seen</strong></td></tr><tr><td>192.0.2[.]77</td><td>cdn[.]example[.]com</td><td>2031-10-02</td></tr></table>
</figure>{ADVICE}</div>{RELATED}</article></main>
<aside class="sidebar"><h3>Popular tags</h3><p>Ransomware, phishing and cloud security</p></aside>{BOTTOM}""",
    [
        *STORY[:2],
        "Figure 1. How the attack",
        "Technical analysis",
        *STORY[2:4],
        "It lists running programs.",
        "It takes screenshots every minute.",
        STORY[4],
        "schtasks /create /tn UpdateLantern",
        "powershell -File",
        "Conclusion",
        STORY[5],
        "IoCs",
        "Files",
        "SHA-256",
        HASHES[0],
        "Shortcut that starts the loader.",
        HASHES[1],
        "LanternDrop loader.",
        "Network",
        "192.0.2[.]77",
        "2031-10-02",
        "reset the passwords of affected accounts",
    ],
    [*AROUND, *AROUND_RELATED, *AROUND_NEWSLETTER, *AROUND_SHARE, "Popular tags", "Ransomware, phishing and cloud"],
)

# Menus built from plain divs, no <article> or <main>, and the indicator table in its own block after the conclusion
_mega_menu = "".join(
    f"""<div class="nav_dropdown"><div class="nav_title">Solutions group {number}</div><div class="nav_link-list">
<a href="/s/{number}">Solution {number} overview</a><p class="nav_text">Protect every one of your devices with solution
{number}, watched day and night by our own team of experts.</p></div></div>"""
    for number in range(12)
)
HEAVY_MENU = (
    f"""{HEAD}<div class="page-wrapper"><div class="navbar_component">{_mega_menu}</div>
<div class="section_blog-post"><div class="blog-post_content"><h1>Copper Lantern intrusion</h1>
<div class="rich-text w-richtext">{INTRO}<h2>What happened</h2>{LOADER}{COMMANDS}<h2>Conclusion</h2>{CONCLUSION}</div>
<div class="ioc-block"><h2>Indicators of Compromise</h2><div class="w-embed"><table><tr><th>Item</th><th>Description</th></tr>
<tr><td>{HASHES[2]}</td><td>LanternDrop loader</td></tr><tr><td>198.51.100.99</td><td>Command server</td></tr>
<tr><td>UpdateLantern</td><td>Scheduled task name</td></tr></table></div></div></div></div>
{RELATED}{NEWSLETTER}</div>{BOTTOM}""",
    [
        *STORY,
        "Indicators of Compromise",
        HASHES[2],
        "LanternDrop loader",
        "198.51.100.99",
        "Command server",
        "Scheduled task name",
    ],
    [
        *AROUND[2:],
        *AROUND_RELATED,
        *AROUND_NEWSLETTER,
        "Solutions group",
        "Solution 3 overview",
        "watched day and night",
    ],
)

# Columns inside columns, and a technique table whose tactic cell covers several rows
NESTED_COLUMNS = (
    f"""{HEAD}{TOP}<main><div class="wp-block-columns"><div class="wp-block-column"><div class="wp-block-group">{INTRO}
<div class="wp-block-columns"><div class="wp-block-column"><h2>Loader</h2>{LOADER}</div><div class="wp-block-column">
<h2>Commands</h2>{COMMANDS}</div></div></div><div class="wp-block-group"><h2>MITRE ATT&amp;CK techniques</h2>
<table><thead><tr><th>Tactic</th><th>Technique</th><th>Use</th></tr></thead><tbody>
<tr><td rowspan="2">Execution</td><td>T1059.001</td><td>PowerShell ran the loader</td></tr>
<tr><td>T1053.005</td><td>A scheduled task restarted it</td></tr>
<tr><td>Command and Control</td><td>T1071.001</td><td>HTTPS carried the commands</td></tr></tbody></table>
<h2>Hunting queries</h2><pre>DeviceProcessEvents
| where FileName == "schtasks.exe"
| where ProcessCommandLine has "UpdateLantern"</pre></div>
<div class="wp-block-group"><h2>Conclusion</h2>{CONCLUSION}</div></div>
<div class="wp-block-column sidebar">{NEWSLETTER}</div></div>{SHARE}</main>{BOTTOM}""",
    [
        *STORY[:2],
        "Loader",
        *STORY[2:4],
        "Commands",
        STORY[4],
        "MITRE ATT&CK techniques",
        "T1059.001",
        "PowerShell ran the loader",
        "T1053.005",
        "A scheduled task restarted it",
        "T1071.001",
        "HTTPS carried the commands",
        "Hunting queries",
        "DeviceProcessEvents",
        '| where FileName == "schtasks.exe"',
        '| where ProcessCommandLine has "UpdateLantern"',
        "Conclusion",
        STORY[5],
    ],
    [*AROUND, *AROUND_NEWSLETTER, *AROUND_SHARE],
)

# No paragraphs: text sits in divs split by <br>, and the indicators are a list of <code> items
PLAIN_DIVS = (
    f"""{HEAD}{TOP}<div id="content"><div class="post-body">In October the actor we call Copper Lantern sent invoices to
staff at several logistics firms.<br><br>The archive held a shortcut file which started PowerShell, and the loader
then waited for ten minutes before it did anything else.<br><br><b>Conclusion</b><br>Copper Lantern keeps its tools simple
and relies on people opening attachments.<br><br><b>Indicators</b><ul><li><code>{HASHES[3]}</code></li>
<li><code>203.0.113.44</code></li><li><code>mail.example.net</code></li></ul></div></div>{BOTTOM}""",
    [
        "In October the actor we call Copper Lantern",
        "The archive held a shortcut file",
        "Conclusion",
        "Copper Lantern keeps its tools simple",
        "Indicators",
        HASHES[3],
        "203.0.113.44",
        "mail.example.net",
    ],
    AROUND,
)

PAGES = {
    "sibling blocks": SIBLING_BLOCKS,
    "wordpress": WORDPRESS,
    "heavy menu": HEAVY_MENU,
    "nested columns": NESTED_COLUMNS,
    "plain divs": PLAIN_DIVS,
}
