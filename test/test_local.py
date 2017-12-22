#!/usr/bin/env python3

__author__ = 'Martin Pecka'

from datasources.local_filesystem import LocalFilesystemDatasource
from watch.watchlist import WatchList

with LocalFilesystemDatasource(".", debug=True) as source:
    tree = source.get_folder_tree()

    print('DirectoryNode: ' + tree.name)
    print(tree)

    watch = WatchList(tree)
    for event in source.watch(watch):
        print(event)