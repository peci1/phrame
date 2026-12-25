#!/usr/bin/env python3

import os
import signal

import time

from rpc.slideshow import SlideshowRpcClient

rpc = None

while True:
    try:
        import touchphat
    except OSError as e:
        print("Touchphat init error: %s" % e)
        time.sleep(10)
        continue
    except BaseException as e:
        print("Touchphat unknown error: %s" % e)
        time.sleep(10)
        continue

    @touchphat.on_release('Back')
    def handle_touch(event):
        try:
            rpc.set_sequential()
            rpc.prev()
        except:
            pass

    @touchphat.on_release('Enter')
    def handle_touch(event):
        try:
            rpc.set_sequential()
            rpc.next()
        except:
            pass

    @touchphat.on_release('A')
    def handle_touch(event):
        try:
            rpc.toggle_play()
        except:
            pass

    @touchphat.on_release('B')
    def handle_touch(event):
        try:
            rpc.toggle_delay()
        except:
            pass

    @touchphat.on_release('C')
    def handle_touch(event):
        try:
            rpc.toggle_sequential_random()
        except:
            pass

    @touchphat.on_release('D')
    def handle_touch(event):
        try:
            rpc.toggle_connection_info()
        except:
            pass

    with SlideshowRpcClient() as rpc_client:
        rpc = rpc_client
        signal.pause()
