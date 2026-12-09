from http.server import BaseHTTPRequestHandler
from urllib.parse import urlsplit

from .codec import decode, encode
from .errors import CaseConflict, GateBlocked, InputError, MissingArtifact
from .rollout_state import RolloutConflict
from .static_assets import asset

MAX_BODY = 8 * 1024 * 1024


class RequestHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(20)
        super().setup()

    def do_GET(self):
        self.dispatch()

    def do_POST(self):
        self.dispatch()

    def dispatch(self):
        try:
            parsed = urlsplit(self.path)
            path = parsed.path
            if path.startswith('/api/'):
                route = path[5:].split('/')
                app = self.server.workbench
                if self.command == 'GET':
                    value = app.get(route, parsed.query)
                else:
                    value = app.post(route, self.read_json())
                self.send_document(200, value)
            elif self.command == 'GET':
                media, value = asset(path)
                self.send_payload(200, media, value)
            else:
                raise MissingArtifact('没有对应的接口')
        except GateBlocked as err:
            self.send_document(409, {'error': str(err), 'qualification': err.report})
        except (RolloutConflict, CaseConflict) as err:
            self.send_document(409, {'error': str(err)})
        except MissingArtifact as err:
            self.send_document(404, {'error': str(err)})
        except InputError as err:
            self.send_document(400, {'error': str(err)})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception as err:  # keep the workbench connection well-formed on unexpected faults
            try:
                self.send_document(500, {'error': f'服务内部错误：{type(err).__name__}'})
            except Exception:
                self.close_connection = True

    def read_json(self):
        if self.headers.get_content_type() != 'application/json':
            raise InputError('请求体类型应为 application/json')
        length = self.headers.get('Content-Length', '')
        if len(length) > 8 or not length.isascii() or not length.isdecimal() or not 0 < int(length) <= MAX_BODY:
            raise InputError('请求体长度无效，最大 8 MiB')
        body = self.rfile.read(int(length))
        if len(body) != int(length):
            raise InputError('请求体未完整传输')
        return decode(body)

    def send_document(self, status, value):
        self.send_payload(status, 'application/json; charset=utf-8', encode(value))

    def send_payload(self, status, media, payload):
        self.send_response(status)
        self.send_header('Content-Type', media)
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; object-src 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(payload)
