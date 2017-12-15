#!/usr/bin/env python3

__author__ = 'Martin Pecka'


from xmlrpc.server import SimpleXMLRPCServer
import xmlrpc.client
import threading


RPC_PORT = 5555


class RpcServer:

    def __init__(self, controlled_object):
        self.server = SimpleXMLRPCServer(("localhost", RPC_PORT), allow_none=True)
        self.server.register_instance(controlled_object)
        self.thread = threading.Thread(target=self.server.serve_forever)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self.server:
            try:
                self.server.shutdown()
            except:
                pass
        if self.server:
            try:
                self.server.server_close()
            except:
                pass
        if self.thread:
            try:
                self.thread.join()
            except RuntimeError:
                pass


class RpcClient:

    def __init__(self):
        self.proxy = xmlrpc.client.ServerProxy("http://localhost:%i/" % RPC_PORT, allow_none=True)

    def __enter__(self):
        self.proxy.__enter__()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self.proxy:
            try:
                self.proxy.__exit__(exc_type, exc_val, exc_tb)
            except:
                pass

    def play(self):
        self.proxy.play()

    def pause(self):
        self.proxy.pause()

    def toggleplay(self):
        self.proxy.toggleplay()

    def next(self):
        self.proxy.next()

    def prev(self):
        self.proxy.prev()

    def random(self):
        self.proxy.random()