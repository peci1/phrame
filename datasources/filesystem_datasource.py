import fnmatch
import os

__author__ = 'Martin Pecka'

from datasources.datasource import Datasource, DirectoryNode, FileNode, ExclusionRules


class FilesystemDatasource(Datasource):

    def __init__(self, hidden_files=False, exclusion_patterns=list(), debug=False):
        super().__init__(exclusion_rules=FilesystemExclusionRules(exclusion_patterns, hidden_files=hidden_files),
                         debug=debug)

        self._nodes = dict()

    def _get_dir(self):
        raise NotImplementedError()

    def _subdirs(self, dir):
        subdirs = [d for d in os.scandir(dir) if d.is_dir()]
        to_exclude = []
        for subdir in subdirs:
            if self._exclusion_rules.is_excluded(subdir.name):
                to_exclude.append(subdir)
        return [d for d in subdirs if d not in to_exclude]

    def get_folder_tree(self):
        self._nodes.clear()
        top = self._get_dir()

        top_dir_node = FilesystemDirectoryNode({'name': '.', 'path': top}, self)
        self._nodes[top_dir_node.id] = top_dir_node

        to_walk = self._subdirs(top)
        while len(to_walk) > 0:
            dir_entry = to_walk.pop()
            try:
                to_walk = to_walk + self._subdirs(dir_entry.path)
            except FileNotFoundError:
                # probably a dead symlink
                pass
            except PermissionError:
                pass

            parent_id = dir_entry.path[0:len(dir_entry.path)-len(dir_entry.name)-len(os.path.sep)]
            self._nodes[dir_entry.path] = FilesystemDirectoryNode(dir_entry, self, parent_id)

        for node in self._nodes.values():
            if node.parent_id is not None:
                self._nodes[node.parent_id].add_child(node)

        return top_dir_node

    def find_parent_node(self, path):
        id = os.path.dirname(path)
        if id in self._nodes:
            return self._nodes[id]
        else:
            return None


class FilesystemFileNode(FileNode):
    def __init__(self, dir_entry, datasource, parent_node_id=None):
        if isinstance(dir_entry, dict):
            path = dir_entry["path"]
            name = dir_entry["name"]
        else:
            path = dir_entry.path
            name = dir_entry.name
        super().__init__(path,
                         name,
                         [parent_node_id] if parent_node_id is not None else [],
                         datasource)


class FilesystemDirectoryNode(DirectoryNode):
    def __init__(self, dir_entry, datasource, parent_node_id=None):
        if isinstance(dir_entry, dict):
            path = dir_entry["path"]
            name = dir_entry["name"]
        else:
            path = dir_entry.path
            name = dir_entry.name
        super().__init__(path,
                         name,
                         [parent_node_id] if parent_node_id is not None else [],
                         datasource)

    def _populate_files(self):
        try:
            for entry in os.scandir(self.id):
                if not entry.is_file():
                    continue

                if not self._datasource.exclusion_rules.is_excluded(entry.path):
                    self.add_file(FilesystemFileNode(entry, self._datasource, self))
        except FileNotFoundError:
            pass  # This node is a broken symlink to a directory, so scandir fails on it.

        self._files_populated = True


class FilesystemExclusionRules(ExclusionRules):
    def __init__(self, exclusion_patterns=list(), hidden_files=False):
        super().__init__()
        self._exclusion_patterns = list(exclusion_patterns)
        if not hidden_files:
            self._exclusion_patterns.append(".?*")

    def is_excluded(self, node_id):
        parts = node_id.split(os.path.sep)
        for pattern in self._exclusion_patterns:
            if len(fnmatch.filter(parts, pattern)) > 0:
                return True
        return False
