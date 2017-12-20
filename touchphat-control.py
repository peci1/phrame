#!/usr/bin/env python3

import os
import signal

import time

from rpc import RpcClient

rpc = None

num_C = 0
num_D = 0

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
        global num_C, num_D
        num_C = 0
        num_D = 0
        os.system("kill $(ps H | grep slideshow | grep -v grep | tr -s ' ' | cut -f2 -d' ')")

    @touchphat.on_release('Enter')
    def handle_touch(event):
        global num_C, num_D
        num_C = 0
        num_D = 0
        os.system("python3 /home/pi/apps/phrame/slideshow.py &")

    @touchphat.on_release('A')
    def handle_touch(event):
        global num_C, num_D
        num_C = 0
        num_D = 0
        try:
            rpc.play()
        except:
            pass

    @touchphat.on_release('B')
    def handle_touch(event):
        global num_C, num_D
        num_C = 0
        num_D = 0
        rpc.pause()

    @touchphat.on_release('C')
    def handle_touch(event):
        global num_C, num_D
        num_C += 1
        num_D = 0

        if num_C >= 3:
            os.system("sudo reboot")

    @touchphat.on_release('D')
    def handle_touch(event):
        global num_C, num_D
        num_C = 0
        num_D += 1

        if num_D >= 3:
            os.system("sudo poweroff")

    with RpcClient() as rpc_client:
        rpc = rpc_client
        signal.pause()
