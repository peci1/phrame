import os
import re

__author__ = 'Martin Pecka'

from datasources.filesystem_datasource import FilesystemDatasource


class FilesystemMappedDatasource(FilesystemDatasource):

    def __init__(self, hidden_files=False, exclusion_patterns=list(), debug=False):
        super().__init__(hidden_files=hidden_files, exclusion_patterns=exclusion_patterns, debug=debug)

        self._mount_dir = None

    def _get_mount_dir_basename(self):
        raise NotImplementedError()

    def _get_mount_dir(self):
        if self._mount_dir is None:
            invalid_chars = r'[^a-zA-Z0-9_-]'
            dirname = re.sub(invalid_chars, "_", self._get_mount_dir_basename())
            self._mount_dir = os.path.join(os.environ.get("HOME", "~"), "mounts", dirname)
        return self._mount_dir

    def _get_dir(self):
        return self._get_mount_dir()

    def _mount(self):
        raise NotImplementedError()

    def _unmount(self):
        raise NotImplementedError()

    def _connect(self):
        return self._mount()

    def _disconnect(self):
        return self._unmount()
