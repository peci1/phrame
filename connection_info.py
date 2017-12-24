#!/usr/bin/env python
import socket

__author__ = 'Martin Pecka'


import qrcode


def get_local_ip():
    # https://stackoverflow.com/a/1267524/1076564
    return [l for l in ([ip for ip in socket.gethostbyname_ex(socket.gethostname())[2] if not ip.startswith("127.")][:1],
                       [[(s.connect(('8.8.8.8', 53)), s.getsockname()[0], s.close()) for s in
                         [socket.socket(socket.AF_INET, socket.SOCK_DGRAM)]][0][1]]) if l][0][0]


def get_local_ip_qrcode(filename_to_save=None):
    img = qrcode.make("http://" + get_local_ip())
    if filename_to_save is None:
        return img
    else:
        img.save(filename_to_save)


if __name__ == '__main__':
    img = get_local_ip_qrcode("/tmp/qr.png")