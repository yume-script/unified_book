# -*- coding: utf-8 -*-
"""BookOasis 없이 플러그인을 불러오기 위한 최소 대역."""
import importlib.util
import os
import sqlite3
import sys
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Gateway:
    def __init__(self):
        self.con = sqlite3.connect(':memory:')
        self.con.row_factory = sqlite3.Row
        self.con.execute(
            'CREATE TABLE books (id INTEGER, library_id INTEGER, title TEXT, title_alias TEXT, author TEXT,'
            ' isbn TEXT, file_path TEXT, cover_image TEXT, publisher TEXT, link TEXT,'
            ' release_date TEXT, summary TEXT, cover_updated_at TEXT)')
        self.con.execute("INSERT INTO books (id, library_id, title, author, summary, file_path)"
                         " VALUES (1, 7, '책', '옛 저자', '옛 소개', '/a/1권.txt')")

    def fetch_all(self, q, p=()):
        return self.con.execute(q, p).fetchall()

    def fetch_one(self, q, p=()):
        return self.con.execute(q, p).fetchone()

    def execute(self, q, p=()):
        self.con.execute(q, p)

    def book(self):
        return dict(self.fetch_one('SELECT * FROM books WHERE id = 1'))


def load_plugin(covers_dir):
    base = types.ModuleType('plugins.metadata.base')

    class Base:
        cfg, gw = {}, None

        def get_plugin_config(self, db_type, default=None):
            return self.cfg

        def get_db_gateway(self, db_type):
            return self.gw
    base.BaseMetadataProvider = Base
    covers = types.ModuleType('services.cover_storage_service')
    covers.get_covers_dir = lambda: str(covers_dir)
    sys.modules.update({'plugins': types.ModuleType('plugins'),
                        'plugins.metadata': types.ModuleType('plugins.metadata'),
                        'plugins.metadata.base': base,
                        'services': types.ModuleType('services'),
                        'services.cover_storage_service': covers})
    spec = importlib.util.spec_from_file_location(
        'ub_test', os.path.join(ROOT, '__init__.py'), submodule_search_locations=[ROOT])
    package = importlib.util.module_from_spec(spec)
    sys.modules['ub_test'] = package
    spec.loader.exec_module(package)
    provider = package.UnifiedBookMetadataProvider()
    provider.gw = Gateway()
    return provider, sys.modules['ub_test.unified_book'], sys.modules['ub_test.kyobo']


@pytest.fixture
def plugin(tmp_path):
    before = dict(sys.modules)
    yield load_plugin(tmp_path / 'covers')
    for name in set(sys.modules) - set(before):
        del sys.modules[name]
