from datasources.datasource import DirectoryNode, ExclusionRules

__author__ = 'Martin Pecka'


class WatchList:
    def __init__(self, watched_nodes, exclusion_rules):
        if not isinstance(watched_nodes, list):
            watched_nodes = [watched_nodes]
        for node in watched_nodes:
            assert isinstance(node, DirectoryNode)
        assert isinstance(exclusion_rules, ExclusionRules)
        self._exclusion_rules = exclusion_rules
        self._watched_nodes = set([node for node in watched_nodes if not self._exclusion_rules.is_excluded(node.id)])

    def get_watched_nodes(self, recursive=False):
        if not recursive:
            for node in self._watched_nodes:
                yield node
        else:
            nodes = list(self._watched_nodes)
            while len(nodes) > 0:
                node = nodes.pop()
                assert isinstance(node, DirectoryNode)
                if not self._exclusion_rules.is_excluded(node.id):
                    yield node
                    nodes = list(node.children.values()) + nodes
