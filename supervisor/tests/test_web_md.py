"""The web UI's Markdown (web_md.py): what instances write reads as they meant it, and never runs as markup."""
from __future__ import annotations

import json
import random
import re
from pathlib import Path
import unittest

from supervisor import web_md


def md(text: str) -> str:
    out = str(web_md.render(text))
    assert out.startswith('<div class="md">') and out.endswith("</div>")
    return out[len('<div class="md">'):-len("</div>")]


class FootnotesTest(unittest.TestCase):
    def test_inline_link_with_a_footnote_shaped_label(self):
        source = "[^1](https://x.example)"
        self.assertEqual(md(source),
                         '<p><a href="https://x.example" rel="noopener noreferrer" target="_blank">^1</a></p>')
        self.assertEqual(md("[^1](relative)"), "<p>^1</p>")
        self.assertEqual(web_md.plain_lines(source + "\n\n[^1]: N"), ["", "(https://x.example)", "", "N"])

    def test_task_fence_keeps_footnote_syntax_literal(self):
        for opener in ("```", "> ```"):
            continuation = "  > " if opener.startswith(">") else "  "
            source = f"- [ ] {opener}\n{continuation}x[^1]\n{continuation}```\n\nA[^1]\n\n[^1]: N"
            with self.subTest(opener=opener):
                out = md(source)
                self.assertIn("<code>x[^1]</code>", out)
                self.assertEqual(out.count('class="fnref"'), 1)

    def test_footnote_markers_stay_out_of_rendered_html(self):
        rng = random.Random(1729)
        for _ in range(80):
            fence = rng.choice(("```", "~~~~"))
            block = [fence, "x[^1]", fence]
            for _ in range(rng.randint(1, 5)):
                prefix, continuation = rng.choice((
                    ("- ", "  "), ("1. ", "   "), ("- [x] ", "  "), ("> ", "> "),
                ))
                block = [prefix + block[0], *(continuation + line for line in block[1:])]
            source = "\n".join(block) + "\n\nA[^1]\n\n[^1]: N"
            with self.subTest(source=source):
                out = md(source)
                self.assertIn("<code>x[^1]</code>", out)
                self.assertNotRegex(out, f"[{web_md.OPEN}{web_md.CLOSE}]")

    def test_task_content_keeps_heading_and_indented_text_rules(self):
        source = "- [x] > # Heading[^1]\n  >\n  >     x[^1]\n\n[^1]: N"
        out = md(source)
        self.assertIn("<blockquote><h2>Heading<sup", out)
        self.assertIn("x[^1]", out)
        self.assertEqual(out.count('class="fnref"'), 1)

    def test_shared_vectors(self):
        cases = json.loads(Path(__file__).with_name("footnotes.json").read_text())["cases"]
        for case in cases:
            with self.subTest(case["name"]):
                body, notes = web_md.footnotes(case["markdown"])
                def shown(text):
                    return web_md._FN_MARK.sub(r"⟦\1⟧", text)
                self.assertEqual(shown(body), case["body"])
                self.assertEqual([shown(note) for note in notes], case["notes"])
                self.assertEqual(md(case["markdown"]).count('class="fnback"'), len(notes))

    def test_link_ids_and_escaping(self):
        hostile = '"><img/src=x/onerror=alert(1)>'
        source = f'First[^{hostile}] and again[^{hostile}].\n\n[^{hostile}]: <script>bad</script>'
        out = md(source)
        first = re.search(r'<sup class="fnref"><a id="fnref-([0-9a-f]{16})-1" href="#fn-\1-1">1</a></sup>', out)
        self.assertIsNotNone(first)
        key = first[1]
        self.assertIn(f'<sup class="fnref"><a href="#fn-{key}-1">1</a></sup>', out)
        self.assertIn(f'<section class="footnotes"><hr><ol><li id="fn-{key}-1"><p>&lt;script&gt;bad&lt;/script&gt;', out)
        self.assertIn(f'<a class="fnback" href="#fnref-{key}-1" aria-label="Back to the text">↩</a></p>', out)
        for raw in ("<img", "<script", "target=", "style="):
            self.assertNotIn(raw, out)
        self.assertNotIn(f"fn-{key}-1", md(source.replace("First", "Second")))

    def test_reference_links_with_numeric_labels_unchanged(self):
        self.assertEqual(md("See [3] and [12].\n\n[3]: https://example.com"),
                         '<p>See <a href="https://example.com" rel="noopener noreferrer" target="_blank">3</a>'
                         ' and [12].</p>')

    def test_container_definitions_and_code_are_literal(self):
        source = (
            "A[^x].\n\n> [^x]: Quote.\n\n- item\n  [^x]: List.\n\n- ~~~\n  [^x]\n  ~~~\n\n"
            "    [^x]: Code.\n\n[^x]: ~~~\n    within [^x]\n\nOutside[^x]."
        )
        out = md(source)
        self.assertEqual(out.count('class="fnref"'), 2)
        for literal in ("[^x]: Quote.", "[^x]: List.", "[^x]: Code.", "within [^x]"):
            self.assertIn(literal, out)
        self.assertIn("within [^x]</code></pre>", out)

    def test_table_responsive_label_and_dotted_prose(self):
        source = ("| Header[^label:thing] | Other |\n| --- | --- |\n| Cell | Other |\n\n"
                  "Lead: one[^label:thing] · two · three\n\n[^label:thing]: Note.")
        out = md(source)
        self.assertIn('<td data-label="Header">Cell</td>', out)
        self.assertIn("<p>Lead:</p><ul><li>one<sup", out)
        self.assertEqual(out.count('class="fnref"'), 2)


