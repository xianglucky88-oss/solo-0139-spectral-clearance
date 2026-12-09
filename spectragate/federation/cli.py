"""``python -m spectragate.federation`` 命令行。

子命令：

* ``serve``     启动工位代理 HTTP 服务（原始光谱留在 ``--data-dir``）；
* ``classify``  不访问网络，用本地封存件判定一条新采光谱；
* ``info``      打印工位清单摘要。
"""
import argparse
import json
import sys
from pathlib import Path

from ..errors import InputError
from .http_link import make_station_server
from .seal import SealedArtifact
from .station import StationNode


def _print_json(value):
    print(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False))


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m spectragate.federation',
                                     description='谱阈多工位试验：工位代理与离线封存判定')
    sub = parser.add_subparsers(dest='command', required=True)

    serve = sub.add_parser('serve', help='启动工位代理服务')
    serve.add_argument('--data-dir', required=True, help='工位本地分片目录（含 *.json 分片）')
    serve.add_argument('--host', default='127.0.0.1')
    serve.add_argument('--port', type=int, default=8900)

    classify = sub.add_parser('classify', help='用封存件离线判定本地新光谱')
    classify.add_argument('--seal', required=True, help='封存件 JSON 路径')
    classify.add_argument('--spectrum', required=True, help='新光谱 JSON 路径')
    classify.add_argument('--output', help='把判定结果写入该文件')

    info = sub.add_parser('info', help='打印工位清单')
    info.add_argument('--data-dir', required=True)

    args = parser.parse_args(argv)
    try:
        if args.command == 'serve':
            node = StationNode.from_directory(args.data_dir)
            server = make_station_server(args.host, args.port, node)
            host, port = server.server_address[:2]
            print(f'谱阈工位 {node.station_id} http://{host}:{port} '
                  f'（本地 {len(node.rows)} 条光谱，原始数据不出工位）', flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                server.shutdown()
            return 0
        if args.command == 'info':
            node = StationNode.from_directory(args.data_dir)
            from .manifest import manifest_counts
            info_data = node.info()
            _print_json({'station_id': node.station_id, 'name': node.name, 'bands': node.bands,
                         'counts': manifest_counts(info_data['manifest'])})
            return 0
        if args.command == 'classify':
            artifact = SealedArtifact.load(args.seal)
            result = artifact.classify_file(args.spectrum)
            text = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
            if args.output:
                Path(args.output).write_text(text + '\n', encoding='utf-8')
            print(text)
            return 0
    except (InputError, FileNotFoundError, ValueError, KeyError) as error:
        print(f'错误：{error}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
