#!/usr/bin/env python3

__author__ = 'Martin Pecka'

from datasources.local_filesystem import LocalFilesystemDatasource

with LocalFilesystemDatasource("/home/pi", debug=True) as source:
    tree = source.get_folder_tree()

    print('DirectoryNode: ' + tree.name)
    print(tree)