class QuoteAnswerTest(unittest.TestCase):
    def test_answers_could_not_be_tied_to_quotes(self):
        from supervisor.web_views import _my_text
        text = "> q1\n\nanswer 1\n\n> q2\n\n> q3\n\nanswer 3\n\nelse"
        self.assertEqual(str(_my_text(text)),
                         '<blockquote class="wrap">q1</blockquote><div class="wrap">answer 1</div>'
                         '<blockquote class="wrap">q2</blockquote><blockquote class="wrap">q3</blockquote>'
                         '<div class="wrap">answer 3\n\nelse</div>')


class NeverMarkupTest(unittest.TestCase):
    EVIL = [
        "<script>alert(1)</script>", "<img src=x onerror=alert(1)>", "[x](javascript:alert(1))",
        "[x](JaVaScRiPt:alert(1))", "[x]( javascript:alert(1) )", "![a](javascript:alert(1))", "[x](data:text/html,hi)",
        '<https://a.example/"onmouseover="alert(1)>', 'https://a.example/"onmouseover="alert(1)',
        '[x](https://a.example/"onmouseover="alert(1))', '```"><script>alert(1)</script>\ncode\n```',
        "| <b>h</b> |\n|---|\n| <i>c</i> |", "> <script>q</script>", "- [ ] <script>t</script>",
        "**<script>b</script>**", "`<script>c</script>`", "\ue0000\ue001 \ue000" + "1" + "\ue001",
        "<a href='javascript:x'>a</a>", "[a](https://ok.example) <style>body{}</style>",
    ]

    def test_nothing_written_runs_as_markup(self):
        for text in self.EVIL:
            out = md(text)
            self.assertNotRegex(out, r"<(script|img|style|iframe)\b", text)
            for tag in re.findall(r"<[a-z][^>]*>", out):         # real tags only: escaped text is text
                self.assertNotRegex(tag, r"\son[a-z]+\s*=", (text, tag))
            self.assertNotIn("javascript:", re.sub(r"&[a-z]+;", "", " ".join(re.findall(r'href="([^"]*)"', out))).lower(),
                             text)
            for href in re.findall(r'href="([^"]*)"', out):
                self.assertTrue(href.startswith(("http://", "https://", "mailto:")), (text, href))
            for attr in re.findall(r'\s[a-z-]+="([^"]*)"', out):
                self.assertNotIn("<", attr, text)

    def test_deep_nesting_never_breaks_the_page(self):
        """Codex review: 1100 nested quotes raised RecursionError, and the stored answer broke every later render."""
        for text in (">" * 1100 + " text", "\n".join("  " * k + "- item" for k in range(600)), "> - " * 400 + "x"):
            out = md(text)
            self.assertIn("text" if text.endswith("text") else "item" if "item" in text else "x", out)

    def test_a_forged_placeholder_is_only_text(self):
        out = md("[a](https://ok.example) and \ue0000\ue001")
        self.assertEqual(out.count("<a "), 1)

    def test_linkify_escapes_text_and_only_links_bare_web_addresses(self):
        source = "**Visit** <b>\n(http://example.com/a(b)?x=1&y=2). mailto:a@example.com"
        self.assertEqual(web_md.linkify(source),
                         '**Visit** &lt;b&gt;\n(<a href="http://example.com/a(b)?x=1&amp;y=2" '
                         'rel="noopener noreferrer" target="_blank">http://example.com/a(b)?x=1&amp;y=2</a>). '
                         'mailto:a@example.com')
        self.assertIn('>https://example.com/a</a>”.', web_md.linkify("“https://example.com/a”."))


