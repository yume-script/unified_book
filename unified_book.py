# -*- coding: utf-8 -*-
import os
import re
import logging
import traceback
import urllib.request
import urllib.parse
import hashlib
import io
import zipfile
import json
import html
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
try:
    from PIL import Image
except ImportError:
    Image = None

from plugins.metadata.base import BaseMetadataProvider

logger = logging.getLogger(__name__)


def _normalize_title(title):
    """제목 비교용 정규화: 공백/기호 제거 후 소문자 변환 (title_alias 분기 판단에 사용)"""
    return "".join(re.findall(r"\w+", title or "")).lower()


def _normalize_author(author_str):
    """저자 비교용 정규화: 쉼표/슬래시 등으로 구분된 저자명을 각각 정규화한 집합으로 변환.
    "홍길동, 김철수" 처럼 공저이거나 "홍길동(지은이)/이영희(옮김)" 처럼 역할이 붙는 경우를 고려한다."""
    if not author_str:
        return set()
    parts = re.split(r'[,;/·]', str(author_str))
    return {"".join(re.findall(r'\w+', p)).lower() for p in parts if p.strip()}


def _authors_match(reference_author, candidate_author):
    """도서 결정 로직(제목+저자 검색)에서 저자 일치 여부 판정.
    정규화된 저자 집합끼리 하나라도 겹치거나 포함관계면 일치로 인정한다(완전일치+포함관계).
    둘 중 하나라도 저자 정보가 비어 있으면 판정 불가로 보고 불일치(False) 처리한다."""
    ref_set, cand_set = _normalize_author(reference_author), _normalize_author(candidate_author)
    if not ref_set or not cand_set:
        return False
    if ref_set & cand_set:
        return True
    return any(x in y or y in x for x in ref_set for y in cand_set)

# 임포트 섀도잉(Import Shadowing) 원천 차단 및 새로운 utils_unified 동적 로드 지원
def _import_local_module(module_name):
    import importlib.util
    current_dir = os.path.dirname(os.path.abspath(__file__))
    module_path = os.path.join(current_dir, f"{module_name}.py")
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

# 임포트 안정성 확보 (패키지 로드 실패 시 경로 우회 동적 임포트 실행)
try:
    from .yes24 import search_yes24, search_yes24_isbn
    from .nlk import search_nlk, search_nlk_isbn
    from .google import search_google
    from .utils_unified import (
        format_date, get_high_res_url, validate_isbn13, validate_isbn10, 
        compare_isbns, extract_isbn_from_epub, extract_isbn_from_pdf, get_row_val, parse_bool
    )
except ImportError:
    _yes24_mod = _import_local_module("yes24")
    _nlk_mod = _import_local_module("nlk")
    _google_mod = _import_local_module("google")
    _utils_mod = _import_local_module("utils_unified")
    
    search_yes24 = _yes24_mod.search_yes24
    search_yes24_isbn = _yes24_mod.search_yes24_isbn
    search_nlk = _nlk_mod.search_nlk
    search_nlk_isbn = _nlk_mod.search_nlk_isbn
    search_google = _google_mod.search_google
    
    format_date = _utils_mod.format_date
    get_high_res_url = _utils_mod.get_high_res_url
    validate_isbn13 = _utils_mod.validate_isbn13
    validate_isbn10 = _utils_mod.validate_isbn10
    compare_isbns = _utils_mod.compare_isbns
    extract_isbn_from_epub = _utils_mod.extract_isbn_from_epub
    extract_isbn_from_pdf = _utils_mod.extract_isbn_from_pdf
    get_row_val = _utils_mod.get_row_val
    parse_bool = _utils_mod.parse_bool

# 표지가 없는 책에 교보문고가 주는 안내 그림의 md5 (표지로 저장하지 않는다)
KYOBO_PLACEHOLDER_COVER_MD5 = 'bfcb50282a9819f380b12ad010a6f197'

# 교보문고(kyobo.py)는 requests/lxml에 의존하는 스크래핑 모듈이라 별도로 임포트한다.
# 두 패키지가 설치되어 있지 않은 환경에서도 unified_book 플러그인 자체(예스24/
# 국립중앙도서관/구글)는 정상 동작해야 하므로, 실패 시 빈 리스트를 반환하는
# 자리표시 함수로 대체하고 교보문고 소스만 비활성화한다.
try:
    from .kyobo import search_kyobo, search_kyobo_isbn
