import os

from watch.watchlist import WatchList

__author__ = 'Martin Pecka'

from datasources.filesystem_datasource import FilesystemDatasource, FilesystemDirectoryNode, FilesystemFileNode
import watch.event

import inotify
import inotify.constants

from distutils.version import LooseVersion
if LooseVersion(inotify.__version__) > LooseVersion("0.2.8"):
    import inotify.adapters
    trees = inotify.adapters
else:
    import inotify_bugfix.trees
    trees = inotify_bugfix.trees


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
        paths = [node.id for node in watch_list.get_watched_nodes(recursive=False)]
        self._inotify = trees.InotifyTrees(paths, mask=inotify.constants.IN_MODIFY | inotify.constants.IN_CREATE | inotify.constants.IN_DELETE | inotify.constants.IN_ISDIR)

        for event in self._inotify.event_gen():
            if event is not None:
                (header, type_names, watch_path, filename) = event

                path = os.path.join(watch_path, filename)
                if header.mask & inotify.constants.IN_ISDIR:
                    node = FilesystemDirectoryNode({"path": path, "name": filename})
                else:
                    node = FilesystemFileNode({"path": path, "name": filename})

                if header.mask & inotify.constants.IN_CREATE:
                    yield watch.event.CreatedEvent(node)
                if header.mask & inotify.constants.IN_MODIFY:
                    yield watch.event.ModifiedEvent(node)
                if header.mask & inotify.constants.IN_DELETE:
                    yield watch.event.DeletedEvent(node)