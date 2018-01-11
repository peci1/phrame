#!/usr/bin/env python3

__author__ = 'Martin Pecka'

from datasources.local_filesystem import LocalFilesystemDatasource
from watch.watchlist import WatchList

exclusion_patterns = ["__pycache__", "b"]
with LocalFilesystemDatasource(".", exclusion_patterns=exclusion_patterns, debug=True) as source:
    tree = source.get_folder_tree()

    print('DirectoryNode: ' + tree.name)
    print(tree)

    watch = WatchList(tree, exclusion_rules=source.exclusion_rules)
    for event in source.watch(watch):
        print(event)