class BlocksTest(unittest.TestCase):
    def test_headings_start_at_h2_and_drop_closing_hashes(self):
        self.assertEqual(md("# Title #\n## Sub\n###### six"), "<h2>Title</h2><h3>Sub</h3><h6>six</h6>")
        self.assertEqual(md("#hashtag"), "<p>#hashtag</p>")

    def test_paragraphs_join_lines_and_keep_hard_breaks(self):
        self.assertEqual(md("one\ntwo\n\nthree"), "<p>one two</p><p>three</p>")
        self.assertEqual(md("one  \ntwo\\\nthree"), "<p>one<br>two<br>three</p>")

    def test_numbered_lists_are_numbered_from_where_they_start(self):
        self.assertEqual(md("1. a\n2. b"), "<ol><li>a</li><li>b</li></ol>")
        self.assertEqual(md("3) c\n4) d"), '<ol start="3"><li>c</li><li>d</li></ol>')

    def test_bullets_nest_and_mix_with_numbers(self):
        out = md("- a\n  1. one\n  2. two\n- b\n  - deep\n    - deeper")
        self.assertEqual(out, "<ul><li>a<ol><li>one</li><li>two</li></ol></li><li>b<ul><li>deep<ul><li>deeper</li>"
                              "</ul></li></ul></li></ul>")

    def test_a_list_item_wrapping_onto_the_next_line_stays_one_item(self):
        self.assertEqual(md("- one long item\n  that wraps\n- two"), "<ul><li>one long item that wraps</li><li>two</li></ul>")
        self.assertEqual(md("- lazy\ncontinuation"), "<ul><li>lazy continuation</li></ul>")

    def test_a_loose_list_keeps_its_paragraphs(self):
        self.assertEqual(md("- a\n\n- b\n\n  more b"), "<ul><li><p>a</p></li><li><p>b</p><p>more b</p></li></ul>")

    def test_task_lists_show_their_boxes(self):
        out = md("- [ ] to do\n- [x] done\n- [X] done too")
        self.assertEqual(out.count('<span class="task" aria-label="to do">☐</span>'), 1)
        self.assertEqual(out.count('<span class="task done" aria-label="done">☑</span>'), 2)
        self.assertIn("☐</span> to do", out)

    def test_issue_16_task_items_do_not_share_checkbox_width_or_colour(self):
        """Reverting #16 gives the li the checkbox's narrow width and dim colour."""
        text = "Review the proposal and send the summary to the team before Friday"
        out = md(f"- [ ] {text}\n- [x] finished")
        self.assertIn(f'<li class="task-item"><span class="task" aria-label="to do">☐</span> {text}</li>', out)
        self.assertIn('<li class="task-item"><span class="task done" aria-label="done">☑</span> finished</li>', out)
        css = (Path(__file__).parents[1] / "web_static" / "web.css").read_text()
        self.assertRegex(css, r"\.md li\.task-item\s*\{[^}]*list-style: none;")
        self.assertRegex(css, r"\.md span\.task\s*\{[^}]*width: 1.1rem;")
        self.assertRegex(css, r"\.md span\.task\.done\s*\{[^}]*color: var\(--good\);")
        self.assertNotRegex(css, r"\.md li\.task-item\s*\{[^}]*(?:width|color):")

    def test_a_list_right_after_a_paragraph_starts_without_a_blank_line(self):
        self.assertEqual(md("Steps:\n- a\n- b"), "<p>Steps:</p><ul><li>a</li><li>b</li></ul>")
        self.assertEqual(md("In 2026\n3. not a list"), "<p>In 2026 3. not a list</p>")   # only 1. interrupts

    def test_numbered_sections_continue_after_the_previous_numbered_item(self):
        source = ("NEWS\nSoftware\n1. Item one text.\nhttps://example.com/one\n\n"
                  "Research\n2. Item two text.\nhttps://example.com/two\n\nTools\n3. Item three text.")
        out = md(source)
        self.assertIn('<ol><li>Item one text.', out)
        self.assertIn('<p>Research</p><ol start="2"><li>Item two text.', out)
        self.assertIn('<p>Tools</p><ol start="3"><li>Item three text.</li></ol>', out)

    def test_numbered_section_normalization_keeps_contiguous_lists_tight(self):
        for source in ("1. a\n2. b", "5. five\n6. six", "1. a\nlazy continuation\n2. b"):
            self.assertEqual(web_md._numbered_sections(source.split("\n")), source.split("\n"))
        self.assertEqual(md("5. five\n6. six"), '<ol start="5"><li>five</li><li>six</li></ol>')

    def test_numbered_sections_ignore_fenced_and_indented_code_predecessors(self):
        for fence in ("```", "~~~~"):
            source = f"{fence}\n1. code\n{fence}\nResearch\n2. still text"
            self.assertIn("<p>Research 2. still text</p>", md(source))
            source = f"1. item\n\n{fence}\nResearch\n2. code"
            self.assertIn("Research\n2. code</code></pre>", md(source))
        source = "    1. code\n\nResearch\n2. still text"
        self.assertEqual(web_md._numbered_sections(source.split("\n")), source.split("\n"))

    def test_numbered_sections_keep_quote_prefixes_and_ignore_quoted_fences(self):
        source = "> 1. one\n>\n> Research\n> 2. two"
        self.assertIn('<p>Research</p><ol start="2"><li>two</li></ol>', md(source))
        self.assertIn("<p>Research 2. text</p>", md("> ```\n> 1. code\n> ```\n> Research\n> 2. text"))

    def test_numbered_sections_do_not_rewrite_table_rows(self):
        source = "1. item\n\nHeading | Value\n---|---\n2. cell | value"
        self.assertEqual(web_md._numbered_sections(source.split("\n")), source.split("\n"))
        self.assertIn("<td data-label=", md(source))

    def test_unrecognized_paragraph_numbers_do_not_seed_a_sequence(self):
        source = "In 2026\n3. not a list\n\nResearch\n4. still text"
        self.assertEqual(md(source), "<p>In 2026 3. not a list</p><p>Research 4. still text</p>")

    def test_numbered_sections_code_indent_is_relative_to_the_list_content_column(self):
        for source in (
            "- text\n\n    ```\n    • a\n    ```",
            "10. text\n    ```\n    • a\n    ```",
            "1. item\n\n        • bullet in code",
            "- item\n\n        Lead: a · b · c",
            "10. text\n    ```\n    1. code\n    ```\n\nResearch\n2. still text",
            "- item\n\n        1. this is code\n\nLater\n2. real",
        ):
            with self.subTest(source=source):
                self.assertEqual(web_md._numbered_sections(source.split("\n")), source.split("\n"))

    def test_numbered_sections_open_fences_use_the_opening_quote_depth(self):
        for source in (
            "```\n> ```\n• hidden\n```",
            "1. before\n\n```\n> ```\nparagraph\n2. inside\n```",
            "> ```\n> > ```\n> 1. hidden\n> ```\n\nLater\n2. text",
        ):
            with self.subTest(source=source):
                self.assertEqual(web_md._numbered_sections(source.split("\n")), source.split("\n"))

    def test_numbered_sections_a_fence_ends_when_its_quote_ends(self):
        for prefix in ("> ", "> > "):
            source = prefix + "```\n1. real\n\nLater\n2. real"
            expected = prefix + "```\n1. real\n\nLater\n\n2. real"
            self.assertEqual(web_md._numbered_sections(source.split("\n")), expected.split("\n"))
        source = "> > ```\n> 1. real\n>\n> Later\n> 2. real"
        expected = "> > ```\n> 1. real\n>\n> Later\n> \n> 2. real"
        self.assertEqual(web_md._numbered_sections(source.split("\n")), expected.split("\n"))

    def test_numbered_sections_one_needs_no_blank_to_interrupt_a_paragraph(self):
        for source in ("<div>\n1. stays\n</div>", "Intro\n1. First"):
            self.assertEqual(web_md._numbered_sections(source.split("\n")), source.split("\n"))

    def test_bullet_character_lists_render_as_lists_not_one_paragraph(self):
        out = md("Impegni:\n• 08:45 Valeriya\n• 09:00 Daniele/Martina")
        self.assertEqual(out, "<p>Impegni:</p><ul><li>08:45 Valeriya</li><li>09:00 Daniele/Martina</li></ul>")
        self.assertNotIn("<p>Impegni: • 08:45 Valeriya", out)
        self.assertEqual(md("• top\n  • sub"), "<ul><li>top<ul><li>sub</li></ul></li></ul>")
        self.assertEqual(md("a • b"), "<p>a • b</p>")
        self.assertEqual(md("•x"), "<p>•x</p>")
        self.assertEqual(web_md.plain("• x"), "x")
        self.assertEqual(web_md.first_line("• x"), "x")

    def test_fenced_code_keeps_everything_and_names_its_language(self):
        out = md("```python\nif a < b:\n    print('**no**')\n```\nafter")
        self.assertEqual(out, '<pre class="code" data-lang="python"><code>if a &lt; b:\n    print(&#x27;**no**&#x27;)'
                              "</code></pre><p>after</p>")
        self.assertEqual(md("~~~\nx\n~~~"), '<pre class="code"><code>x</code></pre>')
        self.assertEqual(md("````\n```\ninner\n```\n````"), '<pre class="code"><code>```\ninner\n```</code></pre>')
        self.assertEqual(md("```\nnever closed"), '<pre class="code"><code>never closed</code></pre>')

    def test_rules_and_quotes(self):
        self.assertEqual(md("a\n\n---\n\nb"), "<p>a</p><hr><p>b</p>")
        self.assertEqual(md("* * *"), "<hr>")
        self.assertEqual(md("> one\n> > two"), "<blockquote><p>one</p><blockquote><p>two</p></blockquote></blockquote>")

    def test_tables_align_and_format_their_cells(self):
        out = md("| **Name** | Qty | Note |\n|:--|--:|:-:|\n| `a\\|b` | 3 | *x* |\n| c |")
        self.assertIn('<th class="al-l"><b>Name</b></th><th class="al-r">Qty</th><th class="al-c">Note</th>', out)
        self.assertIn('<td data-label="Name" class="al-l"><code>a|b</code></td>', out)
        self.assertIn('<td data-label="Note" class="al-c"><i>x</i></td>', out)
        self.assertIn('<td data-label="Qty" class="al-r"></td>', out)              # a short row is filled

    def test_table_width_comment_sets_table_and_column_widths(self):
        table = "| a | b | c |\n|---|---|---|\n| x | y | z |"
        for gap in ("\n", "\n\n"):
            with self.subTest(gap=gap):
                out = md("Lead\n<!-- columns: 20% 30% 20% -->" + gap + table)
                self.assertNotIn("columns:", out)
                # The shares as written, no style attribute (the CSP refuses them): web.js sizes the columns.
                self.assertIn('<p>Lead</p><div class="tablewrap"><table class="md">'
                              '<colgroup data-widths="20 30 20"><col><col><col></colgroup><thead>', out)
                self.assertNotIn("style=", out)

    def test_unfitting_table_width_comments_stay_visible(self):
        table = "| a | b |\n|---|---|"
        for shares in ("100%", "60% 41%", "0% 50%", "30%50%", "50.25% 50.25%"):
            with self.subTest(shares=shares):
                source = f"<!-- columns: {shares} -->\n{table}"
                self.assertEqual(md(source), f"<p>&lt;!-- columns: {shares} --&gt;</p>" + md(table))
                self.assertEqual(web_md.first_line(source), f"<!-- columns: {shares} -->")

    def test_anchor_text_skips_width_metadata_only_where_rendered(self):
        from supervisor.doc_comments import _start_in

        comment = "<!-- columns: 30% 50% -->"
        table = "| a | b |\n|---|---|"
        source = f"Lead\n{comment}\n\n{table}"
        self.assertEqual(_start_in(source, "a\tb", "Lead\n"), len("\nLead\n"))
        self.assertEqual(web_md.first_line(f"{comment}\n{table}"), "a\tb")
        for source in (f"> {comment}\n> " + table.replace("\n", "\n> "),
                       f"- {comment}\n  " + table.replace("\n", "\n  ")):
            self.assertIn('<colgroup data-widths="30 50">', md(source))
            self.assertEqual(web_md.plain_lines(source)[0], "a\tb")
        source = f"```\n{comment}\n{table}\n```"
        self.assertIn("&lt;!-- columns:", md(source))
        self.assertIn(comment, web_md.plain_lines(source))

    def test_issue_35_table_labels_are_visible_heading_text(self):
        """Reverting #35 exposes Markdown delimiters and link destinations in phone labels."""
        headings = '**Name** | *Kind* | `**literal**` | [the **docs**](https://ex.example) | __Bold__ _em_ ~~old~~'
        out = md(f"| {headings} |\n|---|---|---|---|---|\n|a|b|c|d|e|")
        self.assertEqual(re.findall(r'data-label="([^"]*)"', out),
                         ["Name", "Kind", "**literal**", "the docs", "Bold em old"])
        out = md('| **<b> & "x"** |\n|---|\n|value|')
        self.assertIn('data-label="&lt;b&gt; &amp; &quot;x&quot;"', out)
        self.assertNotIn('<b> &', out)



