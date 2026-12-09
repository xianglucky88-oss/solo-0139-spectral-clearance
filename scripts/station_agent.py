#!/usr/bin/env python3
"""启动一个谱阈工位代理：原始光谱留在 ``--data-dir`` 本地。

示例：

    python3 -B scripts/station_agent.py --data-dir /path/to/station-alpha --port 8901

工位目录含 ``station.json``（可选）与一个或多个 ``*.json`` 光谱分片，
格式见 spectragate/federation/manifest.py。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from spectragate.federation.cli import main  # noqa: E402

if __name__ == '__main__':
    raise SystemExit(main(['serve', *sys.argv[1:]]))
