# -*- coding: utf-8 -*-
"""
예스24 Open API 연동 모듈 (https://developers.yes24.com).

인증키(X-Api-Key)는 무료로 발급받는다(기본키 하루 20,000회, 초당 10회).
키가 없으면 unified_book.py가 이 소스를 건너뛴다. 표준 라이브러리만 사용한다.
"""
import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request

BASE_URL = 'https://apis.yes24.com/v1/goods/'
REQUEST_TIMEOUT = 7


def _clean(text):
    text = re.sub(r'<br\s*/?>|</p>', '\n', str(text or ''), flags=re.I)
    text = html.unescape(re.sub(r'<[^>]+>', '', text)).replace('\xa0', ' ')
    return re.sub(r'\n{3,}', '\n\n', re.sub(r'[ \t]+', ' ', text)).strip()


def _to_item(i):
    detail = i.get('contentDetail') or {}
    title = _clean(i.get('title'))
    if i.get('subTitle'):
        title += ' - ' + _clean(i['subTitle'])
    cover = str(i.get('cover') or '')
    return {
        'title': title,
        'author': _clean(i.get('author')),
        'publisher': _clean(i.get('publisher')),
        'pubDate': str(i.get('publishDate') or '')[:10],
        # 상품 그림이 아닌 안내 그림(이미지 없음·19세 등)은 표지로 쓰지 않는다
        'cover': cover if re.search(r'/goods/\d+', cover, re.I) else '',
        'description': _clean(detail.get('bookIntroduction') or detail.get('bookSummary')),
        'link': str(i.get('link') or ''),
        'isbn': str(i.get('isbn13') or i.get('isbn10') or ''),
        'source': '예스24',
    }


def _fetch(path, params, api_key):
    if not api_key:
        return []
    request = urllib.request.Request(BASE_URL + path + '?' + urllib.parse.urlencode(params),
                                     headers={'X-Api-Key': str(api_key).strip(), 'Accept': 'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            data = json.loads(response.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        if e.code != 404:       # 404는 검색 결과 없음
            print(f"[YES24] 요청 실패: HTTP {e.code}" + (" (인증키를 확인하세요)" if e.code == 401 else ""))
        return []
    except Exception as e:
        print(f"[YES24] 요청 실패: {type(e).__name__}: {e}")
        return []
    if not data.get('success'):
        print(f"[YES24] 오류 응답: {data.get('errorCode')} {data.get('message')}")
        return []
    return [_to_item(i) for i in (data.get('data') or {}).get('items') or []]


def _isbn13(isbn):
    """ISBN-10이면 ISBN-13으로 바꾼다. (API가 ISBN-13만 받음)"""
    isbn = re.sub(r'[^0-9X]', '', str(isbn).upper())
    if len(isbn) != 10:
        return isbn
    body = '978' + isbn[:9]
    return body + str(-sum(int(d) * (3 if n % 2 else 1) for n, d in enumerate(body)) % 10)


def search_yes24(query, api_key=None):
    """제목 검색"""
    return _fetch('itemList', {'query': query, 'pageSize': 10, 'detail': 'Y'}, api_key)


def search_yes24_isbn(isbn, api_key=None):
    """ISBN 검색"""
    return _fetch('itemDetail', {'searchType': 'ISBN13', 'query': _isbn13(isbn), 'detail': 'Y'}, api_key)
