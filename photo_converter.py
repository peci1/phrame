#!/usr/bin/env python3

__author__ = 'Martin Pecka'

from photo_processing.photo import Photo
from photo_processing.converter import PhotoConverter as Converter


class PhotoConverter:

    def __init__(self):
        self.converter = Converter()

    def process_photo(self, photo):
        assert isinstance(photo, Photo)
        self.converter.process_photo(photo)