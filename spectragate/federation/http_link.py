"""工位代理的 HTTP 链路与独立工位服务。

协调端通过 :class:`HttpStationLink` 经回环 HTTP 调用各工位进程；工位进程
由 :func:`make_station_server` 启动，原始光谱只在该进程的本地目录内读取。
"""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from ..codec import decode, encode
from ..errors import InputError, MissingArtifact
from .coordinator import StationUnavailable
from .station import StationNode

MAX_BODY = 8 * 1024 * 1024


class HttpStationLink:
    """协调端侧的工位 HTTP 客户端，接口与 ``InProcessLink`` 对齐。"""

    def __init__(self, base_url, timeout=15):
        self.base_url = base_url.rstrip('/')
        self.timeout = timeout
        self.station_id = None

    def _request(self, method, path, payload=None):
        data = None if payload is None else encode(payload)
        headers = {'Content-Type': 'application/json'} if data is not None else {}
        request = Request(f'{self.base_url}{path}', data=data, headers=headers, method=method)
        try:
            with urlopen(request, timeout=self.timeout) as response:
                body = response.read()
        except HTTPError as error:
            detail = error.read()[:500].decode('utf-8', 'replace')
            raise StationUnavailable(f'工位 {self.base_url} 返回 {error.code}：{detail}') from error
        except (URLError, TimeoutError, OSError) as error:
            raise StationUnavailable(f'无法连接工位 {self.base_url}：{error}') from error
        if not body:
            return {}
        return decode(body)

    def _rpc(self, phase, **payload):
        return self._request('POST', '/station/rpc', {'phase': phase, **payload})

    def info(self):
        info = self._request('GET', '/station/info')
        self.station_id = info.get('station_id')
        return info

    def fetch_manifest(self):
        return self.info()['manifest']

    def train_raw_stats(self, trial_id):
        return self._rpc('train_raw', trial_id=trial_id)

    def train_scale_deviations(self, trial_id, centers):
        return self._rpc('train_scale_dev', trial_id=trial_id, centers=centers)

    def train_class_sums(self, trial_id, scaler):
        return self._rpc('train_sums', trial_id=trial_id, scaler=scaler)

    def train_class_deviations(self, trial_id, scaler, centers):
        return self._rpc('train_dev', trial_id=trial_id, scaler=scaler, centers=centers)

    def calibration_scores(self, trial_id, model):
        return self._rpc('calibration', trial_id=trial_id, model=model)

    def trial_predictions(self, trial_id, model, calibration):
        return self._rpc('trial', trial_id=trial_id, model=model, calibration=calibration)


class StationHandler(BaseHTTPRequestHandler):
    server_version = 'SpectraGateStation/1'

    def setup(self):
        self.request.settimeout(30)
        super().setup()

    def log_message(self, fmt, *args):  # 静默常规访问日志，需要时可由外层接管
        return

    def do_GET(self):
        self.dispatch()

    def do_POST(self):
        self.dispatch()

    def dispatch(self):
        path = self.path.split('?', 1)[0]
        node: StationNode = self.server.station
        try:
            if path == '/station/info' and self.command == 'GET':
                self.send_json(200, node.info())
            elif path == '/station/seals' and self.command == 'GET':
                self.send_json(200, {'seals': node.installed_seals()})
            elif path == '/station/rpc' and self.command == 'POST':
                body = self.read_json()
                self.send_json(200, self.dispatch_rpc(node, body))
            elif path == '/station/install-seal' and self.command == 'POST':
                self.send_json(200, node.install_seal(self.read_json()))
            elif path == '/station/classify-local' and self.command == 'POST':
                body = self.read_json()
                self.send_json(200, node.classify_local(body['seal_id'], body['spectrum']))
            elif path == '/station/classify' and self.command == 'POST':
                from .seal import SealedArtifact
                body = self.read_json()
                self.send_json(200, SealedArtifact(body['seal']).classify(body['spectrum']))
            else:
                raise MissingArtifact('没有对应的工位接口')
        except MissingArtifact as error:
            self.send_json(404, {'error': str(error)})
        except InputError as error:
            self.send_json(400, {'error': str(error)})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True

    @staticmethod
    def dispatch_rpc(node, body):
        phase = body.get('phase')
        trial_id = body.get('trial_id')
        if phase == 'train_raw':
            return node.train_raw_stats(trial_id)
        if phase == 'train_scale_dev':
            return node.train_scale_deviations(trial_id, body['centers'])
        if phase == 'train_sums':
            return node.train_class_sums(trial_id, body['scaler'])
        if phase == 'train_dev':
            return node.train_class_deviations(trial_id, body['scaler'], body['centers'])
        if phase == 'calibration':
            return node.calibration_scores(trial_id, body['model'])
        if phase == 'trial':
            return node.trial_predictions(trial_id, body['model'], body['calibration'])
        raise InputError(f'未知工位阶段：{phase}')

    def read_json(self):
        if self.headers.get_content_type() != 'application/json':
            raise InputError('请求体类型应为 application/json')
        length = self.headers.get('Content-Length', '')
        if len(length) > 8 or not length.isascii() or not length.isdecimal() or not 0 < int(length) <= MAX_BODY:
            raise InputError('请求体长度无效，最大 8 MiB')
        data = self.rfile.read(int(length))
        if len(data) != int(length):
            raise InputError('请求体未完整传输')
        return decode(data)

    def send_json(self, status, value):
        payload = encode(value)
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(payload)


def make_station_server(host, port, station):
    server = ThreadingHTTPServer((host, port), StationHandler)
    server.station = station
    return server


def serve_station(station, host='127.0.0.1', port=8900):
    with make_station_server(host, port, station) as server:
        actual = server.server_address[:2]
        print(f'谱阈工位 {station.station_id} http://{actual[0]}:{actual[1]} '
              f'（本地 {len(station.rows)} 条光谱，原始数据不出工位）', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
