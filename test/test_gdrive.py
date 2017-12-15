#!/usr/bin/env python3

__author__ = 'Martin Pecka'

from datasources.gdrive import GoogleDriveDatasource

client = GoogleDriveDatasource(debug=True)

client.connect()
tree = client.get_folder_tree()

print('DirectoryNode: ' + tree.name)
print(tree)