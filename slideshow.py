#!/usr/bin/env python3
import os
import sys
import time
import threading

from fim_client import FIM
from rpc import RpcServer
from repeating_timer import RepeatingTimer

__author__ = 'Martin Pecka'


class Slideshow:
    def __init__(self, dirs, delay=5, playing=True):
        self.fim = FIM()
        self.fim.show_statusbar(False)
        for dir in dirs:
            self.add_dir(dir)

        self.delay_steps = [2, 5, 15, 60, 300, 3600]

        self.rpc = RpcServer(self)
        self._advance_timer = RepeatingTimer(1, self._advance, start_paused=True)
        self._advance_timer.start()

        self.playing = playing
        self.sequential_order = False
        self.delay = None
        self.set_delay(delay)

    def __enter__(self):
        self.rpc.__enter__()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        try:
            self.rpc.__exit__(exc_type, exc_val, exc_tb)
        except:
            pass

        try:
            self._advance_timer.shutdown()
        except:
            pass

    def run(self):
        while True:
            try:
                if self.playing and self._advance_timer.is_paused():
                    self.play()
                time.sleep(1)
            except:
                pass

    def _advance(self):
        if self.sequential_order:
            self.fim.next()
        else:
            self.fim.random()

    def add_dir(self, dir):
        self.fim.add_dir(dir, recursive=True)

    def next(self):
        self.fim.next()
        self.pause()

    def prev(self):
        self.fim.prev()
        self.pause()

    def random(self):
        self.fim.random()

    def play(self, delay=None):
        if delay is not None:
            self.set_delay(delay)
        self.playing = True
        self._advance_timer.resume()

    def pause(self):
        self.playing = False
        self._advance_timer.pause()

    def toggleplay(self):
        if self.playing:
            self.pause()
        else:
            self.play()

    def set_sequential(self):
        self.sequential_order = True

    def set_random(self):
        self.sequential_order = False

    def set_delay(self, delay):
        self.delay = delay
        self._advance_timer.set_interval(delay)

    def toggle_sequential_random(self):
        if self.sequential_order:
            self.set_random()
        else:
            self.set_sequential()

    def toggle_delay(self):
        try:
            delay_index = self.delay_steps.index(self.delay)
            self.set_delay(self.delay_steps[(delay_index + 1) % len(self.delay_steps)])
        except ValueError:
            self.set_delay(self.delay_steps[0])
        # TODO UI?

    def toggle_connection_info(self):
        pass  # TODO


if __name__ == '__main__':
    dir = os.path.join(os.environ["HOME"], "photos") if len(sys.argv) <= 1 else sys.argv[1]
    delay = 5 if len(sys.argv) <= 2 else float(sys.argv[2])

    with Slideshow([dir], delay) as slideshow:
        slideshow.run()