# -*- coding: utf-8 -*-
"""카카오페이지(웹툰·웹소설·만화) 검색 모듈. 인증키가 필요 없다. (카카오웹툰은 서비스 종료로 제외)"""
import json
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

API_URL = 'https://bff-page.kakao.com/api/gateway/api/'
IMAGE_URL = 'https://page-images.kakaoentcdn.com/download/resource?'
REQUEST_TIMEOUT = 7
MAX_RESULTS = 5
HEADERS = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
                         'Chrome/124.0.0.0 Safari/537.36', 'Accept': 'application/json', 'Accept-Language': 'ko-KR,ko;q=0.9',
           'Referer': 'https://page.kakao.com/', 'Origin': 'https://page.kakao.com'}


def _get(path, params):
    request = urllib.request.Request(API_URL + path + '?' + urllib.parse.urlencode(params), headers=HEADERS)
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
        return json.loads(response.read().decode('utf-8')).get('result') or {}


def _item(entry):
    series_id = entry.get('series_id')
    detail = {}
    try:
        detail = _get('v1/content/overview', {'series_id': series_id}).get('content') or {}
    except Exception as e:
        print(f"[Kakao] 작품 정보 조회 실패({series_id}): {type(e).__name__}: {e}")
    category = str(entry.get('category') or '').strip()
    thumbnail = str(detail.get('thumbnail') or entry.get('thumbnail') or '')
    return {
        'title': re.sub(r'^\(이용권\)\s*', '', str(entry.get('title') or '').strip()),
        'author': ', '.join(a.strip() for a in str(entry.get('authors') or '').split(',') if a.strip()),
        'publisher': '카카오페이지',
        'pubDate': str(detail.get('start_sale_dt') or '')[:10],
        'cover': IMAGE_URL + urllib.parse.urlencode({'kid': thumbnail}) if thumbnail else '',
        'description': '\n'.join(line.strip() for line in str(detail.get('description') or '').split('\n')).strip(),
        'isbn': '',
        'link': f'https://page.kakao.com/content/{series_id}',
        'source': f'카카오페이지 {category}'.strip(),
    }


def search_kakao_page(query, api_key=None):
    """제목으로 검색한다."""
    try:
        rows = _get('v2/search/series', {'keyword': query, 'category_uid': 0, 'is_complete': 'false',
                                         'sort_type': 'ACCURACY', 'page': 0, 'size': MAX_RESULTS}).get('list') or []
    except Exception as e:
        print(f"[Kakao] 검색 실패: {type(e).__name__}: {e}")
        return []
    rows = [r for r in rows if r.get('series_id')][:MAX_RESULTS]
    if not rows:
        return []
    with ThreadPoolExecutor(max_workers=3) as executor:
        return list(executor.map(_item, rows))
