import os

__author__ = 'Martin Pecka'


class Datasource:

    def __init__(self, debug=False):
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


class Node:
    def __init__(self, id, name, parent_ids):
        self._id = id
        self._name = name
        self._parent_ids = parent_ids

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

    def __hash__(self):
        return hash(self.id)

    def __str__(self):
        return self._to_string()

    def _to_string(self, level=0):
        raise NotImplementedError()


class FileNode(Node):

    def _to_string(self, level=0):
        return (' ' * level) + self.name


class DirectoryNode(Node):

    def __init__(self, id, name, parent_ids):
        super().__init__(id, name, parent_ids)

        self.children = dict()

    def add_child(self, child):
        assert isinstance(child, Node)
        self.children[child.id] = child
        child.parent = self

    def _to_string(self, level=0):
        result = (' ' * level) + self.name + os.path.sep
        for child in self.children.values():
            result += "\n" + child._to_string(level + 1)
        return result
