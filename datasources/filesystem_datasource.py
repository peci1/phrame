import os

__author__ = 'Martin Pecka'

from datasources.datasource import Datasource, DirectoryNode, FileNode


class FilesystemDatasource(Datasource):

    def __init__(self, hidden_files=False, debug=False):
        super().__init__(debug=debug)

        self._hidden_files = hidden_files

        self._nodes = dict()

    def _get_dir(self):
        raise NotImplementedError()

    def get_folder_tree(self):
        self._nodes.clear()
        top = self._get_dir()

        top_dir_node = FilesystemDirectoryNode({'name': '.', 'path': top})
        self._nodes[top_dir_node.id] = top_dir_node

        to_walk = list(os.scandir(top))
        while len(to_walk) > 0:
            dir_entry = to_walk.pop()
            if not dir_entry.is_dir():
                continue
            if not self._hidden_files and dir_entry.name.startswith("."):
                continue

            try:
                to_walk = to_walk + list(os.scandir(dir_entry.path))
            except FileNotFoundError:
                # probably a dead symlink
                pass
            except PermissionError:
                pass

            parent_id = dir_entry.path[0:len(dir_entry.path)-len(dir_entry.name)-len(os.path.sep)]
            self._nodes[dir_entry.path] = FilesystemDirectoryNode(dir_entry, parent_id)

        for node in self._nodes.values():
            if node.parent_id is not None:
                self._nodes[node.parent_id].add_child(node)

        return top_dir_node


class FilesystemFileNode(FileNode):
    def __init__(self, dir_entry, parent_node_id=None):
        if isinstance(dir_entry, dict):
            path = dir_entry["path"]
            name = dir_entry["name"]
        else:
            path = dir_entry.path
            name = dir_entry.name
        super().__init__(path,
                         name,
                         [parent_node_id] if parent_node_id is not None else [])


class FilesystemDirectoryNode(DirectoryNode):
    def __init__(self, dir_entry, parent_node_id=None):
        if isinstance(dir_entry, dict):
            path = dir_entry["path"]
            name = dir_entry["name"]
        else:
            path = dir_entry.path
            name = dir_entry.name
        super().__init__(path,
                         name,
                         [parent_node_id] if parent_node_id is not None else [])

    def _populate_files(self):
        for entry in os.scandir(self.id):
            if not entry.is_file():
                continue

            self.add_file(FilesystemFileNode(entry, self))

        self._files_populated = True
