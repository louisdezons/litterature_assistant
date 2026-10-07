from html.parser import HTMLParser
import threading

import httpx
import pytest

from litterature_assistant.web import ReviewServer, note_data, render_markdown
from test_personal_notes import personal
from test_pipeline import cfg


class MathElements(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.equations = []
        self.current = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get('class') == 'tex-math':
            self.current = {'display': attrs['data-math-display'] == 'true', 'source': ''}
            self.equations.append(self.current)

    def handle_endtag(self, tag):
        self.current = None

    def handle_data(self, value):
        if self.current is not None:
            self.current['source'] += value


def render(cfg, text):
    return render_markdown(cfg, {'papers': {}, 'digests': {}}, '2026-10-05', text)


@pytest.mark.parametrize('source,expected,display', [
    (r'Policy $\pi_\theta(a_t \mid s_t)$ changes.', r'\pi_\theta(a_t \mid s_t)', False),
    (r'We use $ x_i^2 + x_j^2 $ here.', 'x_i^2 + x_j^2', False),
    ('$$\n\\sum_{t=0}^{T} \\gamma^t r_t\n$$', r'\sum_{t=0}^{T} \gamma^t r_t', True),
    (r'$$\begin{aligned}x_1 &= y_1 \\ x_2 &= y_2\end{aligned}$$', r'\begin{aligned}x_1 &= y_1 \\ x_2 &= y_2\end{aligned}', True),
    (r'An equation $$\frac{a}{b}$$ in a paragraph.', r'\frac{a}{b}', True),
    (r'- A list with $x_i$ inside.', 'x_i', False),
])
def test_math_preserves_tex_before_markdown_parsing(cfg, source, expected, display):
    assert MathElements(render(cfg, source)).equations == [{'source': expected, 'display': display}]


@pytest.mark.parametrize('text', [r'Escaped \$x_i\$ stays literal.', r'Code `$x_i$` stays literal.',
    '```latex\n$$\\frac{a}{b}$$\n```', r'Costs $5 and $10.', 'No closing $ delimiter.'])
def test_code_escaped_dollars_currency_and_unclosed_inline_are_not_math(cfg, text):
    assert MathElements(render(cfg, text)).equations == []


def test_math_content_cannot_inject_html(cfg):
    source = r'$x < y \text{</span><img src=x onerror=alert(1)>}$'
    html = render(cfg, source)
    assert '<img' not in html and '&lt;img' in html
    assert MathElements(html).equations[0]['source'] == source[1:-1]


def test_personal_note_is_unchanged_and_math_is_available_for_browser(cfg):
    path, identifier = personal(cfg, content='# Comments\n\nMy policy $\\pi_\\theta$.\n\n$$Q = \\frac{r}{1-\\gamma}$$\n')
    original = path.read_bytes()
    html = note_data(cfg, '2026-10-05', identifier)['html']
    assert len(MathElements(html).equations) == 2
    assert path.read_bytes() == original


def test_local_math_assets_mime_types_and_path_boundaries(cfg):
    with ReviewServer(cfg, 0) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with httpx.Client(base_url=server.origin, trust_env=False) as client:
                for name, kind in [('katex.min.js', 'text/javascript'), ('katex.min.css', 'text/css'),
                                   ('fonts/KaTeX_Main-Regular.woff2', 'font/woff2')]:
                    response = client.get('/vendor/katex/' + name)
                    assert response.status_code == 200 and response.content
                    assert response.headers['content-type'].startswith(kind)
                for name in ['../config.toml', '%2e%2e%2fconfig.toml', 'fonts/unknown.woff2', 'VERSION.txt']:
                    assert client.get('/vendor/katex/' + name).status_code == 404
                response = client.get('/')
                assert "font-src 'self'" in response.headers['content-security-policy']
                assert "'unsafe-inline'" not in response.headers['content-security-policy']
                assert '/vendor/katex/katex.min.js' in response.text
        finally:
            server.shutdown()
            thread.join()