class InlineTest(unittest.TestCase):
    def test_reference_links_render_like_inline_links(self):
        source = ("Reference [ref **link**][r ef], [R  EF][], [r ef], [r ef][unknown].\n\n"
                  "   [R\tEf]: https://example.org/a_(b)?x=1&y=2 \"title\"\n"
                  "[r ef]: https://example.test/duplicate 'title'\n"
                  r"[mail]: <mailto:hello@example.org> 'it\'s a title'" "\n"
                  "[unsafe]: javascript:alert(1) (title)\n\n"
                  "[mail] and [unsafe].")
        expected = ("Reference [ref **link**](https://example.org/a_(b)?x=1&y=2 \"title\"), "
                    "[R  EF](https://example.org/a_(b)?x=1&y=2), "
                    "[r ef](https://example.org/a_(b)?x=1&y=2), [r ef][unknown].\n\n"
                    "[mail](mailto:hello@example.org) and unsafe.")
        self.assertEqual(md(source), md(expected))

    def test_reference_links_leave_code_tasks_footnotes_and_images_alone(self):
        body = ("[visible][r] [hidden] [^1] ![alt][r] ![r] `[r]`\n\n"
                "- [ ] To do\n- [x] Done\n- [x]\n\n"
                "```md\n[hidden]: https://example.org\n[r]\n```\n\n"
                "- ```md\n  [hidden]: https://example.org\n  [r]\n  ```\n\n"
                "[^1]: footnote")
        source = body + "\n\n[r]: https://example.org\n[x]: https://example.org"
        def without_key(text):
            return re.sub(r"(fn(?:ref)?-)[0-9a-f]{16}-", r"\g<1>KEY-", md(text))

        self.assertEqual(without_key(source), without_key(body.replace("[visible][r]", "[visible](https://example.org)")))

    def test_reference_links_render_in_headings_tables_and_dotted_prose(self):
        source = ("# [Heading][r]\n\n| [Header][r] |\n| --- |\n| [Cell][r] |\n\n"
                  "Lead: [a · b · c][r] and [`code`].\n\n[r]: https://example.org\n"
                  "[`code`]: https://example.org")
        expected = source.split("\n\n[r]:", 1)[0].replace("[r]", "(https://example.org)")
        expected = expected.replace("[`code`]", "[`code`](https://example.org)")
        self.assertEqual(md(source), md(expected))

    def test_front_matter_is_hidden_only_with_the_editors_delimiters(self):
        self.assertEqual(md("--- \t\r\ntitle: X\r\n\r\n---\t\r\n# Body"), "<h2>Body</h2>")
        self.assertEqual(md("---\ntitle: X\n---"), "")
        self.assertEqual(md("---\n \t\nBody\n---"), "<hr><p>Body</p><hr>")
        self.assertEqual(md("---\ntitle: X"), "<hr><p>title: X</p>")
        self.assertEqual(md("\n---\ntitle: X\n---"), "<hr><p>title: X</p><hr>")

    def test_emphasis_in_both_spellings_and_strike(self):
        self.assertEqual(web_md.inline("**b** __b__ *i* _i_ ~~s~~"), "<b>b</b> <b>b</b> <i>i</i> <i>i</i> <s>s</s>")

    def test_underscores_inside_words_and_paths_stay(self):
        self.assertEqual(web_md.inline("snake_case_name and notes/ui_test_file.md"),
                         "snake_case_name and notes/ui_test_file.md")
        self.assertEqual(web_md.inline("2 * 3 * 4"), "2 * 3 * 4")

    def test_backslash_escapes_and_code_spans(self):
        self.assertEqual(web_md.inline(r"\*not em\* and \_no\_"), "*not em* and _no_")
        self.assertEqual(web_md.inline("``a `tick` b`` and `**x**`"), "<code>a `tick` b</code> and <code>**x**</code>")

    def test_links_autolinks_and_bare_addresses(self):
        a = '<a href="{u}" rel="noopener noreferrer" target="_blank">{t}</a>'
        self.assertEqual(web_md.inline("[the **docs**](https://ex.example/a_(b)_c)"),
                         a.format(u="https://ex.example/a_(b)_c", t="the <b>docs</b>"))
        self.assertEqual(web_md.inline("<https://ex.example>"), a.format(u="https://ex.example", t="https://ex.example"))
        self.assertEqual(web_md.inline("see https://ex.example/x_y_z."),
                         "see " + a.format(u="https://ex.example/x_y_z", t="https://ex.example/x_y_z") + ".")
        self.assertEqual(web_md.inline("(https://ex.example/p)"),
                         "(" + a.format(u="https://ex.example/p", t="https://ex.example/p") + ")")
        self.assertEqual(web_md.inline("[mail](mailto:d@ex.example)"), a.format(u="mailto:d@ex.example", t="mail"))
        self.assertEqual(web_md.inline("[a file](notes/docs/plan.md)"), "a file")      # not a link it could follow

    def test_an_image_is_a_link_to_it(self):
        self.assertEqual(web_md.inline("![chart](https://ex.example/c.png)"),
                         '<a href="https://ex.example/c.png" rel="noopener noreferrer" target="_blank">🖼 chart</a>')


