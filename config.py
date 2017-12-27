import os
import yaml

__author__ = 'Martin Pecka'


class Config:
    def __init__(self, config_file=os.path.join(os.path.dirname(os.path.realpath(__file__)), "config.yaml")):
        self._config_file = config_file

        self.config = {
            'delay': 300,
            'sequential': False
        }

        try:
            with open(self._config_file, 'r') as stream:
                try:
                    config = yaml.load(stream)
                    self.config.update(config)  # non-recursive update is intentional
                except yaml.YAMLError as exc:
                    print(exc)
        except IOError as exc:
            print("Creating default config")

        print("Loaded config:\n" + str(self))

    def save(self):
        print("Saving config:\n" + str(self))
        try:
            with open(self._config_file, 'w') as stream:
                try:
                    yaml.dump(self.config, stream)
                except yaml.YAMLError as exc:
                    print(exc)
        except IOError as exc:
            print(exc)

    def __str__(self):
        return str(self.config)
