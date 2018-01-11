import os

__author__ = 'Martin Pecka'


class Datasource:

    def __init__(self, exclusion_rules, debug=False):
        self._exclusion_rules = exclusion_rules
        self._debug = debug

    def __enter__(self):
        self._connect()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        try:
            self._disconnect()
        except:
            pass

    def get_folder_tree(self):
        raise NotImplementedError()

    def _connect(self):
        raise NotImplementedError()

    def _disconnect(self):
        raise NotImplementedError()

    def watch(self, watch_list):
        raise NotImplementedError()

    @property
    def exclusion_rules(self):
        return self._exclusion_rules


class Node:
    def __init__(self, id, name, parent_ids, datasource):
        self._id = id
        self._name = name
        self._parent_ids = parent_ids
        self._datasource = datasource

        self.parent = None

    @property
    def id(self):
        return self._id

    @property
    def name(self):
        return self._name

    @property
    def parent_id(self):
        return self._parent_ids[0] if self._parent_ids is not None and len(self._parent_ids) > 0 else None

    def remove(self):
        if self.parent is not None:
            self.parent = None
            self._parent_ids = []

    def __hash__(self):
        return hash(self.id)

    def __str__(self):
        return self._to_string()

    def _to_string(self, level=0):
        raise NotImplementedError()


class FileNode(Node):

    def _to_string(self, level=0):
        return (' ' * level) + self.name

    def remove(self):
        if self.parent is not None:
            del self.parent.files[self.id]
        super().remove()


class DirectoryNode(Node):

    def __init__(self, id, name, parent_ids, datasource):
        super().__init__(id, name, parent_ids, datasource)

        self.children = dict()
        self.files = dict()

        self._files_populated = False
        self.get_files()

    def add_child(self, child):
        assert isinstance(child, DirectoryNode)
        self.children[child.id] = child
        child.parent = self

    def add_file(self, file):
        assert isinstance(file, FileNode)
        self.files[file.id] = file
        file.parent = self

    def add_node(self, node):
        if isinstance(node, DirectoryNode):
            self.add_child(node)
        else:
            self.add_file(node)

    def remove(self):
        if self.parent is not None:
            del self.parent.children[self.id]
        super().remove()

    def _to_string(self, level=0):
        result = (' ' * level) + self.name + os.path.sep
        for child in self.children.values():
            result += "\n" + child._to_string(level + 1)
        return result

    def get_files(self):
        if not self._files_populated:
            self._populate_files()
        return self.files

    def _populate_files(self):
        raise NotImplementedError()


class ExclusionRules:

    def is_excluded(self, node_id):
        raise NotImplementedError()