def _css_rule_bodies(css: str, selector: str) -> list[str]:
    """Bodies of rules whose selector list includes `selector` exactly, in source order. Comments removed."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    bodies = []
    for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
        selectors = [re.sub(r"\s+", " ", part.strip()) for part in match.group(1).split(",")]
        if selector in selectors:
            bodies.append(match.group(2))
    return bodies


def _last_rem(css: str, selector: str, prop: str) -> float:
    found = None
    for body in _css_rule_bodies(css, selector):
        for match in re.finditer(rf"(?:^|;)\s*{prop}\s*:\s*(\d*\.?\d+)rem", body):
            found = float(match.group(1))
    if found is None:
        raise AssertionError(f"{selector} sets no {prop} in rem")
    return found


def _margin_above_below(css: str, selector: str) -> tuple[float, float]:
    found = None
    for body in _css_rule_bodies(css, selector):
        for match in re.finditer(r"(?:^|;)\s*margin\s*:\s*(\d*\.?\d+)(?:rem|em)\s+0\s+(\d*\.?\d+)(?:rem|em)", body):
            found = (float(match.group(1)), float(match.group(2)))
    if found is None:
        raise AssertionError(f"{selector} sets no margin shorthand")
    return found


class MarkdownHeadingScaleTest(unittest.TestCase):
    """#59: markdown headings are a scale, larger than the text they introduce. Page titles outside .md stay put."""

    def test_issue_59_markdown_headings_step_down_and_stay_at_least_body_size(self):
        """Reverting #59 sets .md h2, h3 and h4 to the same .95rem, smaller than the 1rem body."""
        css = (Path(__file__).parents[1] / "web_static" / "web.css").read_text()
        sizes = {level: _last_rem(css, f".md {level}", "font-size") for level in ("h2", "h3", "h4", "h5", "h6")}
        self.assertGreater(sizes["h2"], sizes["h3"])
        self.assertGreater(sizes["h3"], sizes["h4"])
        self.assertGreaterEqual(sizes["h4"], 1.0)          # body is 1rem (html is 15px)
        self.assertGreaterEqual(sizes["h5"], 1.0)
        self.assertGreaterEqual(sizes["h6"], 1.0)
        self.assertGreaterEqual(sizes["h2"], 2.0)          # a clear document title
        for level in ("h2", "h3", "h4", "h5", "h6"):
            above, below = _margin_above_below(css, f".md {level}")
            self.assertGreater(above, below, level)
        for level in ("h5", "h6"):
            weight = None
            for body in _css_rule_bodies(css, f".md {level}"):
                for match in re.finditer(r"(?:^|;)\s*font-weight\s*:\s*([^;]+)", body):
                    weight = match.group(1).strip()
            self.assertEqual(weight, "700", level)
        # SHAFT's own section titles, not instance text
        self.assertIn("h1 { font-size: 1.3rem; margin: 0 0 .8rem; }", css)
        self.assertIn("h2 { font-size: .95rem; margin: 0 0 .5rem; color: var(--dim); font-weight: 600; }", css)
        self.assertIn(".panel h3 { font-size: .9rem; margin: .8rem 0 .2rem; }", css)
        self.assertIn(".earlier h3 { font-size: .8rem; color: var(--dim); margin: 0 0 .2rem; }", css)
        self.assertIn(".chathead h1 { font-size: 1.1rem;", css)
        self.assertRegex(css, r"\.turn, \.md,[^{]*\{[^}]*overflow-wrap: anywhere")



