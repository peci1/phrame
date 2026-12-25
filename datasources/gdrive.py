#!/usr/bin/env python3
from datasources.datasource import Datasource, DirectoryNode, ExclusionRules

__author__ = 'Martin Pecka'

import httplib2
import os

from apiclient import discovery
from oauth2client import client
from oauth2client import tools
from oauth2client.file import Storage

try:
    import argparse
    flags = argparse.ArgumentParser(parents=[tools.argparser]).parse_args()
except ImportError:
    flags = None

# If modifying these scopes, delete your previously saved credentials
# at ~/.credentials/drive-python-quickstart.json
SCOPES = 'https://www.googleapis.com/auth/drive.metadata.readonly'
CLIENT_SECRET_FILE = 'client_secret.json'
APPLICATION_NAME = 'Drive API Python Quickstart'
MAX_RESULT_PAGES = 10000


class GoogleDriveExclusionRules(ExclusionRules):
    def is_excluded(self, node_id):
        return False  # TODO implement


class GoogleDriveDatasource(Datasource):

    def __init__(self, exclusion_rules=GoogleDriveExclusionRules(), debug=False):
        super().__init__(exclusion_rules=exclusion_rules, debug=debug)

        self._credentials = None
        self._service = None

    def _connect(self):
        credentials = self._get_credentials()
        http = credentials.authorize(httplib2.Http())
        self._service = discovery.build('drive', 'v3', http=http)

    def _disconnect(self):
        pass

    def get_folder_tree(self):
        page_token = None

        root = self._get_file_root()

        nodes = dict()
        nodes[root.id] = root

        for i in range(MAX_RESULT_PAGES):
            results = self._service.files().list(
                pageSize=1000, pageToken=page_token, spaces="drive", orderBy="folder,name",
                fields="nextPageToken, files(id, name, parents)",
                q="mimeType='application/vnd.google-apps.folder' and '1f90D2ElbpUiROrHPA9j-tH3o40S-ib6h' in parents").execute()
            items = results.get('files', [])
            page_token = results.get('nextPageToken', None)

            if self._debug:
                print("Request with %i items" % len(items))

            for item in items:
                nodes[item['id']] = GoogleDirectoryNode(item, self)

            if page_token is None:
                break

        for node in nodes.values():
            if node.parent_id in nodes.keys():
                nodes[node.parent_id].add_child(node)
            else:
                # print('Parent %s not known for %s' % (node.parent_id, node.name))
                pass

        return nodes[root.id]

    def _get_file_root(self):
        root = self._service.files().get(fileId='root', fields='id,name').execute()
        return GoogleDirectoryNode({'id': root['id'], 'name': root['name']}, self)

    def _get_credentials(self):
        """Gets valid user credentials from storage.

        If nothing has been stored, or if the stored credentials are invalid,
        the OAuth2 flow is completed to obtain the new credentials.

        Returns:
            Credentials, the obtained credential.
        """
        home_dir = os.path.expanduser('~')
        credential_dir = os.path.join(home_dir, '.credentials')
        if not os.path.exists(credential_dir):
            os.makedirs(credential_dir)
        credential_path = os.path.join(credential_dir,
                                       'drive-python-quickstart.json')

        store = Storage(credential_path)
        credentials = store.get()
        if not credentials or credentials.invalid:
            flow = client.flow_from_clientsecrets(CLIENT_SECRET_FILE, SCOPES)
            flow.user_agent = APPLICATION_NAME
            if flags:
                credentials = tools.run_flow(flow, store, flags)
            print('Storing credentials to ' + credential_path)

        self._credentials = credentials
        return credentials


class GoogleDirectoryNode(DirectoryNode):
    def __init__(self, data, datasource):
        super().__init__(data['id'], data['name'], data['parents'] if 'parents' in data else None, datasource)

    def _populate_files(self):
        pass  # TODO implement
