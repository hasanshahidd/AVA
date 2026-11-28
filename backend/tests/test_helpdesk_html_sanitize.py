"""Help Desk rich-text sanitizer: XSS payloads are neutralised, editor formatting
survives, old plain text / Markdown is untouched, and the email text/plain part
and LLM-facing text come out readable."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-html")

import pytest

from grc.modules.helpdesk_native.html_sanitize import (
    clean_rich, clean_style, html_to_text, is_html, sanitize_html,
)


@pytest.mark.parametrize("payload, bad", [
    ("<p>hi<script>alert(1)</script></p>", "<script"),
    ("<p>x</p><script src=//evil.example/x.js></script>", "evil.example"),
    ('<p><img src=x onerror="alert(1)"></p>', "onerror"),
    ('<p><img src="data:image/png;base64,AAAA" onload=alert(1)></p>', "onload"),
    ('<p><a href="javascript:alert(1)">click</a></p>', "javascript"),
    ('<p><a href="JaVa\tScRiPt:alert(1)">click</a></p>', "script:"),
    ('<p><a href="&#106;avascript:alert(1)">x</a></p>', "avascript"),
    ('<p><a href="data:text/html;base64,PHNjcmlwdD4=">x</a></p>', "data:text"),
    ('<div><iframe src="https://evil.example"></iframe></div>', "iframe"),
    ('<p style="background:url(javascript:alert(1))">x</p>', "url("),
    ('<p style="position:fixed;top:0;left:0;width:100%">overlay</p>', "position"),
    ('<p style="width: expression(alert(1))">x</p>', "expression"),
    ("<svg><script>alert(1)</script></svg><p>ok</p>", "svg"),
    ("<p>x</p><style>body{display:none}</style>", "display:none"),
    ('<p class="fixed inset-0" id="login">x</p>', "inset-0"),
    ('<form action="https://evil.example"><input type="password" name="p"></form><p>x</p>', "password"),
    ('<p><img src="https://tracker.example/pixel.gif"></p>', "tracker.example"),
    ('<p onclick="alert(1)">x</p>', "onclick"),
    ("<p>a<!-- <script>alert(1)</script> --></p>", "<!--"),
])
def test_xss_payloads_are_neutralised(payload, bad):
    out = sanitize_html(payload)
    assert bad.lower() not in out.lower()
    assert "alert(1)" not in out.lower() or "<script" not in out.lower()


def test_editor_formatting_survives():
    html = (
        '<h1>Outage</h1><p style="text-align: center; line-height: 1.5" data-block-style="title">'
        '<span style="color: #c00000; font-size: 14pt; font-family: \'Times New Roman\', serif">red</span> '
        '<mark data-color="#ffff00" style="background-color: #ffff00">hi</mark> <u>u</u> <s>s</s> '
        "<sub>2</sub><sup>3</sup></p>"
        '<ol type="a"><li><p>one</p></li></ol>'
        '<ul data-type="taskList"><li data-checked="true" data-type="taskItem"><label><input type="checkbox" checked></label><div><p>done</p></div></li></ul>'
        "<table><tbody><tr><th colspan=\"1\" rowspan=\"1\"><p>h</p></th></tr><tr><td><p>c</p></td></tr></tbody></table>"
        '<p><a href="https://example.com/x">link</a> <img src="/api/helpdesk/attachments/12/download" alt="s.png"></p><hr>'
    )
    out = sanitize_html(html)
    for keep in ("<h1>", "color: #c00000", "font-size: 14pt", "Times New Roman", "<mark", "<u>", "<s>",
                 "<sub>", "<sup>", 'type="a"', 'data-type="taskList"', "checked", "<table>", "<th",
                 'href="https://example.com/x"', 'src="/api/helpdesk/attachments/12/download"', "<hr/>",
                 "text-align: center", 'data-block-style="title"'):
        assert keep in out, keep
    assert 'rel="noopener noreferrer nofollow"' in out
    assert "disabled" in out  # checklist boxes are read-only when rendered


def test_data_image_allowed_but_not_svg_data():
    ok = '<p><img src="data:image/png;base64,iVBORw0KGgo="></p>'
    assert "data:image/png" in sanitize_html(ok)
    bad = '<p><img src="data:image/svg+xml;base64,PHN2Zz4="></p>'
    assert "svg" not in sanitize_html(bad)


def test_style_allowlist():
    assert clean_style("color: red; position: absolute; font-size: 12pt") == "color: red; font-size: 12pt"
    assert clean_style("background-color: url(x)") == ""
    assert clean_style("color: red !important") == ""


def test_legacy_plain_text_and_markdown_untouched():
    text = "Server down since 9am.\n\nSteps:\n1. ping\n<not html>"
    md = "## Symptom\n**VPN** fails with `error 809`\n\n- a\n- b"
    assert not is_html(text) and not is_html(md)
    assert clean_rich(text) == text
    assert clean_rich(md) == md
    assert clean_rich(None) is None
    assert clean_rich("") == ""


def test_clean_rich_sanitizes_html_values():
    assert clean_rich('<p>a<img src=x onerror=alert(1)></p>') == "<p>a<img/></p>"


def test_email_template_placeholders_kept():
    tpl = '<p>Hi</p><a href="{{ ticket_url }}">View</a><a href="{{ evil }}x">bad</a>'
    out = sanitize_html(tpl, allow_placeholders=True)
    assert 'href="{{ ticket_url }}"' in out
    assert "{{ evil }}x" not in out
    # without the flag a placeholder href is not a URL and is dropped
    assert "ticket_url" not in sanitize_html(tpl)


def test_html_to_text_is_readable():
    html = ("<h2>Fix</h2><p>Restart <strong>nginx</strong><br>then check</p>"
            '<ul><li><p>one</p></li><li><p>two</p></li></ul><p><a href="https://k.example/a">KB</a></p>'
            '<p><img src="/api/helpdesk/attachments/3/download" alt="shot.png"></p><script>x()</script>')
    txt = html_to_text(html)
    assert "Fix" in txt and "Restart nginx\nthen check" in txt
    assert "- one" in txt and "- two" in txt
    assert "KB (https://k.example/a)" in txt
    assert "[image: shot.png]" in txt
    assert "x()" not in txt and "<" not in txt
    assert html_to_text("plain\ntext") == "plain\ntext"
