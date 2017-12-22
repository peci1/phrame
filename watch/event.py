from datasources.datasource import Node

class Event:

    def __init__(self, node):
        assert isinstance(node, Node)

        self.node = node

    def _action_str(self):
        raise NotImplementedError()

    def __str__(self) -> str:
        return self._action_str() + ": " + self.node.id


class CreatedEvent(Event):
    def _action_str(self):
        return "Created"


class ModifiedEvent(Event):
    def _action_str(self):
        return "Modified"


class DeletedEvent(Event):
    def _action_str(self):
        return "Deleted"