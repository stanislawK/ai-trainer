"""Why a machine photo is refused (ADR-0037 *Photo route* and *Limits*, #678). None of them
carries the photo or anything read from it."""


class UnsupportedPhotoError(Exception):
    """The bytes are not a JPEG, PNG or WebP that decodes: HEIC, text, a GIF, a broken file."""


class PhotoTooLargeError(Exception):
    """The photo declares more pixels than the server decodes, or Pillow calls it a bomb."""


class NotAGymAthleteError(Exception):
    """Only athletes with gym among their sports may send a machine photo."""


class DailyPhotoLimitError(Exception):
    """The athlete has used `machine_photo_daily_limit` for their local day."""