class MarkdownTableLayoutTest(unittest.TestCase):
    def test_document_tables_fit_the_text_column(self):
        css = (Path(__file__).parents[1] / "web_static" / "web.css").read_text()
        selector = r"\.docview > \.docmd table\.md:not\(:has\(> colgroup\[data-widths\]\)\)"
        self.assertRegex(css, selector + r"\s*\{[^}]*width: auto; max-width: 100%; min-width: 0;")
        self.assertRegex(css, selector + r" :is\(td, th\)\s*\{[^}]*overflow-wrap: break-word; min-width: 4em;")
        self.assertIn(".docview > .docmd table.md :is(td, th) :is(a, code) { overflow-wrap: anywhere; }", css)

    def test_cells_preserve_word_width_for_table_layout(self):
        """Table cells inherited overflow-wrap:anywhere; short columns broke letter by letter."""
        css = (Path(__file__).parents[1] / "web_static" / "web.css").read_text()
        bodies = _css_rule_bodies(css, ".md table td")
        self.assertRegex("\n".join(bodies), r"(?:^|;)\s*overflow-wrap\s*:\s*break-word\s*(?:;|$)")


class PlaceholdersInLinksTest(unittest.TestCase):
    """W16 (review 2026-10-24): _LINK's destination did not exclude the placeholders a code span or an autolink leaves,
    so their HTML was expanded inside href="…" and broke out of the attribute (the CSP stopped any script)."""

    def test_w16_a_code_span_in_a_destination_stays_out_of_the_href(self):
        out = md('[x](https://a.example/`q" onclick="x`)')
        for href in re.findall(r'href="([^"]*)"', out):
            self.assertNotIn("<", href)
        self.assertNotIn('href="https://a.example/<code>', out)
        self.assertIn("<code>q&quot; onclick=&quot;x</code>", out)            # still shown, as text

    def test_w16_an_autolink_in_a_destination_stays_out_of_the_href(self):
        out = md("[x](https://a.example/<https://b.example>)")
        self.assertEqual(re.findall(r'href="([^"]*)"', out), ["https://a.example/", "https://b.example"])
        self.assertEqual(out.count("<a "), out.count("</a>"))               # no anchor inside an attribute

    def test_a_code_span_in_a_link_label_renders_instead_of_failing_the_page(self):
        """Found while fixing W16: the label was rendered with a placeholder list of its own, so `code` in a label
        raised IndexError and the whole chat or document failed to render."""
        self.assertEqual(md("[`api`](https://a.example)"),
                         '<p><a href="https://a.example" rel="noopener noreferrer" target="_blank"><code>api</code>'
                         '</a></p>')

    def test_plain_strips_the_block_syntax_of_a_line_too(self):
        """Grok review of 8735c62 (S3): plain() rendered inline Markdown only, so an instance quoting a list item, a
        heading, a quote or a table row kept "- ", "## ", "> " or pipes and never matched the rendered document."""
        cases = {"- [ ] **ship** it": "☐ ship it", "* [x] done": "☑ done", "1. first `step`": "first step",
                 "## The *plan*": "The plan", "> > quoted **twice**": "quoted twice",
                 "| a | **b** | c |": "a\tb\tc", "  - nested": "nested", "plain text": "plain text"}
        for line, shown in cases.items():
            self.assertEqual(web_md.plain(line), shown, line)
        for line, shown in cases.items():                                    # what the page's text holds
            out = re.sub(r"<[^>]*>", "", md(line))
            self.assertIn(shown.split("\t")[0], __import__("html").unescape(out), line)

    def test_plain_is_the_text_the_page_shows(self):
        self.assertEqual(web_md.plain("the **bold** `x < y` and [a link](https://a.example) <b>"),
                         "the bold x < y and a link <b>")


