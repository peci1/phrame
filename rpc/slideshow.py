__author__ = 'Martin Pecka'

from rpc.rpc import RpcServer, RpcClient


RPC_PORT = 5555


class SlideshowRpcServer(RpcServer):

    def __init__(self, controlled_object):
        super().__init__(RPC_PORT, controlled_object)


class SlideshowRpcClient(RpcClient):

    def __init__(self):
        super().__init__(RPC_PORT)

    def play(self):
        self.proxy.play()

    def pause(self):
        self.proxy.pause()

    def toggle_play(self):
        self.proxy.toggleplay()

    def next(self):
        self.proxy.next()

    def prev(self):
        self.proxy.prev()

    def random(self):
        self.proxy.random()

    def toggle_connection_info(self):
        self.proxy.toggle_connection_info()

    def set_sequential(self):
        self.proxy.set_sequential()

    def set_random(self):
        self.proxy.set_random()

    def toggle_sequential_random(self):
        self.proxy.toggle_sequential_random()

    def toggle_delay(self):
        self.proxy.toggle_delay()