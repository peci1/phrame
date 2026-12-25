import copy
import os

import watchdog.events

from datasources.datasource import DirectoryNode
from watch.watchlist import WatchList

__author__ = 'Martin Pecka'

from datasources.filesystem_datasource import FilesystemDatasource, FilesystemDirectoryNode, FilesystemFileNode
import watch.event

from threading import Lock, Condition

from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler


class EventAndWatch:
    def __init__(self, watch, event):
        self.watch = watch
        self.event = event


class Handler(FileSystemEventHandler):

    def __init__(self, datasource, watch):
        self._datasource = datasource
        self._watch = watch

    def on_any_event(self, event):
        self._datasource._has_event.acquire()
        self._datasource._event = EventAndWatch(self._watch, event)
        self._datasource._has_event.notify()
        self._datasource._has_event.release()


class LocalFilesystemDatasource(FilesystemDatasource):

    def __init__(self, dir, hidden_files=False, exclusion_patterns=list(), debug=False):
        super().__init__(hidden_files=hidden_files, exclusion_patterns=exclusion_patterns, debug=debug)

        self._dir = dir

        self._watchdog = None
        self._watch_lock = Lock()
        self._has_event = Condition(self._watch_lock)
        self._event = None

    def _get_dir(self):
        return self._dir

    def _connect(self):
        self._watchdog = Observer()

    def _disconnect(self):
        self._watchdog.unschedule_all()
        self._watchdog.stop()
        self._watchdog.join()

    def watch(self, watch_list):
        assert isinstance(watch_list, WatchList)
        paths = [node.id for node in watch_list.get_watched_nodes(recursive=False)]
        for path in paths:
            self._watchdog.schedule(Handler(self, path), path, recursive=True)
        self._watchdog.start()

        while True:
            self._has_event.acquire()
            self._has_event.wait()
            event_and_watch = self._event
            self._has_event.release()
            if event_and_watch is not None:
                event = event_and_watch.event
                print(event)
                event_type = event.event_type
                is_dir = event.is_directory
                filename = event.src_path
                watch_path = os.path.dirname(filename)
                if watch_path not in self._nodes:
                    continue  # Probably an event in an excluded subdir
                watch_path_node = self._nodes[watch_path]
                path = filename
                if event_type == watchdog.events.EVENT_TYPE_CREATED:
                    if self.exclusion_rules.is_excluded(path):
                        continue
                    if is_dir:
                        node = FilesystemDirectoryNode({"path": path, "name": filename}, self)
                        self._nodes[node.id] = node
                    else:
                        node = FilesystemFileNode({"path": path, "name": filename}, self)
                    watch_path_node.add_node(node)
                    yield watch.event.CreatedEvent(node)
                elif event_type == watchdog.events.EVENT_TYPE_MODIFIED:
                    if is_dir:
                        node = self._nodes[path]
                    else:
                        parent_node = self.find_parent_node(path)
                        node = parent_node.get_files()[path]
                    yield watch.event.ModifiedEvent(node)
                elif event_type == watchdog.events.EVENT_TYPE_DELETED:
                    if is_dir:
                        if path not in self._nodes:
                            continue  # Deleted an ignored subdir
                        node = self._nodes[path]
                        del self._nodes[node.id]
                    else:
                        parent_node = watch_path_node
                        if path not in parent_node.get_files():
                            continue  # Deleted an ignored file
                        node = parent_node.get_files()[path]
                    node.remove()
                    yield watch.event.DeletedEvent(node)
                elif event_type == watchdog.events.EVENT_TYPE_MOVED:
                    dst_path = event.dest_path
                    dst_filename = os.path.basename(dst_path)
                    # TODO probably a more complicated logic is needed when the path moves to another watch
                    if is_dir:
                        if path not in self._nodes:
                            continue  # Deleted an ignored subdir
                        node = self._nodes[path]
                        old_node = copy.copy(node)
                        del self._nodes[node.id]
                        old_node.remove()
                        if self.exclusion_rules.is_excluded(dst_path):
                            continue
                        node = FilesystemDirectoryNode({"path": dst_path, "name": dst_filename}, self)
                        self._nodes[node.id] = node
                        watch_path_node.add_node(node)
                    else:
                        parent_node = watch_path_node
                        if path not in parent_node.get_files():
                            continue  # Deleted an ignored file
                        node = parent_node.get_files()[path]
                        old_node = copy.copy(node)
                        old_node.remove()
                        if self.exclusion_rules.is_excluded(dst_path):
                            continue
                        node = FilesystemFileNode({"path": dst_path, "name": dst_filename}, self)
                        watch_path_node.add_node(node)

                    yield watch.event.MovedEvent(node, old_node)
