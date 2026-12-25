#!/usr/bin/env python3
import os
import sys
import time
import threading
import tempfile

import signal

from fim_client import FIM
from rpc.slideshow import SlideshowRpcServer
from repeating_timer import RepeatingTimer
import connection_info
from config import Config

__author__ = 'Martin Pecka'


class Slideshow:
    def __init__(self, dirs, delay=None, playing=True):
        self.popup_shown = False
        self._should_exit = False
        self._popup_text_hide_timer = None

        self._config = Config()

        self.fim = FIM()
        self.fim.show_statusbar(False)
        for dir in dirs:
            self.add_dir(dir)

        self.delay_steps = [2, 5, 15, 60, 300, 3600]

        self.rpc = SlideshowRpcServer(self)
        self._advance_timer = RepeatingTimer(1, self._advance, start_paused=True)
        self._advance_timer.start()

        self.playing = playing
        self.sequential_order = self._config.config['sequential']
        self.delay = None
        self.set_delay(delay if delay is not None else self._config.config['delay'])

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

    def exit(self):
        self._should_exit = True

    def run(self):
        while not self._should_exit:
            try:
                if self.playing and self._advance_timer.is_paused():
                    self.play()
                time.sleep(1)
            except:
                pass

    def _advance(self):
        if self.popup_shown:
            return

        if self.sequential_order:
            self.fim.next()
        else:
            self.fim.random()

    def add_dir(self, dir):
        self.fim.add_dir(dir, recursive=True)

    def next(self):
        if self.popup_shown:
            return

        self.fim.next()
        self.pause()

    def prev(self):
        if self.popup_shown:
            return

        self.fim.prev()
        self.pause()

    def random(self):
        if self.popup_shown:
            return

        self.fim.random()

    def play(self, delay=None):
        if self.popup_shown:
            return

        self._advance()

        if delay is not None:
            self.set_delay(delay)
        self.playing = True
        self._advance_timer.resume()

        self.show_popup_text("Přehrávání", timeout=3)

    def pause(self):
        if self.popup_shown:
            return

        self.playing = False
        self._advance_timer.pause()

        self.show_popup_text("Pauza", timeout=3)

    def toggleplay(self):
        if self.playing:
            self.pause()
        else:
            self.play()

    def set_sequential(self):
        self.sequential_order = True
        self.show_popup_text("Přehrávání v pořadí", timeout=10)
        self._config.config['sequential'] = True
        self._config.save()

    def set_random(self):
        self.sequential_order = False
        self.show_popup_text("Náhodné přehrávání", timeout=10)
        self._config.config['sequential'] = False
        self._config.save()

    def set_delay(self, delay):
        self.delay = delay
        self._advance_timer.set_interval(delay)
        if delay < 60:
            formatted_delay = "%i s" % int(delay)
        elif delay < 3600:
            formatted_delay = "%i min" % int(delay / 60)
        else:
            formatted_delay = "%i hod" % int(delay / 3600)
        self.show_popup_text("Interval: %s" % formatted_delay, timeout=10)
        self._config.config['delay'] = delay
        self._config.save()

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

    def toggle_connection_info(self):
        # TODO handle case when not connected to wifi
        if self.popup_shown:
            self.hide_popup_text()
            self.hide_popup()
        else:
            file = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
            connection_info.get_local_ip_qrcode(file.name)
            file.close()

            self.show_popup(file.name)
            self.show_popup_text("Adresa rámečku: http://" + connection_info.get_local_ip())

    def show_popup(self, file):
        if self.popup_shown:
            print("Popup already shown!")

        self.popup_shown = True
        self.fim.add_file(file)
        self.fim.last()

    def hide_popup(self):
        self.fim.remove_file()
        self.popup_shown = False
        self._advance()

    def show_popup_text(self, text, timeout=None):
        self.fim.display_popup_text(text)
        if timeout is not None:
            if self._popup_text_hide_timer is not None:
                self._popup_text_hide_timer.cancel()
                self._popup_text_hide_timer = None
            self._popup_text_hide_timer = threading.Timer(timeout, self.hide_popup_text)
            self._popup_text_hide_timer.start()

    def hide_popup_text(self):
        self.fim.hide_popup_text()
        if self._popup_text_hide_timer is not None:
            self._popup_text_hide_timer.cancel()
            self._popup_text_hide_timer = None


if __name__ == '__main__':
    dir = os.path.join(os.environ["HOME"], "photos") if len(sys.argv) <= 1 else sys.argv[1]
    delay = None if len(sys.argv) <= 2 else float(sys.argv[2])

    with Slideshow([dir], delay) as slideshow:
        signal.signal(signal.SIGINT, lambda s, f: slideshow.exit())
        slideshow.run()