import sys
from pathlib import Path

import httpx
import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize('server_static_files', ['asgi', 'rsgi', 'wsgi'], indirect=True)
@pytest.mark.parametrize('runtime_mode', ['mt', 'st'])
@pytest.mark.parametrize('file_name', ['media.png', 'こんにちは.png'])
async def test_static_files(server_static_files, runtime_mode, file_name):
    async with server_static_files(runtime_mode, ws=False) as port:
        res = httpx.get(f'http://localhost:{port}/static/{file_name}')

    assert res.status_code == 200
    assert res.headers.get('content-type') == 'image/png'
    assert res.headers.get('cache-control')


@pytest.mark.asyncio
@pytest.mark.parametrize('server_static_files', ['asgi', 'rsgi', 'wsgi'], indirect=True)
@pytest.mark.parametrize('runtime_mode', ['mt', 'st'])
async def test_static_files_notfound(server_static_files, runtime_mode):
    async with server_static_files(runtime_mode, ws=False) as port:
        res = httpx.get(f'http://localhost:{port}/static/missing.png')

    assert res.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize('server_static_files', ['asgi', 'rsgi', 'wsgi'], indirect=True)
@pytest.mark.parametrize('runtime_mode', ['mt', 'st'])
async def test_static_files_dir_no_rewrite(server_static_files, runtime_mode):
    async with server_static_files(runtime_mode, ws=False) as port:
        res = httpx.get(f'http://localhost:{port}/static/empty')

    assert res.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize('server_static_files', ['asgi', 'rsgi', 'wsgi'], indirect=True)
@pytest.mark.parametrize('runtime_mode', ['mt', 'st'])
async def test_static_files_outsidemount(monkeypatch, server_static_files, runtime_mode):
    monkeypatch.setattr(httpx._urlparse, 'normalize_path', lambda v: v)

    async with server_static_files(runtime_mode, ws=False) as port:
        res = httpx.get(f'http://localhost:{port}/static/../conftest.py')

    assert res.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize('server_static_files', ['asgi', 'rsgi', 'wsgi'], indirect=True)
@pytest.mark.parametrize('runtime_mode', ['mt', 'st'])
async def test_static_files_approute(server_static_files, runtime_mode):
    async with server_static_files(runtime_mode, ws=False) as port:
        res = httpx.get(f'http://localhost:{port}/info')

    assert res.status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize('server_static_files', ['asgi', 'rsgi', 'wsgi'], indirect=True)
@pytest.mark.parametrize('runtime_mode', ['mt', 'st'])
async def test_static_files_rewrite_index(server_static_files, runtime_mode):
    async with server_static_files(runtime_mode, ws=False, static_rewrite=True) as port:
        res = httpx.get(f'http://localhost:{port}/static/file_rewrite')

    assert res.status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize('server_static_files', ['asgi', 'rsgi', 'wsgi'], indirect=True)
@pytest.mark.parametrize('runtime_mode', ['mt', 'st'])
async def test_static_files_rewrite_notfound(server_static_files, runtime_mode):
    async with server_static_files(runtime_mode, ws=False, static_rewrite=True) as port:
        res = httpx.get(f'http://localhost:{port}/static/empty')

    assert res.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize('server_static_files', ['asgi', 'rsgi', 'wsgi'], indirect=True)
@pytest.mark.parametrize('runtime_mode', ['mt', 'st'])
async def test_static_files_multi(server_static_files, runtime_mode):
    async with server_static_files(
        runtime_mode, ws=False, static_mount=[('/static', 'static'), ('/other', 'tls')]
    ) as port:
        res1 = httpx.get(f'http://localhost:{port}/static/media.png')
        res2 = httpx.get(f'http://localhost:{port}/other/cert.pem')

    assert res1.status_code == 200
    assert res2.status_code == 200
    assert res1.headers.get('content-type') == 'image/png'
    assert res2.headers.get('content-type') == 'application/x-x509-ca-cert'


FIXTURES_STATIC = Path.cwd() / 'tests' / 'fixtures' / 'static'


def _get_raw(port, path, accept_encoding):
    with httpx.stream('GET', f'http://localhost:{port}{path}', headers={'accept-encoding': accept_encoding}) as res:
        return res, b''.join(res.iter_raw())


@pytest.mark.asyncio
@pytest.mark.parametrize('server_static_files', ['asgi', 'rsgi', 'wsgi'], indirect=True)
@pytest.mark.parametrize('runtime_mode', ['mt', 'st'])
async def test_static_files_precompressed(server_static_files, runtime_mode):
    async with server_static_files(runtime_mode, ws=False, static_precompressed=['br', 'gzip']) as port:
        res, body = _get_raw(port, '/static/media.png', 'br')

    assert res.status_code == 200
    assert res.headers.get('content-type') == 'image/png'
    assert res.headers.get('content-encoding') == 'br'
    assert res.headers.get('vary') == 'accept-encoding'
    assert body == (FIXTURES_STATIC / 'media.png.br').read_bytes()


