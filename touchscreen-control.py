#!/usr/bin/env python3
import time

__author__ = 'Martin Pecka'


from evdev import InputDevice, ecodes
from rpc.slideshow import SlideshowRpcClient

INPUT_DEVICE = '/dev/input/event0'

last_pos = [-1, -1]


rpc = None


def on_move(pos):
    # print("Move to %i, %i" % pos)
    pass


def on_tap_start(pos):
    print("Tap start   at %i, %i" % pos)
    try:
        if pos[0] < 200:
            rpc.prev()
        elif pos[0] > 800:
            rpc.next()
        elif 400 < pos[0] < 600:
            rpc.toggle_play()
    except:
        pass


def on_tap_release(pos):
    print("Tap release at %i, %i" % pos)


print("Starting event loop")
while True:
    try:
        dev = InputDevice(INPUT_DEVICE)
    except FileNotFoundError as e:
        print("Touchscreen init error: %s" % e)
        time.sleep(10)
        continue
    except BaseException as e:
        print("Touchscreen unknown error: %s" % e)
        time.sleep(10)
        continue

    with SlideshowRpcClient() as rpc_client:
        rpc = rpc_client
        for event in dev.read_loop():
            if event.type == ecodes.EV_ABS:
                if event.code in (ecodes.ABS_X, ecodes.ABS_MT_POSITION_X):
                    last_pos[0] = event.value
                elif event.code in (ecodes.ABS_Y, ecodes.ABS_MT_POSITION_Y):
                    last_pos[1] = event.value
                on_move(tuple(last_pos))
            elif event.type == ecodes.EV_KEY and event.code == ecodes.BTN_TOUCH:
                if event.value == 1:
                    on_tap_start(tuple(last_pos))
                else:
                    on_tap_release(tuple(last_pos))
