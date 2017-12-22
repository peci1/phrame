import inotify
import inotify.constants
from inotify.adapters import BaseTree, _DEFAULT_EPOLL_BLOCK_DURATION_S, _LOGGER
import os


class InotifyTrees(BaseTree):
    """Almost a copy of the upstream class, just fixing bug https://github.com/dsoprea/PyInotify/issues/25"""

    def __init__(self, paths, mask=inotify.constants.IN_ALL_EVENTS,
                 block_duration_s=_DEFAULT_EPOLL_BLOCK_DURATION_S):
        super(InotifyTrees, self).__init__(mask=mask, block_duration_s=block_duration_s)

        self.__load_trees(paths)

    def __load_trees(self, paths):
        _LOGGER.debug("Adding initial watches on trees: [%s]", ",".join(map(str, paths)))

        q = paths
        while q:
            current_path = q[0]
            del q[0]

            self._i.add_watch(current_path, self._mask)

            for filename in os.listdir(current_path):
                entry_filepath = os.path.join(current_path, filename)
                if os.path.isdir(entry_filepath) is False:
                    continue

                q.append(entry_filepath)