@pytest.mark.asyncio
@pytest.mark.parametrize('server_static_files', ['rsgi'], indirect=True)
@pytest.mark.parametrize(
    'accept_encoding,expected',
    [
        ('br', 'br'),
        ('gzip', 'gzip'),
        ('x-gzip', 'gzip'),
        ('zstd', 'zstd'),
        ('GZIP', 'gzip'),
        # same q-value: server preference wins
        ('gzip, deflate, br, zstd', 'zstd'),
        ('gzip, br', 'br'),
        # q-values
        ('gzip;q=1.0, br;q=0.5', 'gzip'),
        ('gzip;q=0.9, br;q=0.8, zstd;q=1.0', 'zstd'),
        ('gzip;q=0, br', 'br'),
        ('zstd;q=0, br;q=0, gzip', 'gzip'),
        # wildcard
        ('*', 'zstd'),
        ('*, zstd;q=0', 'br'),
        ('br;q=0.5, *;q=0.1', 'br'),
        ('*;q=0', None),
        # no acceptable encoding
        ('', None),
        ('deflate', None),
        ('identity', None),
        # malformed
        (',,,gzip,,,', 'gzip'),
        ('gzip;q=2.0', None),
        ('gzip;q=invalid', None),
    ],
)
async def test_static_files_precompressed_negotiation(server_static_files, accept_encoding, expected):
    async with server_static_files('mt', ws=False, static_precompressed=['zstd', 'br', 'gzip']) as port:
        res, body = _get_raw(port, '/static/media.png', accept_encoding)

    assert res.status_code == 200
    assert res.headers.get('content-type') == 'image/png'
    assert res.headers.get('content-encoding') == expected
    assert res.headers.get('vary') == 'accept-encoding'
    ext = {None: '', 'zstd': '.zst', 'br': '.br', 'gzip': '.gz'}[expected]
    assert body == (FIXTURES_STATIC / f'media.png{ext}').read_bytes()


@pytest.mark.asyncio
@pytest.mark.parametrize('server_static_files', ['rsgi'], indirect=True)
@pytest.mark.parametrize('accept_encoding,expected', [('br, gzip', 'gzip'), ('br', None)])
async def test_static_files_precompressed_enabled_only(server_static_files, accept_encoding, expected):
    async with server_static_files('mt', ws=False, static_precompressed=['gzip']) as port:
        res, _ = _get_raw(port, '/static/media.png', accept_encoding)

    assert res.status_code == 200
    assert res.headers.get('content-encoding') == expected


@pytest.mark.asyncio
@pytest.mark.parametrize('server_static_files', ['rsgi'], indirect=True)
async def test_static_files_precompressed_missing(server_static_files):
    async with server_static_files('mt', ws=False, static_precompressed=['br', 'gzip']) as port:
        res, body = _get_raw(port, '/static/こんにちは.png', 'br, gzip')

    assert res.status_code == 200
    assert res.headers.get('content-type') == 'image/png'
    assert res.headers.get('content-encoding') is None
    assert res.headers.get('vary') == 'accept-encoding'
    assert body == (FIXTURES_STATIC / 'こんにちは.png').read_bytes()


@pytest.mark.asyncio
@pytest.mark.parametrize('server_static_files', ['rsgi'], indirect=True)
async def test_static_files_precompressed_disabled(server_static_files):
    async with server_static_files('mt', ws=False) as port:
        res, body = _get_raw(port, '/static/media.png', 'br, gzip')

    assert res.status_code == 200
    assert res.headers.get('content-encoding') is None
    assert res.headers.get('vary') is None
    assert body == (FIXTURES_STATIC / 'media.png').read_bytes()


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == 'win32', reason='symlinks require privileges on Windows')
@pytest.mark.parametrize('server_static_files', ['rsgi'], indirect=True)
async def test_static_files_precompressed_outsidemount(server_static_files, tmp_path):
    mount = tmp_path / 'mount'
    mount.mkdir()
    (mount / 'app.js').write_bytes(b'console.log(1);')
    (tmp_path / 'secret').write_bytes(b'secret')
    (mount / 'app.js.br').symlink_to(tmp_path / 'secret')

    async with server_static_files(
        'mt', ws=False, static_mount=[('/static', mount)], static_precompressed=['br']
    ) as port:
        res, body = _get_raw(port, '/static/app.js', 'br')

    assert res.status_code == 200
    assert res.headers.get('content-encoding') is None
    assert body == b'console.log(1);'


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == 'win32', reason='symlinks require privileges on Windows')
@pytest.mark.parametrize('server_static_files', ['rsgi'], indirect=True)
async def test_static_files_precompressed_symlink_content_type(server_static_files, tmp_path):
    (tmp_path / 'blobs').mkdir()
    (tmp_path / 'blobs' / '3f2a').write_bytes(b'compressed')
    (tmp_path / 'app.js').write_bytes(b'console.log(1);')
    (tmp_path / 'app.js.br').symlink_to(tmp_path / 'blobs' / '3f2a')

    async with server_static_files(
        'mt', ws=False, static_mount=[('/static', tmp_path)], static_precompressed=['br']
    ) as port:
        res, body = _get_raw(port, '/static/app.js', 'br')

    assert res.status_code == 200
    assert res.headers.get('content-encoding') == 'br'
    assert res.headers.get('content-type') == 'text/javascript'
    assert body == b'compressed'


@pytest.mark.asyncio
@pytest.mark.parametrize('server_static_files', ['rsgi'], indirect=True)
@pytest.mark.parametrize('accept_encoding', ['br', ''])
async def test_static_files_precompressed_rewrite_missing_original(server_static_files, tmp_path, accept_encoding):
    (tmp_path / 'docs').mkdir()
    (tmp_path / 'docs' / 'index.txt.br').write_bytes(b'compressed')

    async with server_static_files(
        'mt', ws=False, static_mount=[('/static', tmp_path)], static_rewrite=True, static_precompressed=['br']
    ) as port:
        res, _ = _get_raw(port, '/static/docs', accept_encoding)

    assert res.status_code == 404
