from dataclasses import dataclass


PRECOMPRESSED_ENCODINGS = ('zstd', 'br', 'gzip')


@dataclass
class StaticFilesSettings:
    mounts: list[tuple[str, str]]  # (route, path) pairs
    dir_to_file: str | None
    expires: str | None
    precompressed: list[str]  # encodings, by preference
