from datasources.datasource import Node

class Event:

    def __init__(self, node):
        assert isinstance(node, Node)

        self.node = node

    def _action_str(self):
        raise NotImplementedError()

    def __str__(self):
        return self._action_str() + ": " + str(self.node)


class CreatedEvent(Event):
    def _action_str(self):
        return "Created"


class ModifiedEvent(Event):
    def _action_str(self):
        return "Modified"


class DeletedEvent(Event):
    def _action_str(self):
        return "Deleted"


class MovedEvent(Event):

    def __init__(self, node, old_node):
        super().__init__(node)
        self.old_node = old_node

    def _action_str(self):
        return "Moved"

    def __str__(self):
        return self._action_str() + ": " + str(self.old_node) + " -> " + str(self.node)