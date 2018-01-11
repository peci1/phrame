import time

from datasources.datasource import DirectoryNode
from datasources.filesystem_mapped_datasource import FilesystemMappedDatasource

__author__ = 'Martin Pecka'

import os


class SambaDatasource(FilesystemMappedDatasource):

    def __init__(self, server, share, username="guest", password="guest", hidden_files=False, exclusion_patterns=list(), debug=False):
        super().__init__(hidden_files=hidden_files, exclusion_patterns=exclusion_patterns, debug=debug)

        self._server = server
        self._share = share
        self._username = username
        self._password = password

        self._connected = False

    def _mount(self):
        os.makedirs(self._get_mount_dir(), exist_ok=True)
        command = "sudo mount -t cifs //%s/%s %s -o username='%s',password='%s'" % (
            self._server,
            self._share,
            self._get_mount_dir(),
            self._username,
            self._password
        )

        retcode = os.system(command)
        self._connected = retcode == 0
        return self._connected

    def _unmount(self):
        retcode = os.system("sudo umount %s" % self._get_mount_dir())
        os.rmdir(self._get_mount_dir())
        self._connected = False
        return retcode == 0

    def _get_mount_dir_basename(self):
        return self._server + "-" + self._share

    def __enter__(self):
        return super().__enter__()

    def __exit__(self, exc_type, exc_val, exc_tb):
        super().__exit__(exc_type, exc_val, exc_tb)

