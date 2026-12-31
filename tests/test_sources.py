# -*- coding: utf-8 -*-
import io
import json
import sys
import urllib.error

ISBN = '9788936434120'


def book(title, author, isbn=ISBN, source=''):
    return {'title': title, 'author': author, 'isbn': isbn, 'publisher': '창비', 'pubDate': '2014-05-19',
            'cover': '', 'description': '', 'link': '', 'source': source}


def wire(monkeypatch, module, **found):
    """소스별 가짜 결과를 끼우고 부른 기록을 돌려준다."""
    calls = []
    for name in ('search_kyobo', 'search_kyobo_isbn', 'search_yes24', 'search_yes24_isbn', 'search_ridi', 'search_google',
                 'search_naver_web', 'search_kakao_page'):
        def fake(query, *args, _name=name):
            calls.append((_name, query))
            return [dict(b) for b in found.get(_name, [])]
        monkeypatch.setattr(module, name, fake)
    return calls


def titles(items):
    return [i['title'] for i in items]


def test_isbn_prefers_kyobo_and_skips_yes24_without_key(plugin, monkeypatch):
    provider, module, _ = plugin
    calls = wire(monkeypatch, module, search_kyobo_isbn=[book('소년이 온다', '한강'), book('다른 책', '남', '9788937460449')],
                 search_google=[book('소년이 온다', '한강')])
    assert titles(provider.search('general', ISBN)) == ['[교보문고/ISBN] 소년이 온다 *']
    assert {c[0] for c in calls} == {'search_kyobo_isbn', 'search_google'}


def test_isbn_uses_yes24_with_key_when_kyobo_empty(plugin, monkeypatch):
    provider, module, _ = plugin
    provider.cfg = {'YES24_KEY': 'k'}
    wire(monkeypatch, module, search_yes24_isbn=[book('소년이 온다', '한강')])
    assert titles(provider.search('general', ISBN)) == ['[예스24/ISBN] 소년이 온다 *']


def test_title_search_order_author_filter_and_single_kyobo_call(plugin, monkeypatch):
    provider, module, _ = plugin
    provider.cfg = {'YES24_KEY': 'k'}
    calls = wire(monkeypatch, module, search_kyobo=[book('전혀 다른 책', '남'), book('소년이 온다', '한강')],
                 search_yes24=[book('소년이 온다 특별판', '한강 저')], search_ridi=[book('소년이 온다 해설', '아무개')],
                 search_google=[book('소년이 온다', '한강')])
    assert titles(provider.search('general', '소년이 온다')) == ['[교보문고] 소년이 온다', '[예스24] 소년이 온다 특별판']
    assert [c[0] for c in calls].count('search_kyobo') == 1


def test_no_author_filter_when_kyobo_title_differs(plugin, monkeypatch):
    provider, module, _ = plugin
    wire(monkeypatch, module, search_kyobo=[book('전혀 다른 책', '남')], search_ridi=[book('희귀한 책', '아무개')])
    assert '[리디북스] 희귀한 책' in titles(provider.search('general', '희귀한 책'))


def test_yes24_request_and_parse(plugin, monkeypatch):
    yes24 = sys.modules['ub_test.yes24']
    seen = []
    body = {'success': True, 'data': {'items': [{
        'title': '클린 코드', 'subTitle': '장인 정신', 'author': '로버트 C. 마틴', 'publisher': '인사이트',
        'isbn13': '9788966260959', 'publishDate': '2013-12-24', 'cover': 'https://image.yes24.com/goods/123/L',
        'link': 'https://www.yes24.com/product/goods/123',
        'contentDetail': {'bookIntroduction': '첫 줄<br/>둘째 &amp; 줄', 'bookSummary': None}}]}}

    def urlopen(request, timeout):
        seen.append(request)
        return io.BytesIO(json.dumps(body).encode())
    monkeypatch.setattr(yes24.urllib.request, 'urlopen', urlopen)
    item = yes24.search_yes24_isbn('8966260950', 'KEY')[0]
    assert (item['title'], item['description'], item['pubDate']) == ('클린 코드 - 장인 정신', '첫 줄\n둘째 & 줄', '2013-12-24')
    assert 'itemDetail?searchType=ISBN13&query=9788966260959' in seen[0].full_url
    assert seen[0].get_header('X-api-key') == 'KEY'
    assert plugin[1].get_high_res_url(item['cover'], '예스24').endswith('/goods/123/XL')
    assert yes24.search_yes24('클린 코드', '') == [] and len(seen) == 1


