from http.server import ThreadingHTTPServer

from .api import Workbench
from .store import ArtifactStore
from .transport import RequestHandler


def make_server(host, port, database):
    storage = ArtifactStore(database)
    server = ThreadingHTTPServer((host, port), RequestHandler)
    server.workbench = Workbench(storage)
    return server
