#!/usr/bin/env python3

__author__ = 'Martin Pecka'


from threading import Condition, Lock, Thread


class RepeatingTimer(Thread):
    """A timer that can fire periodically, be paused and resumed."""

    def __init__(self, interval, function, args=None, kwargs=None, start_paused=False):
        Thread.__init__(self)

        self.interval = interval
        self.function = function
        self.args = args if args is not None else tuple()
        self.kwargs = kwargs if kwargs is not None else dict()

        self.should_run = not start_paused
        self.should_shutdown = False

        self.control_condition = Condition(Lock())

    def pause(self):
        with self.control_condition:
            self.should_run = False
            self.control_condition.notify_all()

    def resume(self):
        with self.control_condition:
            self.should_run = True
            self.control_condition.notify_all()

    def set_interval(self, interval):
        with self.control_condition:
            self.interval = interval
            self.control_condition.notify_all()

    def shutdown(self):
        with self.control_condition:
            self.should_shutdown = True
            self.control_condition.notify_all()

    def is_paused(self):
        return not self.should_run

    def run(self):
        while not self.should_shutdown:
            with self.control_condition:
                if self.should_run:
                    # condition.wait() returns False when timeout expired, and True if it has been notified
                    while not self.control_condition.wait(self.interval):
                        self.function(*self.args, **self.kwargs)
                else:
                    self.control_condition.wait()
