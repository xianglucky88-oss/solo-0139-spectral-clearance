from pathlib import Path

from .errors import MissingArtifact

WEB_ROOT = Path(__file__).with_name('web')
MEDIA = {'.html': 'text/html', '.css': 'text/css', '.js': 'text/javascript'}


def asset(path):
    name = 'index.html' if path == '/' else path.removeprefix('/')
    file = WEB_ROOT / name
    if '/' in name or not file.is_file() or file.suffix not in MEDIA:
        raise MissingArtifact('找不到页面资源')
    return MEDIA[file.suffix] + '; charset=utf-8', file.read_bytes()