def test_yes24_errors_give_empty(plugin, monkeypatch):
    yes24 = sys.modules['ub_test.yes24']
    for code in (401, 404, 429):
        def fail(request, timeout, _code=code):
            raise urllib.error.HTTPError(request.full_url, _code, '', {}, None)
        monkeypatch.setattr(yes24.urllib.request, 'urlopen', fail)
        assert yes24.search_yes24('책', 'KEY') == []


def test_manifest_files_exist(plugin):
    import os
    from conftest import ROOT
    assert [f for f in plugin[0].update_manifest['files'] if not os.path.exists(os.path.join(ROOT, f))] == []


def test_web_sources_kept_apart_and_filtered_by_title(plugin, monkeypatch):
    provider, module, _ = plugin
    calls = wire(monkeypatch, module, search_kyobo=[book('원피스 12', '오다 에이치로')],
                 search_naver_web=[book('원피스', 'EIICHIRO ODA', '', '네이버시리즈 만화'), book('딴 작품', 'x', '', '네이버웹툰')],
                 search_kakao_page=[book('원피스', 'ODA', '', '카카오페이지 만화'), book('원피스', 'x', '', '카카오페이지 웹소설')])
    assert titles(provider.search('general', '원피스 12권')) == [
        '[교보문고] 원피스 12', '[네이버시리즈 만화] 원피스', '[카카오페이지 만화] 원피스', '[카카오페이지 웹소설] 원피스']
    assert ('search_naver_web', '원피스') in calls
    provider.cfg = {'SEARCH_WEB': 'false'}
    calls.clear()
    provider.search('general', '원피스 12권')
    assert not {'search_naver_web', 'search_kakao_page'} & {c[0] for c in calls}


def test_web_query(plugin):
    q = plugin[1]._web_query
    assert [q(t) for t in ('원피스 12권', '화산귀환 1-30화 완결', '1984', '나 혼자만 레벨업', '제3인류', '미완')] == [
        '원피스', '화산귀환', '1984', '나 혼자만 레벨업', '제3인류', '미완']


def test_naver_parse(plugin, monkeypatch):
    naver = plugin[1]._import_local_module('naver')
    search = {'searchWebtoonResult': {'searchViewList': [{'titleId': 7, 'titleName': '화산귀환', 'thumbnailUrl': 'https://t/7.jpg',
                                                          'synopsis': '소개', 'communityArtists': [{'name': 'ARCHE'}, {'name': 'LICO'}]}]},
              'searchNbooksComicResult': {'searchViewList': [{'contentId': 9, 'titleName': '화산귀환[독점]', 'communityArtists': [{'name': '비가'}]}]},
              'searchNbooksNovelResult': {'searchViewList': [{'contentId': 5, 'titleName': '성인물', 'adult': True}]}}
    page = ('<meta property="og:image" content="https://c/a.jpg?type=m600x314"/><li><span>출판사</span><a href="#">용대운</a></li>'
            '<div class="_synopsis">짧은.. <span class="al_r"><a>더보기</a></span></div>'
            '<div class="_synopsis" style="display: none"> 긴&nbsp;소개 <br/>둘째 줄 <span class="al_r"><a>접기</a></span></div>')
    opened = []

    def get(url):
        opened.append(url)
        return json.dumps(search) if 'api/search' in url else page
    monkeypatch.setattr(naver, '_get', get)
    webtoon, comic, adult = naver.search_naver_web('화산귀환')
    assert (webtoon['author'], webtoon['source']) == ('ARCHE, LICO', '네이버웹툰')
    assert (comic['title'], comic['publisher'], comic['description']) == ('화산귀환', '용대운', '긴 소개\n둘째 줄')
    assert comic['cover'] == 'https://c/a.jpg?type=m480'
    assert adult['cover'] == '' and len(opened) == 2 and not any('series.naver.com/search' in u for u in opened)


def test_kakao_parse(plugin, monkeypatch):
    kakao = plugin[1]._import_local_module('kakao')

    def get(path, params):
        if 'search' in path:
            return {'list': [{'series_id': 3, 'title': '(이용권) 제목', 'authors': '가,나', 'category': '웹소설', 'thumbnail': 'a/b/c'}]}
        return {'content': {'description': '소개 \n둘째', 'start_sale_dt': '2016-07-25T11:00:00+09:00'}}
    monkeypatch.setattr(kakao, '_get', get)
    item = kakao.search_kakao_page('제목')[0]
    assert item['title'] == '제목'
    assert (item['author'], item['source'], item['pubDate'], item['description']) == ('가, 나', '카카오페이지 웹소설', '2016-07-25', '소개\n둘째')
    assert item['cover'].endswith('kid=a%2Fb%2Fc')
