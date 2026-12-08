import argparse
from os import environ

from .server import make_server


def main():
    parser = argparse.ArgumentParser(description='启动谱阈放行工作台')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8080)
    parser.add_argument('--database', default=environ.get('SPECTRAGATE_DB', '.state/calibration.sqlite3'))
    settings = parser.parse_args()
    with make_server(settings.host, settings.port, settings.database) as server:
        host, port = server.server_address[:2]
        print(f'谱阈放行 http://{host}:{port}', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
