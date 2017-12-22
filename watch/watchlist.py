from datasources.datasource import DirectoryNode

__author__ = 'Martin Pecka'


class WatchList:
    def __init__(self, watched_nodes, excluded_nodes=list()):
        if not isinstance(watched_nodes, list):
            watched_nodes = [watched_nodes]
        for node in watched_nodes + excluded_nodes:
            assert isinstance(node, DirectoryNode)
        self._excluded_nodes = set(excluded_nodes)
        self._watched_nodes = set([node for node in watched_nodes if node not in self._excluded_nodes])

    def get_watched_nodes(self, recursive=False):
        if not recursive:
            for node in self._watched_nodes:
                yield node
        else:
            nodes = list(self._watched_nodes)
            while len(nodes) > 0:
                node = nodes.pop()
                assert isinstance(node, DirectoryNode)
                if node not in self._excluded_nodes:
                    yield node
                    nodes = list(node.children.values()) + nodes
