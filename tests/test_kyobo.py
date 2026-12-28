# -*- coding: utf-8 -*-
"""네트워크 없이 도는 테스트. 실행: python -m pytest tests"""
import hashlib
import io
import os

import pytest
from PIL import Image

NAME = '<span class="inline-flex items-center"><a>%s</a>%s</span>'
COMMA = '<span class="text-gray-800">,</span>'


def detail_html(code):
    return f'''<html><head><title>책 {code} - 교보문고</title>
<meta property="og:image" content="https://img/{code}.jpg"/></head><body>
<span class="prod_title">책 {code}</span><div id="author-info">
<span class="inline-flex gap-1">{NAME % ('정재웅', COMMA)}{NAME % ('김성안', '')} <span class="text-gray-800">저자(글)</span></span>
<span class="inline-flex gap-1">{NAME % ('김역자', '')} <span class="text-gray-800">번역</span></span></div>
<div id="publisher-info"><a>창비</a><span>2014년 05월 19일</span></div>
<div id="bookSimpleIntro"><div>짧은 소개</div></div>
<div id="bookDescription"><style>.a{{color:red}}</style><div>첫 줄<br/>둘째
 줄<img src="x"/>그림 뒤 글</div><p><b>새</b>&nbsp;문단</p></div>
<div id="bookBasicInfo"><table><tr><th>ISBN</th><td>9781847941831 ( 1847941834 )</td></tr></table></div>
</body></html>'''


def search_html(n):
    return '<html><body><main><ul class="prod_list">' + ''.join(f'''<li class="prod_item">
<input class="result_checkbox" data-bid="97889364341{i:02d}"/><div class="prod_name_group">
<a class="prod_info" href="https://product.kyobobook.co.kr/detail/S{i}"><span id="cmdtName_{i}">책 S{i}</span></a></div>
<div class="prod_author_info"><a class="author rep">한강</a></div>
<div class="prod_publish"><a>창비</a><span class="date">2014년 05월 19일</span></div></li>'''
        for i in range(n)) + '</ul></main></body></html>'


class Response:
    status_code = 200

    def __init__(self, text):
        self.text = text

    def raise_for_status(self):
        pass


def serve(monkeypatch, kyobo, detail=detail_html):
    """실제 사이트처럼 데스크톱 UA로 연 상세페이지는 빈 본문을 준다."""
    def get(url, headers=None, timeout=None):
        if '/search' in url:
            return Response(search_html(7))
        return Response(detail(url.rsplit('/', 1)[1]) if 'iPhone' in headers['User-Agent'] else '')
    monkeypatch.setattr(kyobo.requests, 'get', get)


def image(color):
    buf = io.BytesIO()
    Image.new('RGB', (4, 4), color).save(buf, 'PNG')
    return buf.getvalue()


def test_detail_fields(plugin, monkeypatch):
    kyobo = plugin[2]
    serve(monkeypatch, kyobo)
    items = kyobo.search_kyobo('책')
    assert [i['title'] for i in items] == [f'책 S{n}' for n in range(5)]
    assert items[0]['description'] == '짧은 소개\n\n첫 줄\n둘째 줄그림 뒤 글\n\n새 문단'
    assert items[0]['author'] == '정재웅, 김성안'
    assert items[0]['isbn'] == '9781847941831'
    assert items[0]['cover'] == 'https://img/S0.jpg'
    assert len(kyobo.search_kyobo_isbn('9788936434100')) == 3


def test_falls_back_to_search_list(plugin, monkeypatch):
    kyobo = plugin[2]
    serve(monkeypatch, kyobo, detail=lambda code: '')
    item = kyobo.search_kyobo('책')[1]
    assert (item['title'], item['author'], item['pubDate']) == ('책 S1', '한강', '2014-05-19')
    assert item['cover'].endswith('/9788936434101.jpg')


@pytest.mark.parametrize('blank', [False, True])
def test_apply_cover_and_keep_old_values(plugin, monkeypatch, tmp_path, blank):
    provider, unified, _ = plugin
    data = image('red')
    if blank:
        monkeypatch.setattr(unified, 'KYOBO_PLACEHOLDER_COVER_MD5', hashlib.md5(data).hexdigest())
    monkeypatch.setattr(unified.urllib.request, 'urlopen', lambda *a, **k: io.BytesIO(data))
    ok, _ = provider.apply('general', 1, {
        'title': '[교보문고] 책', 'author': '', 'publisher': '창비', 'description': '',
        'pubDate': '2014-05-19 | ISBN: 9788936434120', 'isbn': '9788936434120',
        'cover': 'https://img/x.jpg', 'link': 'https://l', 'source': '교보문고'})
    book = provider.gw.book()
    assert ok and (book['author'], book['summary']) == ('옛 저자', '옛 소개')
    assert (book['title'], book['publisher'], book['release_date']) == ('책', '창비', '2014-05-19')
    name = 'book_%s.webp' % hashlib.md5('/a/1권.txt'.encode()).hexdigest()
    assert book['cover_image'] == (None if blank else '7/' + name)
    assert os.path.exists(tmp_path / 'covers' / '7' / name) is not blank
