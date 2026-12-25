__author__ = 'Martin Pecka'

from rpc.rpc import RpcServer, RpcClient
from photo_processing.photo import Photo


RPC_PORT = 5556


class PhotoConverterRpcServer(RpcServer):

    def __init__(self, controlled_object):
        super().__init__(RPC_PORT, controlled_object)


class PhotoConverterRpcClient(RpcClient):

    def __init__(self):
        super().__init__(RPC_PORT)

    def process_photo(self, photo):
        assert isinstance(photo, Photo)
        self.proxy.process_photo(photo)