except ImportError:
    try:
        _kyobo_mod = _import_local_module("kyobo")
        search_kyobo = _kyobo_mod.search_kyobo
        search_kyobo_isbn = _kyobo_mod.search_kyobo_isbn
    except Exception as _kyobo_err:
        print(f"[UnifiedBook] 교보문고(kyobo) 모듈 로드 실패 (requests/lxml 설치 확인 필요) -> 교보문고 검색 비활성화: {_kyobo_err}")
        def search_kyobo(query, api_key=None):
            return []
        def search_kyobo_isbn(isbn, api_key=None):
            return []

# 리디북스(ridi.py)도 requests에 의존하는 스크래핑(JSON) 모듈이라 동일한 방식으로
# 별도 임포트한다. requests가 없는 환경에서도 나머지 소스는 계속 동작해야 하므로,
# 실패 시 빈 리스트를 반환하는 자리표시 함수로 대체하고 리디북스 소스만 비활성화한다.
try:
    from .ridi import search_ridi, search_ridi_isbn
except ImportError:
    try:
        _ridi_mod = _import_local_module("ridi")
        search_ridi = _ridi_mod.search_ridi
        search_ridi_isbn = _ridi_mod.search_ridi_isbn
    except Exception as _ridi_err:
        print(f"[UnifiedBook] 리디북스(ridi) 모듈 로드 실패 (requests 설치 확인 필요) -> 리디북스 검색 비활성화: {_ridi_err}")
        def search_ridi(query, api_key=None):
            return []
        def search_ridi_isbn(isbn, api_key=None):
            return []


# 네이버(웹툰·시리즈)와 카카오페이지. 자동 업데이트 도중 새 파일이 아직 없어도 나머지 검색은 되게 한다.
def _optional_search(module_name, function_name):
    try:
        return getattr(_import_local_module(module_name), function_name)
    except Exception as e:
        print(f"[UnifiedBook] {module_name} 모듈 로드 실패 -> 해당 검색 비활성화: {e}")
        return lambda query, api_key=None: []


search_naver_web = _optional_search("naver", "search_naver_web")
search_kakao_page = _optional_search("kakao", "search_kakao_page")
WEB_SOURCES = ('네이버', '카카오페이지')


def _web_query(query):
    """웹툰·웹소설은 작품 단위라 '제목 12권', '제목 1-30화 (완결)' 의 권·화 표시를 떼고 찾는다."""
    stripped = re.sub(r'(?:\s*[-_~]?\s*(?:제?\s*\d+(?:\s*[-~]\s*\d+)?\s*(?:권|화|회|부)?|\s\(?(?:완결|완)\)?))+\s*$', '', query).strip()
    return stripped if _normalize_title(stripped) else query


