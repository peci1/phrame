import os
import re

__author__ = 'Martin Pecka'

from datasources.filesystem_datasource import FilesystemDatasource


class LocalFilesystemDatasource(FilesystemDatasource):

    def __init__(self, dir, debug=False):
        super().__init__(debug=debug)

        self._dir = dir

    def _get_dir(self):
        return self._dir

    def _connect(self):
        pass

    def _disconnect(self):
        pass
