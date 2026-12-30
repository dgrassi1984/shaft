import unittest

from supervisor.mail_html import MESSAGE_BYTES, sanitize, shows_something


class MailHTMLTest(unittest.TestCase):
    def clean(self, source, **kwargs):
        return sanitize(source, lambda cid: None, **kwargs)

    def test_allowed_markup_is_serialized_with_escaped_values(self):
        clean, styled, remote, cut = self.clean(
            '<p title="&quot;&lt;x&gt;">A &amp; B &lt;script&gt;<b>hello</b></p>'
            '<a href="https://example.com/?a=1&amp;b=2">web</a>'
            '<a href="mailto:alex@example.com">mail</a><a href="tel:+15550100">phone</a>')
        self.assertEqual(clean, '<p title="&quot;&lt;x&gt;">A &amp; B &lt;script&gt;<b>hello</b></p>'
                         '<a href="https://example.com/?a=1&amp;b=2">web</a>'
                         '<a href="mailto:alex@example.com">mail</a><a href="tel:+15550100">phone</a>')
        self.assertFalse(styled or remote or cut)

    def test_executable_elements_attributes_and_obfuscated_urls(self):
        clean, *_ = self.clean('''
            <meta http-equiv=refresh content="0;url=https://example.com/">
            <link rel=stylesheet href="https://example.com/"><base href="https://example.com/">
            <p onclick=evil() id=x background=x><a href="java&#10;script:evil()" ping=x target=x download>x</a>
            <a href="&#1;https://example.com/">y</a><a href="java&amp;#10;script:evil()">z</a></p>
            <script>script-text</script><iframe>iframe-text</iframe><svg><text>svg-text</text></svg>
            <object><p>object-text</p></object><head><title>title-text</title></head>
            <form action="https://example.com"><button>keep</button><input value=secret></form>
            <!-- comment --> <unknown>also keep</unknown>''')
        self.assertEqual(" ".join(clean.split()), "<p><a>x</a> <a>y</a><a>z</a></p> keep also keep")

    def test_an_embed_which_has_no_end_tag_does_not_swallow_the_rest(self):
        clean, *_ = self.clean('<p>before</p><embed src="https://example.com/x"><p>after</p>')
        self.assertEqual(clean, "<p>before</p><p>after</p>")

    def test_a_tag_left_open_is_reported_as_cut(self):
        for source in ("<p>x</p><title>T<p>body</p>", "<script>x<p>body</p>", "<style>x<p>body</p>", "<svg><p>body</p>"):
            with self.subTest(source=source):
                clean, _, _, cut = self.clean(source)
                self.assertTrue(cut, clean)
        self.assertFalse(shows_something("<style>p {}</style><div><br></div>"))
        self.assertTrue(shows_something("<div>a</div>"))

    def test_a_link_that_reads_as_another_address_loses_it(self):
        for href in ("https://bank.example:x@evil.example/", "https://bank.example\\@evil.example/",
                     "mailto:a@example.com%0ABcc:b@example.com", "https:///path"):
            with self.subTest(href=href):
                self.assertEqual(self.clean(f'<a href="{href}">x</a>')[0], "<a>x</a>")

    def test_css_comments_and_escapes_cost_only_their_own_rule(self):
        clean, styled, *_ = self.clean("<style>/* a */p{color:red /* b */;width:1\\9;background:#fff}</style>x")
        self.assertIn("color:red", clean)
        self.assertIn("background:#fff", clean)
        self.assertNotIn("\\", clean)
        self.assertNotIn("rl(", self.clean("<style>p{background:u/**/rl(https://e.example/x)}</style>")[0].replace("u rl(", ""))
        self.assertTrue(styled)

    def test_nothing_is_sized_from_the_height_of_the_view(self):
        """The app's view takes its height from the page: 100vh made both grow without end."""
        for unit in ("vh", "svh", "lvh", "dvh", "vmin", "vmax", "vb"):
            clean, *_ = self.clean(f'<style>p{{min-height:100{unit};margin:1px}}</style>'
                                   f'<p style="height:calc(100{unit} - 1px);padding:2px">x</p>')
            self.assertNotIn(unit, clean)
            self.assertIn("margin:1px", clean)
            self.assertIn("padding:2px", clean)
        self.assertIn("max-width:100vw", self.clean('<p style="max-width:100vw">x</p>')[0])

    def test_css_and_style_breakout(self):
        clean, styled, remote, _ = self.clean('''
            <style>@import "https://example.com/import";
            @font-face { font-family: fake; src: url(https://example.com/font) }
            p { color: red; background: url(https://example.com/css); position: sticky; }</style>
            <p style="background-color: white; width: expression(bad); position:fixed">keep</p>
            <p style="color:blue; background: u\\72l(https://example.com/escaped)">escape</p>
            <p style="color:red; background-image: image-set('https://example.com/image' 1x)">set</p>
            <style>p:before { content: '<bad'; }</style>
            <style></style><script>breakout</script>''')
        self.assertTrue(styled)
        self.assertFalse(remote)
        self.assertIn("color: red", clean)
        self.assertIn("background-color: white", clean)
        for token in ("example.com", "@import", "@font-face", "position:", "expression(", "<bad", "breakout"):
            self.assertNotIn(token, clean)
        self.assertFalse(self.clean('<p style="font-size: 15px">text</p>')[1])

    def test_remote_images_and_raster_data_only(self):
        clean, _, remote, _ = self.clean(
            '<img src="https://example.com/pixel" width=2><img src="https://example.com/css-pixel" style="height:1px">'
            '<img src="https://example.com/photo" srcset="https://example.com/extra 2x">'
            '<img src="data:image/gif;base64,AAAA"><img src="data:image/svg+xml;base64,AAAA" alt="&lt;alt&gt;">')
        self.assertTrue(remote)
        self.assertEqual(clean, '<img src="https://example.com/photo"><img src="data:image/gif;base64,AAAA">&lt;alt&gt;')
        self.assertFalse(self.clean('<img src="https://example.com/pixel" height=1>')[2])

    def test_first_quote_folds_and_a_bare_forward_stays_open(self):
        clean, *_ = self.clean('<div><p>New text.</p><div class="gmail_quote_container">old</div>'
                               '<p>new again</p><blockquote type=cite>second quote</blockquote></div>')
        self.assertEqual(clean, '<div><p>New text.</p><details><summary>•••</summary>'
                         '<div class="gmail_quote_container">old</div></details><p>new again</p>'
                         '<blockquote>second quote</blockquote></div>')
        self.assertEqual(self.clean('<p> </p><blockquote type=cite>forward</blockquote>')[0],
                         '<p> </p><blockquote>forward</blockquote>')

    def test_malformed_markup_and_size_limits(self):
        for source in ('<p>safe<svg><script>unsafe</svg></script>', '<p>safe<![garbage]>',
                       '<p>safe<iframe src="unterminated', '<p>safe</p>&#' + '9' * 5000 + ';'):
            with self.subTest(prefix=source[:60]):
                clean, *_ = self.clean(source)
                self.assertIn("safe", clean)
                self.assertNotIn("<iframe", clean)
                self.assertNotIn("<script", clean)
                self.assertNotIn("unsafe", clean)
        clean, _, _, cut = self.clean('<p>' + '&amp;' * MESSAGE_BYTES + '</p>')
        self.assertTrue(cut)
        self.assertLessEqual(len(clean.encode()), MESSAGE_BYTES)
        self.assertTrue(clean.startswith("<p>&amp;") and clean.endswith("</p>"))
        clean, _, _, cut = self.clean('<b>&lt;&amp;é</b>', limit=12)
        self.assertEqual(clean, "<b>&lt;</b>")
        self.assertTrue(cut)
