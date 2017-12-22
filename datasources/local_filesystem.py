import os
import re

from datasources.watchlist import WatchList

__author__ = 'Martin Pecka'

from datasources.filesystem_datasource import FilesystemDatasource

import inotify.adapters
import inotify.constants


class LocalFilesystemDatasource(FilesystemDatasource):

    def __init__(self, dir, hidden_files=False, debug=False):
        super().__init__(hidden_files=hidden_files, debug=debug)

        self._dir = dir

        self._inotify = None

    def _get_dir(self):
        return self._dir

    def _connect(self):
        pass

    def _disconnect(self):
        pass

    def watch(self, watch_list):
        assert isinstance(watch_list, WatchList)
        paths = [node.id.encode() for node in watch_list.get_watched_nodes(recursive=False)]
        self._inotify = inotify.adapters.InotifyTrees(paths, mask=inotify.constants.IN_MODIFY | inotify.constants.IN_CREATE | inotify.constants.IN_DELETE)

        for event in self._inotify.event_gen():
            yield event