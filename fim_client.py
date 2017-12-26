import os
import time
import socket

import codecs
from util import lat2_console_codec
codecs.register(lat2_console_codec.search_function)

__author__ = 'Martin Pecka'


class FIM:

    def __init__(self, host='127.0.0.1', port=9999, debug=False):
        self._host = host
        self._port = port
        self._command_batch = b""
        self._debug = debug

    def _send_command(self, command, batch=False):
        if not isinstance(command, bytes):
            command = command.encode()

        if not command.endswith(b";"):
            command += b";"

        if batch:
            self._command_batch += command
            return

        print(command)

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as conn:
            connected = False
            while not connected:
                try:
                    conn.connect((self._host, self._port))
                    connected = True
                except socket.error as e:
                    if self._debug:
                        print(e)
                    time.sleep(0.1)
            try:
                conn.send(command)
            except socket.error as e:
                print(e)

    def send_batch(self):
        self._send_command(self._command_batch, batch=False)
        self._command_batch = b""

    def next(self, batch=False):
        self._send_command("next;", batch)
        return self

    def prev(self, batch=False):
        self._send_command("prev;", batch)
        return self

    def first(self, batch=False):
        self._send_command("0;", batch)
        return self

    def last(self, batch=False):
        self._send_command("$;", batch)
        return self

    def random(self, batch=False):
        self._send_command("goto random;", batch)
        return self

    def add_file(self, file, batch=False):
        file = os.path.abspath(file)
        self._send_command("list 'push' '%s';" % file, batch)
        return self

    def remove_file(self, file=None, batch=False):
        if file is not None:
            file = os.path.abspath(file)
            self._send_command("list 'remove' '%s';" % file, batch)
        else:
            self._send_command("list 'remove';", batch)
        return self

    def add_dir(self, dir, recursive=False, batch=False):
        dir = os.path.abspath(dir)
        print(dir)
        cmd = "pushdir" if not recursive else "pushdirr"
        self._send_command("list '%s' '%s';" % (cmd, dir), batch)
        return self

    def show_statusbar(self, show, batch=False):
        command = "_display_status={0};" \
                  "_display_status_bar={0};" \
                  "_display_busy={0};" \
                  "redisplay;".format(int(show))
        self._send_command(command, batch)

    def display_popup_text(self, text):
        self._send_command("_display_status=1;", batch=True)
        escaped_text = text.replace('\'', '"')
        encoded_text = escaped_text.encode('lat2-console')
        self._send_command(b"_display_status_fmt='" + encoded_text + b"';", batch=True)
        self._send_command("_info_fmt_str=' ';", batch=True)
        self._send_command("redisplay;", batch=True)
        self.send_batch()

    def hide_popup_text(self):
        self._send_command("_display_status_fmt='';", batch=True)
        self._send_command("_info_fmt_str='';", batch=True)
        self.show_statusbar(False, batch=True)
        self.send_batch()