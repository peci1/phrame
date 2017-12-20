#!/usr/bin/env python3

__author__ = 'Martin Pecka'

from datasources.gdrive import GoogleDriveDatasource

with GoogleDriveDatasource(debug=True) as client:
    tree = client.get_folder_tree()

    print('DirectoryNode: ' + tree.name)
    print(tree)