class UnifiedBookMetadataProvider(BaseMetadataProvider):
    id = "unified_book"
    name = "통합 도서 검색"
    is_searchable = True

    update_manifest = {
        "enabled": True,
        "provider": "github-raw",
        "raw_base_url": "https://raw.githubusercontent.com/yume-script/unified_book/refs/heads/main/",
        "files": ["unified_book.py", "nlk.py", "google.py", "ridi.py", "kyobo.py", "yes24.py", "naver.py", "kakao.py", "utils_unified.py", "settings.html", "settings.css", "__init__.py", "VERSION"],
        "version_file": "VERSION",
        "version_key": "plugin version",
        "show_sample_update_button": True,
    }
    config_schema = [
        {"key": "DB_TYPE", "label": "데이터베이스 유형", "type": "select",
         "options": [{"value": "sqlite", "label": "SQLite"}, {"value": "mariadb", "label": "MariaDB"}],
         "default": "sqlite", "required": False},
        {"key": "NLK_CERT_KEY", "label": "국립중앙도서관 Seoji 인증키", "type": "text", "required": False},
        {"key": "YES24_KEY", "label": "예스24 Open API Key", "type": "text", "required": False},
        {"key": "SEARCH_WEB", "label": "네이버·카카오페이지(웹툰·웹소설) 검색", "type": "checkbox", "default": True, "required": False},
        {"key": "GOOGLE_API_KEY", "label": "Google API Key", "type": "text", "required": False},
        {"key": "GEMINI_API_KEY", "label": "Gemini/LiteLLM API Key", "type": "text", "required": False},
        {"key": "LITELLM_ENDPOINT", "label": "LiteLLM API 주소 (선택)", "type": "text", "required": False},
        {"key": "LITELLM_MODEL", "label": "LiteLLM 모델명 (선택)", "type": "text", "required": False},
        {"key": "STRICT_MATCH", "label": "검색 결과 엄격한 필터링", "type": "checkbox", "required": False},
        {"key": "ISBN_FILE_SCAN", "label": "도서 파일(EPUB/PDF) 내부에서 ISBN 검출 시도", "type": "checkbox", "required": False}
    ]

    def search(self, db_type, query):
        if not query:
            return []

        print(f"[UnifiedBook] ===== 검색 시작 | 검색어='{query}' =====")

        config = self.get_plugin_config(db_type, default={})
        strict_match = parse_bool(config.get("STRICT_MATCH", False), default=False)
        isbn_file_scan = parse_bool(config.get("ISBN_FILE_SCAN", True), default=True)
        gemini_key = config.get("GEMINI_API_KEY", "").strip()
        llm_endpoint = config.get("LITELLM_ENDPOINT", "").strip()
        llm_model = config.get("LITELLM_MODEL", "").strip()
        
        # 검색어 정밀 전처리 전개 (파일 확장자 및 대괄호/소괄호 노이즈 제거)
        clean_query_base = re.sub(r'\.(epub|pdf|txt|zip|cbz|mobi|azw3|djvu|html)$', '', query, flags=re.IGNORECASE)
        clean_query_base = re.sub(r'\[.*?\]|\(.*?\)', '', clean_query_base).strip()
        if not clean_query_base:
            clean_query_base = query

        norm_query = "".join(re.findall(r'\w+', clean_query_base.replace('_', ''))).lower()
        
        # 입력받은 기본 검색어가 이미 유효한 ISBN 구성인지 우선 감지
        clean_query = re.sub(r'[^0-9X]', '', query.upper())
        is_isbn = validate_isbn13(clean_query) or validate_isbn10(clean_query)
        search_query = clean_query if is_isbn else query
        
        # 시각화 개선: ISBN 매칭이 출발한 소스 위치를 추적하기 위한 변수 정의
        detection_source = "INPUT" if is_isbn else None

        print(f"[UnifiedBook] 1단계(검색어 확인): 입력값 ISBN 여부={is_isbn} 검색어='{clean_query_base}'")

        # ISBN이 아닐 경우, 로컬 DB 추적 및 파일 실시간 파싱을 통한 ISBN 추적 가동
        if not is_isbn:
            gateway = self.get_db_gateway(db_type)
            
            # 가공된 clean_query_base를 사용하여 DB를 검색하므로 매칭 확률과 인덱스 속도가 대폭 향상됩니다.
            print(f"[UnifiedBook] 2단계(내 서재에서 같은 책 찾기): '{clean_query_base}' 로 내 서재(DB)에서 제목 조회 시작")
            book = gateway.fetch_one("SELECT file_path, isbn FROM books WHERE title = ? LIMIT 1", (clean_query_base,))
            if not book:
                book = gateway.fetch_one("SELECT file_path, isbn FROM books WHERE file_path LIKE ? LIMIT 1", (f"%{clean_query_base}%",))
                
            # 유연한 부분일치 검색 추가 가동
            if not book:
                words = [w for w in clean_query_base.split() if len(w) > 1]
                if len(words) >= 2:
                    sub_query = " ".join(words[:2])
                    book = gateway.fetch_one("SELECT file_path, isbn FROM books WHERE title LIKE ? LIMIT 1", (f"%{sub_query}%",))

            print(f"[UnifiedBook] 2단계(내 서재에서 같은 책 찾기): 내 서재에 같은 책이 {'있음' if book else '없음'}")

            if book:
                db_isbn = get_row_val(book, 'isbn')
                clean_db_isbn = re.sub(r'[^0-9X]', '', str(db_isbn).upper()) if db_isbn else ''
                
                if validate_isbn13(clean_db_isbn) or validate_isbn10(clean_db_isbn):
                    is_isbn = True
                    search_query = clean_db_isbn
                    detection_source = "DB"  # 감지출처: 데이터베이스
                    print(f"[UnifiedBook] 2단계(내 서재에서 같은 책 찾기): 내 서재 DB에 이미 저장된 ISBN 발견 -> {search_query}")
                else:
                    # 파일 실시간 스캔 옵션이 켜져 있을 때만 EPUB/PDF의 무거운 헤더 디코딩을 진행함
                    if isbn_file_scan:
                        file_path = get_row_val(book, 'file_path')
                        print(f"[UnifiedBook] 3단계(책 파일에서 ISBN 직접 스캔): 내 서재 DB에 ISBN이 없어서 실제 책 파일을 열어 판권지를 스캔합니다: '{file_path}'")
                        extracted_isbn, method = None, None
                        if file_path and os.path.exists(file_path):
                            ext = os.path.splitext(file_path)[1].lower()
                            if ext == '.epub':
                                extracted_isbn, method = extract_isbn_from_epub(file_path, gemini_key=gemini_key, llm_endpoint=llm_endpoint, llm_model=llm_model)
                            elif ext == '.pdf':
                                extracted_isbn, method = extract_isbn_from_pdf(file_path, gemini_key=gemini_key, llm_endpoint=llm_endpoint, llm_model=llm_model)
                                
                        if extracted_isbn:
                            is_isbn = True
                            search_query = extracted_isbn
                            detection_source = method  # 감지출처: LOCAL 또는 AI
                            method_desc = "AI가 판독" if method == "AI" else "텍스트 패턴(정규식)으로 직접 발견"
                            print(f"[UnifiedBook] 3단계(책 파일에서 ISBN 직접 스캔): 파일 스캔 성공! {method_desc} -> {extracted_isbn}")
                        else:
                            print("[UnifiedBook] 3단계(책 파일에서 ISBN 직접 스캔): 파일 안에서도 ISBN을 찾지 못함")
                    else:
                        print("[UnifiedBook] 3단계(책 파일에서 ISBN 직접 스캔): 설정에서 파일 스캔 옵션이 꺼져 있어 건너뜀")

        # 내부 검색 수행 전용 헬퍼 함수
        # source_order: 최종 결과를 이 순서대로 정렬 (API 응답 도착 순서가 아니라 지정된 서점 우선순위)
        # author_filter: 지정되면, 이 저자와 일치하지 않는 도서는 결과에서 제외 (ISBN 없는 상태의 "제목+저자 검색"용)
        def _execute_search(sources, s_query, is_isbn_mode, source_order, author_filter=None):
            # ⚠️ 중복 제목 제거는 API 응답 도착 순서가 아니라, source_order 우선순위로 정렬한
            # *다음에* 수행한다. 도착 순서로 먼저 제거해버리면 낮은 우선순위 소스가 먼저 응답했을 때
            # 그 항목이 자리를 차지해버려서, 나중에 도착한 더 높은 우선순위 소스(예: 교보문고)의
            # 동일 제목 항목이 "중복"으로 걸러지는 문제가 생긴다 (우선순위가 사실상 무의미해짐).
            candidates = []  # (정렬용 순위, 중복판정용 정규화 제목, item)
            order_index = {name: i for i, name in enumerate(source_order)}

            print(f"[UnifiedBook] 5단계(서점 동시 검색): 검색어='{s_query}' ({'ISBN으로 검색' if is_isbn_mode else '제목으로 검색'}) / 대상 서점={[s[0] for s in sources]}")
            if author_filter:
                print(f"[UnifiedBook] 5단계(서점 동시 검색): 기준 저자='{author_filter}' 와 일치하지 않는 도서는 제외합니다")

            # 워커 스레드를 할당하여 API를 동시 다발적으로 호출
            futures = {}
            with ThreadPoolExecutor(max_workers=len(sources)) as executor:
                for source_name, func, args in sources:
                    if source_name != '구글' and not all(args): 
                        print(f"[UnifiedBook] 5단계(서점 동시 검색): '{source_name}' 인증키가 설정 안 되어 있어 건너뜀")
                        continue
                    # 비동기 백그라운드 쿼리 등록
                    future = executor.submit(func, s_query, *args)
                    futures[future] = source_name
                
                # 먼저 완성되는 결과부터 처리하지만, 최종 채택/중복제거는 뒤에서 우선순위 기준으로 다시 함
                for future in as_completed(futures):
                    source_name = futures[future]
                    try:
                        items = future.result()
                    except Exception as e:
                        logger.warning("[통합 도서 검색] '%s' 소스 조회 실패: %s", source_name, e)
                        print(f"[UnifiedBook] 5단계(서점 동시 검색): '{source_name}' 요청 실패: {e}")
                        continue

                    print(f"[UnifiedBook] 5단계(서점 동시 검색): '{source_name}'에서 {len(items)}건 응답 받음")
                    kept_count = 0
                    excluded_by_author = 0
                    for item in items:
                        if is_isbn_mode:
                            item_isbn = item.get('isbn', '')
                            if not compare_isbns(s_query, item_isbn):
                                continue
                        
                        original_title = item.get('title', '')
                        if not is_isbn_mode and strict_match and norm_query:
                            if norm_query not in "".join(re.findall(r'\w+', original_title.replace('_', ''))).lower():
                                continue

                        # 웹툰·웹소설은 종이책과 저자 표기(필명·영문)가 달라 저자 대신 제목으로 거른다.
                        # 같은 제목의 책·웹툰·웹소설은 서로 다른 작품이므로 중복으로 합치지 않는다.
                        is_web = source_name in WEB_SOURCES
                        label = item.get('source') or source_name if is_web else source_name
                        if is_web:
                            wanted, found = _normalize_title(_web_query(clean_query_base)), _normalize_title(original_title)
                            if not found or (wanted not in found and found not in wanted):
                                continue

                        # 저자 필터: 기준 저자와 일치하지 않으면 제외 (ISBN 없는 상태에서만 적용됨)
                        if author_filter and not is_web:
                            if not _authors_match(author_filter, item.get('author', '')):
                                excluded_by_author += 1
                                continue

                        norm = "".join(re.findall(r'\w+', original_title)).lower()
                        if not norm:
                            continue

                        item['cover'] = get_high_res_url(item.get('cover'), source_name)

                        formatted_date = format_date(item.get('pubDate'))
                        isbn = item.get('isbn', '')
                        if isbn:
                            item['pubDate'] = f"{formatted_date} | ISBN: {isbn}"
                        else:
                            item['pubDate'] = formatted_date

                        # 💡 피드백 반영: 깔끔한 출처 레이블과 매칭 표시용 별표(*)만 타이틀 끝에 부여하도록 정리
                        if is_isbn_mode:
                            if detection_source == "INPUT":
                                item['title'] = f"[{source_name}/ISBN] {original_title} *"
                            elif detection_source == "DB":
                                item['title'] = f"[{source_name}/DB] {original_title} *"
                            elif detection_source == "LOCAL":
                                item['title'] = f"[{source_name}/LOCAL] {original_title} *"
                            elif detection_source == "AI":
                                item['title'] = f"[{source_name}/AI] {original_title} *"
                            else:
                                item['title'] = f"[{source_name}/ISBN] {original_title} *"
                        else:
                            item['title'] = f"[{label}] {original_title}"

                        item['description'] = re.sub(r'^\[.*?\]\s*', '', item.get('description', '')) if 'description' in item else ''

                        candidates.append((order_index.get(source_name, 999), (label, norm) if is_web else norm, item))
                        kept_count += 1
                    if author_filter and excluded_by_author:
                        print(f"[UnifiedBook] 5단계(서점 동시 검색): '{source_name}' 저자 불일치로 {excluded_by_author}건 제외")
                    print(f"[UnifiedBook] 5단계(서점 동시 검색): '{source_name}' 응답 중 {kept_count}/{len(items)}건이 필터 통과 (최종 중복제거 전)")

            # 지정된 서점 우선순위(source_order)로 먼저 정렬한 뒤, 그 순서 그대로 중복 제목을 제거한다.
            # -> 동일한 책이 여러 소스에서 나오면, 우선순위가 더 높은 소스의 항목이 항상 채택된다.
            candidates.sort(key=lambda c: c[0])
            res = []
            titles_seen = set()
            for _, norm, item in candidates:
                if norm in titles_seen:
                    continue
                titles_seen.add(norm)
                res.append(item)

            print(f"[UnifiedBook] 5단계(서점 동시 검색): 모든 서점 합산 최종 {len(res)}건 (정렬 순서: {' → '.join(source_order)})")
            return res

        results = []

        # 1차 검색: ISBN이 확인된 경우 정밀 ISBN 검색 시도
        if is_isbn:
            # 국립중앙도서관은 순위 경쟁에는 참여하지 않고, ISBN으로 정확한 제목/저자를
            # 확보하는 "참고용"으로만 사용한다 (화면에 노출되는 후보 목록에는 포함 안 됨)
            nlk_key = config.get("NLK_CERT_KEY")
            if nlk_key:
                try:
                    nlk_ref_items = search_nlk_isbn(search_query, nlk_key)
                    if nlk_ref_items:
                        ref = nlk_ref_items[0]
                        print(f"[UnifiedBook] 4단계(ISBN 정밀 조회): 국립중앙도서관 참고정보 -> "
                              f"제목='{ref.get('title', '')}' 저자='{ref.get('author', '')}' (순위 경쟁에는 미포함, 참고용)")
                    else:
                        print("[UnifiedBook] 4단계(ISBN 정밀 조회): 국립중앙도서관에 해당 ISBN 정보 없음")
                except Exception as e:
                    print(f"[UnifiedBook] 4단계(ISBN 정밀 조회): 국립중앙도서관 참고 조회 실패: {e}")
            else:
                print("[UnifiedBook] 4단계(ISBN 정밀 조회): 국립중앙도서관 인증키 미설정 -> 참고 조회 건너뜀")

            # ISBN이 일치하면 제목과 무관하게 채택. 교보문고 -> 예스24 -> 구글 순으로 우선순위 고정
            # (리디북스는 전자책 ISBN이라 종이책과 달라 이 경쟁에는 관여하지 않음)
            print(f"[UnifiedBook] 4단계(ISBN 정밀 조회): 교보문고 -> 예스24 -> 구글 순으로 ISBN 일치 도서 조회: {search_query}")
            sources_isbn = [
                ('교보문고', search_kyobo_isbn, ()),
                ('예스24', search_yes24_isbn, (config.get("YES24_KEY"),)),
                ('구글', search_google, (config.get("GOOGLE_API_KEY"),)),
            ]
            results = _execute_search(sources_isbn, search_query, is_isbn_mode=True,
                                       source_order=['교보문고', '예스24', '구글'])
            print(f"[UnifiedBook] 4단계(ISBN 정밀 조회): ISBN으로 찾은 결과 {len(results)}건")

        # 2차 백업 검색 (Fallback):
        # ISBN 검색 결과가 없거나 실패한 경우, 제목+저자 검색으로 전환
        if not results:
            print(f"[UnifiedBook] 4단계(제목+저자 검색): ISBN으로는 결과가 없어서 제목+저자 검색으로 전환: '{clean_query_base}'")

            # 저자 필터의 기준(reference)은 최우선순위 소스인 교보문고에서 정한다. 검색어와 제목이
            # 맞는 첫 결과의 저자만 쓰고(엉뚱한 책의 저자로 나머지를 걸러내지 않도록), 조회한 결과는
            # 5단계에서 그대로 다시 써서 같은 요청을 두 번 보내지 않는다.
            reference_author = ''
            kyobo_items = []
            try:
                kyobo_items = search_kyobo(clean_query_base)
                for item in kyobo_items:
                    norm_title = _normalize_title(item.get('title', '')).replace('_', '')
                    if norm_title and item.get('author') and (norm_query in norm_title or norm_title in norm_query):
                        reference_author = item['author']
                        break
                if reference_author:
                    print(f"[UnifiedBook] 4단계(제목+저자 검색): 교보문고 결과의 저자='{reference_author}' 를 기준 저자로 채택 "
                          f"(이후 이 저자와 다른 도서는 제외)")
                else:
                    print("[UnifiedBook] 4단계(제목+저자 검색): 교보문고에 제목이 맞는 결과가 없어 기준 저자를 못 정함 -> 저자 필터 없이 진행")
            except Exception as e:
                print(f"[UnifiedBook] 4단계(제목+저자 검색): 교보문고 사전 조회 실패({e}) -> 저자 필터 없이 진행")

            # 국립중앙도서관은 ISBN 기반 제목 확보가 목적이므로, ISBN이 없는 이 상태에는 관여하지 않음
            sources_title = [
                ('교보문고', lambda q: kyobo_items, ()),
                ('예스24', search_yes24, (config.get("YES24_KEY"),)),
                ('리디북스', search_ridi, ()),
                ('구글', search_google, (config.get("GOOGLE_API_KEY"),)),
            ]
            if parse_bool(config.get("SEARCH_WEB", True), default=True):
                web_query = _web_query(clean_query_base)
                sources_title += [('네이버', lambda q: search_naver_web(web_query), ()),
                                  ('카카오페이지', lambda q: search_kakao_page(web_query), ())]
            results = _execute_search(sources_title, clean_query_base, is_isbn_mode=False,
                                       source_order=['교보문고', '예스24', '리디북스', '네이버', '카카오페이지', '구글'],
                                       author_filter=reference_author or None)

        print(f"[UnifiedBook] ===== 검색 종료 | 최종 {len(results)}건 반환 =====")
        return results

    def apply(self, db_type, book_id, item_data):
        print(f"[UnifiedBook] 6단계(내 서재에 저장): 선택한 검색결과 저장 시작 | book_id={book_id!r} 제목={item_data.get('title')!r} 출처={item_data.get('source')!r}")

        if Image is None:
            print("[UnifiedBook] 6단계(내 서재에 저장): Pillow(PIL) 라이브러리 미설치로 저장 중단")
            return False, "Pillow 라이브러리가 필요합니다."
            
        gateway = self.get_db_gateway(db_type)
        config = self.get_plugin_config(db_type, default={})
        # 설정 화면에서 선택된 DB 엔진 (기본값: sqlite)
        db_engine = (config.get("DB_TYPE") or "sqlite").strip().lower()

        try:
            book = gateway.fetch_one("SELECT file_path, library_id FROM books WHERE id = ?", (book_id,))
            if not book:
                print(f"[UnifiedBook] 6단계(내 서재에 저장): book_id={book_id} 에 해당하는 도서를 내 서재에서 찾지 못함")
                return False, "도서를 찾을 수 없습니다."

            file_path = get_row_val(book, 'file_path')
            library_id = get_row_val(book, 'library_id')

            # 안전 조치: DB 테이블 정보 조회하여 'isbn'/'title_alias' 등 선택적 컬럼 존재 여부 동적 체크
            # 설정의 DB_TYPE 값을 우선 참고하되, 실제 게이트웨이가 다른 엔진일 수 있으므로
            # 첫 시도가 실패하면 반대 방식으로 자동 폴백한다 (라이브러리별로 엔진이 섞여 있는 경우 대비)
            def _try_pragma():
                info = gateway.fetch_all("PRAGMA table_info(books)")
                return [col['name'].lower() for col in info] if info else []

            def _try_show_columns():
                info = gateway.fetch_all("SHOW COLUMNS FROM books")
                return [col['Field'].lower() for col in info] if info else []

            primary, fallback = (_try_show_columns, _try_pragma) if db_engine == "mariadb" else (_try_pragma, _try_show_columns)
            try:
                columns = primary()
            except Exception as e:
                logger.warning("[통합 도서 검색] 컬럼 조회 1차 시도 실패(설정: %s), 다른 방식으로 재시도합니다: %s", db_engine, e)
                try:
                    columns = fallback()
                except Exception as e2:
                    logger.error("[통합 도서 검색] 컬럼 조회 최종 실패 (book_id=%s): %s", book_id, e2)
                    columns = []
            has_isbn_column = 'isbn' in columns
            has_title_alias_column = 'title_alias' in columns
            print(f"[UnifiedBook] 6단계(내 서재에 저장): DB 컬럼 확인 결과 - isbn 컬럼 있음={has_isbn_column}, title_alias(별칭) 컬럼 있음={has_title_alias_column}")

            cover_url, cover_filename = item_data.get('cover'), None

            if cover_url:
                print(f"[UnifiedBook] 6단계(내 서재에 저장): 표지 이미지 다운로드 시작: {cover_url}")
                try:
                    import os
                    try:
                        from services.cover_storage_service import get_covers_dir
                        covers_root = get_covers_dir()  # 코어 설정의 표지 저장 위치
                    except ImportError:
                        covers_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', 'covers'))
                    covers_dir = os.path.join(covers_root, str(library_id))
                    os.makedirs(covers_dir, exist_ok=True)
                    # 코어와 같은 규칙(전체 경로). 파일명만 쓰면 다른 폴더의 같은 이름 책끼리 표지를 덮어쓴다.
                    book_hash = hashlib.md5(file_path.encode('utf-8')).hexdigest()
                    cover_filename = f"book_{book_hash}.webp"
                    dest_path = os.path.join(covers_dir, cover_filename)
                    
                    req = urllib.request.Request(cover_url, headers={'User-Agent': 'Mozilla/5.0'})
                    with urllib.request.urlopen(req, timeout=15) as response:
                        image_data = response.read()
                    if hashlib.md5(image_data).hexdigest() == KYOBO_PLACEHOLDER_COVER_MD5:
                        raise ValueError("표지가 없는 책의 안내 그림")
                    with Image.open(io.BytesIO(image_data)) as img:
                        img.save(dest_path, "WEBP", quality=95)
                    cover_filename = f"{library_id}/{cover_filename}"
                    print(f"[UnifiedBook] 6단계(내 서재에 저장): 표지 이미지 저장 완료: {cover_filename}")
                except Exception as e:
                    logger.warning("[통합 도서 검색] 표지 이미지 다운로드/저장 실패 (book_id=%s): %s", book_id, e)
                    print(f"[UnifiedBook] 6단계(내 서재에 저장): 표지 이미지 저장 실패: {e}")
                    cover_filename = None

            # DB 저장용 정리 (UI용으로 임시 처리했던 ' | ISBN: ...' 및 별표(*) 정제)
            pub_date_raw = item_data.get('pubDate', '')
            clean_pub_date = pub_date_raw.split(" | ISBN:")[0].replace(" *", "").strip() if pub_date_raw else ''

            # 💡 [추가] UI용 접두사 및 별표(*)를 제거하여 순수 책 이름(title)만 추출
            raw_title = item_data.get('title', '')
            clean_title = re.sub(r'^\[.*?\]\s*', '', raw_title).replace(' *', '').strip()
            if not clean_title:
                clean_title = raw_title

            # ISBN 표준화 (특수 문자 및 하이픈 제거 후 대문자 X 정렬)
            raw_isbn = item_data.get('isbn', '')
            clean_isbn = re.sub(r'[^0-9X]', '', str(raw_isbn).upper()) if raw_isbn else ''

            # 본문 가공 제거를 위한 클리닝
            final_summary = re.sub('<[^<]+?>', '', item_data.get('description', ''))

            # 🏷️ title_alias 보호 저장: title_alias 컬럼이 실제로 존재하고, 기존 DB의 title과
            # 새로 검색된 title이 (정규화 기준으로) 다르면 원본 title 컬럼은 건드리지 않고
            # 새 제목을 title_alias(표시용 별칭)에 저장한다. 파일명 유래 title을 함부로
            # 덮어쓰지 않기 위함. 같거나(또는 title_alias 컬럼이 없으면) title을 그대로 갱신한다.
            final_title = clean_title
            title_alias_value = ''
            if has_title_alias_column:
                existing = gateway.fetch_one("SELECT title FROM books WHERE id = ?", (book_id,))
                existing_title = get_row_val(existing, 'title') if existing else ''
                if existing_title and clean_title and _normalize_title(existing_title) != _normalize_title(clean_title):
                    final_title = existing_title
                    title_alias_value = clean_title
                    print(f"[UnifiedBook] 6단계(내 서재에 저장): 기존 제목={existing_title!r} 과 새로 검색된 제목={clean_title!r} 이 달라서 "
                          f"-> 기존 제목은 그대로 두고, 새 제목은 title_alias(별칭)에 저장")

            # 동적으로 UPDATE SET 절 구성 (isbn/title_alias는 컬럼이 실제로 있을 때만 포함)
            set_parts = ["title = ?"] + [
                # 검색 결과에 없는 값으로 기존 정보를 지우지 않는다
                f"{col} = COALESCE(NULLIF(?, ''), {col})"
                for col in ("author", "publisher", "summary", "link", "release_date")]
            params = [final_title, item_data.get('author'), item_data.get('publisher'), final_summary,
                      item_data.get('link'), clean_pub_date]

            if has_isbn_column:
                set_parts.append("isbn = COALESCE(NULLIF(?, ''), isbn)")
                params.append(clean_isbn)

            if has_title_alias_column:
                set_parts.append("title_alias = COALESCE(NULLIF(?, ''), title_alias)")
                params.append(title_alias_value)

            set_parts.append("cover_image = COALESCE(NULLIF(?, ''), cover_image)")
            params.append(cover_filename)
            set_parts.append("cover_updated_at = CASE WHEN ? IS NOT NULL AND ? != '' THEN CURRENT_TIMESTAMP ELSE cover_updated_at END")
            params.extend([cover_filename, cover_filename])

            params.append(book_id)
            sql = "UPDATE books SET " + ", ".join(set_parts) + " WHERE id = ?"
            gateway.execute(sql, tuple(params))

            print(f"[UnifiedBook] 6단계(내 서재에 저장): 내 서재 DB 저장 완료 (book_id={book_id}, 제목={final_title!r}, "
                  f"별칭={title_alias_value!r})")
            return True, f"[{item_data.get('source')}] 정보가 성공적으로 적용되었습니다."
        except Exception as e:
            logger.error("[통합 도서 검색] apply() 처리 중 오류 (book_id=%s): %s\n%s", book_id, e, traceback.format_exc())
            print(f"[UnifiedBook] 6단계(내 서재에 저장): 저장 중 오류 발생 (book_id={book_id}): {e}")
            return False, f"적용 오류: {str(e)}"

    #def get_context_menu_items(self, db_type, context):
    #    return [
    #        {
    #            'id': 'unified_search_link',
    #            'label': '통합 검색 결과 열기',
    #            'icon': 'fa-solid fa-magnifying-glass',
    #        }
    #    ]

    #def run_context_menu_action(self, db_type, action_id, context):
    #    if action_id == 'unified_search_link':
    #        query = context.get('book_title')
    #        url = f"https://search.naver.com/search.naver?where=book&query={urllib.parse.quote(query)}"
    #        return {
    #            'success': True, 
    #            'message': '통합 검색 페이지를 엽니다.', 
    #            'open_url': url
    #        }
    #    return {'success': False, 'error': '알 수 없는 액션입니다.'}