class PointsTest(unittest.TestCase):
    """Operator 2026-10-30: tundra's brief listed "I cinque punti: a · b · c · d · e" in one bullet, a wall of text in
    the document where a list was meant. A line of points is its lead over a bullet list, in chat and documents."""

    def test_a_line_of_points_in_a_list_item_is_a_nested_list(self):
        """Without the fix the item is one <li> of text holding every ·: no nested list at all."""
        out = md("- **Call**. I cinque punti: il testo è pronto · ci serve · i tempi\n- **Paolo**")
        self.assertEqual(out, "<ul><li><b>Call</b>. I cinque punti:<ul><li>il testo è pronto</li><li>ci serve</li>"
                              "<li>i tempi</li></ul></li><li><b>Paolo</b></li></ul>")
        self.assertNotIn("·", out)

    def test_a_paragraph_of_points_is_its_lead_over_a_list(self):
        self.assertEqual(md("**Solo FYI**: 13:30 L&L · 14:00 Nebius · 18:00 poesia."),
                         "<p><b>Solo FYI</b>:</p><ul><li>13:30 L&amp;L</li><li>14:00 Nebius</li>"
                         "<li>18:00 poesia.</li></ul>")

    def test_what_is_not_a_line_of_points_stays_text(self):
        for text in ("Due: a · b",                                  # a pair of facts
                     "a · b · c",                                   # no lead
                     "Code: `x · y · z`",                           # the · are code
                     "See: [a · b · c](https://a.example)",         # the · are a link's
                     # an aside's, as tundra wrote in chat 2026-10-30: a split left "(testo pronto" and "tempi)"
                     "In coda: i cinque punti nel documento (testo pronto · organi (nostri) · tempi).",
                     "## Agenda: a · b · c",                        # a heading stays one line
                     "| k: a · b · c |\n|---|"):                    # so does a table cell
            self.assertNotIn("<li>", md(text), text)

    def test_a_point_keeps_its_inline_markdown_and_its_escaping(self):
        out = md("Links: [one](https://a.example) · `<b>` · **three**")
        self.assertIn('<li><a href="https://a.example" rel="noopener noreferrer" target="_blank">one</a></li>', out)
        self.assertIn("<li><code>&lt;b&gt;</code></li><li><b>three</b></li>", out)

    def test_an_anchor_on_a_line_of_points_matches_the_page_text(self):
        """comments.js walks each <li> as a line of its own: an instance's quote of the whole line must be laid out the
        same way or it shows as detached; the terminal's plain() keeps the line whole."""
        line = "- **Call**: a · b · `c`"
        self.assertEqual(web_md.plain(line, page=True), "Call:\na\nb\nc")
        self.assertEqual(web_md.plain(line), "Call: a · b · c")
        self.assertEqual(web_md.first_line(line), "Call: a · b · c")


if __name__ == "__main__":
    unittest.main()
