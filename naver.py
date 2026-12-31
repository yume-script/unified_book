# -*- coding: utf-8 -*-
"""
네이버웹툰 / 네이버시리즈(만화·웹소설) 검색 모듈. 인증키가 필요 없다.

네이버웹툰의 통합 검색 하나로 웹툰·시리즈 만화·시리즈 웹소설을 함께 찾고, 시리즈 작품은
작품 페이지에서 소개·출판사·표지를 보강한다.
(series.naver.com/search 는 robots.txt가 자동 조회를 금지하므로 쓰지 않는다.)
"""
import html
import json
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

SEARCH_URL = 'https://comic.naver.com/api/search/all?'
SERIES_URL = 'https://series.naver.com/%s/detail.series?originalProductId=%s'
REQUEST_TIMEOUT = 7
MAX_DETAIL_FETCH = 3      # 종류(만화/웹소설)별로 작품 페이지까지 여는 개수
HEADERS = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
                         'Chrome/124.0.0.0 Safari/537.36', 'Accept-Language': 'ko-KR,ko;q=0.9'}


def _get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=REQUEST_TIMEOUT) as response:
        return response.read().decode('utf-8', 'replace')


def _clean(text):
    text = re.sub(r'<br\s*/?>', '\n', str(text or ''), flags=re.I)
    text = html.unescape(re.sub(r'<[^>]+>', '', text)).replace('\xa0', ' ').replace('\r', '')
    return '\n'.join(line.strip() for line in text.split('\n')).strip()


def _title(text):
    """'화산귀환[독점]' 같은 판매용 꼬리표를 뗀다. ([단행본]은 구분에 필요하므로 남긴다)"""
    return re.sub(r'\s*\[(?:독점|완전판|연재|무료|신작|선공개)[^\]]*\]', '', _clean(text)).strip()


def _names(entry):
    names = []
    for artist in entry.get('communityArtists') or []:
        for name in re.split(r'[,/]', str(artist.get('name') or '')):
            if name.strip() and name.strip() not in names:
                names.append(name.strip())
    return ', '.join(names)


def _webtoon(entry):
    return {
        'title': _title(entry.get('titleName')), 'author': _names(entry), 'publisher': '네이버웹툰', 'pubDate': '',
        'cover': str(entry.get('thumbnailUrl') or ''), 'description': _clean(entry.get('synopsis')), 'isbn': '',
        'link': f"https://comic.naver.com/webtoon/list?titleId={entry.get('titleId')}", 'source': '네이버웹툰',
    }


def _series(kind, entry):
    link = SERIES_URL % (kind, entry.get('contentId'))
    item = {
        'title': _title(entry.get('titleName')), 'author': _names(entry), 'publisher': '', 'pubDate': '', 'cover': '',
        'description': '', 'isbn': '', 'link': link,
        'source': '네이버시리즈 만화' if kind == 'comic' else '네이버시리즈 웹소설',
    }
    if entry.get('adult') or entry.get('nineteen'):      # 로그인이 필요한 작품은 목록 정보만 쓴다
        return item
    try:
        page = _get(link)
    except Exception as e:
        print(f"[Naver] 작품 페이지 조회 실패({link}): {type(e).__name__}: {e}")
        return item
    synopsis = re.findall(r'<div class="_synopsis"[^>]*>(.*?)</div>', page, re.S)
    if synopsis:                                          # 접힌 짧은 소개 뒤에 전체 소개가 온다
        item['description'] = _clean(re.sub(r'<span class="al_r">.*?</span>', '', synopsis[-1], flags=re.S))
    cover = re.search(r'<meta property="og:image" content="([^"]+)"', page)
    if cover and 'noimg' not in cover[1]:
        item['cover'] = html.unescape(cover[1]).split('?')[0] + '?type=m480'
    publisher = re.search(r'<li><span>출판사</span>\s*<a[^>]*>(.*?)</a>', page, re.S)
    if publisher:
        item['publisher'] = _clean(publisher[1])
    canonical = re.search(r'<meta property="og:url" content="([^"]*productNo=\d+[^"]*)"', page)
    if canonical:
        item['link'] = html.unescape(canonical[1])
    return item


def search_naver_web(query, api_key=None):
    """웹툰·시리즈 만화·시리즈 웹소설을 제목으로 검색한다."""
    try:
        data = json.loads(_get(SEARCH_URL + urllib.parse.urlencode({'keyword': query})))
    except Exception as e:
        print(f"[Naver] 검색 실패: {type(e).__name__}: {e}")
        return []

    def rows(key):
        return ((data.get(key) or {}).get('searchViewList') or [])

    items = [_webtoon(e) for e in rows('searchWebtoonResult')]
    jobs = [(kind, e) for kind, key in (('comic', 'searchNbooksComicResult'), ('novel', 'searchNbooksNovelResult'))
            for e in rows(key)[:MAX_DETAIL_FETCH]]
    if jobs:
        with ThreadPoolExecutor(max_workers=3) as executor:
            items += executor.map(lambda job: _series(*job), jobs)
    return items
