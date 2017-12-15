import os
import re

__author__ = 'Martin Pecka'

from datasources.datasource import Datasource, DirectoryNode


class FilesystemMappedDatasource(Datasource):

    def __init__(self, debug=False):
        super().__init__(debug=debug)

        self._mount_dir = None
        self._nodes = dict()

    def _get_mount_dir_basename(self):
        raise NotImplementedError()

    def _get_mount_dir(self):
        if self._mount_dir is None:
            invalid_chars = r'[^a-zA-Z0-9_-]'
            dirname = re.sub(invalid_chars, "_", self._get_mount_dir_basename())
            self._mount_dir = os.path.join(os.environ.get("HOME", "~"), "mounts", dirname)
        return self._mount_dir

    def _mount(self):
        raise NotImplementedError()

    def _unmount(self):
        raise NotImplementedError()

    def _connect(self):
        return self._mount()

    def _disconnect(self):
        return self._unmount()

    def get_folder_tree(self):
        self._nodes.clear()
        top = self._get_mount_dir()

        class ObjectView:
            def __init__(self, values):
                self.__dict__ = values

        top_dir_entry = ObjectView({'name': '.', 'path': top})
        top_dir_node = FilesystemMappedDirectoryNode(top_dir_entry)
        self._nodes[top_dir_node.id] = top_dir_node

        to_walk = list(os.scandir(top))
        while len(to_walk) > 0:
            dir_entry = to_walk.pop()
            if not dir_entry.is_dir():
                continue

            try:
                to_walk = to_walk + list(os.scandir(dir_entry.path))
            except FileNotFoundError:
                # probably a dead symlink
                pass

            parent_id = dir_entry.path[0:len(dir_entry.path)-len(dir_entry.name)-len(os.path.sep)]
            self._nodes[dir_entry.path] = FilesystemMappedDirectoryNode(dir_entry, parent_id)

        for node in self._nodes.values():
            if node.parent_id is not None:
                self._nodes[node.parent_id].add_child(node)

        return top_dir_node


class FilesystemMappedDirectoryNode(DirectoryNode):
    def __init__(self, dir_entry, parent_node_id=None):
        super().__init__(dir_entry.path,
                         dir_entry.name,
                         [parent_node_id] if parent_node_id is not None else [])
