#!/usr/bin/env python3

__author__ = 'Martin Pecka'

import getpass

from datasources.samba import SambaDatasource

password = getpass.getpass()
with SambaDatasource("192.168.137.1", "Fotky", username="Martin Pecka", password=password, debug=True) as source:
    tree = source.get_folder_tree()

    print('DirectoryNode: ' + tree.name)
    print(tree)