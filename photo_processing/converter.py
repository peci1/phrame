__author__ = 'Martin Pecka'


from photo_processing.photo import Photo


class PhotoConverter:
    def process_photo(self, photo):
        assert isinstance(photo, Photo)