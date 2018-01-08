import os

from datasources.datasource import DirectoryNode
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
    raise RuntimeError("PyInotify >= 0.2.9 is needed, but %s is installed!" % inotify.__version__)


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
                watch_path_node = self._nodes[watch_path]
                path = os.path.join(watch_path, filename)
                if header.mask & inotify.constants.IN_CREATE:
                    if header.mask & inotify.constants.IN_ISDIR:
                        node = FilesystemDirectoryNode({"path": path, "name": filename})
                        self._nodes[node.id] = node
                        self._inotify._i.add_watch(path)
                    else:
                        node = FilesystemFileNode({"path": path, "name": filename})
                    watch_path_node.add_node(node)
                    yield watch.event.CreatedEvent(node)
                if header.mask & inotify.constants.IN_MODIFY:
                    node = self._nodes[path]
                    yield watch.event.ModifiedEvent(node)
                if header.mask & inotify.constants.IN_DELETE:
                    node = self._nodes[path]
                    if isinstance(node, DirectoryNode):
                        self._inotify._i.remove_watch(node.id)
                        del self._nodes[node.id]
                        node.remove()
                    yield watch.event.DeletedEvent(node)